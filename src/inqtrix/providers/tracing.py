"""Measuring wrappers around the provider chokepoints.

ONE wrap point per capability covers every call site in the codebase:
``TracingLLMProvider`` around the :class:`~inqtrix.providers.base.LLMProvider`
ABC (all ``complete*``/``chat`` callers — research nodes, kernel via
the kernel gateway, knowledge, chat, editor), ``TracingSearchProvider``
around :class:`~inqtrix.providers.base.SearchProvider`, and
``TracingEmbeddingProvider`` around the knowledge embedding client.

Each call gets: wall-clock duration (``duration_ms`` on the response
DTOs — measured for the first time anywhere in the codebase), a
``gen_ai``-semconv span (metadata always; CONTENT only through the
:mod:`~inqtrix.observability.content` policy), and error visibility
(exception recorded on the span, status ERROR). Without the
``observability`` extra or with tracing off, no span is written, but the
wrappers still measure the duration, feed the metrics and the usage ledger
and run the reasoning check — no OpenTelemetry import is required.

Transparency contract: the wrappers subclass the ABCs, delegate every
non-instrumented member (including private attributes) to the wrapped
provider via ``__getattr__``, and expose it as ``_provider`` so
``runtime_logging.unwrap_provider`` reaches the real backend class.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time
from collections.abc import AsyncIterator
from contextlib import aclosing, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Iterator

from inqtrix.constants import REASONING_TIMEOUT
from inqtrix.harness.contracts.errors import AgentCancelled, AgentRequiredToolCallMissing, AgentToolArgumentsError
from inqtrix.model_cards import resolve_model_card
from inqtrix.observability import semconv
from inqtrix.observability.content import ContentCapturePolicy
from inqtrix.providers.attempts import (
    AttemptCount, AttemptInfo, AttemptOutcome, AttemptSettlement, AttemptUsage, bind_attempt_observer, call_on_loop,
    estimate_request_tokens, output_limit, provider_attempt,
)
from inqtrix.providers.base import (
    ChatTurn,
    LLMProvider,
    SearchProvider,
    _given,
    _operation_deadline,
    _set_verbosity,
    async_call,
    checked_cache_counts,
    optional_usage_count,
    current_provider_attempt_budget,
    redact_thinking,
    reported_capability,
    reported_reasoning_levels,
    stream_call,
)
from inqtrix.harness.contracts.model import INCOMPLETE_FINISH_REASONS, ModelDelta, ReplyAssembler, UsageBlock
from inqtrix.providers.embeddings import EmbeddingProvider
from inqtrix.search_form import answer_form_brief
from inqtrix.text import estimate_tokens

log = logging.getLogger(__name__)

UsageSink = Callable[..., None]
"""Books one transport attempt with the keyword arguments of :func:`_book`."""

_usage_sink: UsageSink | None = None


def install_usage_sink(sink: UsageSink | None) -> None:
    """Install where every provider call is booked; ``None`` books nothing.

    The usage ledger installs its sink when its module loads, so the provider
    layer never imports the application layer.
    """
    global _usage_sink
    _usage_sink = sink


def _book(
    *,
    operation: str,
    model: str,
    outcome: str,
    duration_seconds: float,
    input_tokens: int = 0,
    output_tokens: int = 0,
    usage_status: str,
    search_tool: str | None,
    search_tool_calls: int | None,
) -> None:
    """Hand one provider attempt to the installed usage sink, if there is one."""
    sink = _usage_sink
    if sink is None:
        return
    try:
        sink(
            operation=operation,
            model=model,
            outcome=outcome,
            duration_seconds=duration_seconds,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usage_status=usage_status,
            search_tool=search_tool,
            search_tool_calls=search_tool_calls,
        )
    except Exception:
        log.warning("Usage sink failed. The usage history is incomplete.")


_DEEP_REASONING_EFFORTS = frozenset({"medium", "high", "xhigh", "max"})
_MISSES_BEFORE_WARNING = 3


class _ThinkingWatch:
    """Counts answers without reasoning tokens per provider, model and effort; says it once.

    A provider that ignores the reasoning setting answers with zero reasoning
    tokens. Only a known figure judges, only at medium or higher, and only for
    a model whose card lists that effort, so a model that cannot reason is
    never reported for it.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._misses: dict[tuple[str, str, str], int] = {}
        self._warned: set[tuple[str, str, str]] = set()

    def answer_lacks_reasoning(
        self,
        provider: str,
        models: tuple[str | None, ...],
        effort: str | None,
        reasoning_tokens: int | None,
    ) -> bool:
        """Note one answer; true from the third in a row without reasoning tokens.

        *models* are the requested model, then the one the answer reports; the
        first one with a card decides.
        """
        level = (effort or "").strip().lower()
        if reasoning_tokens is None or level not in _DEEP_REASONING_EFFORTS:
            return False
        card = next((found for found in map(_card_of, models) if found is not None), None)
        if card is None or level not in (card.reasoning_levels or ()):
            return False
        model = card.id
        key = (provider, model, level)
        with self._lock:
            if reasoning_tokens > 0:
                self._misses.pop(key, None)
                return False
            misses = self._misses.get(key, 0) + 1
            self._misses[key] = misses
            if misses < _MISSES_BEFORE_WARNING:
                return False
            first = key not in self._warned
            self._warned.add(key)
        if first:
            log.warning(
                "Model %s of provider %s answered %d times in a row without reasoning "
                "tokens at reasoning effort %s; the provider may ignore the reasoning setting.",
                model,
                provider,
                misses,
                level,
            )
        return True


def _card_of(model: str | None):
    return resolve_model_card(model) if model else None


def _generation_name(operation: str, attributes: dict[str, Any]) -> str:
    """A model call's name in the trace: its operation, then the purpose its caller bound, if any."""
    purpose = attributes.get(semconv.INQTRIX_PURPOSE)
    return f"{operation} {purpose}" if purpose else operation


def _tool_name(tool: dict[str, Any]) -> str:
    """The name of one offered tool, in the OpenAI function form every provider takes."""
    return str(tool.get("function", {}).get("name", ""))


