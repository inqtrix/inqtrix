# Writing a custom provider

## Scope

How to integrate a backend that is not covered by the built-in providers. The walkthrough covers both `SearchProvider` and `LLMProvider`, shows concrete `main.py` wiring, and flags the conventions the custom adapter must follow.

## Checklist before you start

- Look at [Providers overview](../configuration/providers.md) first — a dedicated adapter is only needed when model params and `extra_body` cannot express what you want.
- Confirm that no in-tree provider covers your target. Custom Azure flavours should probably subclass an existing adapter rather than starting from scratch.
- Plan for the Constructor-First convention: your adapter must not read environment variables; pass every secret and endpoint as a constructor argument.

## `SearchProvider`

```python
from inqtrix import ResearchAgent, AgentConfig, SearchProvider
from inqtrix.search_result import GroundedSearchResult, GroundedSource


class CustomWebSearch(SearchProvider):
    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    def search(
        self,
        query: str,
        *,
        search_context_size: str = "high",
        recency_filter: str | None = None,
        language_filter: list[str] | None = None,
        domain_filter: list[str] | None = None,
        search_mode: str | None = None,
        return_related: bool = False,
        deadline: float | None = None,
    ) -> GroundedSearchResult:
        return GroundedSearchResult(
            answer="Summarised answer text",
            sources=[
                GroundedSource(url="https://source1.com", title="Source 1", rank=1),
                GroundedSource(url="https://source2.com", title="Source 2", rank=2),
            ],
            related_questions=[],
            prompt_tokens=0,
            completion_tokens=0,
        )

    def is_available(self) -> bool:
        return bool(self._api_key)


agent = ResearchAgent(AgentConfig(search=CustomWebSearch(api_key="...")))
```

### Hints are optional, return shape is not

Inqtrix passes the hints as keyword arguments but does not require every backend to honour them. `query` is the only required input; `recency_filter`, `language_filter`, `domain_filter`, `search_mode`, `return_related` are best-effort. The return type above is **mandatory** — the search node fails fast when a provider returns a legacy dict instead of `GroundedSearchResult`.

If your backend rejects unsupported parameters, declare the accepted subset. The search node will filter every other hint before calling your provider:

```python
class CustomWebSearch(SearchProvider):
    supported_search_parameters = frozenset({
        "search_context_size",
        "recency_filter",
        "language_filter",
        "return_related",
    })
```

Use `search_capabilities` when the set is dynamic:

```python
from inqtrix.providers.base import SearchProviderCapabilities


class MySearch(SearchProvider):
    @property
    def search_capabilities(self) -> SearchProviderCapabilities:
        return SearchProviderCapabilities(
            supported_parameters=frozenset({"domain_filter"})
        )
```

### The answer form is asked only of a provider that names it

The hints above count as accepted when a provider names none of them. `answer_form` is the other way round: the agent's
quick web search may ask for a `table` or a `timeline`, and that choice is handed only to a provider that lists
`answer_form` among its `supported_search_parameters` (or in `search_capabilities`). A provider that does not list it never
receives the keyword, so a `search` written against the signature above keeps running unchanged; the search then runs as
usual, the agent is told in the first line of the tool result that the provider takes no answer form, the record of the
search keeps that the form was not handed on, and the log says so. A type checker still compares an override of `search`
with the signature of `SearchProvider`, which carries the keyword.

This form of a search answer is how one search lays out what it found. It is not the answer contract of a research run,
which decides the sections of a report.

The two statements are read apart. In `supported_search_parameters`, every name other than `answer_form` makes the list the
hints the provider accepts, known or not: a list that names nothing besides `answer_form` accepts every hint, as before.
A misspelt name matches no hint, so a list whose other names are all misspelt leaves the provider without any.
`answer_form` is accepted only when it is listed, and listing
it says nothing about the hints. A provider that lists `answer_form` alone therefore keeps every hint, and one that lists
`answer_form` beside `recency_filter` accepts that one hint and the form. A `SearchProviderCapabilities` object is read as
it is written: it accepts exactly the names in it.

To take part, list the name and accept the keyword. The value is `table` or `timeline`; the default form `overview` is never
handed on. `answer_form_brief` returns the fixed text for a form, and `None` for anything that is no form, so a provider
never sends a text of the caller's own:

