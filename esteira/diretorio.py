"""Cliente do diretório da Nimbus, sempre pelo servidor MCP (nunca pelo arquivo).

Cada função abre uma sessão MCP curta em `NIMBUS_DIRETORIO_URL` e chama uma
ferramenta somente leitura do servidor. Cada chamada fica registrada pelo
próprio servidor em `var/diretorio-consultas.log`.
"""

import asyncio
import json
import logging
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from esteira import config

log = logging.getLogger(__name__)


class DiretorioIndisponivel(RuntimeError):
    pass


async def _chamar(ferramenta: str, argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
    ultimo_erro: Exception | None = None
    for tentativa in range(1, 4):
        try:
            async with streamable_http_client(config.DIRETORIO_URL) as (leitura, escrita, _):
                async with ClientSession(leitura, escrita) as sessao:
                    await sessao.initialize()
                    resultado = await sessao.call_tool(ferramenta, argumentos or {})
            if resultado.isError:
                raise DiretorioIndisponivel(f"{ferramenta} respondeu erro: {resultado.content}")
            if isinstance(resultado.structuredContent, dict):
                dados = resultado.structuredContent
                return dados.get("result", dados) if set(dados) == {"result"} else dados
            texto = "".join(getattr(c, "text", "") for c in resultado.content)
            return json.loads(texto)
        except DiretorioIndisponivel:
            raise
        except Exception as erro:  # rede, protocolo
            ultimo_erro = erro
            log.warning("diretório MCP falhou (%s, tentativa %d): %s", ferramenta, tentativa, erro)
            await asyncio.sleep(0.5 * tentativa)
    raise DiretorioIndisponivel(f"diretório MCP indisponível em {config.DIRETORIO_URL}: {ultimo_erro}")


async def listar_times() -> list[dict[str, Any]]:
    return (await _chamar("listar_times"))["times"]


async def consultar_time(nome_ou_id: str) -> dict[str, Any] | None:
    dados = await _chamar("consultar_time", {"nome_ou_id": nome_ou_id})
    return dados if dados.get("encontrado") else None


async def listar_cargos() -> dict[str, Any]:
    """Devolve {"cargos": [{"id", "nome"}], "niveis": [...]}."""
    return await _chamar("listar_cargos")


async def consultar_colaborador(nome_ou_email: str) -> dict[str, Any] | None:
    dados = await _chamar("consultar_colaborador", {"nome_ou_email": nome_ou_email})
    return dados if dados.get("encontrado") else None
