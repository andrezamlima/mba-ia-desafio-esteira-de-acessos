"""Execução personalizada do workflow: abre pedidos e retoma pausas pelo Runner.

Cada pedido é uma sessão do ADK (session_id = pedido_id) guardada em SQLite,
o que permite retomar uma pausa depois de reiniciar a API. A retomada segue o
protocolo do ADK: uma mensagem com `function_response` cujo id é o
`interrupt_id` da pausa (o mesmo id que a API expõe como `pendencia.id`).
"""

import asyncio
import logging
import uuid
from typing import Any

from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types

from esteira import config
from esteira.auditoria import PEDIDO_INPUT, TrilhaPlugin
from esteira.persistencia import repositorio
from esteira.workflow import criar_workflow

log = logging.getLogger(__name__)


class PedidoNaoEncontrado(Exception):
    pass


class PendenciaInexistente(Exception):
    pass


class RespostaInvalida(Exception):
    pass


def visao(pedido_id: str) -> dict[str, Any]:
    """O objeto único devolvido pelas rotas da API."""
    pedido = repositorio.obter(pedido_id)
    if pedido is None:
        raise PedidoNaoEncontrado(pedido_id)
    return {
        "pedido_id": pedido["id"],
        "situacao": pedido["situacao"],
        "pendencia": pedido["pendencia"],
        "pedido": pedido["pedido"],
        "acessos": {"criados": pedido["criados"], "revogados": pedido["revogados"]},
    }


def _pendencia(args: dict[str, Any]) -> dict[str, Any]:
    payload = dict(args.get("payload") or {})
    return {
        "id": args.get("interruptId") or args.get("interrupt_id"),
        "tipo": payload.pop("tipo", "dado_faltante"),
        "mensagem": args.get("message"),
        **payload,  # na aprovação: gestor, pessoa e acessos_sensiveis
    }


class Esteira:
    def __init__(self) -> None:
        config.PASTA_VAR.mkdir(parents=True, exist_ok=True)
        self.sessoes = SqliteSessionService(db_path=str(config.BANCO_SESSOES))
        app = App(name=config.APP_NOME, root_agent=criar_workflow(), plugins=[TrilhaPlugin()])
        self.runner = Runner(app=app, session_service=self.sessoes)
        self._trava = asyncio.Lock()

    async def abrir(self, texto: str) -> dict[str, Any]:
        pedido_id = uuid.uuid4().hex
        repositorio.criar_pedido(pedido_id, texto)
        repositorio.registrar(pedido_id, "pedido_recebido", {"texto": texto})
        await self.sessoes.create_session(
            app_name=config.APP_NOME, user_id=config.USUARIO_RH, session_id=pedido_id, state={"pedido_id": pedido_id}
        )
        mensagem = types.Content(role="user", parts=[types.Part(text=texto)])
        async with self._trava:
            await self._executar(pedido_id, mensagem)
        return visao(pedido_id)

    async def responder(self, pedido_id: str, pendencia_id: str, resposta: dict[str, Any]) -> dict[str, Any]:
        atual = repositorio.obter(pedido_id)
        if atual is None:
            raise PedidoNaoEncontrado(pedido_id)
        pendencia = atual["pendencia"]
        if pendencia is None or pendencia.get("id") != pendencia_id:
            raise PendenciaInexistente(pendencia_id)
        if pendencia["tipo"] == "aprovacao":
            if not isinstance(resposta.get("aprovado"), bool):
                raise RespostaInvalida('na aprovação, a resposta é {"aprovado": true} ou {"aprovado": false}')
            resposta = {"aprovado": resposta["aprovado"]}
        else:
            texto = resposta.get("texto")
            if not isinstance(texto, str) or not texto.strip():
                raise RespostaInvalida('a resposta é {"texto": "..."}')
            resposta = {"texto": texto.strip()}

        async with self._trava:
            # Consome a pendência antes de retomar: uma segunda resposta recebe 409.
            if repositorio.tomar_pendencia(pedido_id, pendencia_id) is None:
                raise PendenciaInexistente(pendencia_id)
            if pendencia["tipo"] == "aprovacao":
                repositorio.registrar(
                    pedido_id,
                    "decisao_gestor",
                    {
                        "gestor": pendencia.get("gestor"),
                        "aprovado": resposta["aprovado"],
                        "acessos_sensiveis": pendencia.get("acessos_sensiveis"),
                    },
                )
            else:
                repositorio.registrar(
                    pedido_id, "resposta_rh", {"pergunta": pendencia.get("mensagem"), "resposta": resposta["texto"]}
                )
            mensagem = types.Content(
                role="user",
                parts=[types.Part(function_response=types.FunctionResponse(id=pendencia_id, name=PEDIDO_INPUT, response=resposta))],
            )
            await self._executar(pedido_id, mensagem)
        return visao(pedido_id)

    async def _executar(self, pedido_id: str, mensagem: types.Content) -> None:
        """Roda até o workflow concluir ou pausar. Ramos irmãos de uma pausa terminam antes de voltar."""
        pausas: list[dict[str, Any]] = []
        try:
            async for evento in self.runner.run_async(
                user_id=config.USUARIO_RH, session_id=pedido_id, new_message=mensagem
            ):
                for chamada in evento.get_function_calls():
                    if chamada.name == PEDIDO_INPUT:
                        pausas.append(dict(chamada.args or {}))
        except Exception as erro:
            log.exception("pedido %s falhou", pedido_id)
            repositorio.registrar(pedido_id, "erro", {"tipo": type(erro).__name__, "mensagem": str(erro)})
            repositorio.atualizar(pedido_id, situacao="falhou", pendencia=None)
            return

        situacao = repositorio.obter(pedido_id)["situacao"]
        if situacao == "concluido":
            return
        if pausas:
            pendencia = _pendencia(pausas[-1])
            repositorio.atualizar(pedido_id, situacao="aguardando_resposta", pendencia=pendencia)
            etapa = "aprovacao_solicitada" if pendencia["tipo"] == "aprovacao" else "pergunta_rh"
            repositorio.registrar(pedido_id, etapa, pendencia)
            return
        repositorio.registrar(pedido_id, "erro", {"mensagem": "o workflow terminou sem concluir nem pausar"})
        repositorio.atualizar(pedido_id, situacao="falhou", pendencia=None)