```python
from inqtrix.search_form import answer_form_brief


class CustomWebSearch(SearchProvider):
    supported_search_parameters = frozenset({"recency_filter", "answer_form"})

    def search(self, query: str, *, answer_form: str | None = None, **hints) -> GroundedSearchResult:
        brief = answer_form_brief(answer_form)  # None: search as usual
        ...
```

### Add a `search_model` property

`SearchProvider.search_model` has a loud default (`"<ClassName>(unknown)"`) so `/v1/stacks` stays useful even for external subclasses. Override it to name the backend (see the built-in providers in [Providers overview](../configuration/providers.md)):

```python
@property
def search_model(self) -> str:
    return "custom-web-search-v1"
```

If a custom search uses a model with a list price, expose its catalog ID
through `search_model` before the request. A backend label alone can hide
the price until the response arrives. Repeated calls can then exceed a
configured spending limit. Use a provider with a known upper bound when
you need to enforce that limit.

### Provider provenance via `GroundedSource`

Each `GroundedSource` row drives the per-source forensic events (`source_record`, `provider_citation_record`, `claim_record`). Fill `url`, `rank`, `title`, `snippet`, `date`, `last_updated`, and `origin` when the backend exposes them; omit fields the backend does not know.

```python
def search(self, query, **hints):
    raw = self._call_backend(query, **hints)
    sources = [
        GroundedSource(
            url=item["url"],
            title=item.get("title", ""),
            snippet=item.get("snippet", ""),
            rank=index + 1,
            origin="search_result",
        )
        for index, item in enumerate(raw)
    ]
    return GroundedSearchResult(answer=self._compose_answer(raw), sources=sources)
```

See the [Forensic cookbook](../observability/forensic-cookbook.md) for the full event catalog and `jq`/Python recipes that consume normalized source records.

### Say why a search came back empty: `notices`

A search that cannot deliver (the backend failed or stopped before its answer was finished) returns an empty `GroundedSearchResult` with a `ProviderNotice` that says why, instead of raising. The research run keeps the query with the notice, the kernel's web tool reports the restriction to the model when the notice has a `code`, and the trace shows the search as a WARNING generation with the notice as its status message. Put only your own fixed text in the message, never the backend's error text or the query.

```python
from inqtrix.search_result import ProviderNotice

return GroundedSearchResult(notices=(ProviderNotice(
    "CustomWebSearch failed; the empty result remains a visible evidence gap.",
    code="upstream_5xx",
    http_status=502,
),))
```

A rate limit raises `AgentRateLimited`, and the run's deadline (`AgentTimeout`) and a cancellation (`AgentCancelled`) always pass through: a run that hit its deadline or was cancelled ends, it does not degrade into an empty result.

## `LLMProvider`

```python
from inqtrix import ResearchAgent, AgentConfig, LLMProvider


class MyLLM(LLMProvider):
    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = 600.0,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
    ) -> str:
        return "LLM response"

    def is_available(self) -> bool:
        return True


agent = ResearchAgent(AgentConfig(llm=MyLLM()))
```

### Updating custom providers for 0.2.0.15

Remove the `state` keyword from completion methods and callers. Return measured
usage with the response. For example, a provider whose text method returns
the same content as its metadata method can implement the following methods
on its `LLMProvider` subclass.

```python
from inqtrix.providers.base import LLMProvider, LLMResponse

class MeteredLLM(LLMProvider):
    complete_uses_metadata = True

    def __init__(self, client):
        self.client = client

    def is_available(self):
        return self.client.is_available()

    def complete(self, prompt, **options):
        return self.complete_with_metadata(prompt, **options).content

    def complete_with_metadata(self, prompt, **options):
        reply = self.client.generate(prompt, **options)
        return LLMResponse(
            content=reply.text,
            prompt_tokens=reply.input_tokens,
            completion_tokens=reply.output_tokens,
        )
```

Here `self.client` is the backend client supplied by the implementation.
Keep `complete_uses_metadata` false for distinct text operations. A bare
string has no usage fields. Use the transport attempt contract below to
report usage for that operation. Unmeasured usage remains unknown and
cannot be charged as measured tokens.

