"""Plugin de auditoria: registra na trilha o que passa pelo Runner.

Captura as pausas para resposta humana (pendências abertas) e a resposta bruta
do modelo. O pedido extraído, a decisão do gestor e as chamadas aos sistemas
são gravados pelos próprios nós e pelo cliente dos sistemas, porque a saída do
agente não chega ao plugin como saída de nó.
"""

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.adk.plugins.base_plugin import BasePlugin

from esteira import armazem


class TrilhaPlugin(BasePlugin):
    def __init__(self) -> None:
        super().__init__(name="trilha")

    async def on_event_callback(self, *, invocation_context: InvocationContext, event: Event) -> None:
        pedido_id = invocation_context.session.id
        for chamada in event.get_function_calls():
            if chamada.name == "adk_request_input":
                armazem.registrar_trilha(pedido_id, "pendencia_aberta", {"id": chamada.id, **(chamada.args or {})})
        if event.author == "interpretar" and event.content and not event.partial:
            texto = "".join(p.text or "" for p in event.content.parts or [] if not p.thought)
            if texto:
                armazem.registrar_trilha(pedido_id, "resposta_do_modelo", {"texto": texto})
        return None
