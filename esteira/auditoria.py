"""Plugin do ADK que alimenta a trilha de auditoria com o que o runner produz.

Registra cada saída de nó do workflow, cada pausa aberta (RequestInput) e cada
retomada recebida. A saída do agente não chega aqui como saída de nó, por
isso o pedido extraído é gravado explicitamente pelo nó `validar` do workflow,
e as chamadas aos sistemas são gravadas por `esteira/sistemas.py`.
"""

from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from esteira.persistencia import repositorio

PEDIDO_INPUT = "adk_request_input"


def _resumo(valor: Any, limite: int = 2000) -> Any:
    texto = repr(valor)
    if len(texto) <= limite:
        return valor if isinstance(valor, (dict, list, str, int, float, bool, type(None))) else texto
    return texto[:limite] + "..."


class TrilhaPlugin(BasePlugin):
    def __init__(self) -> None:
        super().__init__(name="trilha_de_auditoria")

    async def on_user_message_callback(
        self, *, invocation_context: InvocationContext, user_message: types.Content
    ) -> types.Content | None:
        pedido_id = invocation_context.session.id
        for parte in user_message.parts or []:
            if parte.function_response and parte.function_response.name == PEDIDO_INPUT:
                repositorio.registrar(
                    pedido_id,
                    "workflow_retomado",
                    {"pendencia_id": parte.function_response.id, "resposta": parte.function_response.response},
                )
        return None

    async def on_event_callback(self, *, invocation_context: InvocationContext, event: Event) -> Event | None:
        pedido_id = invocation_context.session.id
        caminho = event.node_info.path if event.node_info else None
        for chamada in event.get_function_calls():
            if chamada.name == PEDIDO_INPUT:
                repositorio.registrar(pedido_id, "workflow_pausado", {"no": caminho, "pausa": chamada.args})
        if event.output is not None and caminho:
            repositorio.registrar(pedido_id, "no_concluido", {"no": caminho, "saida": _resumo(event.output)})
        return None