### Async methods

Every call method has an async twin with the same arguments, result and errors: `acomplete`, `acomplete_with_metadata`, `acomplete_structured` and `achat` on `LLMProvider`, `asearch` on `SearchProvider`. Async callers use them.

A provider that implements only the sync methods, like `MyLLM` above, keeps working. Its async twins run the sync method on the provider lane of the process loop, a thread held for the whole call, and the first such call names the class once in a `WARNING` (`CONFIG: MyLLM has no async complete; ...`). Keyword arguments left at `None` are not passed to the sync method, so a `complete` that predates a parameter such as `reasoning_effort` still serves its twin. To run on the event loop without a thread, implement the async methods yourself; the sync methods stay what sync callers use.

### Calling a provider

Use `ResearchAgent` or the server for normal work. They bind the budget
and caller identity before dispatch. Calling a transport directly without
an account raises `BudgetContextMissing` before a network request.
When an adapter dispatches work to another thread, carry its existing
context into that thread. The adapter must keep the caller's account.

### Transport attempts

An injected model or search provider normally sends one transport request per call.
Inqtrix counts the attempt at the provider boundary. Disable retries in the SDK
and honor the requested output limit. A method that delegates to another method
on the same provider still sends just one request.

If your adapter owns the retry loop, set `manages_provider_attempts = True`
on the adapter and use `inqtrix.providers.attempts.call_with_retries` or
`stream_with_retries` for every request. Each send receives its own
`AttemptSettlement`. Record usage on that settlement before parsing the answer.
A later cumulative measurement replaces the previous one. The caller cannot
detect additional requests hidden inside an SDK.

### Optional: verbosity

The sections of a research report and the turns of the agent kernel ask for the `verbosity` the card of their model names (see [Model cards](../configuration/model-cards.md)). A provider is handed the keyword `verbosity` in `complete`, `complete_with_metadata` and `chat` only when it says it sends one:

```python
class MyLLM(LLMProvider):
    def supports_verbosity(self, *, model: str | None = None) -> bool:
        return True

    def complete(self, prompt: str, *, verbosity: str | None = None, **kwargs) -> str:
        ...  # put verbosity into the request when it is set
```

The default answer is `False`, so a provider written without the parameter, like the first `MyLLM` above, is never called with it. `complete_structured` has no such parameter.

### Exposing a `.models` property

`ResearchAgent` expects the provider to tell the strategies layer which model each role resolves to. If your adapter exposes the `ModelSettings`-shaped `.models` property, the strategies consume it directly. If not, `ResearchAgent` wraps the provider with empty model names, so every role runs on the adapter's own default model. Provide `.models` explicitly.

Every LLM implementation exposes `.models` — a `ModelSettings`-shaped object that captures the model names chosen at construction time. Code that needs to know which model a given role resolves to reads it **constructor-first**:

```python
provider.models.effective_classify_model    # falls back to reasoning
provider.models.effective_claim_extract_model   # falls back to reasoning
provider.models.effective_evaluate_model    # falls back to reasoning
provider.models.reasoning_model
```

The `resolve_claim_extract_model(llm, fallback)` helper in `inqtrix.strategies` is the canonical way to read the claim-extraction model; it emits a warning marker when neither constructor path nor reasoning fallback yields a value and a non-empty `fallback` was passed, so callers that omit `fallback` — `ResearchAgent` among them — get an empty model name back without a log line. Use that helper when you write custom strategy wiring so provider-specific model names do not leak back to global `Settings` defaults.

### Optional structured output

`LLMProvider.complete_structured()` is optional. The default implementation
reports `supports_structured_output() == False`, so existing custom providers
continue to work through the legacy prompt-based JSON path. Implement it only
when the backend can enforce a caller-supplied JSON Schema natively.

The claim extractor uses this capability for the high-volume claim-extraction
helper call. When your provider returns `True`, it must either return a
`StructuredLLMResponse` with a parsed top-level dictionary or raise a provider
error / `AgentStructuredOutputError`. The search node will surface failures as
`ALGO-FAIL claim_extraction`; do not swallow malformed structured responses.

