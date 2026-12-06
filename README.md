# Esteira de acessos da Nimbus

Um pedido do RH em texto livre vira exatamente os acessos que a política prevê, criados uma única vez nos quatro sistemas, com aprovação do gestor para o que é sensível. Feito com Google ADK 2 (`google-adk==2.16.0`), Gemini, MCP e FastAPI.

> O modelo lê o pedido, a política decide o acesso e o código garante que ele aconteça uma vez só.

Sumário: [Arquitetura](#arquitetura) · [Garantias](#garantias) · [Como rodar](#como-rodar) · [Limitações do framework e contornos](#limitações-do-framework-e-contornos)

---

## Arquitetura

### Visão geral

```
                 ┌──────────────────────── API FastAPI :8000 (esteira/api.py) ───────────────────────┐
  RH / gestor ──►│ POST /pedidos · POST /pedidos/{id}/respostas · GET /pedidos/{id} · GET .../trilha │
                 └──────────────┬────────────────────────────────────────────────────────────────────┘
                                │ Runner + App (esteira/servico.py), 1 sessão ADK por pedido
                                ▼
         ┌──────────── Workflow ADK "esteira_de_acessos" (esteira/workflow.py) ────────────┐
         │                                                                                  │
         │  START → preparar → leitor_de_pedidos (LLM) → validar ──perguntar──► perguntar_rh │
         │             ▲                                  │                       (pausa)  │
         │             └──────────── resposta do RH ──────┼───────────────────────────┘    │
         │                                    admissao    │    desligamento                 │
         │                        ┌───────────────────────┴──────────────┐                  │
         │                aplicar_politica                       planejar_revogacao         │
         │      ┌───────┬───────┬───────┬────────┐          ┌───────┬───────┬───────┐       │
         │   prov_    prov_   prov_   prov_   aprovacao_   rev_    rev_    rev_    rev_      │
         │   email    github  chat    nuvem   gestor       email   github  chat    nuvem     │
         │      │       │       │       │     (pausa)        │       │       │       │       │
         │      │       │       │       │   prov_sensiveis   │       │       │       │       │
         │      └───────┴───┬───┴───────┴────────┘          └───────┴───┬───┴───────┘       │
         │           juncao_admissao                          juncao_desligamento           │
         │                  └──────────────────► concluir ◄─────────────┘                    │
         └──────────────────────────────────────────────────────────────────────────────────┘
               │ MCP (streamable HTTP)                     │ HTTP com repetição e idempotência
               ▼                                           ▼
     diretório :8765/mcp (esteira/diretorio.py)     sistemas :8100 (esteira/sistemas.py)

  Persistência em var/: esteira-sessoes.db (sessões e pausas do ADK) · esteira-pedidos.db (pedidos e trilha)
```

O grafo é declarado em [esteira/workflow.py](esteira/workflow.py), na função `criar_workflow()`. Só o nó `leitor_de_pedidos` usa o modelo. Todos os outros nós são código determinístico.

### Nós do workflow e o motivo de cada um

| Nó | Tipo | O que faz | Por quê |
|---|---|---|---|
| `preparar` | código | Monta a entrada do agente: o texto original, as perguntas e respostas anteriores do RH e a lista de cargos e níveis consultada no diretório pelo MCP (`listar_cargos`). | O agente vê só o que importa (`include_contents="none"`) e recebe os ids válidos para mapear "engenheira plena" em `engenheiro-de-software`/`pleno`. |
| `leitor_de_pedidos` | **LlmAgent** com `output_schema` | Converte o texto em `PedidoExtraido` (tipo, pessoa, time, cargo, nível). Sem ferramentas, `temperature=0`, sem *thinking*. | Uma única chamada barata por leitura. O agente só extrai: não confere nada e não escolhe acesso. |
| `validar` | código | Confere time (`consultar_time`), cargo e nível (`listar_cargos`) e, no desligamento, a pessoa (`consultar_colaborador`), tudo pelo MCP. Gera o e-mail pela regra 3. Emite a rota `perguntar`, `admissao` ou `desligamento`. | A conferência é determinística e passa pelo MCP. O modelo não consegue "aprovar" um time que não existe. |
| `perguntar_rh` | código + **RequestInput** | Pausa o workflow com a pergunta ao RH. A resposta vira a saída do nó e volta para `preparar`, formando o laço. | Atende a regra 5: dado faltante ou inexistente vira pergunta, e nada é criado antes da resposta. |
| `aplicar_politica` | código | `calcular_acessos(time, nivel)` sobre `dados/politica.json`. Marca os sensíveis. | É a Garantia 1. |
| `provisionar_email/github/chat/nuvem` | código, 4 ramos paralelos | Cada ramo cria os acessos **não sensíveis** do seu sistema, com `asyncio.gather` entre os recursos do ramo. | É a Garantia 4. Cada ramo tem `RetryConfig` do ADK como segunda camada de repetição. |
| `aprovacao_gestor` | código + **RequestInput**, 5º ramo paralelo | Se houver sensíveis, pausa com a pendência de aprovação (gestor, pessoa e acessos sensíveis). Se não houver, segue sem pausar. | Pausa só o próprio ramo: os 4 ramos irmãos terminam enquanto a decisão não chega (Garantia 2). |
| `provisionar_sensiveis` | código | Cria os sensíveis apenas se `aprovado is True`. Na recusa, registra e termina sem erro. | Garantia 2. |
| `juncao_admissao` | **JoinNode** | Espera os 5 ramos. | O pedido só conclui quando todos terminam. |
| `planejar_revogacao` | código | Lista todos os times do GitHub e canais que aparecem na política, inclusive os sensíveis. | Garantia 5: a revogação não depende de saber em que time a pessoa entrou. |
| `revogar_email/github/chat/nuvem` | código, 4 ramos paralelos | Revogam só o que é da pessoa (pelo e-mail dela ou pelo id da atribuição dela). | Garantias 4 e 5. |
| `juncao_desligamento` | **JoinNode** | Espera os 4 ramos. | |
| `concluir` | código | Marca o pedido como `concluido` e grava o resumo na trilha. | Só é alcançado depois de uma junção. |

### Agente

[esteira/agente.py](esteira/agente.py): um `LlmAgent` com `output_schema=PedidoExtraido`, `include_contents="none"`, `temperature=0` e `thinking_budget=0`. O modelo vem de `ESTEIRA_MODELO`.

- **Por que o agente não chama o MCP:** a conferência no diretório feita em código é determinística e evita depender do modelo para encadear ferramentas. Modelos menores às vezes devolvem resposta vazia depois de chamar uma ferramenta. Além disso, cada leitura custa exatamente uma chamada ao modelo.
- **Respostas do RH:** entram como "Pergunta / Resposta" no texto de entrada. A instrução manda a resposta mais recente prevalecer, por isso "Jurídico" e depois "Dados" resulta em `dados`.
- **Falhas do Gemini:** o modelo é um `Gemini(retry_options=...)` que repete até 6 vezes em `408`, `429` e `5xx`, com espera exponencial. Um pico de sobrecarga do Google não derruba o pedido.
- **Saída vazia ou fora do schema:** o nó `validar` não inventa valores. Ele trata o caso como dado faltante e pergunta ao RH.

### Execução personalizada e retomada

[esteira/servico.py](esteira/servico.py) é a camada de execução sobre o Runner:

- Cada pedido é uma sessão do ADK (`session_id = pedido_id`) num `SqliteSessionService` em `var/esteira-sessoes.db`.
- `abrir()` executa o workflow com o texto do RH.
- `responder()` retoma a pausa com uma mensagem `function_response` cujo `id` é o `interrupt_id` do `RequestInput`. Esse é o mesmo id que a API expõe em `pendencia.id`.
- A chamada à API só devolve quando o `run_async` termina, ou seja, quando o pedido conclui ou quando todos os ramos que não estão pausados terminaram.

### Trilha de auditoria

Fica em `var/esteira-pedidos.db`, na tabela `trilha`, e é consultada por `GET /pedidos/{id}/trilha`. Ela tem duas fontes:

1. **Plugin do ADK** ([esteira/auditoria.py](esteira/auditoria.py), `TrilhaPlugin`): grava cada saída de nó (`no_concluido`), cada pausa (`workflow_pausado`) e cada retomada (`workflow_retomado`).
2. **Gravações explícitas no código:**

   | Etapa | Onde é gravada |
   |---|---|
   | `pedido_recebido` | `servico.py` |
   | `pedido_extraido`, que é a saída do agente | `validar` |
   | `validacao_diretorio` | `validar` |
   | `pedido_estruturado` | `validar` |
   | `pergunta_rh`, `resposta_rh`, `aprovacao_solicitada`, `decisao_gestor` | `servico.py` |
   | `politica_aplicada` | `aplicar_politica` |
   | `acesso_criado`, `acesso_revogado` | nós de provisionamento e revogação |
   | `chamada_sistema`: cada escrita, com status HTTP, resultado e número da tentativa | `sistemas.py` |
   | `pedido_concluido` | `concluir` |
   | `erro` | `servico.py` |

O pedido extraído é gravado explicitamente porque a saída de um agente pode não chegar ao plugin como saída de nó. Assim a trilha não depende disso.

### Contrato da API

Implementado em [esteira/api.py](esteira/api.py). As três rotas de pedido devolvem o mesmo objeto `{pedido_id, situacao, pendencia, pedido, acessos: {criados, revogados}}`.

- Pedido inexistente: `404`.
- Pendência inexistente, ou já respondida: `409`.
- Resposta com formato errado: `422`.

Na aprovação, a pendência traz também `gestor` (`id`, `nome`, `email`), `pessoa` e `acessos_sensiveis`.

---

## Garantias

### Garantia 1: quem decide acesso é a política

- **Onde:** [esteira/politica.py](esteira/politica.py), na função `calcular_acessos` (linha 34). Ela é chamada pelo nó `aplicar_politica` em [esteira/workflow.py](esteira/workflow.py) (linha 199).
- **Como:** lê `dados/politica.json` e soma `todos` + `por_time[time]` + `por_nivel[nivel]`, sem repetir. O e-mail sai do campo `email`, e cada acesso vem marcado como sensível se constar em `sensiveis`. Os nós de provisionamento só criam o que está nessa lista.
- **Por que não depende do modelo:**
  - O agente devolve apenas tipo, pessoa, time, cargo e nível ([`PedidoExtraido`](esteira/agente.py)). Não existe campo de acesso no schema.
  - O time só segue adiante se o diretório confirmar (pelo MCP), e o time confirmado é o `id` do diretório, não o texto do modelo.
  - A função é pura: o mesmo time e nível sempre produzem a mesma lista.
  - Nada é importado de `nimbus/`: a soma foi reimplementada.
- **E-mail:** também é calculado em código, pela regra 3, em [esteira/regras.py](esteira/regras.py) (`gerar_email`, linha 20).

### Garantia 2: nada sensível sem o gestor

- **Onde:** [esteira/workflow.py](esteira/workflow.py).
  - `aprovacao_gestor` (linha 239) emite um `RequestInput` com `payload` contendo o gestor (vindo de `consultar_time` no MCP) e os acessos sensíveis.
  - `provisionar_sensiveis` (linha 260) cria os sensíveis somente se `node_input.get("aprovado") is True`.
- **Como:**
  - **Os não sensíveis não esperam:** `aprovacao_gestor` é um ramo paralelo aos quatro de provisionamento. No ADK, a pausa segura só o próprio ramo, então os não sensíveis são criados enquanto a decisão não chega.
  - **Recusa:** encerra o pedido sem os sensíveis e sem erro, passando pela junção.
  - **Reinício:** a pausa fica gravada no `SqliteSessionService` e a pendência em `esteira-pedidos.db`. Depois de reiniciar a API, a retomada (`servico.py`, linha 120) continua do ramo pausado sem refazer os ramos já concluídos.
  - **Resposta repetida:** [esteira/persistencia.py](esteira/persistencia.py), `tomar_pendencia` (linha 85), consome a pendência de forma atômica antes de retomar. Uma segunda resposta com o mesmo id recebe `409` e não executa nada.
- **Por que não depende do modelo:** a marcação de sensível vem da política, o gestor vem do diretório e a decisão vem da API. A condição é um `is True` explícito: qualquer coisa diferente de aprovação explícita não cria o sensível.

### Garantia 3: cada acesso acontece uma vez só

- **Onde:** [esteira/sistemas.py](esteira/sistemas.py). Toda escrita repete até o sistema confirmar (`_tentativas`, linha 42: até 15 tentativas, com espera exponencial de 0,5 s até 4 s).
- **Técnica de cada sistema:**

  | Sistema | Técnica | Trecho |
  |---|---|---|
  | E-mail | `409` na criação e `404` na remoção contam como sucesso. Depois de um `504` que gravou, a repetição recebe `409`. | `criar_conta_email` (linha 105), `remover_conta_email` (linha 116) |
  | GitHub | `PUT`/`DELETE` são idempotentes por natureza. A remoção consulta antes, para registrar só o que de fato existia. | `adicionar_github` (linha 130), `remover_github` (linha 150) |
  | Chat | Consulta antes de escrever e envia `Idempotency-Key` estável por pessoa e canal. Depois de `503` ou `504`, a repetição devolve o registro anterior em vez de criar outro. | `adicionar_chat` (linhas 175 a 185) |
  | Nuvem | Não tem chave de idempotência, então **consulta (`GET /nuvem/papeis?email=`) antes de cada `POST`**. As leituras nunca são afetadas pelas falhas. Se o `POST` gravou e respondeu `504`, a consulta seguinte já encontra a atribuição e o `POST` não é repetido. | `atribuir_nuvem` (linha 222, comentário na linha 225) |

- **Segunda camada:** cada ramo tem `RetryConfig` do ADK (`REPETICAO_RAMO`, [esteira/workflow.py](esteira/workflow.py), linha 38). Isso é seguro justamente porque todas as operações acima são idempotentes.
- **Por que não depende do modelo:** o modelo não participa do provisionamento. O que impede o duplicado é a ordem das chamadas no código, e não limpeza posterior: nenhuma chamada sai com efeito `duplicado`.

### Garantia 4: os quatro sistemas em paralelo

- **Onde:** [esteira/workflow.py](esteira/workflow.py), `criar_workflow()` (linha 332).
  - A aresta `(aplicar_politica, (prov_email, prov_github, prov_chat, prov_nuvem, aprovacao_gestor))` faz o *fan-out*.
  - `((... ramos ...), juncao_admissao, concluir)` faz a junção com `JoinNode`.
  - O desligamento tem a mesma forma, com `juncao_desligamento`.
- **Como:** o ADK agenda os ramos de uma mesma origem concorrentemente. Dentro de cada ramo, os recursos também vão juntos (`asyncio.gather` em `_no_provisionar`, linha 226). O `JoinNode` só dispara quando todos os predecessores terminam.
- **Comprovação:** em `GET /admin/registro`, as escritas de sistemas diferentes têm intervalos sobrepostos. Uma admissão com 8 acessos leva cerca de 10 s, contra mais de 20 s se fosse em fila.
- **Por que não depende do modelo:** o paralelismo está na estrutura do grafo, declarada em código.

### Garantia 5: desligamento não deixa sobra

- **Onde:**
  - [esteira/workflow.py](esteira/workflow.py): `planejar_revogacao` (linha 279) e os quatro ramos `revogar_*` (linhas 286 a 313).
  - [esteira/politica.py](esteira/politica.py): `recursos_para_revogacao` (linha 59).
  - [esteira/sistemas.py](esteira/sistemas.py): `remover_*`.
- **Como:**
  - A pessoa é confirmada no diretório pelo MCP (`consultar_colaborador`), e o e-mail vem do diretório.
  - A revogação cobre **todos** os times do GitHub e canais que aparecem em qualquer bloco da política, inclusive os sensíveis.
  - Na nuvem, as atribuições são listadas pelo e-mail da pessoa e removidas uma a uma pelo `id`, até a consulta voltar vazia.
  - Cada remoção repete enquanto o sistema estiver fora (`503`) e só conclui quando a consulta confirma a ausência.
  - `404` ou "não era membro" conta como sucesso.
- **Ninguém mais é afetado:** toda remoção usa o e-mail da pessoa (GitHub e chat) ou o `id` de uma atribuição listada pelo e-mail dela (nuvem).
- **Por que não depende do modelo:** o modelo só identifica o nome. A pessoa e o e-mail são confirmados no diretório, e a lista do que revogar sai da política e do estado real dos sistemas.

---

## Como rodar

### Pré-requisitos

- Python 3.12 ou superior e [uv](https://docs.astral.sh/uv/).
- Uma chave do Google AI Studio (https://aistudio.google.com/apikey).

### Variáveis do `.env`

```
cp .env.example .env      # no Windows: copy .env.example .env
```

| Variável | Obrigatória | Padrão | Descrição |
|---|---|---|---|
| `GOOGLE_API_KEY` | sim | | Chave do Google AI Studio. |
| `GOOGLE_GENAI_USE_VERTEXAI` | não | `FALSE` | Usa a API do AI Studio, não a Vertex AI. |
| `ESTEIRA_MODELO` | não | `gemini-2.5-flash` | Modelo do agente leitor. |
| `NIMBUS_SISTEMAS_URL` | não | `http://localhost:8100` | Sistemas simulados. |
| `NIMBUS_DIRETORIO_URL` | não | `http://localhost:8765/mcp` | Diretório MCP. |

O `.env` está no `.gitignore`. O `.env.example` não contém segredos.

### Subir tudo

São três terminais, todos abertos na raiz do projeto:

```
uv sync

# terminal 1: sistemas simulados
uv run nimbus-sistemas

# terminal 2: diretório da empresa (MCP)
uv run nimbus-diretorio

# terminal 3: a API da esteira, em http://localhost:8000
uv run python -m esteira
```

A documentação interativa fica em http://localhost:8000/docs.

**Estado:** a API grava o que precisa sobreviver a um reinício em `var/esteira-sessoes.db` e `var/esteira-pedidos.db`, criados sozinhos. Para começar do zero, apague esses dois arquivos com a API parada.

### Exemplo

```
curl -X POST localhost:8000/pedidos -H "Content-Type: application/json" \
  -d '{"texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."}'

uv run nimbus-verificar --pessoa carla.mendes@nimbus.dev --time risco --cargo engenheiro-de-software --nivel pleno
```

### Roteiro de validação

[scripts/fluxo_avaliador.py](scripts/fluxo_avaliador.py) reproduz os passos 1 a 11 do fluxo do avaliador contra a API real. Ele mesmo sobe a API, derruba e sobe de novo no passo 7. Antes de rodar, os dois serviços da Nimbus precisam estar no ar:

```
uv run python scripts/fluxo_avaliador.py           # passos 1 a 11, cerca de 10 chamadas ao modelo
uv run python scripts/fluxo_avaliador.py --ate 2   # só até o passo 2
```

**Escolha do modelo:** o fluxo inteiro faz cerca de 10 chamadas curtas, uma por leitura de pedido.

- O desenvolvimento usou `gemini-2.5-flash-lite`, mais barato, e ele já passou nos 11 passos.
- O padrão do `.env.example` é `gemini-2.5-flash`, com mais folga para variações de redação. O *thinking* fica desligado para reduzir custo e latência.

---

## Limitações do framework e contornos

O que foi encontrado no ADK 2.16 e como foi tratado:

1. **Resposta a uma pausa fora do `adk web`.** O cliente responde enviando uma `types.Part(function_response=FunctionResponse(id=<interrupt_id>, name="adk_request_input", response=...))`. O Runner localiza a invocação pausada pelo id. A API usa o `interrupt_id` como `pendencia.id`.
2. **Uma pausa segura apenas o próprio ramo.** Foi usado a favor: a aprovação do gestor é um ramo irmão dos quatro ramos de provisionamento, então os não sensíveis já existem quando a pendência aparece.
3. **`rerun_on_resume=False`.** Num nó com `RequestInput`, a resposta humana vira a saída do nó. Isso permitiu o laço `perguntar_rh → preparar` sem estado extra e a aprovação alimentando `provisionar_sensiveis` diretamente.
4. **Saída do agente na trilha.** O enunciado avisa que a saída de um agente pode não chegar ao plugin como saída de nó. Para não depender disso, o nó de código `validar` grava `pedido_extraido` explicitamente.
5. **`RetryConfig` repete o nó inteiro.** A repetição por chamada fica em `sistemas.py`, e o `RetryConfig` do ADK foi mantido como segunda camada. Isso só é seguro porque cada operação é idempotente.
6. **Empacotamento.** O `pyproject.toml` do repositório base empacota apenas o módulo `nimbus`. Para não alterar essa configuração, a API roda como módulo a partir da raiz (`uv run python -m esteira`), sem *entry point* próprio.
7. **Sem repetição nas chamadas ao modelo.** Por padrão (`retry_options=None`), o ADK não repete as chamadas ao Gemini. O agente usa `Gemini(retry_options=HttpRetryOptions(...))` em [esteira/agente.py](esteira/agente.py).
8. **`thinking_budget=0` não vale para todos os modelos.** Ele só é aplicado quando `ESTEIRA_MODELO` é da série 2.5. Nos demais modelos, fica o padrão de raciocínio, para que trocar o modelo no `.env` não quebre a chamada.

Restrições respeitadas: `dados/`, `nimbus/` e `testes/` não foram alterados. O código da solução não importa nada de `nimbus/`, e o diretório é consultado apenas pelo MCP.
