# Esteira de acessos da Nimbus

Pedido do RH em texto livre → exatamente os acessos da política, criados uma única vez, com aprovação do gestor para o que é sensível. Feito com **Google ADK 2.16.1** (workflow em grafo + `LlmAgent` Gemini), **FastAPI** e o diretório consultado por **MCP**.

> O modelo lê o pedido, a política decide o acesso e o código garante que ele aconteça uma vez só.

## Arquitetura

```
                         ┌───────────────── perguntar ───────────────┐
                         ▼                                           │
START ──▶ entrada ──▶ interpretar ──▶ validar ──┬── perguntar ──▶ pergunta_rh (RequestInput)
          (código+MCP)  (LlmAgent)   (código+MCP)│
                                                 ├── admissao ──▶ politica_de_acessos ──┬─▶ criar_email  ─┐
                                                 │                                       ├─▶ criar_github ─┤
                                                 │                                       ├─▶ criar_chat   ─┼─▶ juntar_admissao ─┐
                                                 │                                       ├─▶ criar_nuvem  ─┤                    │
                                                 │                                       └─▶ sensiveis    ─┘                    ├─▶ concluir
                                                 │                               (RequestInput ao gestor)                       │
                                                 └── desligamento ──┬─▶ revogar_email  ─┐                                       │
                                                                    ├─▶ revogar_github ─┼─▶ juntar_desligamento ────────────────┘
                                                                    ├─▶ revogar_chat   ─┤
                                                                    └─▶ revogar_nuvem  ─┘
```

O grafo está em [`esteira/workflow.py`](esteira/workflow.py) (objeto `esteira`, no fim do arquivo).

| Nó | Tipo | O que faz e por quê |
|---|---|---|
| `entrada` | código | Acumula a conversa com o RH (pedido original + perguntas e respostas) no estado da sessão e busca no diretório, **via MCP**, a lista de times, cargos e níveis para o agente ter os ids válidos. Assim o agente vê sempre a conversa inteira numa única chamada ao modelo. |
| `interpretar` | `LlmAgent` ([`esteira/agente.py`](esteira/agente.py)) | Único ponto em que o modelo entra. Com `output_schema=PedidoExtraido`, devolve `tipo`, `pessoa`, `time`, `cargo`, `nivel` — ou `null` quando falta. Temperatura 0, retentativa HTTP no cliente Gemini. Não tem ferramentas: só extrai, não decide nada. |
| `validar` | código | Confere tudo no diretório **pelo MCP** (`consultar_time`, `listar_cargos`, `consultar_colaborador`). Se falta dado ou o valor não existe, roteia para `perguntar`; senão roteia para `admissao` ou `desligamento`. Por ser código, o modelo não consegue “chutar” um time. |
| `pergunta_rh` | código + `RequestInput` | Pausa o workflow até o RH responder pela API; a resposta volta para `entrada` (loop). Nada é criado antes de o pedido estar completo, porque os nós de sistema só ficam depois de `validar`. |
| `politica_de_acessos` | código | Soma `todos` + `por_time[time]` + `por_nivel[nivel]` de `dados/politica.json`, separa os sensíveis e calcula o e-mail. |
| `criar_*` (4) | código | Um ramo por sistema, todos em paralelo (fan-out do ADK). Dentro de cada ramo, os recursos também vão em paralelo (`asyncio.gather`). |
| `sensiveis` | código + `RequestInput` | 5º ramo paralelo: pede aprovação ao gestor do time. A pausa vale só para este ramo; os outros quatro terminam antes de a API responder. Aprovado → cria os sensíveis; recusado → termina sem eles. |
| `revogar_*` (4) | código | Desligamento: um ramo por sistema, em paralelo. Considera todos os times e canais citados em qualquer bloco da política (inclusive os sensíveis) e, na nuvem, todas as atribuições do e-mail. |
| `juntar_*` | `JoinNode` | Junção: espera todos os ramos. `concluir` registra o fim na trilha. |

Outras peças:

