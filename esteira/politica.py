"""Garantia 1: a lista de acessos sai da política, aplicada em código.

O modelo nunca escolhe acesso. Este módulo lê `dados/politica.json` e soma os
blocos `todos`, `por_time[time]` e `por_nivel[nivel]`, marcando como sensível o
que aparece em `sensiveis`. É uma função pura e determinística: o mesmo time e
nível sempre produzem a mesma lista.
"""

import json
from dataclasses import asdict, dataclass
from typing import Any

from esteira import config

# Chave da política -> sistema que atende aquele tipo de acesso.
SISTEMA_POR_CHAVE = {"times_github": "github", "canais": "chat", "papeis_nuvem": "nuvem"}


@dataclass(frozen=True)
class Acesso:
    sistema: str  # email, github, chat ou nuvem
    recurso: str  # "conta" no e-mail; time, canal ou papel nos demais
    sensivel: bool = False

    def como_dict(self) -> dict[str, Any]:
        return asdict(self)


def carregar_politica() -> dict[str, Any]:
    with config.CAMINHO_POLITICA.open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def calcular_acessos(time: str, nivel: str, politica: dict[str, Any] | None = None) -> list[Acesso]:
    """Soma os três blocos da política para o time e o nível, sem repetir."""
    politica = politica or carregar_politica()
    if time not in politica.get("por_time", {}):
        raise ValueError(f"time sem bloco na política: {time}")
    if nivel not in politica.get("por_nivel", {}):
        raise ValueError(f"nível sem bloco na política: {nivel}")

    camadas = (politica.get("todos", {}), politica["por_time"][time], politica["por_nivel"][nivel])
    sensiveis = politica.get("sensiveis", {})

    acessos: list[Acesso] = []
    if any(camada.get("email", False) for camada in camadas):
        acessos.append(Acesso("email", "conta"))
    for chave, sistema in SISTEMA_POR_CHAVE.items():
        vistos: list[str] = []
        for camada in camadas:
            for recurso in camada.get(chave, []):
                if recurso not in vistos:
                    vistos.append(recurso)
        for recurso in vistos:
            acessos.append(Acesso(sistema, recurso, recurso in sensiveis.get(chave, [])))
    return acessos


def recursos_para_revogacao(politica: dict[str, Any] | None = None) -> dict[str, list[str]]:
    """Todos os times do GitHub e canais que aparecem em qualquer bloco da política.

    No desligamento a pessoa pode ter sido admitida em qualquer time, então a
    revogação confere todos eles, inclusive os sensíveis. Papéis da nuvem não
    entram aqui porque a nuvem permite listar as atribuições pelo e-mail.
    """
    politica = politica or carregar_politica()
    blocos = [politica.get("todos", {}), *politica.get("por_time", {}).values(), *politica.get("por_nivel", {}).values()]
    resultado: dict[str, list[str]] = {"times_github": [], "canais": []}
    for chave in resultado:
        for bloco in blocos:
            for recurso in bloco.get(chave, []):
                if recurso not in resultado[chave]:
                    resultado[chave].append(recurso)
        for recurso in politica.get("sensiveis", {}).get(chave, []):
            if recurso not in resultado[chave]:
                resultado[chave].append(recurso)
    return resultado
