"""O agente que lê o pedido do RH e devolve um pedido estruturado.

Ele só extrai dados do texto (output_schema). Não escolhe acesso e não confere
nada no diretório: a conferência é feita em código, pelo MCP, no nó `validar`
do workflow. Uma única chamada ao modelo por leitura, sem ferramentas, para
gastar pouco e não depender do modelo para encadear chamadas.
"""

from typing import Literal

from google.adk.agents import LlmAgent
from google.genai import types
from pydantic import BaseModel, Field

from esteira import config


class PedidoExtraido(BaseModel):
    tipo: Literal["admissao", "desligamento"] | None = Field(
        default=None, description="admissao ou desligamento; null se o texto não deixar claro"
    )
    pessoa: str | None = Field(default=None, description="nome completo da pessoa, como escrito")
    time: str | None = Field(default=None, description="time citado, como escrito (ex.: Risco); null se não citado")
    cargo: str | None = Field(default=None, description="id do cargo da lista, ou o texto citado se não estiver na lista")
    nivel: str | None = Field(default=None, description="junior, pleno ou senior; ou o texto citado se for outro")


INSTRUCAO = """Você lê pedidos do RH da Nimbus, escritos em português, e devolve o pedido estruturado.

Regras:
- tipo: "admissao" para entrada/contratação/admissão; "desligamento" para saída/desligamento/demissão.
- pessoa: o nome completo da pessoa exatamente como escrito no texto.
- time: o nome do time como citado (ex.: "Risco", "Plataforma"). Não deduza o time a partir do cargo.
- cargo: o id da lista de cargos existentes que corresponde ao cargo citado, ignorando gênero e acentos
  (ex.: "engenheira de software" -> "engenheiro-de-software"). Se o cargo citado não estiver na lista,
  devolva o texto citado.
- nivel: "junior", "pleno" ou "senior", ignorando gênero e acentos (ex.: "plena" -> "pleno",
  "sênior" -> "senior", "júnior" -> "junior"). Se for outro nível, devolva o texto citado.
- As respostas do RH às perguntas complementam o pedido original; quando uma resposta mais recente
  contradiz uma anterior, vale a mais recente.
- Use null para qualquer campo que não foi informado. Nunca invente nem chute valores.
- Datas de início ou de último dia não fazem parte do pedido estruturado.
"""


def criar_agente() -> LlmAgent:
    return LlmAgent(
        name="leitor_de_pedidos",
        model=config.MODELO,
        description="Transforma o texto livre do RH em pedido estruturado.",
        instruction=INSTRUCAO,
        include_contents="none",  # só vê a entrada montada pelo nó anterior
        output_schema=PedidoExtraido,
        generate_content_config=types.GenerateContentConfig(
            temperature=0,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        ),
    )
