"""Pedidos e trilha de auditoria em SQLite, para sobreviver ao reinício da API.

O estado de execução do workflow (pausas, saídas de nós) fica nas sessões do
ADK, em outro arquivo SQLite. Aqui fica a visão do contrato da API (situação,
pendência, pedido estruturado, acessos) e a trilha, em ordem de gravação.
"""

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from esteira import config

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS pedidos (
    id TEXT PRIMARY KEY,
    texto TEXT NOT NULL,
    situacao TEXT NOT NULL,
    pendencia TEXT,
    pedido TEXT,
    criados TEXT NOT NULL DEFAULT '[]',
    revogados TEXT NOT NULL DEFAULT '[]',
    criado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trilha (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id TEXT NOT NULL,
    horario TEXT NOT NULL,
    etapa TEXT NOT NULL,
    detalhe TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trilha_pedido ON trilha (pedido_id, seq);
"""


def agora() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class Repositorio:
    def __init__(self, caminho: Path) -> None:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(caminho, check_same_thread=False, isolation_level=None)
        self._con.row_factory = sqlite3.Row
        self._trava = threading.Lock()
        with self._trava:
            self._con.executescript(_ESQUEMA)

    # Pedidos

    def criar_pedido(self, pedido_id: str, texto: str) -> None:
        with self._trava:
            self._con.execute(
                "INSERT INTO pedidos (id, texto, situacao, criado_em) VALUES (?, ?, ?, ?)",
                (pedido_id, texto, "aguardando_resposta", agora()),
            )

    def obter(self, pedido_id: str) -> dict[str, Any] | None:
        with self._trava:
            linha = self._con.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
        if linha is None:
            return None
        return {
            "id": linha["id"],
            "texto": linha["texto"],
            "situacao": linha["situacao"],
            "pendencia": json.loads(linha["pendencia"]) if linha["pendencia"] else None,
            "pedido": json.loads(linha["pedido"]) if linha["pedido"] else None,
            "criados": json.loads(linha["criados"]),
            "revogados": json.loads(linha["revogados"]),
        }

    def atualizar(self, pedido_id: str, **campos: Any) -> None:
        permitidos = {"situacao", "pendencia", "pedido"}
        if set(campos) - permitidos:
            raise ValueError(f"campos inválidos: {set(campos) - permitidos}")
        valores = [json.dumps(v, ensure_ascii=False) if k != "situacao" and v is not None else v for k, v in campos.items()]
        sets = ", ".join(f"{k} = ?" for k in campos)
        with self._trava:
            self._con.execute(f"UPDATE pedidos SET {sets} WHERE id = ?", (*valores, pedido_id))

    def tomar_pendencia(self, pedido_id: str, pendencia_id: str) -> dict[str, Any] | None:
        """Retira a pendência se ela for a atual. Atômico: uma resposta só a consome."""
        with self._trava:
            linha = self._con.execute("SELECT pendencia FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
            if linha is None or not linha["pendencia"]:
                return None
            pendencia = json.loads(linha["pendencia"])
            if pendencia.get("id") != pendencia_id:
                return None
            self._con.execute("UPDATE pedidos SET pendencia = NULL WHERE id = ?", (pedido_id,))
            return pendencia

    def adicionar_acessos(self, pedido_id: str, *, criados: list[dict] = (), revogados: list[dict] = ()) -> None:
        with self._trava:
            linha = self._con.execute("SELECT criados, revogados FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
            if linha is None:
                return
            atuais_c, atuais_r = json.loads(linha["criados"]), json.loads(linha["revogados"])
            atuais_c += [c for c in criados if c not in atuais_c]
            atuais_r += [r for r in revogados if r not in atuais_r]
            self._con.execute(
                "UPDATE pedidos SET criados = ?, revogados = ? WHERE id = ?",
                (json.dumps(atuais_c, ensure_ascii=False), json.dumps(atuais_r, ensure_ascii=False), pedido_id),
            )

    # Trilha

    def registrar(self, pedido_id: str, etapa: str, detalhe: Any) -> None:
        with self._trava:
            self._con.execute(
                "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
                (pedido_id, agora(), etapa, json.dumps(detalhe, ensure_ascii=False, default=str)),
            )

    def trilha(self, pedido_id: str) -> list[dict[str, Any]]:
        with self._trava:
            linhas = self._con.execute(
                "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq", (pedido_id,)
            ).fetchall()
        return [{"horario": l["horario"], "etapa": l["etapa"], "detalhe": json.loads(l["detalhe"])} for l in linhas]


repositorio = Repositorio(config.BANCO_PEDIDOS)