def _schema_digest(value: Any) -> str:
    """SHA-256 of *value* as canonical JSON: equal schemas, equal digest, whatever their key order."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


_THINKING_WATCH = _ThinkingWatch()


try:  # Optional dependency: the wrappers work without OpenTelemetry.
    from opentelemetry import trace as _otel_trace
except Exception:  # noqa: BLE001 — extra not installed
    _otel_trace = None

if TYPE_CHECKING:
    from inqtrix.providers.base import (
        LLMResponse,
        StructuredLLMResponse,
    )
    from inqtrix.search_result import GroundedSearchResult


def _set_content(
    span: Any, key: str, value: Any, policy: ContentCapturePolicy,
    *, json_text_key: str | None = None,
) -> None:
    """Set one CONTENT attribute through the policy (redact + cap).

    Every truncation raises the ``inqtrix.truncation`` span event so an
    accidentally capped prompt is findable instead of silently thin.
    """
    clipped = (
        policy.clip_text(value, json_string=bool(json_text_key))
        if isinstance(value, str)
        else policy.clip_payload(value, json_string=bool(json_text_key))
    )
    recorded_key = json_text_key or key
    span.set_attribute(recorded_key, clipped.text)
    if json_text_key:
        # Both views use one redacted/capped value. JSON encoding keeps the
        # native input/output a string even when the text itself is JSON.
        span.set_attribute(key, json.loads(clipped.text))
    if clipped.truncated:
        span.add_event(
            semconv.TRUNCATION_EVENT,
            {
                semconv.TRUNCATION_LIMIT_NAME: recorded_key,
                semconv.TRUNCATION_ORIGINAL_SIZE: clipped.original_size,
                semconv.TRUNCATION_CAPPED_SIZE: len(
                    clipped.text.encode("utf-8")
                ),
            },
        )


class _TracingBase:
    """Shared span plumbing for the three wrappers."""

    def __init__(
        self,
        provider: Any,
        *,
        policy: ContentCapturePolicy,
        tracer_provider: Any | None = None,
    ) -> None:
        self._provider = provider
        self._policy = policy
        self._tracer_provider = tracer_provider
        self._self_metered = getattr(provider, "manages_provider_attempts", False) is True

    def _invoke(self, method: str, call: _TracedCall) -> Any:
        send = getattr(self._provider, method)
        if self._self_metered:
            return send(*call.args, **call.kwargs)
        # Keep synchronous providers on their calling thread. Submitting them to
        # the same provider pool that is waiting for them could fill every slot.
        scope = call.single_attempt(self._provider, method)
        attempt = call_on_loop(scope.__aenter__())
        try:
            result = send(*call.args, **_given(call.kwargs))
            call.record(attempt, result)
        except BaseException as exc:
            call_on_loop(scope.__aexit__(type(exc), exc, exc.__traceback__))
            raise
        call_on_loop(scope.__aexit__(None, None, None))
        return result

    async def _ainvoke(self, method: str, call: _TracedCall) -> Any:
        send = async_call(self._provider, method)
        if self._self_metered:
            return await send(*call.args, **call.kwargs)
        async with call.single_attempt(self._provider, method) as attempt:
            result = await attempt.wait(send(*call.args, **_given(call.kwargs)))
            call.record(attempt, result)
            return result

    async def _stream(self, call: _TracedCall) -> AsyncIterator[ModelDelta]:
        stream = stream_call(self._provider)
        async with call.single_attempt(self._provider, "chat") as attempt:
            async with aclosing(stream(*call.args, **call.kwargs)) as parts:
                while True:
                    try:
                        delta = await attempt.wait(anext(parts))
                    except StopAsyncIteration:
                        return
                    attempt.accepted = True
                    if (usage := delta.usage) is not None:
                        attempt.usage = AttemptUsage(
                            usage.input_tokens, usage.output_tokens, usage.cache_read_tokens, usage.cache_creation_tokens,
                            output_final=False, reasoning_tokens=usage.reasoning_tokens,
                        )
                    if delta.kind == "finish":
                        attempt.response_model = delta.model
                        attempt.finish_reason = delta.finish_reason
                        attempt.usage = replace(attempt.usage, output_final=True)
                    yield delta

    def __getattr__(self, name: str) -> Any:
        # Reached only when normal lookup fails. Guard the delegate
        # attribute itself so a half-constructed instance cannot recurse.
        if name == "_provider":
            raise AttributeError(name)
        return getattr(self._provider, name)

    @staticmethod
    def _context_attributes() -> dict[str, Any]:
        """Attribution of the call to its run and call site.

        Read from the bound purpose (:func:`bind_purpose`), the bound
        count of the input (:func:`bind_counted_input`) and the log
        context: the wrapper is the one wrap point and cannot know its
        caller, so the caller says who it is. The purpose is mirrored
        into the filterable Langfuse metadata namespace; the rest stays
        an Inqtrix attribute (visible in the observation, joinable with
        the run events by ``run_id``).
        """
        from inqtrix.observability.context import (
            current_counted_input,
            current_log_context,
            current_purpose,
        )

        attributes: dict[str, Any] = {}
        run_id = current_log_context().get("run_id") or ""
        if run_id:
            attributes[semconv.INQTRIX_RUN_ID] = run_id
        counted = current_counted_input()
        if counted is not None:
            attributes[semconv.INQTRIX_COUNTED_INPUT_TOKENS] = counted
        purpose = current_purpose()
        if purpose is None:
            return attributes
        if purpose.purpose:
            attributes[semconv.INQTRIX_PURPOSE] = purpose.purpose
            attributes[semconv.observation_metadata_key("purpose")] = (
                purpose.purpose
            )
        return attributes

    @contextmanager
    def _span(
        self, name: str, attributes: dict[str, Any]
    ) -> Iterator[tuple[Any | None, _CallMeter]]:
        attempts = _CallMeter(attributes[semconv.GEN_AI_PROVIDER_NAME], attributes.get(semconv.GEN_AI_OPERATION_NAME, name))
        if _otel_trace is None:
            with bind_attempt_observer(attempts):
                yield None, attempts
            return
        from inqtrix.observability.otel import record_projected_exception

        tracer = _otel_trace.get_tracer(
            "inqtrix.providers", tracer_provider=self._tracer_provider
        )
        with tracer.start_as_current_span(
            name,
            attributes=attributes,
            record_exception=False,
            set_status_on_exception=False,
        ) as span, bind_attempt_observer(attempts):
            # A non-recording span (tracing off, or sampled out) exports
            # nothing — yield None so the whole wrapper collapses to the
            # real call plus duration, and no content redaction/
            # serialization runs on the hot path.
            recording = span if span.is_recording() else None
            try:
                yield recording, attempts
            except (asyncio.CancelledError, AgentCancelled):
                # The run's stop cut the call off, as a cancel of its task or through the cancel
                # probe of a sync wait: no answer came, the generation says why, and it is no error.
                if recording is not None:
                    recording.set_attribute(semconv.INQTRIX_OUTCOME, semconv.OUTCOME_CANCELLED)
                raise
            except Exception as exc:
                if recording is not None:
                    record_projected_exception(span, exc)
                raise
            finally:
                if recording is not None:
                    _record_attempts(recording, attempts)

    def _start_detached_span(self, name: str, attributes: dict[str, Any]) -> Any | None:
        """A generation that is never made the current span, for a stream that holds it over its ``yield``s.

        Attaching it would bind it to the context the stream started in; a stream closed from
        another task could not detach it again. ``None`` where nothing is recorded.
        """
        if _otel_trace is None:
            return None
        tracer = _otel_trace.get_tracer("inqtrix.providers", tracer_provider=self._tracer_provider)
        span = tracer.start_span(
            name, attributes=attributes, record_exception=False, set_status_on_exception=False
        )
        if span.is_recording():
            return span
        span.end()
        return None


def _record_attempts(span: Any, attempts: _CallMeter) -> None:
    """The requests of a logical call on its generation, with what the last one sent."""
    if attempts.capacity_class is not None:
        for attr, label, value in (
            (semconv.INQTRIX_CAPACITY_CLASS, "capacity_class", attempts.capacity_class),
            (semconv.INQTRIX_CAPACITY_WAIT_COUNT, "capacity_wait_count", attempts.capacity_waits),
            (semconv.INQTRIX_CAPACITY_WAIT_SECONDS, "capacity_wait_seconds", attempts.capacity_seconds),
        ):
            span.set_attribute(attr, value)
            span.set_attribute(semconv.observation_metadata_key(label), value)
    # Cache hits and refusals before dispatch have no transport attempts.
    if not attempts.value:
        return
    span.set_attribute(semconv.INQTRIX_PROVIDER_ATTEMPTS, attempts.value)
    span.set_attribute(semconv.observation_metadata_key("attempts"), attempts.value)
    totals = attempts.totals
    # The normal result carries only the last answer. A failed operation
    # may have no result at all even though its provider reported usage.
    if attempts.value > 1 or attempts.failed:
        if "input_tokens" in totals or "output_tokens" in totals:
            _record_token_usage(
                span, totals["input_tokens"], totals["output_tokens"],
                cache_read_tokens=totals.get("cache_read_tokens"),
                cache_creation_tokens=totals.get("cache_creation_tokens"),
                reasoning_tokens=totals.get("reasoning_tokens"),
            )
        if "search_tool_calls" in totals:
            span.set_attribute(semconv.INQTRIX_SEARCH_TOOL_CALL_COUNT, totals["search_tool_calls"])
    # The budget the request sent, also for a chat turn, whose
    # answer does not repeat it (Claude raises it for thinking).
    if attempts.max_output_tokens:
        span.set_attribute(semconv.GEN_AI_REQUEST_MAX_TOKENS, attempts.max_output_tokens)
    # The effort the request carried, next to the one asked for
    # (a level the model's API cannot send runs one below it).
    if attempts.reasoning_effort:
        span.set_attribute(semconv.INQTRIX_REASONING_EFFORT_SENT, attempts.reasoning_effort)
    # The verbosity the request carried; a prose-writing call site
    # asks for one, and only an adapter that sends it says so here.
    if attempts.verbosity:
        span.set_attribute(semconv.INQTRIX_VERBOSITY_SENT, attempts.verbosity)


def _completion_start(time_ns: int) -> str:
    """*time_ns* in the form of :data:`semconv.LANGFUSE_OBSERVATION_COMPLETION_START_TIME`."""
    seconds, rest = divmod(time_ns, 1_000_000_000)
    moment = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(microsecond=rest // 1_000)
    return json.dumps(moment.isoformat().replace("+00:00", "Z"))


def _streamed_turn(streamed: ReplyAssembler, model: str | None) -> ChatTurn:
    """What a complete stream added up to, as the turn a generation records; its calls stay as written."""
    usage = streamed.usage or UsageBlock()
    return ChatTurn(
        text=streamed.text,
        finish_reason=streamed.finish_reason,
        model=streamed.model or model or "",
        prompt_tokens=usage.input_tokens,
        completion_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_creation_tokens=usage.cache_creation_tokens,
        reasoning_tokens=usage.reasoning_tokens,
    )


class _CallMeter(AttemptCount):
    """Book a request when its own transport ends, even if its caller already left."""

    def __init__(self, provider: str, operation: str) -> None:
        super().__init__()
        self.provider = provider
        self.operation = operation
        self.failed = False

    def before_attempt(self, info: AttemptInfo) -> object:
        super().before_attempt(info)
        return info, time.monotonic()

    def after_attempt(self, ticket: object, outcome: AttemptOutcome) -> None:
        super().after_attempt(ticket, outcome)
        info, started = ticket
        self.failed = outcome.status != "ok"
        self._emit(info, outcome, time.monotonic() - started)

    def _emit(self, info: AttemptInfo, outcome: AttemptOutcome, duration: float) -> None:
        from inqtrix.observability.context import current_feature
        from inqtrix.observability.metrics_defs import active_metrics, metric_model_label

        usage = outcome.usage
        model = outcome.response_model or info.model or "unknown"
        result = outcome.error_outcome or ("success" if outcome.status == "ok" else "error")
        measured = (
            usage.input_tokens is not None
            and (usage.output_tokens is not None or self.operation == semconv.OPERATION_EMBEDDINGS)
            and usage.output_final
            and (info.search_tool is None or usage.search_tool_calls is not None)
        )
        status = "released" if not outcome.sent else "known" if measured else "unknown"
        metrics = active_metrics()
        if metrics is not None:
            if self.operation == "web_search":
                metrics.observe_search(
                    provider=self.provider, engine=info.model or "unknown",
                    outcome=result, duration_seconds=duration,
                )
            else:
                incomplete = result == "success" and outcome.finish_reason.strip().lower() in INCOMPLETE_FINISH_REASONS
                metrics.observe_llm(
                    provider=self.provider, model=metric_model_label(model), operation=self.operation,
                    outcome="incomplete" if incomplete else result, duration_seconds=duration,
                    feature=current_feature(), prompt_tokens=usage.input_tokens or 0, completion_tokens=usage.output_tokens or 0,
                )
        _book(
            operation=self.operation, model=model, outcome=result, duration_seconds=duration,
            input_tokens=usage.input_tokens or 0, output_tokens=usage.output_tokens or 0, usage_status=status,
            search_tool=info.search_tool, search_tool_calls=usage.search_tool_calls,
        )


@contextmanager
def meter_rerank(provider: str) -> Iterator[None]:
    """Record the standalone ranking service. LLM ranking uses its normal model meter."""
    with bind_attempt_observer(_CallMeter(provider, "rerank")):
        yield


@dataclass
class _TracedCall:
    """What one instrumented call forwards to the wrapped provider, and what it returns."""

    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    result: Any = None

    def record(self, attempt: AttemptSettlement, result: Any) -> None:
        attempt.usage = self.measured(result)
        attempt.response_model = getattr(result, "model", "") or ""
        attempt.finish_reason = getattr(result, "finish_reason", "") or ""

    def measured(self, result: Any) -> AttemptUsage:
        prompt = getattr(result, "prompt_tokens", None)
        completion = getattr(result, "completion_tokens", None)
        # Bare text can be wrapped in placeholder zeros. They are not a report.
        if not (prompt or completion):
            return AttemptUsage(search_tool_calls=getattr(result, "tool_call_count", None))
        return AttemptUsage(
            prompt, completion, getattr(result, "cache_read_tokens", None),
            getattr(result, "cache_creation_tokens", None), getattr(result, "tool_call_count", None),
            reasoning_tokens=getattr(result, "reasoning_tokens", None),
        )

    def single_attempt(self, provider: object, method: str):
        """One external provider invocation with no internal retries."""
        from inqtrix.observability.context import current_purpose

        purpose = current_purpose()
        model = self.kwargs.get("model") or ""
        limit = self.kwargs.get("max_output_tokens")
        if method == "search":
            model = getattr(provider, "search_model", "")
        elif limit is None and (card := _card_of(model)) is not None:
            limit = card.max_output_tokens
        info = AttemptInfo(
            purpose=purpose.purpose if purpose else "", provider=type(provider).__name__, model=model,
            operation="web_search" if method == "search" else method, attempt=1,
            estimated_input_tokens=estimate_request_tokens(
                *self.args, self.kwargs.get("system"), self.kwargs.get("tools"), self.kwargs.get("schema"),
            ),
            max_output_tokens=limit, reasoning_effort=self.kwargs.get("reasoning_effort"),
            verbosity=self.kwargs.get("verbosity"),
        )
        outer = self.kwargs.get("deadline")
        return provider_attempt(
            info, label=method, deadline=_operation_deadline(self.kwargs.get("timeout", REASONING_TIMEOUT), outer),
            outer_deadline=outer, budget=current_provider_attempt_budget(),
        )


def _record_token_usage(
    span: Any, prompt_tokens: int, completion_tokens: int, *,
    cache_read_tokens: int | None = None,
    cache_creation_tokens: int | None = None,
    reasoning_tokens: int | None = None,
) -> None:
    """One inclusive-total and disjoint-detail contract for model/search calls."""
    span.set_attribute(
        semconv.GEN_AI_USAGE_INPUT_TOKENS, int(prompt_tokens)
    )
    span.set_attribute(
        semconv.GEN_AI_USAGE_OUTPUT_TOKENS, int(completion_tokens)
    )
    read, written = checked_cache_counts(prompt_tokens, cache_read_tokens, cache_creation_tokens)
    details = {
        "input_cached_tokens": read,
        "input_cache_creation": written,
        "output_reasoning_tokens": optional_usage_count({"reasoning": reasoning_tokens}, "reasoning"),
    }
    cached = (read or 0) + (written or 0)
    reasoning = details["output_reasoning_tokens"] or 0
    if reasoning > completion_tokens:
        log.warning("Provider reasoning count exceeds output tokens; breakdown omitted.")
        details["output_reasoning_tokens"] = None
        reasoning = 0
    attribute_names = {
        "input_cached_tokens": semconv.GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS,
        "input_cache_creation": semconv.GEN_AI_USAGE_CACHE_CREATION_INPUT_TOKENS,
        "output_reasoning_tokens": semconv.GEN_AI_USAGE_REASONING_OUTPUT_TOKENS,
    }
    measured = {key: value for key, value in details.items() if value is not None}
    if measured:
        for key, value in measured.items():
            span.set_attribute(attribute_names[key], value)
        # Langfuse's generic OTel parser subtracts cache but not reasoning.
        # Explicit usage_details takes precedence and is already disjoint.
        span.set_attribute(
            semconv.LANGFUSE_OBSERVATION_USAGE_DETAILS,
            json.dumps({
                "input": int(prompt_tokens) - cached,
                "output": int(completion_tokens) - reasoning,
                **measured,
                "total": int(prompt_tokens) + int(completion_tokens),
            }),
        )


class TracingLLMProvider(_TracingBase, LLMProvider):
    """Instrument every LLM call of the wrapped provider."""

    def __init__(
        self,
        provider: LLMProvider,
        *,
        provider_name: str,
        policy: ContentCapturePolicy,
        tracer_provider: Any | None = None,
    ) -> None:
        _TracingBase.__init__(
            self, provider, policy=policy, tracer_provider=tracer_provider
        )
        self._gen_ai_provider = provider_name

    # -- delegated capability surface (base-class defaults must never
    # -- shadow the wrapped provider's answers) -------------------------
    @property
    def complete_uses_metadata(self) -> bool:
        """Forward the wrapped provider's text/metadata equivalence declaration."""
        return getattr(self._provider, "complete_uses_metadata", False) is True

    @property
    def selectable_models(self) -> list[str]:
        models = getattr(self._provider, "selectable_models", None)
        return [str(model) for model in models] if isinstance(models, (tuple, list)) else []

    @property
    def context_window_tokens(self) -> int | None:
        from inqtrix.model_cards import llm_context_window_tokens

        return llm_context_window_tokens(self._provider)

    def supports_structured_output(self, *, model: str | None = None) -> bool:
        return reported_capability(
            self._provider, "supports_structured_output", model=model
        )

    def supports_tool_calls(self, *, model: str | None = None) -> bool:
        return reported_capability(
            self._provider, "supports_tool_calls", model=model
        )

    def reasoning_levels(self, *, model: str | None = None) -> list[str] | None:
        return reported_reasoning_levels(self._provider, model=model or "")

    def supports_verbosity(self, *, model: str | None = None) -> bool:
        return reported_capability(
            self._provider, "supports_verbosity", model=model
        )

    def supports_streaming(self, *, model: str | None = None) -> bool:
        return reported_capability(
            self._provider, "supports_streaming", model=model
        )

    def is_available(self) -> bool:
        return self._provider.is_available()

    # -- instrumentation helpers ----------------------------------------
    def _base_attributes(
        self,
        operation: str,
        *,
        model: str | None,
        reasoning_effort: str | None,
    ) -> dict[str, Any]:
        attributes: dict[str, Any] = {
            semconv.GEN_AI_OPERATION_NAME: operation,
            semconv.GEN_AI_PROVIDER_NAME: self._gen_ai_provider,
        }
        if model:
            attributes[semconv.GEN_AI_REQUEST_MODEL] = model
        if reasoning_effort:
            attributes[semconv.INQTRIX_REASONING_EFFORT] = reasoning_effort
        attributes.update(self._context_attributes())
        return attributes

    def _record_response(
        self,
        span: Any | None,
        *,
        response_model: str,
        prompt_tokens: int | None,
        completion_tokens: int | None,
        finish_reason: str,
        request_max_tokens: int,
        cache_read_tokens: int | None = None,
        cache_creation_tokens: int | None = None,
        reasoning_tokens: int | None = None,
        reasoning_unseen: bool = False,
    ) -> None:
        if span is None:
            return
        if response_model:
            span.set_attribute(
                semconv.GEN_AI_RESPONSE_MODEL, response_model
            )
        if prompt_tokens is None or completion_tokens is None:
            span.set_attribute(semconv.INQTRIX_USAGE_UNAVAILABLE, True)
        else:
            _record_token_usage(
                span, prompt_tokens, completion_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_creation_tokens=cache_creation_tokens,
                reasoning_tokens=reasoning_tokens,
            )
        incomplete = finish_reason.strip().lower() in INCOMPLETE_FINISH_REASONS
        if finish_reason:
            span.set_attribute(
                semconv.GEN_AI_RESPONSE_FINISH_REASONS, [finish_reason]
            )
            if incomplete:
                # The provider stopped before the response was finished: a
                # WARNING generation, never a normal one.
                span.set_attribute(
                    semconv.LANGFUSE_OBSERVATION_LEVEL,
                    semconv.OBSERVATION_LEVEL_WARNING,
                )
                span.set_attribute(
                    semconv.LANGFUSE_OBSERVATION_STATUS_MESSAGE,
                    "provider stopped before completing the response "
                    f"(finish_reason={finish_reason})",
                )
        if reasoning_unseen and not incomplete:
            span.set_attribute(
                semconv.LANGFUSE_OBSERVATION_LEVEL,
                semconv.OBSERVATION_LEVEL_WARNING,
            )
            span.set_attribute(
                semconv.LANGFUSE_OBSERVATION_STATUS_MESSAGE,
                "no reasoning tokens in several answers in a row at this reasoning "
                "effort; the provider may ignore the reasoning setting",
            )
        if request_max_tokens:
            span.set_attribute(
                semconv.GEN_AI_REQUEST_MAX_TOKENS, int(request_max_tokens)
            )

    def _record_prompt_input(self, span: Any | None, *, prompt: str, system: str | None) -> None:
        """What a text call was sent, recorded when it starts: a call the run's stop cuts off or the
        provider fails shows it as well."""
        if span is None or not self._policy.capture_content:
            return
        if system:
            _set_content(
                span,
                semconv.GEN_AI_SYSTEM_INSTRUCTIONS,
                system,
                self._policy,
            )
        _set_content(
            span,
            semconv.GEN_AI_INPUT_MESSAGES,
            [{"role": "user", "content": prompt}],
            self._policy,
        )

    def _record_prompt_output(
        self,
        span: Any | None,
        *,
        output_text: str,
        raw: dict[str, Any] | None,
    ) -> None:
        if span is None or not self._policy.capture_content:
            return
        _set_content(
            span,
            semconv.GEN_AI_OUTPUT_MESSAGES,
            [{"role": "assistant", "content": output_text}],
            self._policy,
        )
        if raw:
            _set_content(
                span, semconv.INQTRIX_RESPONSE_RAW, redact_thinking(raw), self._policy
            )
        else:
            span.set_attribute(semconv.INQTRIX_RAW_UNAVAILABLE, True)

    # -- instrumented calls ----------------------------------------------
    # Every call is one context manager around the wrapped call, shared by the
    # sync method and its async twin, so the two never measure differently.
    @staticmethod
    def _completion_call(
        prompt: str,
        *,
        system: str | None,
        model: str | None,
        max_output_tokens: int | None,
        timeout: float,
        deadline: float | None,
        reasoning_effort: str | None,
        verbosity: str | None = None,
    ) -> _TracedCall:
        # A structured call builds on this one and has no verbosity.
        return _TracedCall(
            (prompt,),
            {
                "system": system,
                "model": model,
                "max_output_tokens": max_output_tokens if max_output_tokens is not None else output_limit(),
                "timeout": timeout,
                "deadline": deadline,
                "reasoning_effort": reasoning_effort,
                # Only when set: a wrapped provider that never learned the
                # parameter still serves the call.
                **_set_verbosity(verbosity),
            },
        )

    @contextmanager
    def _traced_text(self, call: _TracedCall) -> Iterator[_TracedCall]:
        """A text-only provider can report measured usage on its physical attempts."""
        (prompt,) = call.args
        system = call.kwargs["system"]
        model = call.kwargs["model"]
        attributes = self._base_attributes(
            semconv.OPERATION_TEXT_COMPLETION,
            model=model,
            reasoning_effort=call.kwargs["reasoning_effort"],
        )
        with self._span(_generation_name(semconv.OPERATION_TEXT_COMPLETION, attributes), attributes) as (span, attempts):
            self._record_prompt_input(span, prompt=prompt, system=system)
            yield call
            if usage := attempts.text_usage():
                self._record_response(
                    span, response_model="", finish_reason="",
                    request_max_tokens=int(call.kwargs["max_output_tokens"] or 0),
                    **usage,
                )
            elif span is not None:
                span.set_attribute(semconv.INQTRIX_USAGE_UNAVAILABLE, True)
            self._record_prompt_output(span, output_text=call.result, raw=None)

    @contextmanager
    def _traced_response(
        self, call: _TracedCall, *, schema_name: str | None = None
    ) -> Iterator[_TracedCall]:
        """complete_with_metadata() and complete_structured(): usage from the response.

        A structured call names its schema and its digest, never the schema text: a trace tells which
        schema a generation answered and whether it changed between calls.
        """
        (prompt,) = call.args
        model = call.kwargs["model"]
        attributes = self._base_attributes(
            semconv.OPERATION_TEXT_COMPLETION,
            model=model,
            reasoning_effort=call.kwargs["reasoning_effort"],
        )
        if schema_name is not None:
            attributes[semconv.INQTRIX_SCHEMA_NAME] = schema_name
            attributes[semconv.INQTRIX_REQUEST_SCHEMA_SHA256] = _schema_digest(call.kwargs["schema"])
        started = time.monotonic()
        with self._span(_generation_name(semconv.OPERATION_TEXT_COMPLETION, attributes), attributes) as (span, attempts):
            self._record_prompt_input(span, prompt=prompt, system=call.kwargs["system"])
            yield call
            response = call.result
            # A text-only provider may supply its receipt on the attempt
            # while the inherited metadata method returns placeholder zeros.
            usage = call.measured(response)
            reported = attempts.text_usage() if usage.input_tokens is None else {}
            response = replace(
                response, **reported,
                duration_ms=round((time.monotonic() - started) * 1000.0, 3),
            )
            reasoning_unseen = _THINKING_WATCH.answer_lacks_reasoning(
                self._gen_ai_provider,
                (model, response.model),
                call.kwargs["reasoning_effort"],
                response.reasoning_tokens,
            )
            self._record_response(
                span,
                response_model=response.model,
                prompt_tokens=reported.get("prompt_tokens", usage.input_tokens),
                completion_tokens=reported.get("completion_tokens", usage.output_tokens),
                cache_read_tokens=response.cache_read_tokens,
                cache_creation_tokens=response.cache_creation_tokens,
                reasoning_tokens=response.reasoning_tokens,
                finish_reason=response.finish_reason,
                request_max_tokens=response.request_max_tokens,
                reasoning_unseen=reasoning_unseen,
            )
            self._record_prompt_output(span, output_text=response.content, raw=response.raw)
            call.result = response

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
        verbosity: str | None = None,
    ) -> str:
        call = self._completion_call(
            prompt, system=system, model=model, max_output_tokens=max_output_tokens,
            timeout=timeout, deadline=deadline,
            reasoning_effort=reasoning_effort, verbosity=verbosity,
        )
        # The metadata method is the native providers' canonical call. Keep
        # that receipt before projecting to text; no second model invocation.
        if self.complete_uses_metadata:
            return self.complete_with_metadata(*call.args, **call.kwargs).content
        with self._traced_text(call):
            call.result = self._invoke("complete", call)
        return call.result

    async def acomplete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
        verbosity: str | None = None,
    ) -> str:
        """Async twin of :meth:`complete`, instrumented the same way."""
        call = self._completion_call(
            prompt, system=system, model=model, max_output_tokens=max_output_tokens,
            timeout=timeout, deadline=deadline,
            reasoning_effort=reasoning_effort, verbosity=verbosity,
        )
        if self.complete_uses_metadata:
            return (await self.acomplete_with_metadata(*call.args, **call.kwargs)).content
        with self._traced_text(call):
            call.result = await self._ainvoke("complete", call)
        return call.result

    def complete_with_metadata(
        self,
        prompt: str,
        *,
        system: str | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
        verbosity: str | None = None,
    ) -> "LLMResponse":
        call = self._completion_call(
            prompt, system=system, model=model, max_output_tokens=max_output_tokens,
            timeout=timeout, deadline=deadline,
            reasoning_effort=reasoning_effort, verbosity=verbosity,
        )
        with self._traced_response(call):
            call.result = self._invoke("complete_with_metadata", call)
        return call.result

    async def acomplete_with_metadata(
        self,
        prompt: str,
        *,
        system: str | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
        verbosity: str | None = None,
    ) -> "LLMResponse":
        """Async twin of :meth:`complete_with_metadata`, instrumented the same way."""
        call = self._completion_call(
            prompt, system=system, model=model, max_output_tokens=max_output_tokens,
            timeout=timeout, deadline=deadline,
            reasoning_effort=reasoning_effort, verbosity=verbosity,
        )
        with self._traced_response(call):
            call.result = await self._ainvoke("complete_with_metadata", call)
        return call.result

    @classmethod
    def _structured_call(
        cls,
        prompt: str,
        *,
        schema: dict[str, Any],
        schema_name: str,
        schema_description: str,
        **completion: Any,
    ) -> _TracedCall:
        call = cls._completion_call(prompt, **completion)
        call.kwargs.update(
            schema=schema,
            schema_name=schema_name,
            schema_description=schema_description,
        )
        return call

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
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
    ) -> "StructuredLLMResponse":
        call = self._structured_call(
            prompt, schema=schema, schema_name=schema_name,
            schema_description=schema_description, system=system, model=model,
            max_output_tokens=max_output_tokens, timeout=timeout,
            deadline=deadline, reasoning_effort=reasoning_effort,
        )
        with self._traced_response(call, schema_name=schema_name):
            call.result = self._invoke("complete_structured", call)
        return call.result

    async def acomplete_structured(
        self,
        prompt: str,
        *,
        schema: dict[str, Any],
        schema_name: str,
        schema_description: str = "",
        system: str | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
    ) -> "StructuredLLMResponse":
        """Async twin of :meth:`complete_structured`, instrumented the same way."""
        call = self._structured_call(
            prompt, schema=schema, schema_name=schema_name,
            schema_description=schema_description, system=system, model=model,
            max_output_tokens=max_output_tokens, timeout=timeout,
            deadline=deadline, reasoning_effort=reasoning_effort,
        )
        with self._traced_response(call, schema_name=schema_name):
            call.result = await self._ainvoke("complete_structured", call)
        return call.result

    def _record_chat_turn(self, span, turn, *, raw_tool_calls=None, reasoning_unseen=False):
        self._record_response(
            span,
            response_model=turn.model,
            prompt_tokens=turn.prompt_tokens,
            completion_tokens=turn.completion_tokens,
            cache_read_tokens=turn.cache_read_tokens,
            cache_creation_tokens=turn.cache_creation_tokens,
            reasoning_tokens=turn.reasoning_tokens,
            finish_reason=turn.finish_reason,
            request_max_tokens=0,
            reasoning_unseen=reasoning_unseen,
        )
        if span is None:
            return
        calls = (
            [
                {"id": call["id"], "name": call["function"]["name"],
                 "arguments": call["function"]["arguments"]}
                for call in raw_tool_calls
            ]
            if raw_tool_calls is not None
            else [
                {"id": call.id, "name": call.name, "arguments": call.arguments}
                for call in turn.tool_calls
            ]
        )
        span.set_attribute(semconv.INQTRIX_TOOL_CALL_COUNT, len(calls))
        if self._policy.capture_content:
            output_message: dict[str, Any] = {"role": "assistant", "content": turn.text}
            if calls:
                output_message["tool_calls"] = calls
            _set_content(span, semconv.GEN_AI_OUTPUT_MESSAGES, [output_message], self._policy)
            if turn.raw is not None:
                _set_content(span, semconv.INQTRIX_RESPONSE_RAW, redact_thinking(turn.raw), self._policy)
            else:
                span.set_attribute(semconv.INQTRIX_RAW_UNAVAILABLE, True)

    @staticmethod
    def _chat_call(
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        model: str | None,
        max_output_tokens: int | None,
        timeout: float,
        deadline: float | None,
        reasoning_effort: str | None,
        tool_choice: str | None,
        verbosity: str | None,
    ) -> _TracedCall:
        return _TracedCall(
            (messages,),
            {
                "tools": tools,
                "model": model,
                "max_output_tokens": max_output_tokens if max_output_tokens is not None else output_limit(),
                "timeout": timeout,
                "deadline": deadline,
                "reasoning_effort": reasoning_effort,
                # Only when set: a wrapped provider that never learned the
                # parameter still serves plain turns.
                **({"tool_choice": tool_choice} if tool_choice is not None else {}),
                **_set_verbosity(verbosity),
            },
        )

    def _chat_attributes(self, call: _TracedCall) -> dict[str, Any]:
        """The attributes a chat turn's generation opens with, for a whole turn and a stream alike."""
        attributes = self._base_attributes(
            semconv.OPERATION_CHAT,
            model=call.kwargs["model"],
            reasoning_effort=call.kwargs["reasoning_effort"],
        )
        tool_choice = call.kwargs.get("tool_choice")
        if tool_choice is not None:
            attributes[semconv.INQTRIX_TOOL_CHOICE] = tool_choice
        tools = call.kwargs["tools"]
        if tools:
            # Names and a fingerprint, never the schema text: a trace tells which tools a turn offered
            # and whether their schemas changed between turns.
            attributes[semconv.INQTRIX_REQUEST_TOOLS] = tuple(_tool_name(tool) for tool in tools)
            attributes[semconv.INQTRIX_REQUEST_TOOLS_SHA256] = _schema_digest(tools)
        return attributes

    def _record_chat_failure(self, span: Any | None, exc: Exception) -> None:
        """What a failed chat turn leaves on its generation: the reason, and a refused turn's answer and usage."""
        from inqtrix.execution_failures import classify_execution_failure

        if span is not None:
            span.set_attribute(
                semconv.INQTRIX_MODEL_FAILURE_REASON,
                classify_execution_failure(exc),
            )
        if isinstance(exc, (AgentToolArgumentsError, AgentRequiredToolCallMissing)):
            turn = exc.turn
            self._record_chat_turn(
                span, turn, raw_tool_calls=getattr(exc, "raw_tool_calls", None)
            )
        elif span is not None and self._policy.capture_content:
            original = getattr(exc, "original", None) or exc
            body = getattr(original, "body", None)
            if isinstance(body, dict):
                _set_content(span, semconv.INQTRIX_RESPONSE_RAW, redact_thinking(body), self._policy)
            else:
                span.set_attribute(semconv.INQTRIX_RAW_UNAVAILABLE, True)

    @contextmanager
    def _traced_chat(self, call: _TracedCall) -> Iterator[_TracedCall]:
        (messages,) = call.args
        model = call.kwargs["model"]
        attributes = self._chat_attributes(call)
        started = time.monotonic()
        with self._span(_generation_name(semconv.OPERATION_CHAT, attributes), attributes) as (span, _):
            if span is not None and self._policy.capture_content:
                _set_content(span, semconv.GEN_AI_INPUT_MESSAGES, redact_thinking(messages), self._policy)
            try:
                yield call
            except Exception as exc:
                self._record_chat_failure(span, exc)
                raise
            turn = call.result
            turn = replace(
                turn,
                duration_ms=round((time.monotonic() - started) * 1000.0, 3),
            )
            reasoning_unseen = _THINKING_WATCH.answer_lacks_reasoning(
                self._gen_ai_provider,
                (model, turn.model),
                call.kwargs["reasoning_effort"],
                turn.reasoning_tokens,
            )
            self._record_chat_turn(span, turn, reasoning_unseen=reasoning_unseen)
            call.result = turn

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
        tool_choice: str | None = None,
        verbosity: str | None = None,
    ) -> "ChatTurn":
        call = self._chat_call(
            messages, tools=tools, model=model, max_output_tokens=max_output_tokens,
            timeout=timeout, deadline=deadline, reasoning_effort=reasoning_effort,
            tool_choice=tool_choice, verbosity=verbosity,
        )
        with self._traced_chat(call):
            call.result = self._invoke("chat", call)
        return call.result

    async def achat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
        tool_choice: str | None = None,
        verbosity: str | None = None,
    ) -> "ChatTurn":
        """Async twin of :meth:`chat`, instrumented the same way."""
        call = self._chat_call(
            messages, tools=tools, model=model, max_output_tokens=max_output_tokens,
            timeout=timeout, deadline=deadline, reasoning_effort=reasoning_effort,
            tool_choice=tool_choice, verbosity=verbosity,
        )
        with self._traced_chat(call):
            call.result = await self._ainvoke("chat", call)
        return call.result

    async def astream_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
        tool_choice: str | None = None,
        verbosity: str | None = None,
    ) -> AsyncIterator[ModelDelta]:
        """The stream of :meth:`achat`, one generation like it, holding no context over a ``yield``.

        The generation opens with the stream and is never the current span, and the attempt count
        is bound only while the stream waits for its next part, where its attempts are made: a
        stream closed from another task leaves nothing to detach. The completion start is the
        first part that carries content. The attempts, the usage reported so far and the completion
        start are set when the stream ends, also when its caller closes it or the run's stop cuts
        it off (``cancelled``, no error).
        """
        from inqtrix.observability.otel import record_projected_exception

        call = self._chat_call(
            messages, tools=tools, model=model, max_output_tokens=max_output_tokens,
            timeout=timeout, deadline=deadline, reasoning_effort=reasoning_effort,
            tool_choice=tool_choice, verbosity=verbosity,
        )
        attributes = self._chat_attributes(call)
        span = self._start_detached_span(_generation_name(semconv.OPERATION_CHAT, attributes), attributes)
        if span is not None and self._policy.capture_content:
            _set_content(span, semconv.GEN_AI_INPUT_MESSAGES, redact_thinking(messages), self._policy)
        attempts = _CallMeter(self._gen_ai_provider, semconv.OPERATION_CHAT)
        streamed = ReplyAssembler()
        first_content_ns: int | None = None
        completed = False
        try:
            try:
                source = stream_call(self._provider)(*call.args, **call.kwargs) if self._self_metered else self._stream(call)
                async with aclosing(source) as deltas:
                    while True:
                        with bind_attempt_observer(attempts):
                            try:
                                delta = await anext(deltas)
                            except StopAsyncIteration:
                                break
                        if first_content_ns is None and delta.carries_content:
                            first_content_ns = time.time_ns()
                        streamed.add(delta)
                        yield delta
            except Exception as exc:
                self._record_chat_failure(span, exc)
                raise
            completed = True
            turn = _streamed_turn(streamed, model)
            reasoning_unseen = _THINKING_WATCH.answer_lacks_reasoning(
                self._gen_ai_provider,
                (model, turn.model),
                call.kwargs["reasoning_effort"],
                turn.reasoning_tokens,
            )
            self._record_chat_turn(
                span, turn, raw_tool_calls=streamed.raw_tool_calls(), reasoning_unseen=reasoning_unseen
            )
        except (asyncio.CancelledError, AgentCancelled, GeneratorExit):
            # Its caller closed the stream, or the run's stop cut it off: no answer, and no error.
            if span is not None:
                span.set_attribute(semconv.INQTRIX_OUTCOME, semconv.OUTCOME_CANCELLED)
            raise
        except Exception as exc:
            if span is not None:
                record_projected_exception(span, exc)
            raise
        finally:
            if span is not None:
                if not completed and streamed.usage is not None:
                    usage = streamed.usage
                    _record_token_usage(
                        span, usage.input_tokens, usage.output_tokens,
                        cache_read_tokens=usage.cache_read_tokens,
                        cache_creation_tokens=usage.cache_creation_tokens,
                        reasoning_tokens=usage.reasoning_tokens,
                    )
                _record_attempts(span, attempts)
                if first_content_ns is not None:
                    span.set_attribute(
                        semconv.LANGFUSE_OBSERVATION_COMPLETION_START_TIME, _completion_start(first_content_ns)
                    )
                span.end()


