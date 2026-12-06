"""Regras determinísticas de texto: normalização e e-mail corporativo."""

import re
import unicodedata

DOMINIO = "nimbus.dev"


def sem_acentos(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def normalizar(texto: str) -> str:
    """Minúsculas, sem acentos, espaços e hífens unificados."""
    base = sem_acentos(texto).casefold().strip()
    return re.sub(r"[\s_-]+", " ", base)


def gerar_email(nome_completo: str) -> str:
    """Regra 3: primeiro nome + último sobrenome, minúsculas, sem acentos, com ponto.

    Levanta ValueError quando não há nome e sobrenome.
    """
    partes = [re.sub(r"[^a-z0-9]", "", p) for p in sem_acentos(nome_completo).lower().split()]
    partes = [p for p in partes if p]
    if len(partes) < 2:
        raise ValueError(f"nome sem sobrenome: {nome_completo!r}")
    return f"{partes[0]}.{partes[-1]}@{DOMINIO}"
