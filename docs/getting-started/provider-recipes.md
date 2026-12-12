# Provider recipes (mix and match)

> Files: `src/inqtrix/providers/__init__.py`, `src/inqtrix/settings.py`, `examples/webserver_stacks/`

## Scope

Copy-paste environment recipes for every supported LLM + search provider
combination, configured without Python code. Host-side server mode may place
both blocks of a recipe in one private `.env`. Stack mode must keep the blocks
separate: copy **visible configuration** into the selected
`deploy/.env.stack.<name>` and **credentials** into its single companion
`deploy/.env.stack.secrets.<name>`. Never copy a credential into the visible
stack file.

This is the env-driven front door for the HTTP server
(`python -m inqtrix`) and the Stack-mode Compose deployment. Library-mode
users who build providers in Python keep using the explicit constructors (see
[Library mode](../deployment/library-mode.md) and the scripts in
[`examples/provider_stacks/`](../../examples/provider_stacks)).

**What these settings give you.** With one LLM + one search provider configured, the server runs the full agent: iterative web research with live SSE events (`/v1/runs`), the OpenAI-compatible chat endpoint (`/v1/chat/completions`), and the editor/text-improvement endpoints. The *search* provider only does web search — the *LLM* does the reasoning, planning, and answer synthesis, so the server is far more than "just web search". Features that need extra infrastructure — knowledge/RAG over your own documents, file uploads, multi-user/sharing — are **not** enabled by these recipes; see [More configuration](#more-configuration-production) below. The full endpoint surface is documented in [Web server mode](../deployment/webserver-mode.md).

## LLM providers and the search provider

The provider stack has two parts:

```dotenv
INQTRIX_LLM_PROVIDERS=azure          # azure | anthropic | bedrock, comma-separated; the first is the default
INQTRIX_SEARCH_PROVIDER=perplexity   # perplexity | azure_foundry                   (default: perplexity)
```

Every provider `INQTRIX_LLM_PROVIDERS` lists is a stack of its own with its own
models, its *profile*. With several providers, each user picks one under
Settings > General ("Model provider"), and `GET /v1/stacks` lists them; a run
stays on the provider it started on, its child runs too. The search provider,
the embeddings and the reranker are shared by all providers, and any LLM pairs
with any search provider.

What the start checks, naming the variable each time and never falling back to
another provider:

- `INQTRIX_LLM_PROVIDERS` names at least one provider; without one the server
  does not start.
- Each listed provider has its three tier models,
  `INQTRIX_<PROVIDER>_HIGH_MODEL`, `_MID_MODEL` and `_FAST_MODEL`.
- Each listed provider has its credentials (`ANTHROPIC_API_KEY`;
  `AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_API_KEY`), and an `azure_foundry`
  search its project endpoint, agent name and key.
- A variable from before provider profiles stops the start with the name of its
  replacement (see [Upgrading](#upgrading-from-the-single-provider-variables)).

Two things stay deliberately lenient: `perplexity` accepts an empty
`PERPLEXITY_API_KEY`, so a missing key surfaces on the first search, and Bedrock
signs in through the standard AWS credential chain at call time.

### The matrix

LLM down the side, search across the top. Each cell links to a runnable webserver example stack (the Python equivalent of the `.env` recipe, useful for library mode or as a reference):

| LLM ↓ / Search → | `perplexity` | `azure_foundry` |
|---|---|---|
| **`anthropic`** | ✅ [`anthropic_perplexity.py`](../../examples/webserver_stacks/anthropic_perplexity.py) | ⚙ env-supported |
| **`azure`** | ✅ [`azure_openai_perplexity.py`](../../examples/webserver_stacks/azure_openai_perplexity.py) | ✅ [`azure_foundry_web_search.py`](../../examples/webserver_stacks/azure_foundry_web_search.py) |
| **`bedrock`** | ✅ [`bedrock_perplexity.py`](../../examples/webserver_stacks/bedrock_perplexity.py) | ⚙ env-supported |

✅ = shipped example stack · ⚙ = supported via env, no dedicated example script. Every cell is a valid runtime combination.

## Recipe shape

Each recipe has exactly two labelled blocks: visible configuration and
credentials. Pick the LLM block(s) and **one** search block, set the model
names, and replace the corresponding canonical assignments in a copied stack
template; never append a second assignment for an existing key. Place
credentials according to the deployment mode described above, start the server,
and verify. `INQTRIX_<PROVIDER>_PICKER_MODELS` (comma-separated) populates the
in-app model picker of that provider and appears in every recipe so the surface
is uniform — drop it if the picker should offer only the three tiers.

## Recipes

### Anthropic + Perplexity

Claude models via the direct Messages API + Perplexity search.

```dotenv
# Visible configuration
INQTRIX_LLM_PROVIDERS=anthropic
INQTRIX_SEARCH_PROVIDER=perplexity
INQTRIX_ANTHROPIC_HIGH_MODEL=claude-opus-4-8
INQTRIX_ANTHROPIC_MID_MODEL=claude-sonnet-4-6
INQTRIX_ANTHROPIC_FAST_MODEL=claude-haiku-4-5
INQTRIX_ANTHROPIC_HIGH_EFFORT=medium
INQTRIX_ANTHROPIC_PICKER_MODELS=claude-opus-4-8,claude-sonnet-4-6,claude-haiku-4-5
```

```dotenv
# Credentials
ANTHROPIC_API_KEY=sk-ant-...
PERPLEXITY_API_KEY=pplx-...
```

`ANTHROPIC_BASE_URL` is optional and is the **full Messages endpoint** of a
proxy (`https://your-proxy.example/v1/messages`), not the bare host the
Anthropic SDK takes under the same name; with the bare host every call ends
with HTTP 404.

Python equivalent: [`examples/webserver_stacks/anthropic_perplexity.py`](../../examples/webserver_stacks/anthropic_perplexity.py).

### Azure OpenAI + Perplexity

GPT models on Azure (the model name is the **deployment** name) + Perplexity search. Azure authenticates with the resource's API key.

```dotenv
# Visible configuration
INQTRIX_LLM_PROVIDERS=azure
AZURE_OPENAI_ENDPOINT=https://your-resource.openai.azure.com/
INQTRIX_SEARCH_PROVIDER=perplexity
INQTRIX_AZURE_HIGH_MODEL=gpt-5.4
INQTRIX_AZURE_MID_MODEL=gpt-5.4
INQTRIX_AZURE_FAST_MODEL=gpt-5.4-mini
INQTRIX_AZURE_PICKER_MODELS=gpt-5.4,gpt-5.4-mini
```

```dotenv
# Credentials
AZURE_OPENAI_API_KEY=...
PERPLEXITY_API_KEY=pplx-...
```

Python equivalent: [`examples/webserver_stacks/azure_openai_perplexity.py`](../../examples/webserver_stacks/azure_openai_perplexity.py).

### Azure OpenAI + Azure Foundry Web Search (all-Azure)

GPT models on Azure + the Azure AI Foundry Web Search agent. Each side authenticates with its own key: the Azure OpenAI resource key and the Foundry project key.

```dotenv
# Visible configuration
INQTRIX_LLM_PROVIDERS=azure
AZURE_OPENAI_ENDPOINT=https://your-resource.openai.azure.com/
INQTRIX_SEARCH_PROVIDER=azure_foundry
AZURE_AI_PROJECT_ENDPOINT=https://your-project.services.ai.azure.com/api/projects/your-project
WEB_SEARCH_AGENT_NAME=web-search-agent
# WEB_SEARCH_AGENT_VERSION=2          # optional pin
INQTRIX_AZURE_HIGH_MODEL=gpt-5.4
INQTRIX_AZURE_MID_MODEL=gpt-5.4
INQTRIX_AZURE_FAST_MODEL=gpt-5.4-mini
INQTRIX_AZURE_PICKER_MODELS=gpt-5.4,gpt-5.4-mini
```

```dotenv
# Credentials
AZURE_OPENAI_API_KEY=...
AZURE_AI_PROJECT_API_KEY=...
```

Python equivalent: [`examples/webserver_stacks/azure_foundry_web_search.py`](../../examples/webserver_stacks/azure_foundry_web_search.py).

### Bedrock + Perplexity

Claude models on AWS Bedrock (a Bedrock API key, or the standard AWS credential chain: named profile, env vars, or instance role) + Perplexity search.

```dotenv
# Visible configuration
INQTRIX_LLM_PROVIDERS=bedrock
AWS_PROFILE=your-profile           # optional; omit to use the default AWS chain
AWS_REGION=eu-central-1
INQTRIX_SEARCH_PROVIDER=perplexity
INQTRIX_BEDROCK_HIGH_MODEL=eu.anthropic.claude-opus-4-8-v1
INQTRIX_BEDROCK_MID_MODEL=eu.anthropic.claude-sonnet-4-6
INQTRIX_BEDROCK_FAST_MODEL=eu.anthropic.claude-haiku-4-5
INQTRIX_BEDROCK_PICKER_MODELS=eu.anthropic.claude-opus-4-8-v1,eu.anthropic.claude-sonnet-4-6
```

```dotenv
# Credentials. A Bedrock API key, or leave it out and Bedrock uses the normal AWS credential chain.
AWS_BEARER_TOKEN_BEDROCK=ABSK...   # optional; AWS_PROFILE is then not used
PERPLEXITY_API_KEY=pplx-...
```

Python equivalent: [`examples/webserver_stacks/bedrock_perplexity.py`](../../examples/webserver_stacks/bedrock_perplexity.py).

The `⚙` cells (e.g. Anthropic + Azure Foundry, Bedrock + Azure Foundry) work the same way: combine the chosen LLM block with the `azure_foundry` search block.

### Several providers side by side

Azure as the default and Anthropic as a second provider; each user picks one
under Settings > General.

```dotenv
# Visible configuration
INQTRIX_LLM_PROVIDERS=azure,anthropic      # the first, azure, is the default
INQTRIX_SEARCH_PROVIDER=perplexity
AZURE_OPENAI_ENDPOINT=https://your-resource.openai.azure.com/
INQTRIX_AZURE_HIGH_MODEL=gpt-6.1-terra
INQTRIX_AZURE_MID_MODEL=gpt-6.1-terra
INQTRIX_AZURE_FAST_MODEL=gpt-6-luna
INQTRIX_ANTHROPIC_HIGH_MODEL=claude-sonnet-4-6
INQTRIX_ANTHROPIC_MID_MODEL=claude-sonnet-4-6
INQTRIX_ANTHROPIC_FAST_MODEL=claude-haiku-4-5
```

```dotenv
# Credentials
AZURE_OPENAI_API_KEY=...
ANTHROPIC_API_KEY=sk-ant-...
PERPLEXITY_API_KEY=pplx-...
```

Every call of a run goes to the run's provider: the agent, its review and its
helper roles, its session title and its child runs. Web search, embeddings and
the reranker are no part of a profile and serve every provider; the knowledge
context and an `llm` reranker are built once per process on the default
provider. A provider removed from the list ends its parked runs visibly with
the error type `provider_unavailable`.

## Model knobs (the full env surface)

Every model-related knob is reachable from `.env` — the server never needs Python to expose the full experience.

| Variable | Applies to | Meaning |
|---|---|---|
| `INQTRIX_LLM_PROVIDERS` | — | The LLM providers, comma-separated (`azure`, `anthropic`, `bedrock`); the first is the default |
| `INQTRIX_<PROVIDER>_HIGH_MODEL` / `_MID_MODEL` / `_FAST_MODEL` | each listed provider | The three tier models, all required: high = the agent's main loop and final answers; mid = planning, evaluation, direct chat; fast = classification, claim extraction, session titles |
| `INQTRIX_<PROVIDER>_HIGH_EFFORT` / `_MID_EFFORT` / `_FAST_EFFORT` | each listed provider | Per-tier reasoning effort (`none`..`xhigh`) |
| `INQTRIX_<PROVIDER>_PICKER_MODELS` | each listed provider | Further models offered in the UI model picker (feeds `models_catalog` in `/v1/stacks`) |
| `INQTRIX_<PROVIDER>_EXTRA_HEADERS` | anthropic, azure | Extra HTTP headers for every call of that provider; secrets file; Bedrock refuses it |
| `INQTRIX_TEMPERATURE` | anthropic, azure, bedrock | Sampling temperature |
| `INQTRIX_TOKEN_BUDGET_PARAMETER` | azure | `max_tokens` or `max_completion_tokens` (the latter for OpenAI o-series) |
| `SEARCH_MODEL` | perplexity | Explicit search model |
| `INQTRIX_SEARCH_PRESET` | perplexity | `fast-search` / `pro-search` / `deep-research` |
| `INQTRIX_SEARCH_INSTRUCTIONS` | perplexity | System instructions for the search agent |

Notes:

- **Context window and output budget are not env vars.** They come from the model-card catalogue ([`model_cards.py`](../../src/inqtrix/model_cards.py)); the constructor values are a fallback only for models without a card. See [Model cards](../configuration/model-cards.md).
- **Web search has no high/mid/fast tiers** like the LLM. Search is one model (`SEARCH_MODEL`) plus the Perplexity preset/instructions.
- A knob set for a provider that cannot honour it (e.g. `INQTRIX_TOKEN_BUDGET_PARAMETER` with `anthropic`) is **not** silently dropped — the server logs a visible `CONFIG: ... ignoring` warning at startup.

## Upgrading from the single-provider variables

Before provider profiles, an installation spoke to one LLM provider chosen by
`INQTRIX_LLM_PROVIDER`, and the model names came from variables without a
provider in their name. These variables are retired: each one set in the
environment or the dotenv file stops the start with a message that names its
replacement. Move a configuration as follows; the values stay the same.

| Old variable | New form |
|---|---|
| `INQTRIX_LLM_PROVIDER=azure` | `INQTRIX_LLM_PROVIDERS=azure` |
| `TIER_HIGH_MODEL`, `TIER_MID_MODEL`, `TIER_FAST_MODEL` | `INQTRIX_<PROVIDER>_HIGH_MODEL`, `_MID_MODEL`, `_FAST_MODEL` |
| `TIER_HIGH_EFFORT`, `TIER_MID_EFFORT`, `TIER_FAST_EFFORT` | `INQTRIX_<PROVIDER>_HIGH_EFFORT`, `_MID_EFFORT`, `_FAST_EFFORT` |
| `INQTRIX_SELECTABLE_CHAT_MODELS` | `INQTRIX_<PROVIDER>_PICKER_MODELS` |
| `INQTRIX_LLM_EXTRA_HEADERS` (secrets file) | `INQTRIX_<PROVIDER>_EXTRA_HEADERS` (secrets file) |
| `REASONING_MODEL`, `CLASSIFY_MODEL`, `CLAIM_EXTRACT_MODEL`, `EVALUATE_MODEL`, `PLAN_MODEL`, `ANSWER_MODEL`, `DIRECT_CHAT_MODEL` | delete: each role runs on its tier, and the high model is the provider's default |
| `MODEL_OVERRIDE`, `EFFORT_OVERRIDE` | delete: a request still picks a model and effort through `agent_overrides.model` and `agent_overrides.effort` |
| `LITELLM_BASE_URL`, `LITELLM_API_KEY` | delete: LiteLLM is no LLM provider any more. Embeddings with `INQTRIX_EMBEDDING_PROVIDER=openai_compatible` name their own endpoint: `INQTRIX_EMBEDDING_BASE_URL` and, in the secrets file, `INQTRIX_EMBEDDING_API_KEY` |

A model that was reached only through a LiteLLM gateway now runs on one of the
three providers: GPT models on `azure`, Claude models on `anthropic` or
`bedrock`. In a Helm installation the same names go into `config` and the
provider keys into the secret; see [Kubernetes](../deployment/kubernetes.md).

## More configuration (production)

The recipes above cover the providers and models. Everything else lives in dedicated pages so this one stays focused — the full set of environment variables is the reference, not just what is shown here:

- **All env variables** (storage, auth, knowledge, queue, logging, limits): [Settings and env](../configuration/settings-and-env.md).
- **Infrastructure & features** (Postgres, S3 object store, Qdrant/RAG, Valkey workers — which feature needs which component): [Platform components](platform-components.md).
- **Authentication** (`none` / `apikey` / `local` / `oidc` / `gateway`, and how users are created): [Auth modes](../deployment/auth-modes.md).
- **Running the full stack with all of the above**: [Stack quickstart](stack-quickstart.md) and [Runbooks](../deployment/runbooks.md).

## Verify

```bash
# uv
uv run python -m inqtrix

# or, after `python -m pip install -e .`
python -m inqtrix
# in a second shell:
curl http://localhost:5100/health        # liveness, llm.provider / search.provider readiness
curl http://localhost:5100/v1/stacks     # one entry per listed LLM provider
curl http://localhost:5100/v1/capabilities
```

`/health` reports liveness and the default provider's readiness, `/v1/stacks` every listed provider with its models; if `INQTRIX_<PROVIDER>_PICKER_MODELS` is set, `models_catalog` lists the picker entries. A missing provider list, tier model or credential of a listed provider (`anthropic`, `azure`, `azure_foundry`) surfaces as a loud startup error naming the variable; a missing `PERPLEXITY_API_KEY` or AWS credential surfaces on the first upstream call instead. The full request/response shapes for every endpoint are in [Web server mode](../deployment/webserver-mode.md); the SSE event schema is in [Runs API](../extending/runs-api.md).

## Related docs

- [First research run](first-research-run.md)
- [Web server mode](../deployment/webserver-mode.md) — the endpoint surface
- [Settings and env](../configuration/settings-and-env.md) — every variable
- [Platform components](platform-components.md) — RAG, files, workers
- [Providers overview](../configuration/providers.md)
- [Model cards](../configuration/model-cards.md)