- [`esteira/api.py`](esteira/api.py) — FastAPI com o contrato do enunciado. Usa `Runner` + `App` do ADK com `SqliteSessionService` (`var/sessoes.db`): a sessão do ADK guarda o histórico de eventos, e o workflow é reconstruído dela na retomada, inclusive depois de reiniciar a API.
- [`esteira/armazem.py`](esteira/armazem.py) — SQLite próprio (`var/esteira.db`) com situação/pendência de cada pedido, acessos criados/revogados e a trilha.
- [`esteira/plugin.py`](esteira/plugin.py) — `TrilhaPlugin` (plugin do ADK) que grava na trilha as pendências abertas e a resposta bruta do modelo.
- [`esteira/sistemas.py`](esteira/sistemas.py) — clientes idempotentes dos quatro sistemas, com retentativa.
- [`esteira/diretorio.py`](esteira/diretorio.py) — cliente MCP (streamable HTTP) do diretório.
- [`esteira/politica.py`](esteira/politica.py) — política e regra do e-mail. Não importa nada de `nimbus/`.

Por que o identificador da sessão do ADK é o próprio `pedido_id`: assim cada nó obtém o pedido por `ctx.session.id` para gravar trilha e acessos, sem estado global.

### Limitações do framework encontradas e como contornei

1. **Campos `null` no `output_schema`.** O ADK descarta chaves com valor `null` da saída do agente antes de revalidar no schema; um campo `str | None` sem default vira "Field required" e derruba o workflow. Todos os campos de `PedidoExtraido` têm `default=None` ([`esteira/agente.py`](esteira/agente.py)).
2. **A saída do agente não chega ao plugin como saída de nó.** O pedido extraído é gravado na trilha pelo nó `validar` (etapas `pedido_extraido` e `pedido_estruturado`), e o plugin grava apenas o texto do modelo (`resposta_do_modelo`) e as pendências.
3. **Responder a uma pausa fora do `adk web`.** A API devolve a resposta como uma mensagem do usuário com um `FunctionResponse` de nome `adk_request_input` e `id` igual ao `interrupt_id` da pendência ([`esteira/api.py`](esteira/api.py), função `responder`). Na aprovação, o `interrupt_id` é fixo (`aprovacao:<pedido_id>`) e o nó usa `rerun_on_resume=True` para ler a decisão em `ctx.resume_inputs`.
4. **Retentativa.** O `RetryConfig` do ADK reexecutaria o nó inteiro; preferi uma política de repetição por operação ([`esteira/sistemas.py`](esteira/sistemas.py), `repetir`: até 30 tentativas, backoff exponencial de 0,3 s a 3 s), porque assim a consulta da nuvem é refeita a cada tentativa e cada tentativa aparece na trilha.

## Garantias

### 1. Quem decide acesso é a política
- [`esteira/politica.py`](esteira/politica.py), `acessos_para` e `separar_sensiveis`: a lista é a soma dos três blocos de `dados/politica.json` e a divisão em sensíveis vem do bloco `sensiveis`.
- [`esteira/workflow.py`](esteira/workflow.py), `politica_de_acessos`: único lugar onde a lista é montada, a partir de `time` e `nivel` **já conferidos no diretório** por `validar`.
- Por que não depende do modelo: o `LlmAgent` só produz `PedidoExtraido` (tipo, pessoa, time, cargo, nível); ele não tem campo nem ferramenta para acesso, e tudo o que ele devolve passa por `validar` antes de virar entrada da política.

### 2. Nada sensível sem o gestor
- [`esteira/workflow.py`](esteira/workflow.py), nó `sensiveis`: emite `RequestInput` com `payload` `{"tipo": "aprovacao", "gestor": {...}, "acessos": [...]}`. O gestor vem de `consultar_time` no MCP (em `validar`), não do modelo.
- O nó é um ramo irmão dos quatro `criar_*`; o ADK pausa só esse ramo, então os não sensíveis já existem quando a API devolve `aguardando_resposta`.
- Recusa (`{"aprovado": false}`) → o nó termina com `criados: []`, a junção fecha e o pedido conclui sem erro. Só `aprovado is True` cria (qualquer outra coisa é tratada como recusa).
- Reinício: sessão em `SqliteSessionService` ([`esteira/api.py`](esteira/api.py)) e pendência em `var/esteira.db`; ao retomar, o ADK reconstrói o grafo dos eventos e não reexecuta os ramos já concluídos.
- Resposta repetida: [`esteira/api.py`](esteira/api.py), `responder`, fecha a pendência (`pendencia=None`) antes de retomar; uma segunda resposta com o mesmo id recebe `409`.

