"""Agente que lê o pedido do RH e devolve um pedido estruturado.

Ele só extrai dados do texto. Não escolhe acessos e não confere o diretório:
a conferência é feita depois, em código, pelo servidor MCP (ver `workflow.validar`).
"""

import os
from typing import Literal

from google.adk.agents import LlmAgent
from google.adk.models.google_llm import Gemini
from google.genai import types
from pydantic import BaseModel, Field

MODELO = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")


class PedidoExtraido(BaseModel):
    tipo: Literal["admissao", "desligamento"] | None = Field(default=None, description="admissao ou desligamento; null se não estiver claro")
    pessoa: str | None = Field(default=None, description="nome completo da pessoa como escrito; null se ausente")
    time: str | None = Field(default=None, description="id do time da lista, ou o nome como escrito se não estiver na lista; null se ausente")
    cargo: str | None = Field(default=None, description="id do cargo da lista, ou o nome como escrito se não estiver na lista; null se ausente")
    nivel: str | None = Field(default=None, description="junior, pleno ou senior; ou como escrito se for outro; null se ausente")


INSTRUCAO = """Você lê pedidos do RH da Nimbus, em português, e extrai um pedido estruturado.

Regras:
- tipo: "admissao" para entrada/contratação, "desligamento" para saída/demissão/último dia.
- pessoa: o nome completo da pessoa exatamente como aparece no texto.
- time, cargo, nivel: use o id da lista de referência quando o texto citar claramente um deles,
  ignorando gênero e acentos ("engenheira de software plena" -> cargo "engenheiro-de-software", nivel "pleno";
  "sênior" -> "senior"; "júnior" -> "junior"; "time de Risco" -> "risco").
- Se o texto citar um time, cargo ou nível que NÃO está na lista, devolva o valor como escrito, sem trocar por outro.
- Se a informação não aparece no texto, devolva null. Nunca invente nem deduza valores.
- Datas de início ou de saída não importam.
- Considere a conversa inteira: respostas do RH completam ou corrigem o pedido original.
"""

interpretar = LlmAgent(
    name="interpretar",
    model=Gemini(model=MODELO, retry_options=types.HttpRetryOptions(attempts=6, initial_delay=2, exp_base=2)),
    instruction=INSTRUCAO,
    output_schema=PedidoExtraido,
    generate_content_config=types.GenerateContentConfig(temperature=0),
)