class TracingSearchProvider(_TracingBase, SearchProvider):
    """Instrument every web-search call of the wrapped provider."""

    def __init__(
        self,
        provider: SearchProvider,
        *,
        policy: ContentCapturePolicy,
        tracer_provider: Any | None = None,
    ) -> None:
        _TracingBase.__init__(
            self, provider, policy=policy, tracer_provider=tracer_provider
        )

    @property
    def search_model(self) -> str:
        return self._provider.search_model

    def is_available(self) -> bool:
        return self._provider.is_available()

    @staticmethod
    def _search_call(
        query: str,
        *,
        search_context_size: str,
        recency_filter: str | None,
        language_filter: list[str] | None,
        domain_filter: list[str] | None,
        search_mode: str | None,
        return_related: bool,
        deadline: float | None,
        answer_form: str | None,
    ) -> _TracedCall:
        # The general hints always go on. The answer form goes on only when
        # it was given: it is handed only to a provider that names it, and a
        # provider written against the signature without it must be called
        # as before.
        return _TracedCall(
            (query,),
            {
                "search_context_size": search_context_size,
                "recency_filter": recency_filter,
                "language_filter": language_filter,
                "domain_filter": domain_filter,
                "search_mode": search_mode,
                "return_related": return_related,
                "deadline": deadline,
                **({"answer_form": answer_form} if answer_form else {}),
            },
        )

    @contextmanager
    def _traced_search(self, call: _TracedCall) -> Iterator[_TracedCall]:
        (query,) = call.args
        search_mode = call.kwargs["search_mode"]
        recency_filter = call.kwargs["recency_filter"]
        domain_filter = call.kwargs["domain_filter"]
        # The query text is user content and can carry PII, so it is
        # attached ONLY under content capture (below), like every other
        # content attribute — never as always-on metadata. Provider,
        # engine, source count and latency keep the span useful without
        # it.
        #
        # A grounded web search IS a model generation on the provider
        # side (the search agent reads pages and writes the answer), and
        # its tokens are billed and booked like any other call. The
        # span is therefore exported as a Langfuse generation with the
        # engine as its model and the provider's usage in the standard
        # keys — otherwise the trace total silently misses the search
        # share (44 % of a Tief run, measured).
        engine = str(self._provider.search_model or "unknown")
        attributes: dict[str, Any] = {
            semconv.LANGFUSE_OBSERVATION_TYPE: (
                semconv.OBSERVATION_TYPE_GENERATION
            ),
            semconv.GEN_AI_PROVIDER_NAME: type(self._provider).__name__,
            semconv.GEN_AI_REQUEST_MODEL: engine,
            semconv.INQTRIX_SEARCH_PROVIDER: type(self._provider).__name__,
            semconv.INQTRIX_SEARCH_ENGINE: self._provider.search_model,
        }
        attributes.update(self._context_attributes())
        if search_mode:
            attributes[semconv.INQTRIX_SEARCH_MODE] = search_mode
        if recency_filter:
            attributes[semconv.INQTRIX_SEARCH_RECENCY] = recency_filter
        # Named only where a brief goes out: the default form and a name
        # that is no form send none.
        if answer_form_brief(call.kwargs.get("answer_form")):
            attributes[semconv.INQTRIX_SEARCH_ANSWER_FORM] = call.kwargs["answer_form"]
        if domain_filter:
            attributes[semconv.INQTRIX_SEARCH_DOMAIN_FILTER_COUNT] = len(
                domain_filter
            )
        with self._span("web_search", attributes) as (span, _):
            yield call
            result = call.result
            if span is not None:
                span.set_attribute(
                    semconv.INQTRIX_SEARCH_SOURCE_COUNT, len(result.sources)
                )
                span.set_attribute(
                    semconv.INQTRIX_SEARCH_ANSWER_LENGTH,
                    len(result.answer or ""),
                )
                _record_token_usage(
                    span, result.prompt_tokens, result.completion_tokens,
                    cache_read_tokens=result.cache_read_tokens,
                    cache_creation_tokens=result.cache_creation_tokens,
                    reasoning_tokens=result.reasoning_tokens,
                )
                if result.model:
                    span.set_attribute(semconv.GEN_AI_RESPONSE_MODEL, result.model)
                if result.tool_call_count is not None:
                    span.set_attribute(semconv.INQTRIX_SEARCH_TOOL_CALL_COUNT, result.tool_call_count)
                if result.notices:
                    # A search that degraded (an empty result after a provider
                    # failure, an unfinished answer) is a WARNING generation,
                    # never a normal one. The notices are the adapter's own
                    # fixed texts, never provider prose.
                    span.set_attribute(
                        semconv.LANGFUSE_OBSERVATION_LEVEL,
                        semconv.OBSERVATION_LEVEL_WARNING,
                    )
                    span.set_attribute(
                        semconv.LANGFUSE_OBSERVATION_STATUS_MESSAGE,
                        " ".join(n.message for n in result.notices if n.message),
                    )
                if self._policy.capture_content:
                    if result.raw is not None:
                        _set_content(span, semconv.INQTRIX_RESPONSE_RAW, result.raw, self._policy)
                    else:
                        span.set_attribute(semconv.INQTRIX_RAW_UNAVAILABLE, True)
                    _set_content(
                        span,
                        semconv.INQTRIX_SEARCH_QUERY,
                        query,
                        self._policy,
                        json_text_key=semconv.LANGFUSE_OBSERVATION_INPUT,
                    )
                    _set_content(
                        span,
                        semconv.INQTRIX_SEARCH_ANSWER,
                        result.answer,
                        self._policy,
                        json_text_key=semconv.LANGFUSE_OBSERVATION_OUTPUT,
                    )
                if self._policy.capture_content and result.sources:
                    # The per-source records ARE the evidence a bad
                    # report has to be explained from — without them the
                    # trace shows a provider answer whose provenance
                    # cannot be reconstructed. Content, so the same
                    # redaction + cap + truncation-event path applies.
                    _set_content(
                        span,
                        semconv.INQTRIX_SEARCH_SOURCES,
                        [
                            {
                                "url": source.url,
                                "title": source.title,
                                "snippet": source.snippet,
                                "date": source.date,
                                "last_updated": source.last_updated,
                                "rank": source.rank,
                                "origin": source.origin,
                                "spans": [
                                    {"start": span.start, "end": span.end}
                                    for span in source.spans
                                ],
                            }
                            for source in result.sources
                        ],
                        self._policy,
                    )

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
        answer_form: str | None = None,
    ) -> "GroundedSearchResult":
        call = self._search_call(
            query, search_context_size=search_context_size,
            recency_filter=recency_filter, language_filter=language_filter,
            domain_filter=domain_filter, search_mode=search_mode,
            return_related=return_related, deadline=deadline,
            answer_form=answer_form,
        )
        with self._traced_search(call):
            call.result = self._invoke("search", call)
        return call.result

    async def asearch(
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
        answer_form: str | None = None,
    ) -> "GroundedSearchResult":
        """Async twin of :meth:`search`, instrumented the same way."""
        call = self._search_call(
            query, search_context_size=search_context_size,
            recency_filter=recency_filter, language_filter=language_filter,
            domain_filter=domain_filter, search_mode=search_mode,
            return_related=return_related, deadline=deadline,
            answer_form=answer_form,
        )
        with self._traced_search(call):
            call.result = await self._ainvoke("search", call)
        return call.result