```python
from typing import Any
from inqtrix import LLMProvider, StructuredLLMResponse


class MyLLM(LLMProvider):
    def supports_structured_output(self, *, model: str | None = None) -> bool:
        return model in {"my-json-schema-model"}

    def complete_structured(
        self,
        prompt: str,
        *,
        schema: dict[str, Any],
        schema_name: str,
        schema_description: str = "",
        system: str | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = 600.0,
        deadline: float | None = None,
    ) -> StructuredLLMResponse:
        parsed = {"claims": []}  # Replace with the backend's parsed response.
        return StructuredLLMResponse(parsed=parsed, model=model or "", schema_name=schema_name)
```

### Direct Anthropic example

```python
import os
from dotenv import load_dotenv
from inqtrix import AgentConfig, AnthropicLLM, ResearchAgent


load_dotenv()


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


agent = ResearchAgent(AgentConfig(
    llm=AnthropicLLM(
        api_key=_require_env("ANTHROPIC_API_KEY"),
        default_model="claude-sonnet-4-6",
        classify_model="claude-haiku-4-5",
        claim_extract_model="claude-haiku-4-5",
        evaluate_model="claude-sonnet-4-6",
        # thinking={"type": "adaptive"},
    ),
))
```

## Mixing custom and built-in providers

You can set only one side and leave the other `None`:

- Only custom search: `search=MySearch(...)` with `llm=None`. `ResearchAgent` will auto-create the LLM from environment variables.
- Only custom LLM: `llm=AnthropicLLM(...)` with `search=None`. Same auto-creation for the search side.

The distinction matters when it comes to `.env` loading:

- `ResearchAgent()` env mode: `.env` is auto-loaded internally by the settings layer.
- Custom-provider scripts that call `os.environ[...]` themselves must call `load_dotenv()` or rely on exported shell variables.

## Full custom `main.py`

```python
import os
from dotenv import load_dotenv
from my_project.providers import MySearch
from inqtrix import AgentConfig, AnthropicLLM, ResearchAgent


load_dotenv()


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


agent = ResearchAgent(AgentConfig(
    llm=AnthropicLLM(
        api_key=_require_env("ANTHROPIC_API_KEY"),
        default_model="claude-sonnet-4-6",
        classify_model="claude-haiku-4-5",
        claim_extract_model="claude-haiku-4-5",
    ),
    search=MySearch(api_key=_require_env("MY_SEARCH_API_KEY")),
    max_rounds=4,
    confidence_stop=8,
))

result = agent.research("Was ist der aktuelle Stand der GKV-Reform?")

print(result.answer)
print(f"Confidence: {result.metrics.confidence}/10")
print(f"Sources: {result.metrics.total_citations}")
print(f"Rounds: {result.metrics.rounds}")
```

Run it with:

```bash
# uv
uv sync --extra dev
uv run python main.py

# or standard Python/pip
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python main.py
```

For streaming output, replace the last block with a `for chunk in agent.stream(...)` loop.

## `ProviderContext`

Frozen dataclass bundling the active providers:

```python
@dataclass(frozen=True)
class ProviderContext:
    llm: LLMProvider
    search: SearchProvider
```

Every node receives `providers` via dependency injection; tests replace providers with stubs against this interface only.

## Constructor-first convention

All built-in providers honour the Constructor-First principle: they do not read environment variables directly. The example scripts under `examples/provider_stacks/`, `examples/webserver_stacks/`, and `examples/custom_providers/` are where `.env` translates to constructor arguments. The documentation surface of the provider ABCs and their implementations is locked in by the structural tests in `tests/test_docstring_completeness.py`, which assert that public symbols, public methods and Pydantic fields carry non-empty docstrings and `Field(description=...)` values.

If you integrate a new provider, follow the same pattern:

- Read no env var inside the provider module.
- Accept every secret, endpoint, deployment, and model id as a named constructor argument.
- Use `sanitize_log_message(...)` (from `inqtrix.urls`) before logging anything that may contain credentials.

## Related docs

- [Providers overview](../configuration/providers.md)
- [Agent config](../configuration/agent-config.md)
- [Library mode](../deployment/library-mode.md)
