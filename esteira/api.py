"""API HTTP da esteira de acessos (contrato do enunciado), em http://localhost:8000."""

import logging
import uuid
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from fastapi import FastAPI  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from google.adk.apps import App  # noqa: E402
from google.adk.runners import Runner  # noqa: E402
from google.adk.sessions.sqlite_session_service import SqliteSessionService  # noqa: E402
from google.genai import types  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from esteira import armazem  # noqa: E402
from esteira.plugin import TrilhaPlugin  # noqa: E402
from esteira.workflow import esteira  # noqa: E402

log = logging.getLogger("esteira")
NOME_APP, USUARIO = "esteira", "rh"
CAMINHO_SESSOES = Path(__file__).resolve().parent.parent / "var" / "sessoes.db"
CAMINHO_SESSOES.parent.mkdir(parents=True, exist_ok=True)

sessoes = SqliteSessionService(db_path=str(CAMINHO_SESSOES))
runner = Runner(app=App(name=NOME_APP, root_agent=esteira, plugins=[TrilhaPlugin()]), session_service=sessoes)
app = FastAPI(title="Esteira de acessos da Nimbus")


class NovoPedido(BaseModel):
    texto: str


class Resposta(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


def _nao_encontrado() -> JSONResponse:
    return JSONResponse(status_code=404, content={"erro": "pedido não encontrado"})


async def _executar(pedido_id: str, mensagem: types.Content) -> dict[str, Any]:
    """Roda o workflow até ele concluir ou pausar esperando uma resposta humana."""
    pendencia = None
    try:
        async for evento in runner.run_async(user_id=USUARIO, session_id=pedido_id, new_message=mensagem):
            for chamada in evento.get_function_calls():
                if chamada.name == "adk_request_input":
                    args = chamada.args or {}
                    payload = dict(args.get("payload") or {})
                    pendencia = {"id": chamada.id, "tipo": payload.pop("tipo"), "mensagem": args.get("message"), **payload}
    except Exception as erro:  # o pedido falha, mas a API responde e a trilha explica
        log.exception("pedido %s falhou", pedido_id)
        armazem.registrar_trilha(pedido_id, "erro", {"erro": repr(erro)})
        armazem.atualizar_pedido(pedido_id, situacao="falhou", pendencia=None)
        return armazem.obter_pedido(pedido_id)
    situacao = "aguardando_resposta" if pendencia else "concluido"
    armazem.atualizar_pedido(pedido_id, situacao=situacao, pendencia=pendencia)
    return armazem.obter_pedido(pedido_id)


@app.post("/pedidos", status_code=201)
async def abrir_pedido(corpo: NovoPedido) -> dict[str, Any]:
    pedido_id = str(uuid.uuid4())
    armazem.criar_pedido(pedido_id)
    armazem.registrar_trilha(pedido_id, "pedido_recebido", {"texto": corpo.texto})
    await sessoes.create_session(app_name=NOME_APP, user_id=USUARIO, session_id=pedido_id)
    return await _executar(pedido_id, types.Content(role="user", parts=[types.Part(text=corpo.texto)]))


@app.post("/pedidos/{pedido_id}/respostas")
async def responder(pedido_id: str, corpo: Resposta) -> Any:
    atual = armazem.obter_pedido(pedido_id)
    if atual is None:
        return _nao_encontrado()
    pendencia = atual["pendencia"]
    if pendencia is None or pendencia["id"] != corpo.pendencia_id:
        return JSONResponse(status_code=409, content={"erro": "não existe pendência com esse id nesse pedido"})
    if pendencia["tipo"] == "aprovacao":
        if not isinstance(corpo.resposta.get("aprovado"), bool):
            return JSONResponse(status_code=422, content={"erro": 'a resposta de aprovação é {"aprovado": true|false}'})
        etapa = "resposta_gestor"
    else:
        if not isinstance(corpo.resposta.get("texto"), str):
            return JSONResponse(status_code=422, content={"erro": 'a resposta ao RH é {"texto": "..."}'})
        etapa = "resposta_rh"
    armazem.registrar_trilha(pedido_id, etapa, {"pendencia_id": pendencia["id"], "resposta": corpo.resposta})
    # Fecha a pendência antes de retomar: uma segunda resposta igual recebe 409.
    armazem.atualizar_pedido(pedido_id, pendencia=None)
    parte = types.Part(
        function_response=types.FunctionResponse(id=pendencia["id"], name="adk_request_input", response=corpo.resposta)
    )
    return await _executar(pedido_id, types.Content(role="user", parts=[parte]))


@app.get("/pedidos/{pedido_id}")
async def consultar(pedido_id: str) -> Any:
    return armazem.obter_pedido(pedido_id) or _nao_encontrado()


@app.get("/pedidos/{pedido_id}/trilha")
async def trilha(pedido_id: str) -> Any:
    if armazem.obter_pedido(pedido_id) is None:
        return _nao_encontrado()
    return armazem.obter_trilha(pedido_id)