class TracingEmbeddingProvider(_TracingBase, EmbeddingProvider):
    """Instrument embedding calls (ingestion batches and queries)."""

    def __init__(
        self,
        provider: EmbeddingProvider,
        *,
        policy: ContentCapturePolicy,
        tracer_provider: Any | None = None,
    ) -> None:
        _TracingBase.__init__(
            self, provider, policy=policy, tracer_provider=tracer_provider
        )

    @property
    def selectable_embedding_models(self) -> list[str]:
        return self._provider.selectable_embedding_models

    @property
    def default_model(self) -> str:
        return self._provider.default_model

    def _attributes(self, model: str | None, count: int) -> dict[str, Any]:
        attributes = {
            semconv.GEN_AI_OPERATION_NAME: semconv.OPERATION_EMBEDDINGS,
            semconv.GEN_AI_PROVIDER_NAME: type(self._provider).__name__,
            semconv.GEN_AI_REQUEST_MODEL: model or self.default_model,
            semconv.INQTRIX_EMBED_TEXT_COUNT: count,
        }
        attributes.update(self._context_attributes())
        return attributes

    def embed_documents(
        self, texts: list[str], *, model: str | None = None
    ) -> list[list[float]]:
        if not texts:
            return []
        with self._embedding_call(texts, model):
            return self._provider.embed_documents(texts, model=model)

    def embed_query(
        self, text: str, *, model: str | None = None,
    ) -> list[float]:
        with self._embedding_call([text], model):
            return self._provider.embed_query(text, model=model)

    @contextmanager
    def _embedding_call(self, texts: list[str], model: str | None) -> Iterator[None]:
        with self._span("embeddings", self._attributes(model, len(texts))) as (span, attempts):
            started = time.monotonic()
            try:
                yield
            finally:
                if span is not None:
                    if "input_tokens" in attempts.totals:
                        _record_token_usage(span, attempts.totals["input_tokens"], 0)
                    else:
                        span.set_attribute(semconv.INQTRIX_USAGE_UNAVAILABLE, True)
            if not attempts.value:
                # A successful third-party vector-only provider has no transport report.
                _book(
                    operation=semconv.OPERATION_EMBEDDINGS, model=model or self.default_model, outcome="success",
                    duration_seconds=time.monotonic() - started, input_tokens=sum(estimate_tokens(t) for t in texts),
                    usage_status="unknown", search_tool=None, search_tool_calls=None,
                )


