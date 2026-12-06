"""O workflow da esteira (Google ADK 2.x): grafo, nós de código e pausas humanas.

    START -> preparar -> leitor_de_pedidos (LLM) -> validar
    validar --perguntar--> perguntar_rh --(resposta do RH)--> preparar   (laço)
    validar --admissao---> aplicar_politica
        aplicar_politica -> provisionar_email | provisionar_github | provisionar_chat
                            | provisionar_nuvem | aprovacao_gestor        (em paralelo)
        aprovacao_gestor -> provisionar_sensiveis
        (5 ramos) -> juncao_admissao -> concluir
    validar --desligamento--> planejar_revogacao
        planejar_revogacao -> revogar_email | revogar_github | revogar_chat | revogar_nuvem
        (4 ramos) -> juncao_desligamento -> concluir

Só `leitor_de_pedidos` usa o modelo. Todo o resto é código determinístico.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.workflow import START, FunctionNode, JoinNode, RetryConfig, Workflow, node
from google.genai import types

from esteira import diretorio, sistemas
from esteira.agente import PedidoExtraido, criar_agente
from esteira.persistencia import repositorio
from esteira.politica import calcular_acessos, recursos_para_revogacao
from esteira.regras import gerar_email, normalizar

log = logging.getLogger(__name__)

# Segunda camada de repetição: se um ramo esgotar as tentativas internas, o ADK
# executa o nó de novo. Seguro porque toda operação de sistemas.py é idempotente.
REPETICAO_RAMO = RetryConfig(max_attempts=3, initial_delay=2.0, backoff_factor=2.0, exceptions=["SistemaNaoConcluiu"])

_GENERO = {"engenheira": "engenheiro", "plena": "pleno"}


def _pid(ctx) -> str:
    return ctx.state["pedido_id"]


def _sem_genero(texto: str) -> str:
    return " ".join(_GENERO.get(p, p) for p in normalizar(texto).split())


# ---------------------------------------------------------------------------
# Leitura do pedido
# ---------------------------------------------------------------------------


async def preparar(ctx, node_input: Any) -> str:
    """Monta a entrada do agente: texto original + perguntas e respostas do RH."""
    if isinstance(node_input, types.Content):  # primeira execução: texto do RH
        ctx.state["texto"] = "".join(p.text or "" for p in node_input.parts or [])
        ctx.state["respostas_rh"] = []
    elif isinstance(node_input, dict):  # volta do laço: resposta a perguntar_rh
        historico = list(ctx.state.get("respostas_rh", []))
        historico.append({"pergunta": ctx.state.get("pergunta"), "resposta": str(node_input.get("texto", ""))})
        ctx.state["respostas_rh"] = historico

    catalogo = await diretorio.listar_cargos()  # consulta pelo MCP
    ctx.state["catalogo"] = catalogo
    linhas = [f"Pedido do RH:\n{ctx.state['texto']}"]
    if ctx.state.get("respostas_rh"):
        linhas.append("Respostas do RH às perguntas feitas (em ordem):")
        linhas += [f"- Pergunta: {r['pergunta']} | Resposta: {r['resposta']}" for r in ctx.state["respostas_rh"]]
    linhas.append("Cargos existentes (id: nome): " + "; ".join(f"{c['id']}: {c['nome']}" for c in catalogo["cargos"]))
    linhas.append("Níveis existentes: " + ", ".join(catalogo["niveis"]))
    return "\n".join(linhas)


def _casar_cargo(valor: str, cargos: list[dict]) -> str | None:
    alvo = _sem_genero(valor)
    for cargo in cargos:
        if alvo in (_sem_genero(cargo["id"]), _sem_genero(cargo["nome"])):
            return cargo["id"]
    return None


def _casar_nivel(valor: str, niveis: list[str]) -> str | None:
    alvo = _sem_genero(valor)
    return next((n for n in niveis if _sem_genero(n) == alvo), None)


async def _consultar_time(valor: str) -> dict | None:
    encontrado = await diretorio.consultar_time(valor)
    if encontrado is None:
        limpo = normalizar(valor)
        for prefixo in ("time de ", "time do ", "time da ", "time "):
            if limpo.startswith(prefixo):
                return await diretorio.consultar_time(limpo[len(prefixo):])
    return encontrado


async def validar(ctx, node_input: Any):
    """Confere o pedido extraído no diretório (MCP) e decide: perguntar, admitir ou desligar."""
    pid = _pid(ctx)
    try:
        if isinstance(node_input, str):
            extraido = PedidoExtraido.model_validate_json(node_input)
        else:
            extraido = PedidoExtraido.model_validate(node_input)
    except ValueError:
        # Resposta vazia ou fora do schema: não inventa nada, pergunta ao RH.
        log.warning("saída inválida do agente: %r", node_input)
        repositorio.registrar(pid, "saida_invalida_do_agente", {"saida": repr(node_input)[:500]})
        extraido = PedidoExtraido()
    repositorio.registrar(pid, "pedido_extraido", extraido.model_dump())
    catalogo = ctx.state.get("catalogo") or await diretorio.listar_cargos()
    perguntas: list[str] = []
    pessoa = (extraido.pessoa or "").strip()
    pedido: dict[str, Any] = {"tipo": extraido.tipo, "pessoa": pessoa or None}

    if extraido.tipo is None:
        perguntas.append("O pedido é de admissão ou de desligamento?")
    if not pessoa:
        perguntas.append("Qual é o nome completo da pessoa?")

    if extraido.tipo == "admissao":
        nome = pessoa or "a pessoa"
        time = None
        if not extraido.time:
            perguntas.append(f"Qual é o time de {nome}?")
        else:
            time = await _consultar_time(extraido.time)
            if time is None:
                nomes = ", ".join(t["nome"] for t in await diretorio.listar_times())
                perguntas.append(f'O time "{extraido.time}" não existe no diretório. Qual é o time de {nome}? Times existentes: {nomes}.')
        cargo = _casar_cargo(extraido.cargo, catalogo["cargos"]) if extraido.cargo else None
        if cargo is None:
            nomes = ", ".join(c["nome"] for c in catalogo["cargos"])
            inicio = f'O cargo "{extraido.cargo}" não existe no diretório. ' if extraido.cargo else ""
            perguntas.append(f"{inicio}Qual é o cargo de {nome}? Cargos existentes: {nomes}.")
        nivel = _casar_nivel(extraido.nivel, catalogo["niveis"]) if extraido.nivel else None
        if nivel is None:
            inicio = f'O nível "{extraido.nivel}" não existe no diretório. ' if extraido.nivel else ""
            perguntas.append(f"{inicio}Qual é o nível de {nome}? Níveis existentes: {', '.join(catalogo['niveis'])}.")
        email = None
        if pessoa:
            try:
                email = gerar_email(pessoa)
            except ValueError:
                perguntas.append("Qual é o nome completo (nome e sobrenome) da pessoa?")
        if not perguntas:
            pedido.update({"time": time["id"], "cargo": cargo, "nivel": nivel, "email": email})
            ctx.state["gestor"] = time["gestor"]

    elif extraido.tipo == "desligamento" and pessoa:
        colaborador = await diretorio.consultar_colaborador(pessoa)
        if colaborador is None or colaborador.get("situacao") != "ativo":
            perguntas.append(
                f'Não encontrei "{pessoa}" entre os colaboradores ativos do diretório. '
                "Qual é o nome completo ou o e-mail corporativo da pessoa?"
            )
        else:
            pedido.update(
                {
                    "pessoa": colaborador["nome"],
                    "time": colaborador["time"],
                    "cargo": colaborador["cargo"],
                    "nivel": colaborador["nivel"],
                    "email": colaborador["email"],
                }
            )

    if perguntas:
        pergunta = " ".join(perguntas)
        ctx.state["pergunta"] = pergunta
        repositorio.registrar(pid, "validacao_diretorio", {"valido": False, "pergunta": pergunta})
        yield Event(output={"pergunta": pergunta}, route="perguntar")
        return

    ctx.state["pedido"] = pedido
    repositorio.atualizar(pid, pedido=pedido)
    repositorio.registrar(pid, "pedido_estruturado", pedido)
    yield Event(output=pedido, route=pedido["tipo"])


@node(rerun_on_resume=False)
def perguntar_rh(ctx, node_input: Any):
    """Pausa o fluxo até o RH responder. A resposta vira a saída do nó e volta para `preparar`."""
    yield RequestInput(
        interrupt_id=f"pend-{uuid.uuid4().hex[:12]}",
        message=ctx.state["pergunta"],
        payload={"tipo": "dado_faltante"},
    )


# ---------------------------------------------------------------------------
# Admissão
# ---------------------------------------------------------------------------


def aplicar_politica(ctx, node_input: dict) -> dict:
    """Garantia 1: os acessos saem de dados/politica.json, calculados em código."""
    pedido = node_input
    acessos = [a.como_dict() for a in calcular_acessos(pedido["time"], pedido["nivel"])]
    plano = {"email": pedido["email"], "pessoa": pedido["pessoa"], "gestor": ctx.state.get("gestor"), "acessos": acessos}
    ctx.state["plano"] = plano
    repositorio.registrar(_pid(ctx), "politica_aplicada", {"time": pedido["time"], "nivel": pedido["nivel"], "acessos": acessos})
    return plano


async def _conceder(pid: str, email: str, acesso: dict) -> dict:
    sistema, recurso = acesso["sistema"], acesso["recurso"]
    if sistema == "email":
        resultado, recurso = await sistemas.criar_conta_email(pid, email), email
    elif sistema == "github":
        resultado = await sistemas.adicionar_github(pid, recurso, email)
    elif sistema == "chat":
        resultado = await sistemas.adicionar_chat(pid, recurso, email)
    elif sistema == "nuvem":
        resultado = await sistemas.atribuir_nuvem(pid, recurso, email)
    else:
        raise ValueError(f"sistema desconhecido: {sistema}")
    item = {"sistema": sistema, "recurso": recurso, "sensivel": acesso["sensivel"]}
    repositorio.registrar(pid, "acesso_criado", {**item, "resultado": resultado})
    return item


def _no_provisionar(sistema: str) -> FunctionNode:
    """Um ramo paralelo por sistema; dentro do ramo, os recursos também vão juntos."""

    async def provisionar(ctx, node_input: dict) -> list[dict]:
        pid, plano = _pid(ctx), node_input
        itens = [a for a in plano["acessos"] if a["sistema"] == sistema and not a["sensivel"]]
        criados = list(await asyncio.gather(*(_conceder(pid, plano["email"], a) for a in itens)))
        repositorio.adicionar_acessos(pid, criados=criados)
        return criados

    return FunctionNode(func=provisionar, name=f"provisionar_{sistema}", retry_config=REPETICAO_RAMO)


@node(rerun_on_resume=False)
def aprovacao_gestor(ctx, node_input: dict):
    """Garantia 2: sensíveis esperam o gestor do time. Pausa só este ramo."""
    sensiveis = [a for a in node_input["acessos"] if a["sensivel"]]
    if not sensiveis:
        yield Event(output={"aprovado": None, "motivo": "sem acessos sensíveis"})
        return
    gestor = node_input["gestor"]
    descricao = ", ".join(f"{a['recurso']} ({a['sistema']})" for a in sensiveis)
    yield RequestInput(
        interrupt_id=f"aprov-{uuid.uuid4().hex[:12]}",
        message=f"{gestor['nome']}, gestor(a) do time, aprova os acessos sensíveis de {node_input['pessoa']}: {descricao}?",
        payload={
            "tipo": "aprovacao",
            "gestor": gestor,
            "pessoa": node_input["pessoa"],
            "acessos_sensiveis": [{"sistema": a["sistema"], "recurso": a["recurso"]} for a in sensiveis],
        },
    )


async def provisionar_sensiveis(ctx, node_input: dict) -> list[dict]:
    """Cria os sensíveis só com aprovação explícita (`aprovado is True`)."""
    pid, plano = _pid(ctx), ctx.state["plano"]
    sensiveis = [a for a in plano["acessos"] if a["sensivel"]]
    if not sensiveis:
        return []
    if node_input.get("aprovado") is not True:
        repositorio.registrar(pid, "sensiveis_nao_criados", {"motivo": "gestor recusou", "acessos": sensiveis})
        return []
    criados = list(await asyncio.gather(*(_conceder(pid, plano["email"], a) for a in sensiveis)))
    repositorio.adicionar_acessos(pid, criados=criados)
    return criados


# ---------------------------------------------------------------------------
# Desligamento
# ---------------------------------------------------------------------------


def planejar_revogacao(ctx, node_input: dict) -> dict:
    """Garantia 5: confere todos os times e canais da política, inclusive os sensíveis."""
    plano = {"email": node_input["email"], "pessoa": node_input["pessoa"], **recursos_para_revogacao()}
    repositorio.registrar(_pid(ctx), "revogacao_planejada", plano)
    return plano


def _no_revogar(sistema: str, operacao: Callable[[str, dict], Awaitable[list[dict]]]) -> FunctionNode:
    async def revogar(ctx, node_input: dict) -> list[dict]:
        pid = _pid(ctx)
        revogados = await operacao(pid, node_input)
        for item in revogados:
            repositorio.registrar(pid, "acesso_revogado", item)
        repositorio.adicionar_acessos(pid, revogados=revogados)
        return revogados

    return FunctionNode(func=revogar, name=f"revogar_{sistema}", retry_config=REPETICAO_RAMO)


async def _revogar_email(pid: str, plano: dict) -> list[dict]:
    resultado = await sistemas.remover_conta_email(pid, plano["email"])
    return [{"sistema": "email", "recurso": plano["email"]}] if resultado == "removido" else []


async def _revogar_github(pid: str, plano: dict) -> list[dict]:
    resultados = await asyncio.gather(*(sistemas.remover_github(pid, t, plano["email"]) for t in plano["times_github"]))
    return [{"sistema": "github", "recurso": t} for t, r in zip(plano["times_github"], resultados) if r == "removido"]


async def _revogar_chat(pid: str, plano: dict) -> list[dict]:
    resultados = await asyncio.gather(*(sistemas.remover_chat(pid, c, plano["email"]) for c in plano["canais"]))
    return [{"sistema": "chat", "recurso": c} for c, r in zip(plano["canais"], resultados) if r == "removido"]


async def _revogar_nuvem(pid: str, plano: dict) -> list[dict]:
    return [{"sistema": "nuvem", "recurso": p} for p in await sistemas.remover_nuvem(pid, plano["email"])]


# ---------------------------------------------------------------------------
# Fim
# ---------------------------------------------------------------------------


def concluir(ctx, node_input: Any) -> dict:
    """Só roda depois da junção: todos os ramos terminaram."""
    pid = _pid(ctx)
    repositorio.atualizar(pid, situacao="concluido", pendencia=None)
    pedido = repositorio.obter(pid)
    resumo = {"criados": pedido["criados"], "revogados": pedido["revogados"]}
    repositorio.registrar(pid, "pedido_concluido", resumo)
    return resumo


def criar_workflow() -> Workflow:
    leitor = criar_agente()
    prov_email, prov_github, prov_chat, prov_nuvem = (_no_provisionar(s) for s in ("email", "github", "chat", "nuvem"))
    prov_sensiveis = FunctionNode(func=provisionar_sensiveis, name="provisionar_sensiveis", retry_config=REPETICAO_RAMO)
    rev_email = _no_revogar("email", _revogar_email)
    rev_github = _no_revogar("github", _revogar_github)
    rev_chat = _no_revogar("chat", _revogar_chat)
    rev_nuvem = _no_revogar("nuvem", _revogar_nuvem)
    juncao_admissao = JoinNode(name="juncao_admissao")
    juncao_desligamento = JoinNode(name="juncao_desligamento")

    return Workflow(
        name="esteira_de_acessos",
        edges=[
            (START, preparar, leitor, validar),
            (validar, {"perguntar": perguntar_rh, "admissao": aplicar_politica, "desligamento": planejar_revogacao}),
            (perguntar_rh, preparar),
            (aplicar_politica, (prov_email, prov_github, prov_chat, prov_nuvem, aprovacao_gestor)),
            (aprovacao_gestor, prov_sensiveis),
            ((prov_email, prov_github, prov_chat, prov_nuvem, prov_sensiveis), juncao_admissao, concluir),
            (planejar_revogacao, (rev_email, rev_github, rev_chat, rev_nuvem)),
            ((rev_email, rev_github, rev_chat, rev_nuvem), juncao_desligamento, concluir),
        ],
    )
