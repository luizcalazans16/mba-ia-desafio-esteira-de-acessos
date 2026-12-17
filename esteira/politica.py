"""Política de acessos aplicada em código.

O modelo nunca escolhe acesso: a lista de cada pessoa sai daqui, a partir do
time e do nível já conferidos no diretório. Este módulo lê `dados/politica.json`
diretamente e não importa nada de `nimbus/`.
"""

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

CAMINHO_POLITICA = Path(__file__).resolve().parent.parent / "dados" / "politica.json"
CATEGORIAS = ("times_github", "canais", "papeis_nuvem")


def carregar() -> dict[str, Any]:
    return json.loads(CAMINHO_POLITICA.read_text(encoding="utf-8"))


def acessos_para(time: str, nivel: str) -> dict[str, Any]:
    """Soma os blocos `todos`, `por_time[time]` e `por_nivel[nivel]`."""
    politica = carregar()
    blocos = (politica["todos"], politica["por_time"][time], politica["por_nivel"][nivel])
    acessos: dict[str, Any] = {"email": any(b.get("email", False) for b in blocos)}
    for categoria in CATEGORIAS:
        acessos[categoria] = list(dict.fromkeys(item for b in blocos for item in b.get(categoria, [])))
    return acessos


def separar_sensiveis(acessos: dict[str, Any]) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Divide os acessos em comuns e sensíveis conforme o bloco `sensiveis`."""
    sensiveis_politica = carregar().get("sensiveis", {})
    comuns: dict[str, Any] = {"email": acessos["email"]}
    sensiveis: dict[str, list[str]] = {}
    for categoria in CATEGORIAS:
        marcados = set(sensiveis_politica.get(categoria, []))
        comuns[categoria] = [a for a in acessos[categoria] if a not in marcados]
        sensiveis[categoria] = [a for a in acessos[categoria] if a in marcados]
    return comuns, sensiveis


def todos_da_politica(categoria: str) -> list[str]:
    """Todo recurso de uma categoria que aparece em qualquer bloco da política (para o desligamento)."""
    politica = carregar()
    blocos = [politica["todos"], *politica["por_time"].values(), *politica["por_nivel"].values(), politica.get("sensiveis", {})]
    return list(dict.fromkeys(item for b in blocos for item in b.get(categoria, [])))


def email_de(nome: str) -> str:
    """Primeiro nome e último sobrenome, minúsculas, sem acentos, separados por ponto."""
    sem_acento = "".join(c for c in unicodedata.normalize("NFKD", nome) if not unicodedata.combining(c))
    partes = re.sub(r"[^a-z\s]", "", sem_acento.lower()).split()
    if len(partes) < 2:
        raise ValueError(f"nome incompleto: {nome!r}")
    return f"{partes[0]}.{partes[-1]}@nimbus.dev"


assert email_de("Ândrea da Conceição Ávila") == "andrea.avila@nimbus.dev"
