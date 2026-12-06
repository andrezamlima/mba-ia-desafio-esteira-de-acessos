"""API HTTP da esteira, no contrato do enunciado. Sobe em http://localhost:8000."""

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from esteira import config
from esteira.persistencia import repositorio
from esteira.servico import Esteira, PedidoNaoEncontrado, PendenciaInexistente, RespostaInvalida, visao

config.PASTA_VAR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler(config.CAMINHO_LOG, encoding="utf-8")],
)
for ruidoso in ("httpx", "httpcore", "mcp", "google_genai", "google_adk"):
    logging.getLogger(ruidoso).setLevel(logging.WARNING)

esteira: Esteira | None = None


@asynccontextmanager
async def ciclo_de_vida(_: FastAPI):
    global esteira
    esteira = Esteira()
    yield


app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=ciclo_de_vida)


class NovoPedido(BaseModel):
    texto: str = Field(min_length=1)


class NovaResposta(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


def _erro(status: int, mensagem: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"erro": mensagem})


@app.post("/pedidos", status_code=201)
async def abrir_pedido(corpo: NovoPedido) -> dict[str, Any]:
    return await esteira.abrir(corpo.texto)


@app.post("/pedidos/{pedido_id}/respostas")
async def responder_pendencia(pedido_id: str, corpo: NovaResposta):
    try:
        return await esteira.responder(pedido_id, corpo.pendencia_id, corpo.resposta)
    except PedidoNaoEncontrado:
        return _erro(404, "pedido não encontrado")
    except PendenciaInexistente:
        return _erro(409, "não existe pendência com esse id nesse pedido")
    except RespostaInvalida as erro:
        return _erro(422, str(erro))


@app.get("/pedidos/{pedido_id}")
async def consultar_pedido(pedido_id: str):
    try:
        return visao(pedido_id)
    except PedidoNaoEncontrado:
        return _erro(404, "pedido não encontrado")


@app.get("/pedidos/{pedido_id}/trilha")
async def consultar_trilha(pedido_id: str):
    if repositorio.obter(pedido_id) is None:
        return _erro(404, "pedido não encontrado")
    return repositorio.trilha(pedido_id)
