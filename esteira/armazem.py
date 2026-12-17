"""Persistência própria da esteira: pedidos, trilha de auditoria e acessos.

Fica em SQLite (`var/esteira.db`) para sobreviver ao reinício da API. As
sessões do ADK ficam em outro arquivo (`var/sessoes.db`).
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CAMINHO = Path(__file__).resolve().parent.parent / "var" / "esteira.db"


def _conexao() -> sqlite3.Connection:
    CAMINHO.parent.mkdir(parents=True, exist_ok=True)
    conexao = sqlite3.connect(CAMINHO)
    conexao.row_factory = sqlite3.Row
    conexao.executescript(
        """
        CREATE TABLE IF NOT EXISTS pedidos (
            id TEXT PRIMARY KEY, situacao TEXT NOT NULL, pendencia TEXT, pedido TEXT);
        CREATE TABLE IF NOT EXISTS trilha (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, pedido_id TEXT NOT NULL,
            horario TEXT NOT NULL, etapa TEXT NOT NULL, detalhe TEXT);
        CREATE TABLE IF NOT EXISTS acessos (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, pedido_id TEXT NOT NULL, tipo TEXT NOT NULL,
            item TEXT NOT NULL, UNIQUE (pedido_id, tipo, item));
        """
    )
    return conexao


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def criar_pedido(pedido_id: str) -> None:
    with _conexao() as c:
        c.execute("INSERT INTO pedidos (id, situacao) VALUES (?, 'em_andamento')", (pedido_id,))


def atualizar_pedido(pedido_id: str, **campos: Any) -> None:
    valores = {k: (json.dumps(v, ensure_ascii=False) if k in ("pendencia", "pedido") else v) for k, v in campos.items()}
    atribuicoes = ", ".join(f"{k} = ?" for k in valores)
    with _conexao() as c:
        c.execute(f"UPDATE pedidos SET {atribuicoes} WHERE id = ?", (*valores.values(), pedido_id))


def obter_pedido(pedido_id: str) -> dict[str, Any] | None:
    with _conexao() as c:
        linha = c.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
        if linha is None:
            return None
        acessos = c.execute("SELECT tipo, item FROM acessos WHERE pedido_id = ? ORDER BY seq", (pedido_id,)).fetchall()
    return {
        "pedido_id": linha["id"],
        "situacao": linha["situacao"],
        "pendencia": json.loads(linha["pendencia"]) if linha["pendencia"] else None,
        "pedido": json.loads(linha["pedido"]) if linha["pedido"] else None,
        "acessos": {
            "criados": [a["item"] for a in acessos if a["tipo"] == "criado"],
            "revogados": [a["item"] for a in acessos if a["tipo"] == "revogado"],
        },
    }


def registrar_acesso(pedido_id: str, tipo: str, item: str) -> None:
    with _conexao() as c:
        c.execute("INSERT OR IGNORE INTO acessos (pedido_id, tipo, item) VALUES (?, ?, ?)", (pedido_id, tipo, item))


def registrar_trilha(pedido_id: str, etapa: str, detalhe: Any) -> None:
    with _conexao() as c:
        c.execute(
            "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
            (pedido_id, agora(), etapa, json.dumps(detalhe, ensure_ascii=False, default=str)),
        )


def obter_trilha(pedido_id: str) -> list[dict[str, Any]]:
    with _conexao() as c:
        linhas = c.execute("SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq", (pedido_id,)).fetchall()
    return [{"horario": l["horario"], "etapa": l["etapa"], "detalhe": json.loads(l["detalhe"])} for l in linhas]
