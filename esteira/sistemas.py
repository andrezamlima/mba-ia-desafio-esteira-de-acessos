"""Garantia 3: cada acesso acontece uma vez só, apesar das falhas dos sistemas.

Regra geral: toda escrita é repetida até o sistema confirmar, e nenhuma
repetição pode duplicar. Cada sistema pede uma técnica diferente:

- e-mail: `409` na criação e `404` na remoção contam como sucesso;
- GitHub: o `PUT`/`DELETE` já é idempotente, basta repetir;
- chat: consulta antes de escrever e envia `Idempotency-Key` determinística,
  então a repetição depois de um `503`/`504` devolve o registro anterior;
- nuvem: sem chave de idempotência, então *consulta antes de cada POST*
  (as leituras nunca falham). Se o POST gravou e respondeu `504`, a próxima
  consulta já encontra a atribuição e o POST não é repetido.

Cada chamada HTTP fica na trilha do pedido com o status e o resultado.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

import httpx

from esteira import config
from esteira.persistencia import repositorio

log = logging.getLogger(__name__)

MAX_TENTATIVAS = 15
TIMEOUT = httpx.Timeout(20.0, connect=5.0)


class SistemaNaoConcluiu(RuntimeError):
    """O sistema não confirmou a operação depois de todas as tentativas."""


def _p(valor: str) -> str:
    return quote(valor, safe="@")


async def _tentativas() -> AsyncIterator[int]:
    """Gera números de tentativa com espera exponencial entre elas (0,5 s até 4 s)."""
    for numero in range(1, MAX_TENTATIVAS + 1):
        if numero > 1:
            await asyncio.sleep(min(0.5 * 2 ** (numero - 2), 4.0))
        yield numero


def _resultado(status: int | None) -> str:
    if status is None:
        return "sem_resposta"
    if status == 503:
        return "indisponivel"
    if status >= 500:
        return "erro_servidor"
    if status == 409:
        return "ja_existia"
    if status == 404:
        return "nao_encontrado"
    if status < 300:
        return "sucesso"
    return "erro_cliente"


async def _http(
    pedido_id: str, sistema: str, operacao: str, metodo: str, caminho: str, tentativa: int = 1, **kwargs: Any
) -> httpx.Response | None:
    """Faz uma chamada e registra na trilha. Devolve None quando não houve resposta."""
    url = f"{config.SISTEMAS_URL}{caminho}"
    resposta: httpx.Response | None = None
    erro: str | None = None
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as cliente:
            resposta = await cliente.request(metodo, url, **kwargs)
    except httpx.HTTPError as exc:
        erro = f"{type(exc).__name__}: {exc}"
    status = resposta.status_code if resposta is not None else None
    if metodo != "GET" or erro:
        repositorio.registrar(
            pedido_id,
            "chamada_sistema",
            {
                "sistema": sistema,
                "operacao": operacao,
                "metodo": metodo,
                "caminho": caminho,
                "tentativa": tentativa,
                "status": status,
                "resultado": _resultado(status),
                **({"erro": erro} if erro else {}),
            },
        )
    log.info("%s %s %s -> %s", sistema, metodo, caminho, status or erro)
    return resposta


def _transitorio(resposta: httpx.Response | None) -> bool:
    return resposta is None or resposta.status_code >= 500


# E-mail


async def criar_conta_email(pedido_id: str, email: str) -> str:
    async for t in _tentativas():
        r = await _http(pedido_id, "email", "criar_conta", "POST", "/email/contas", t, json={"email": email})
        if _transitorio(r):
            continue
        if r.status_code in (201, 409):
            return "criado" if r.status_code == 201 else "ja_existia"
        raise SistemaNaoConcluiu(f"e-mail respondeu {r.status_code}: {r.text}")
    raise SistemaNaoConcluiu("e-mail não confirmou a criação da conta")


async def remover_conta_email(pedido_id: str, email: str) -> str:
    async for t in _tentativas():
        r = await _http(pedido_id, "email", "remover_conta", "DELETE", f"/email/contas/{_p(email)}", t)
        if _transitorio(r):
            continue
        if r.status_code in (204, 404):
            return "removido" if r.status_code == 204 else "nao_existia"
        raise SistemaNaoConcluiu(f"e-mail respondeu {r.status_code}: {r.text}")
    raise SistemaNaoConcluiu("e-mail não confirmou a remoção da conta")


# GitHub


async def adicionar_github(pedido_id: str, time: str, email: str) -> str:
    caminho = f"/github/times/{_p(time)}/membros/{_p(email)}"
    async for t in _tentativas():
        r = await _http(pedido_id, "github", "adicionar_membro", "PUT", caminho, t)
        if _transitorio(r):
            continue
        if r.status_code == 200:
            return "ja_existia" if r.json().get("ja_era_membro") else "criado"
        raise SistemaNaoConcluiu(f"github respondeu {r.status_code}: {r.text}")
    raise SistemaNaoConcluiu(f"github não confirmou {time}")


async def _membros_github(pedido_id: str, time: str) -> list[str]:
    async for t in _tentativas():
        r = await _http(pedido_id, "github", "listar_membros", "GET", f"/github/times/{_p(time)}/membros", t)
        if not _transitorio(r) and r.status_code == 200:
            return r.json().get("membros", [])
    raise SistemaNaoConcluiu(f"github não listou {time}")


async def remover_github(pedido_id: str, time: str, email: str) -> str:
    if email not in await _membros_github(pedido_id, time):
        return "nao_existia"
    caminho = f"/github/times/{_p(time)}/membros/{_p(email)}"
    async for t in _tentativas():
        r = await _http(pedido_id, "github", "remover_membro", "DELETE", caminho, t)
        if _transitorio(r):
            continue
        if r.status_code == 204:
            return "removido"
        raise SistemaNaoConcluiu(f"github respondeu {r.status_code}: {r.text}")
    raise SistemaNaoConcluiu(f"github não confirmou a remoção de {time}")


# Chat


async def _registros_chat(pedido_id: str, canal: str, email: str) -> list[dict[str, Any]]:
    async for t in _tentativas():
        r = await _http(pedido_id, "chat", "listar_membros", "GET", f"/chat/canais/{_p(canal)}/membros", t)
        if not _transitorio(r) and r.status_code == 200:
            return [reg for reg in r.json().get("registros", []) if reg.get("email") == email]
    raise SistemaNaoConcluiu(f"chat não listou {canal}")


async def adicionar_chat(pedido_id: str, canal: str, email: str) -> str:
    # Chave estável por pessoa e canal: qualquer repetição devolve o mesmo registro.
    chave = f"esteira:{email}:{canal}"
    tentou_escrever = False
    async for t in _tentativas():
        if await _registros_chat(pedido_id, canal, email):
            return "criado" if tentou_escrever else "ja_existia"
        tentou_escrever = True
        r = await _http(
            pedido_id, "chat", "adicionar_membro", "POST", f"/chat/canais/{_p(canal)}/membros", t,
            json={"email": email}, headers={"Idempotency-Key": chave},
        )
        if _transitorio(r):
            continue
        if r.status_code in (200, 201):
            return "criado"
        raise SistemaNaoConcluiu(f"chat respondeu {r.status_code}: {r.text}")
    raise SistemaNaoConcluiu(f"chat não confirmou {canal}")


async def remover_chat(pedido_id: str, canal: str, email: str) -> str:
    removeu = False
    async for t in _tentativas():
        if not await _registros_chat(pedido_id, canal, email):
            return "removido" if removeu else "nao_existia"
        r = await _http(pedido_id, "chat", "remover_membro", "DELETE", f"/chat/canais/{_p(canal)}/membros/{_p(email)}", t)
        if _transitorio(r):
            removeu = True  # pode ter aplicado; a próxima consulta confirma
            continue
        if r.status_code == 204:
            removeu = True
            continue  # confirma com nova consulta
        raise SistemaNaoConcluiu(f"chat respondeu {r.status_code}: {r.text}")
    raise SistemaNaoConcluiu(f"chat não confirmou a remoção de {canal}")


# Nuvem


async def _atribuicoes_nuvem(pedido_id: str, email: str) -> list[dict[str, Any]]:
    async for t in _tentativas():
        r = await _http(pedido_id, "nuvem", "listar_atribuicoes", "GET", "/nuvem/papeis", t, params={"email": email})
        if not _transitorio(r) and r.status_code == 200:
            return [a for a in r.json().get("atribuicoes", []) if a.get("email") == email]
    raise SistemaNaoConcluiu("nuvem não listou as atribuições")


async def atribuir_nuvem(pedido_id: str, papel: str, email: str) -> str:
    tentou_escrever = False
    async for t in _tentativas():
        # Consulta antes de cada POST: é o que impede o duplicado depois de um 504.
        if any(a.get("papel") == papel for a in await _atribuicoes_nuvem(pedido_id, email)):
            return "criado" if tentou_escrever else "ja_existia"
        tentou_escrever = True
        r = await _http(pedido_id, "nuvem", "atribuir_papel", "POST", "/nuvem/papeis", t, json={"email": email, "papel": papel})
        if _transitorio(r):
            continue
        if r.status_code == 201:
            return "criado"
        raise SistemaNaoConcluiu(f"nuvem respondeu {r.status_code}: {r.text}")
    raise SistemaNaoConcluiu(f"nuvem não confirmou {papel}")


async def remover_nuvem(pedido_id: str, email: str) -> list[str]:
    """Remove todas as atribuições da pessoa (só dela, pelo id) e devolve os papéis removidos."""
    removidos: list[str] = []
    async for t in _tentativas():
        atribuicoes = await _atribuicoes_nuvem(pedido_id, email)
        if not atribuicoes:
            return removidos  # só confirma pela consulta: nada da pessoa sobrou
        for a in atribuicoes:
            await _http(pedido_id, "nuvem", "remover_atribuicao", "DELETE", f"/nuvem/papeis/{_p(a['id'])}", t)
            if a["papel"] not in removidos:
                removidos.append(a["papel"])
            # 5xx ou sem resposta: a próxima volta consulta de novo e repete só o que restou
    raise SistemaNaoConcluiu("nuvem não confirmou a remoção das atribuições")