### 3. Cada acesso acontece uma vez só
[`esteira/sistemas.py`](esteira/sistemas.py) — toda operação pode ser repetida sem efeito `duplicado`:
- `criar_email`: `409` (já existe) conta como sucesso.
- `adicionar_github`: `PUT` já é idempotente.
- `adicionar_canal`: `Idempotency-Key` determinística (`<email>:<canal>`), então a repetição depois de um `503`/`504` devolve o registro anterior.
- `atribuir_papel`: a nuvem não tem chave de idempotência e pode gravar e responder `504`; por isso **cada tentativa** consulta `GET /nuvem/papeis?email=` antes de criar. Nunca cria o repetido para limpar depois.
- `repetir`: repete só falhas transitórias (5xx ou rede), com backoff; 4xx inesperado falha o pedido em vez de insistir.
- Não depende do modelo: o modelo não chama sistema algum; quem chama é código determinístico, depois da validação.

### 4. Os quatro sistemas em paralelo
- [`esteira/workflow.py`](esteira/workflow.py), arestas `(politica_de_acessos, provisionar, juntar_admissao, concluir)` e `(revogar, juntar_desligamento, concluir)`: fan-out do ADK para um nó por sistema e `JoinNode` como junção — o pedido só conclui quando todos terminam.
- `_executar` usa `asyncio.gather` para os recursos de um mesmo sistema. No `GET /admin/registro`, as escritas de uma admissão começam no mesmo instante e terminam ~0,8 s depois.

### 5. Desligamento não deixa sobra
- [`esteira/workflow.py`](esteira/workflow.py), `revogar_*`: o e-mail vem de `consultar_colaborador` no MCP; GitHub e chat percorrem `politica.todos_da_politica(...)` (todos os times e canais de qualquer bloco, inclusive sensíveis); a nuvem remove todas as atribuições listadas para aquele e-mail.
- [`esteira/sistemas.py`](esteira/sistemas.py), `_remover_se_existir` e `remover_papeis`: só tocam o e-mail da pessoa (os caminhos e filtros levam o e-mail), aceitam `404` como já removido e repetem até concluir quando o sistema está fora do ar. `revogados` lista só o que a pessoa tinha.

### Trilha de auditoria
`GET /pedidos/{id}/trilha` lê `var/esteira.db` ([`esteira/armazem.py`](esteira/armazem.py)), que sobrevive ao reinício. Etapas: `pedido_recebido`, `resposta_do_modelo` (plugin), `pedido_extraido`, `pergunta_rh`, `pendencia_aberta` (plugin), `resposta_rh`, `pedido_estruturado`, `politica_aplicada`, `resposta_gestor`, `decisao_gestor`, `chamada_sistema` (cada tentativa, com status e corpo da resposta), `concluido` ou `erro`.

## Como rodar

### Pré-requisitos
- Python 3.12+ e [uv](https://docs.astral.sh/uv/).
- Uma chave do [Google AI Studio](https://aistudio.google.com/apikey).

### Variáveis (`.env`)
```bash
cp .env.example .env
```
| Variável | Obrigatória | Descrição |
|---|---|---|
| `GOOGLE_API_KEY` | sim | chave do Google AI Studio |
| `GEMINI_MODEL` | não | modelo do agente (padrão `gemini-3.5-flash-lite`); confira os limites ativos do seu projeto no AI Studio |
| `NIMBUS_SISTEMAS_URL` | não | padrão `http://localhost:8100` |
| `NIMBUS_DIRETORIO_URL` | não | padrão `http://localhost:8765/mcp` |

### Subir (três terminais, a partir da raiz do projeto)
```bash
uv sync
```
```bash
uv run nimbus-sistemas
```
```bash
uv run nimbus-diretorio
```
```bash
uv run python -m esteira
```
A API fica em `http://localhost:8000` (docs em `/docs`). Os dados da API ficam em `var/` (fora do Git); para começar do zero, pare a API e apague `var/esteira.db` e `var/sessoes.db`.

### Exemplo
```bash
curl -s -X POST localhost:8000/pedidos -H 'content-type: application/json' -d '{"texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."}'
```
```bash
uv run nimbus-verificar --pessoa carla.mendes@nimbus.dev --time risco --cargo engenheiro-de-software --nivel pleno
```