def instrument_llm(
    provider: LLMProvider,
    *,
    provider_name: str,
    policy: ContentCapturePolicy,
    tracer_provider: Any | None = None,
) -> LLMProvider:
    """Wrap one LLM provider (idempotent — never double-wraps).

    Looks along the whole ``_provider`` chain, not at the outermost
    object only: the untrusted-content rule decorator sits outside the
    tracing layer, and a second tracing layer under it would record every
    call twice (two spans, two metric observations, two ledger rows).
    """
    link: Any = provider
    seen: set[int] = set()
    while link is not None and id(link) not in seen:
        if isinstance(link, TracingLLMProvider):
            return provider
        seen.add(id(link))
        link = vars(link).get("_provider") if hasattr(link, "__dict__") else None
    return TracingLLMProvider(
        provider,
        provider_name=provider_name,
        policy=policy,
        tracer_provider=tracer_provider,
    )


def instrument_search(
    provider: SearchProvider,
    *,
    policy: ContentCapturePolicy,
    tracer_provider: Any | None = None,
) -> SearchProvider:
    """Wrap one search provider (idempotent)."""
    if isinstance(provider, TracingSearchProvider):
        return provider
    return TracingSearchProvider(
        provider, policy=policy, tracer_provider=tracer_provider
    )


def instrument_embeddings(
    provider: EmbeddingProvider,
    *,
    policy: ContentCapturePolicy,
    tracer_provider: Any | None = None,
) -> EmbeddingProvider:
    """Wrap one embedding provider (idempotent)."""
    if isinstance(provider, TracingEmbeddingProvider):
        return provider
    return TracingEmbeddingProvider(
        provider, policy=policy, tracer_provider=tracer_provider
    )
