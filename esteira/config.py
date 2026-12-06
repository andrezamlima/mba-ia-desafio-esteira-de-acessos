"""Configuração lida do ambiente (.env na raiz do projeto)."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

MODELO = os.getenv("ESTEIRA_MODELO", "gemini-2.5-flash")
SISTEMAS_URL = os.getenv("NIMBUS_SISTEMAS_URL", "http://localhost:8100").rstrip("/")
DIRETORIO_URL = os.getenv("NIMBUS_DIRETORIO_URL", "http://localhost:8765/mcp")

CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"
PASTA_VAR = RAIZ / "var"
BANCO_PEDIDOS = PASTA_VAR / "esteira-pedidos.db"
BANCO_SESSOES = PASTA_VAR / "esteira-sessoes.db"
CAMINHO_LOG = PASTA_VAR / "esteira.log"

APP_NOME = "esteira_de_acessos"
USUARIO_RH = "rh"

HOST = "127.0.0.1"
PORTA = 8000
