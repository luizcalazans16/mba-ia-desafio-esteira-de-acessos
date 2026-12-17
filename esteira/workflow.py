"""Workflow da esteira de acessos (Google ADK 2.x).

Grafo:

    START -> entrada -> interpretar (LlmAgent) -> validar
    validar --perguntar--> pergunta_rh --> entrada               (loop até o pedido ficar completo)
    validar --admissao---> politica -> (criar_email, criar_github, criar_chat, criar_nuvem, sensiveis)
                                     -> juntar_admissao -> concluir
    validar --desligamento-> (revogar_email, revogar_github, revogar_chat, revogar_nuvem)
                                     -> juntar_desligamento -> concluir

Só `interpretar` usa o modelo. Validação, política, provisionamento e aprovação são código.
"""

import asyncio
import unicodedata
from typing import Any

from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.workflow import JoinNode, Workflow, node
from google.genai import types

from esteira import armazem, diretorio, politica, sistemas
from esteira.agente import interpretar


def _normalizar(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.strip().casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _texto(entrada: Any) -> str:
    if isinstance(entrada, types.Content):
        return "".join(p.text or "" for p in entrada.parts or [])
    return str(entrada)


# Interpretação e conferência


async def entrada(ctx: Context, node_input: Any) -> Event:
    """Acumula a conversa com o RH e monta a entrada do agente com o catálogo do diretório (via MCP)."""
    conversa = list(ctx.state.get("conversa", []))
    if isinstance(node_input, dict):  # resposta do RH a uma pergunta
        conversa.append(f"Pergunta ao RH: {ctx.state.get('ultima_pergunta')}\nResposta do RH: {node_input.get('texto', '')}")
    else:
        conversa.append(f"Pedido do RH: {_texto(node_input)}")
    times = (await diretorio.consultar("listar_times"))["times"]
    catalogo = await diretorio.consultar("listar_cargos")
    referencia = (
        "Times (id: nome): " + "; ".join(f"{t['id']}: {t['nome']}" for t in times) + "\n"
        "Cargos (id: nome): " + "; ".join(f"{c['id']}: {c['nome']}" for c in catalogo["cargos"]) + "\n"
        "Níveis: " + ", ".join(catalogo["niveis"])
    )
    prompt = f"Lista de referência do diretório:\n{referencia}\n\nConversa com o RH:\n" + "\n\n".join(conversa)
    return Event(output=prompt, state={"conversa": conversa})


async def validar(ctx: Context, node_input: dict[str, Any]) -> Event:
    """Confere no diretório (MCP) o que o agente extraiu. Falta ou valor inexistente vira pergunta ao RH."""
    pedido_id = ctx.session.id
    extraido = dict(node_input)
    armazem.registrar_trilha(pedido_id, "pedido_extraido", extraido)
    tipo, pessoa = extraido.get("tipo"), extraido.get("pessoa")
    nome = pessoa or "a pessoa"
    perguntas: list[str] = []
    pedido: dict[str, Any] = {"tipo": tipo, "pessoa": pessoa}

    if tipo not in ("admissao", "desligamento"):
        perguntas.append("O pedido é de admissão ou de desligamento?")
    if not pessoa or len(pessoa.split()) < 2:
        perguntas.append("Qual é o nome completo da pessoa?")

    if tipo == "admissao":
        time, cargo, nivel = extraido.get("time"), extraido.get("cargo"), extraido.get("nivel")
        times = (await diretorio.consultar("listar_times"))["times"]
        opcoes_time = ", ".join(t["nome"] for t in times)
        if not time:
            perguntas.append(f"Qual é o time de {nome}? Opções: {opcoes_time}.")
        else:
            achado = await diretorio.consultar("consultar_time", nome_ou_id=time)
            if achado.get("encontrado"):
                pedido["time"] = achado["id"]
                pedido_gestor = achado["gestor"]
            else:
                perguntas.append(f"O time '{time}' não existe no diretório. Qual é o time de {nome}? Opções: {opcoes_time}.")
        catalogo = await diretorio.consultar("listar_cargos")
        cargos = {_normalizar(c["id"]): c["id"] for c in catalogo["cargos"]} | {
            _normalizar(c["nome"]): c["id"] for c in catalogo["cargos"]
        }
        if not cargo:
            perguntas.append(f"Qual é o cargo de {nome}? Opções: {', '.join(c['nome'] for c in catalogo['cargos'])}.")
        elif _normalizar(cargo) not in cargos:
            perguntas.append(f"O cargo '{cargo}' não existe no diretório. Qual é o cargo de {nome}?")
        else:
            pedido["cargo"] = cargos[_normalizar(cargo)]
        if not nivel:
            perguntas.append(f"Qual é o nível de {nome}? Opções: {', '.join(catalogo['niveis'])}.")
        elif _normalizar(nivel) not in catalogo["niveis"]:
            perguntas.append(f"O nível '{nivel}' não existe no diretório. Qual é o nível de {nome}?")
        else:
            pedido["nivel"] = _normalizar(nivel)
        if "time" in pedido and not perguntas:
            pedido["gestor"] = pedido_gestor
    elif tipo == "desligamento" and pessoa:
        achado = await diretorio.consultar("consultar_colaborador", nome_ou_email=pessoa)
        if achado.get("encontrado") and achado.get("situacao") == "ativo":
            pedido.update(pessoa=achado["nome"], email=achado["email"])
        else:
            perguntas.append(f"Não encontrei '{pessoa}' entre os colaboradores ativos. Qual é o nome completo ou o e-mail?")

    publico = {k: v for k, v in pedido.items() if k in ("tipo", "pessoa", "time", "cargo", "nivel")}
    armazem.atualizar_pedido(pedido_id, pedido=publico)
    if perguntas:
        mensagem = " ".join(perguntas)
        armazem.registrar_trilha(pedido_id, "pergunta_rh", {"mensagem": mensagem})
        return Event(output={"mensagem": mensagem}, route="perguntar", state={"ultima_pergunta": mensagem})
    armazem.registrar_trilha(pedido_id, "pedido_estruturado", pedido)
    return Event(output=pedido, route=tipo)


async def pergunta_rh(node_input: dict[str, Any]):
    """Pausa este ramo até o RH responder. A resposta vira a saída do nó e volta para `entrada`."""
    yield RequestInput(message=node_input["mensagem"], payload={"tipo": "dado_faltante"})


# Admissão


async def politica_de_acessos(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Aplica `dados/politica.json` ao time e ao nível. O modelo não participa daqui em diante."""
    acessos = politica.acessos_para(node_input["time"], node_input["nivel"])
    comuns, sensiveis = politica.separar_sensiveis(acessos)
    plano = {"email": politica.email_de(node_input["pessoa"]), "gestor": node_input["gestor"], "comuns": comuns, "sensiveis": sensiveis}
    armazem.registrar_trilha(ctx.session.id, "politica_aplicada", plano)
    return plano


async def _executar(pedido_id: str, tipo: str, chamadas: list) -> list[str]:
    """Roda as chamadas de um sistema ao mesmo tempo e registra os acessos que mudaram."""
    itens = await asyncio.gather(*chamadas)
    planos = [i for item in itens for i in (item if isinstance(item, list) else [item]) if i]
    for item in planos:
        armazem.registrar_acesso(pedido_id, tipo, item)
    return planos


async def criar_email(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pid, email = ctx.session.id, node_input["email"]
    return await _executar(pid, "criado", [sistemas.criar_email(pid, email)] if node_input["comuns"]["email"] else [])


async def criar_github(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pid, email = ctx.session.id, node_input["email"]
    return await _executar(pid, "criado", [sistemas.adicionar_github(pid, email, t) for t in node_input["comuns"]["times_github"]])


async def criar_chat(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pid, email = ctx.session.id, node_input["email"]
    return await _executar(pid, "criado", [sistemas.adicionar_canal(pid, email, c) for c in node_input["comuns"]["canais"]])


async def criar_nuvem(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pid, email = ctx.session.id, node_input["email"]
    return await _executar(pid, "criado", [sistemas.atribuir_papel(pid, email, p) for p in node_input["comuns"]["papeis_nuvem"]])


@node(rerun_on_resume=True)
async def sensiveis(ctx: Context, node_input: dict[str, Any]):
    """Acessos sensíveis só depois do gestor do time. A pausa vale só para este ramo."""
    pid, email, gestor, marcados = ctx.session.id, node_input["email"], node_input["gestor"], node_input["sensiveis"]
    itens = [f"github:{t}" for t in marcados["times_github"]] + [f"chat:{c}" for c in marcados["canais"]] + [
        f"nuvem:{p}" for p in marcados["papeis_nuvem"]
    ]
    if not itens:
        yield {"aprovado": None, "criados": []}
        return
    interrupt_id = f"aprovacao:{pid}"
    resposta = ctx.resume_inputs.get(interrupt_id)
    if resposta is None:
        yield RequestInput(
            interrupt_id=interrupt_id,
            message=f"{gestor['nome']} precisa aprovar os acessos sensíveis de {email}: {', '.join(itens)}.",
            payload={"tipo": "aprovacao", "gestor": gestor, "acessos": itens},
        )
        return
    aprovado = resposta.get("aprovado") is True
    armazem.registrar_trilha(pid, "decisao_gestor", {"gestor": gestor, "aprovado": aprovado, "acessos": itens})
    criados: list[str] = []
    if aprovado:
        chamadas = (
            [sistemas.adicionar_github(pid, email, t) for t in marcados["times_github"]]
            + [sistemas.adicionar_canal(pid, email, c) for c in marcados["canais"]]
            + [sistemas.atribuir_papel(pid, email, p) for p in marcados["papeis_nuvem"]]
        )
        criados = await _executar(pid, "criado", chamadas)
    yield {"aprovado": aprovado, "criados": criados}


# Desligamento: revoga tudo que a política poderia ter dado, inclusive os sensíveis.


async def revogar_email(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pid = ctx.session.id
    return await _executar(pid, "revogado", [sistemas.remover_email(pid, node_input["email"])])


async def revogar_github(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pid, email = ctx.session.id, node_input["email"]
    return await _executar(pid, "revogado", [sistemas.remover_github(pid, email, t) for t in politica.todos_da_politica("times_github")])


async def revogar_chat(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pid, email = ctx.session.id, node_input["email"]
    return await _executar(pid, "revogado", [sistemas.remover_canal(pid, email, c) for c in politica.todos_da_politica("canais")])


async def revogar_nuvem(ctx: Context, node_input: dict[str, Any]) -> list[str]:
    pid = ctx.session.id
    return await _executar(pid, "revogado", [sistemas.remover_papeis(pid, node_input["email"])])


async def concluir(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    armazem.registrar_trilha(ctx.session.id, "concluido", node_input)
    return node_input


juntar_admissao = JoinNode(name="juntar_admissao")
juntar_desligamento = JoinNode(name="juntar_desligamento")
provisionar = (criar_email, criar_github, criar_chat, criar_nuvem, sensiveis)
revogar = (revogar_email, revogar_github, revogar_chat, revogar_nuvem)

esteira = Workflow(
    name="esteira",
    edges=[
        ("START", entrada, interpretar, validar),
        (validar, {"perguntar": pergunta_rh, "admissao": politica_de_acessos, "desligamento": revogar}),
        (pergunta_rh, entrada),
        (politica_de_acessos, provisionar, juntar_admissao, concluir),
        (revogar, juntar_desligamento, concluir),
    ],
)
