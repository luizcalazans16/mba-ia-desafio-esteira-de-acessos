"""Clientes dos quatro sistemas da Nimbus, idempotentes e com retentativa.

Cada operação é escrita para poder ser repetida sem efeito duplicado, porque
um sistema pode aplicar o efeito e mesmo assim responder erro:

- e-mail: 409 na criação e 404 na remoção contam como sucesso;
- GitHub: PUT/DELETE já são idempotentes;
- chat: `Idempotency-Key` fixa por pessoa e canal, então a repetição devolve o registro anterior;
- nuvem: sem chave de idempotência, então cada tentativa consulta antes de criar.

Toda chamada (inclusive as que falham) entra na trilha do pedido.
"""

import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from esteira import armazem

URL = os.environ.get("NIMBUS_SISTEMAS_URL", "http://localhost:8100")
TENTATIVAS = 30
ESPERA_MAXIMA_S = 3.0


class Transitorio(Exception):
    """Falha que vale repetir: 5xx ou erro de rede."""


async def repetir[T](operacao: Callable[[], Awaitable[T]]) -> T:
    """Repete uma operação idempotente com backoff exponencial até ela concluir."""
    for tentativa in range(1, TENTATIVAS + 1):
        try:
            return await operacao()
        except Transitorio:
            if tentativa == TENTATIVAS:
                raise
            await asyncio.sleep(min(0.3 * 2 ** (tentativa - 1), ESPERA_MAXIMA_S))
    raise AssertionError("inalcançável")


async def _chamar(pedido_id: str, metodo: str, caminho: str, aceitos: set[int], **kwargs: Any) -> httpx.Response:
    sistema = caminho.strip("/").split("/")[0]
    detalhe: dict[str, Any] = {"sistema": sistema, "metodo": metodo, "caminho": caminho}
    try:
        async with httpx.AsyncClient(base_url=URL, timeout=30) as cliente:
            resposta = await cliente.request(metodo, caminho, **kwargs)
    except httpx.TransportError as erro:
        armazem.registrar_trilha(pedido_id, "chamada_sistema", {**detalhe, "status": None, "resultado": f"erro de rede: {erro}"})
        raise Transitorio(str(erro)) from erro
    corpo = resposta.json() if resposta.content else None
    armazem.registrar_trilha(pedido_id, "chamada_sistema", {**detalhe, "status": resposta.status_code, "resultado": corpo})
    if resposta.status_code >= 500:
        raise Transitorio(f"{metodo} {caminho} respondeu {resposta.status_code}")
    if resposta.status_code not in aceitos:
        raise RuntimeError(f"{metodo} {caminho} respondeu {resposta.status_code}: {corpo}")
    return resposta


# Admissão


async def criar_email(pedido_id: str, email: str) -> str:
    await repetir(lambda: _chamar(pedido_id, "POST", "/email/contas", {201, 409}, json={"email": email}))
    return "email:conta"


async def adicionar_github(pedido_id: str, email: str, time: str) -> str:
    await repetir(lambda: _chamar(pedido_id, "PUT", f"/github/times/{time}/membros/{email}", {200}))
    return f"github:{time}"


async def adicionar_canal(pedido_id: str, email: str, canal: str) -> str:
    cabecalho = {"Idempotency-Key": f"{email}:{canal}"}
    caminho = f"/chat/canais/{canal}/membros"
    await repetir(lambda: _chamar(pedido_id, "POST", caminho, {200, 201}, json={"email": email}, headers=cabecalho))
    return f"chat:{canal}"


async def atribuir_papel(pedido_id: str, email: str, papel: str) -> str:
    async def garantir() -> None:
        # Consulta antes de cada tentativa: um 504 pode ter gravado a atribuição.
        lista = await _chamar(pedido_id, "GET", "/nuvem/papeis", {200}, params={"email": email})
        if any(a["papel"] == papel for a in lista.json()["atribuicoes"]):
            return
        await _chamar(pedido_id, "POST", "/nuvem/papeis", {201}, json={"email": email, "papel": papel})

    await repetir(garantir)
    return f"nuvem:{papel}"


# Desligamento


async def _remover_se_existir(pedido_id: str, listar: str, chave: str, email: str, remover: str, aceitos: set[int]) -> bool:
    """Consulta antes de remover, para a trilha só listar o que a pessoa de fato tinha."""
    existia = False

    async def operacao() -> None:
        nonlocal existia
        itens = (await _chamar(pedido_id, "GET", listar, {200})).json()[chave]
        if any(email == (i["email"] if isinstance(i, dict) else i) for i in itens):
            existia = True  # lembrado entre tentativas: um 504 pode ter removido de fato
            await _chamar(pedido_id, "DELETE", remover, aceitos)

    await repetir(operacao)
    return existia


async def remover_email(pedido_id: str, email: str) -> str | None:
    existia = await _remover_se_existir(pedido_id, "/email/contas", "contas", email, f"/email/contas/{email}", {204, 404})
    return "email:conta" if existia else None


async def remover_github(pedido_id: str, email: str, time: str) -> str | None:
    caminho = f"/github/times/{time}/membros"
    existia = await _remover_se_existir(pedido_id, caminho, "membros", email, f"{caminho}/{email}", {204})
    return f"github:{time}" if existia else None


async def remover_canal(pedido_id: str, email: str, canal: str) -> str | None:
    caminho = f"/chat/canais/{canal}/membros"
    existia = await _remover_se_existir(pedido_id, caminho, "registros", email, f"{caminho}/{email}", {204})
    return f"chat:{canal}" if existia else None


async def remover_papeis(pedido_id: str, email: str) -> list[str]:
    removidos: list[str] = []

    async def limpar() -> None:
        lista = await _chamar(pedido_id, "GET", "/nuvem/papeis", {200}, params={"email": email})
        for atribuicao in lista.json()["atribuicoes"]:
            await _chamar(pedido_id, "DELETE", f"/nuvem/papeis/{atribuicao['id']}", {204, 404})
            removidos.append(f"nuvem:{atribuicao['papel']}")

    await repetir(limpar)
    return list(dict.fromkeys(removidos))
