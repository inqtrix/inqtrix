"""OpenTelemetry setup (``INQTRIX_TRACING``) — optional and no-op-safe.

Follows the ``server/metrics.py`` contract for optional subsystems: the
feature is off by default, a missing extra degrades LOUDLY (one
WARNING) but never crashes, and with ``off`` nothing OpenTelemetry is
even imported.

Modes (see ``ObservabilitySettings``):

* ``local`` — a real ``TracerProvider`` with an always-drop sampler:
  spans stay NON-recording but carry valid ids, so JSON log lines gain
  ``trace_id``/``span_id`` while content capture and span-event bridges
  stay on their cheap early-return paths; nothing leaves the process.
* ``file`` — spans spool as OTLP-JSON lines (see
  :mod:`inqtrix.observability.spool`), replayable into Langfuse later.
* ``otlp`` — live ``OTLPSpanExporter`` (http/protobuf). Endpoint and
  headers come from the standard ``OTEL_EXPORTER_OTLP_ENDPOINT`` /
  ``OTEL_EXPORTER_OTLP_HEADERS`` variables; for Langfuse the headers
  MUST include ``Authorization=Basic <base64(pk:sk)>`` and
  ``x-langfuse-ingestion-version=4``.

The provider is installed process-globally exactly once; repeated
``setup_tracing`` calls (tests build many apps) return the existing
provider instead of fighting over the global.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING, Any, Iterator, Mapping

from inqtrix.harness.contracts.errors import AgentCancelled

if TYPE_CHECKING:  # pragma: no cover — typing only
    from opentelemetry.sdk.trace import TracerProvider

    from inqtrix.settings import Settings

log = logging.getLogger(__name__)

try:  # Optional dependency: resolved ONCE at import time so the first
    # run thread never pays the OpenTelemetry import latency.
    from opentelemetry import trace as _otel_trace
except Exception:  # noqa: BLE001 — extra not installed
    _otel_trace = None

_state: dict[str, Any] = {"provider": None, "installed": False}


def build_tracer_provider(
    settings: "Settings", *, service_role: str
) -> "TracerProvider | None":
    """Build (but do not install) the provider for the configured mode.

    Returns ``None`` for mode ``off`` and for a missing extra (with one
    WARNING). Pure factory — tests use it without touching the global.
    """
    mode = settings.observability.tracing
    if mode == "off":
        return None
    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import SpanLimits, TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.sampling import (
            ALWAYS_OFF,
            ParentBased,
            TraceIdRatioBased,
        )
    except ImportError:
        log.warning(
            "INQTRIX_TRACING=%s is set, but the observability extra is not installed "
            "(pip install inqtrix[observability]); tracing remains disabled.",
            mode,
        )
        return None

    from inqtrix.version import __version__

    resource = Resource.create(
        {
            "service.name": f"inqtrix-{service_role}",
            "service.version": __version__,
        }
    )
    if mode == "local":
        # local = correlation ids only. A DROP-sampled span still gets a
        # valid SpanContext (trace_id/span_id for JSON log lines) but is
        # non-recording — every recording-gated code path (content
        # capture, forensic span-event bridge, attribute serialization)
        # collapses to its cheap early return. A recording span without
        # an exporter would pay all of that for data nobody ever sees.
        sampler = ALWAYS_OFF
    else:
        sampler = ParentBased(
            TraceIdRatioBased(settings.observability.trace_sample_rate)
        )
    provider = TracerProvider(
        resource=resource,
        sampler=sampler,
        # The SDK default of 128 events per span silently drops events
        # (the bridge attaches one per runtime event to the enclosing
        # node span). 1024 was NOT enough: a deep research run with 8
        # first-round queries x ~40 sources hit exactly 1024 on the
        # search node and lost the OLDEST 476 — the head of the query
        # lineage. 8192 covers that with headroom, and add_span_event
        # now WARNS whenever the ceiling still evicts anything.
        span_limits=SpanLimits(max_events=8192),
    )
    if mode == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )

        # An unreachable backend stays VISIBLE without any wiring here: the
        # SDK reports export failures and queue-full drops on its
        # `opentelemetry` loggers at WARNING, which propagate to the root
        # handlers that configure_logging installs (foreign arguments are
        # reduced to type names there).
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        from inqtrix.observability.trace_scores import build_score_processor

        try:
            score_processor = build_score_processor(settings)
        except Exception:  # noqa: BLE001 — ordinary tracing remains available
            log.warning("Run-score setup failed; continuing without score export.")
            score_processor = None
        if score_processor is not None:
            provider.add_span_processor(score_processor)
    elif mode == "file":
        from inqtrix.observability.spool import build_spool_exporter

        try:
            exporter = build_spool_exporter(
                settings.observability.trace_spool_dir,
                settings.observability.trace_spool_max_mb,
            )
        except OSError as exc:
            # An unwritable spool directory (read-only mount, missing
            # volume, wrong ownership) must NOT take the API or worker
            # down — telemetry is an add-on. Degrade to correlation-only
            # ids, loudly: the operator sees exactly what is missing.
            log.error(
                "INQTRIX_TRACING=file: spool directory %s is not writable (%s); spans "
                "are not recorded and the service starts with trace-id correlation "
                "only.",
                settings.observability.trace_spool_dir,
                exc,
            )
        else:
            provider.add_span_processor(BatchSpanProcessor(exporter))
    # mode == "local": provider without processor — valid span ids for
    # log correlation, zero persistence, zero network.
    return provider


def setup_tracing(
    settings: "Settings", *, service_role: str
) -> "TracerProvider | None":
    """Install the tracer provider process-globally (idempotent)."""
    if _state["installed"]:
        return _state["provider"]
    provider = build_tracer_provider(settings, service_role=service_role)
    if provider is None:
        return None
    _otel_trace.set_tracer_provider(provider)
    _state["provider"] = provider
    _state["installed"] = True
    log.info(
        "Tracing active: mode=%s service=inqtrix-%s sample_rate=%s",
        settings.observability.tracing,
        service_role,
        settings.observability.trace_sample_rate,
    )
    return provider


def tracing_installed() -> bool:
    """Whether a real tracer provider is installed in this process.

    Lets status surfaces distinguish CONFIGURED (settings say local/
    file/otlp) from EFFECTIVE (the observability extra was present and
    setup actually installed a provider).
    """
    return bool(_state.get("installed"))


def shutdown_tracing() -> None:
    """Flush pending spans (SIGTERM/lifespan) WITHOUT tearing the provider down.

    Uses ``force_flush``, not ``shutdown``: a full shutdown would leave
    the tracer provider dead while the OpenTelemetry global still points
    at it (``set_tracer_provider`` refuses a second install), so a later
    ``create_app`` in the same process — the multi-app test topology —
    would silently drop every span. force_flush drains the
    BatchSpanProcessor's last batch (the real span-loss risk on worker
    exit) and is safe to call repeatedly; the process teardown itself
    reclaims the daemon export thread.
    """
    provider = _state.get("provider")
    if provider is None:
        return
    try:
        provider.force_flush()
    except Exception:  # noqa: BLE001 — flush must never mask the real exit
        log.warning("Tracing flush failed.", exc_info=True)


def record_run_wait(
    run_id: str, reason: str, since: float, until: float, carrier: Mapping[str, Any] | None,
) -> None:
    """Close a parked interval in the original trace, without keeping a span alive across workers."""
    if _otel_trace is None or not carrier:
        return
    from inqtrix.observability import semconv
    from inqtrix.observability.propagation import TELEMETRY_FIELD, extract_context

    try:
        context = extract_context({TELEMETRY_FIELD: carrier})
        if context is None:
            return
        tracer = _otel_trace.get_tracer("inqtrix.worker")
        span = tracer.start_span(
            "inqtrix.run.wait", context=context, start_time=int(since * 1e9),
            attributes={
                semconv.INQTRIX_RUN_ID: run_id,
                semconv.INQTRIX_WAITING_FOR: reason,
                semconv.observation_metadata_key("waiting_for"): reason,
            },
        )
        span.end(end_time=int(max(since, until) * 1e9))
    except Exception:  # noqa: BLE001 — telemetry never changes a committed decision
        log.warning("Could not record a completed run wait.")


@contextmanager
def run_execute_span(
    *,
    run_id: str,
    tenant_id: str,
    attempt: int,
    payload: Mapping[str, Any] | None,
) -> Iterator[Any]:
    """The ``inqtrix.run`` span around one run segment (worker or in-process).

    Parented via the traceparent persisted in the run payload — the 1:1
    job relationship makes parent-child the documented messaging-semconv
    exception (more readable than links). ``execute_run_request``
    enriches this span with the Langfuse trace fields and the outcome.
    An incognito ask, marked in the payload's request body, records no
    content in any span of the segment and says so on this span.
    Degrades to a no-op without the extra; with tracing off the span is
    simply non-recording.
    """
    if _otel_trace is None:
        yield None
        return
    from inqtrix.observability import semconv
    from inqtrix.observability.content import withheld_content
    from inqtrix.observability.propagation import extract_context
    from inqtrix.observability.incognito import incognito_request

    incognito = incognito_request(payload)

    tracer = _otel_trace.get_tracer("inqtrix.worker")
    # The run algorithm catches its own failures (terminate_native_run)
    # so the exception never reaches this block — the failure path marks
    # the span explicitly via mark_current_span_error() in run_service.
    # One that escapes anyway is recorded by its projection.
    with (
        withheld_content() if incognito else nullcontext()
    ), tracer.start_as_current_span(
        "inqtrix.run",
        context=extract_context(payload),
        attributes={
            semconv.INQTRIX_RUN_ID: run_id,
            semconv.INQTRIX_TENANT: tenant_id,
            semconv.INQTRIX_ATTEMPT: attempt,
            # Langfuse maps invoke_agent to the "agent" observation type.
            semconv.GEN_AI_OPERATION_NAME: semconv.OPERATION_INVOKE_AGENT,
            **(
                {
                    semconv.INQTRIX_INCOGNITO: True,
                    semconv.trace_metadata_key("incognito"): True,
                }
                if incognito
                else {}
            ),
        },
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        with projected_exceptions(span):
            yield span


@contextmanager
def operation_span(
    name: str,
    attributes: Mapping[str, Any] | None = None,
    *,
    tracer_provider: Any | None = None,
    record_exceptions: bool = True,
    root: bool = False,
    start_time: int | None = None,
) -> Iterator[Any]:
    """Generic span for a service-start boundary (chat, indexing, ...).

    No-op without the extra; non-recording with tracing off.
    ``tracer_provider`` defaults to the process-global provider and is
    injectable for tests. An exception escaping the span is recorded by its
    projection (:func:`projected_exceptions`); a span whose caller
    classifies exceptions itself passes ``record_exceptions=False`` and
    records nothing here. ``start_time`` (Unix nanoseconds) starts the span
    before the block, where its work began before the block could open.
    A root starts an independent trace while retaining the other context values.
    """
    if _otel_trace is None:
        yield None
        return
    tracer = _otel_trace.get_tracer(
        "inqtrix.runs", tracer_provider=tracer_provider
    )
    context = None
    if root:
        from opentelemetry.trace import INVALID_SPAN, set_span_in_context

        context = set_span_in_context(INVALID_SPAN)
    with tracer.start_as_current_span(
        name,
        context=context,
        attributes=dict(attributes or {}),
        start_time=start_time,
        record_exception=False,
        set_status_on_exception=False,
    ) as span, (
        projected_exceptions(span) if record_exceptions else nullcontext()
    ):
        yield span


@contextmanager
def phase_span(phase_id: str, purpose: str, *, start_time: int | None = None) -> Iterator[Any]:
    """The named span of one block of a workflow phase, ``phase.<phase_id>``, with *purpose* bound.

    Every provider call inside the block that binds no purpose of its own is attributed to
    *purpose*; a call that binds one keeps it. A stop of the run inside is no error
    (:func:`projected_exceptions`). The run's phase reporter opens it for each block of a phase.
    *start_time* (Unix nanoseconds) starts the span where the block's work began before the block could
    open: the kernel's answer turn is known as one only once it ended.
    """
    from inqtrix.observability import semconv
    from inqtrix.observability.context import bind_purpose

    with operation_span(
        f"phase.{phase_id}", {semconv.INQTRIX_PHASE: phase_id}, start_time=start_time
    ) as span, bind_purpose(purpose):
        yield span


@contextmanager
def projected_exceptions(span: Any) -> Iterator[None]:
    """Record an exception escaping the block on *span* by its projection.

    Takes the place of the SDK's own recording, which writes the
    exception's text into the event and the status: the same exceptions
    (``Exception``, not a ``GeneratorExit`` or other ``BaseException``),
    recorded by :func:`record_projected_exception`. A stop of the run the
    step saw itself (:class:`~inqtrix.harness.contracts.errors.AgentCancelled`) is no
    error: the span carries ``inqtrix.outcome`` ``cancelled``, as a provider
    generation the stop cut off does. The exception itself propagates
    unchanged.
    """
    try:
        yield
    except AgentCancelled:
        if span.is_recording():
            from inqtrix.observability import semconv

            span.set_attribute(semconv.INQTRIX_OUTCOME, semconv.OUTCOME_CANCELLED)
        raise
    except Exception as exc:
        if span.is_recording():
            record_projected_exception(span, exc)
        raise


def record_projected_exception(span: Any, exc: BaseException) -> None:
    """Record an escaping exception the way the logs record it.

    Same event (type, message, stack trace) and ERROR status as the SDK's
    default recording, but the message, the stack trace and the status text
    are the logs' projection of the exception
    (:func:`inqtrix.logging_config.project_exception`): type and stable
    code, frame locations, no exception prose and no source lines. Prose can
    carry a request path (and with it a guest-link token), the parameters of
    a failed statement (document text, e-mail addresses), a provider's answer
    or a tool's arguments; a trace keeps none of it, as no log line does.
    Every span this package opens records an exception this way.
    """
    from inqtrix.logging_config import project_exception
    from inqtrix.observability import semconv

    try:
        from opentelemetry.trace import Status, StatusCode

        descriptor, stacktrace = project_exception(exc)
        span.record_exception(
            exc,
            attributes={
                semconv.EXCEPTION_MESSAGE: descriptor,
                semconv.EXCEPTION_STACKTRACE: stacktrace,
            },
        )
        span.set_status(Status(StatusCode.ERROR, descriptor))
    except Exception:  # noqa: BLE001 — telemetry never masks the real error
        log.warning(
            "An exception could not be recorded on its span.",
            exc_info=True,
        )


def enrich_current_span(attributes: Mapping[str, Any]) -> None:
    """Set attributes on the active span (no-op-safe).

    The run root span is opened by the EXECUTION boundary (worker
    ``_execute`` / in-process ``_run_worker``); the shared
    ``execute_run_request`` body enriches it here with the Langfuse
    trace fields and the outcome — one enrichment path for both.
    """
    if _otel_trace is None:
        return
    span = _otel_trace.get_current_span()
    if not span.is_recording():
        return
    for key, value in attributes.items():
        if value is None or value == "":
            continue
        span.set_attribute(key, value)


def record_current_span_content(values: Mapping[str, Any]) -> None:
    """Write content values to the active span under the content policy (no-op-safe).

    Nothing is written where the policy captures no content, in the scope of an
    incognito run included, and nothing for an empty value.
    """
    if _otel_trace is None:
        return
    span = _otel_trace.get_current_span()
    if not span.is_recording():
        return
    from inqtrix.observability.content import active_content_policy, record_content

    policy = active_content_policy()
    if not policy.capture_content:
        return
    for key, value in values.items():
        if value:
            record_content(span, key, value, policy)


def span_is_recording() -> bool:
    """Whether a recording span is active (cheap gate for bridges)."""
    if _otel_trace is None:
        return False
    return _otel_trace.get_current_span().is_recording()


_NESTED_ATTR_MAX_BYTES = 262_144
"""Byte BACKSTOP for a flattened nested span-event value.

Sized so it does not fire in normal operation: a cap that trims real
lineage would defeat the point of recording it. The original 2048 cut
id lists mid-token (300 ids survived as ~93 entries of invalid JSON);
256 KiB holds the largest observed evidence/citation payloads whole.
It exists only to stop a pathological value from breaking the export —
and when it does fire, an inqtrix.truncation event plus a WARNING name
the field and both sizes."""

_event_truncation_warned = False
_event_ceiling_warned = False


def _clip_nested(value: Any) -> tuple[str, int]:
    """Serialize a nested value, returning (text, original_byte_size)."""
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(value)
    raw = text.encode("utf-8")
    if len(raw) <= _NESTED_ATTR_MAX_BYTES:
        return text, len(raw)
    clipped = raw[:_NESTED_ATTR_MAX_BYTES].decode("utf-8", "ignore")
    return clipped, len(raw)


def add_span_event(name: str, payload: Mapping[str, Any]) -> None:
    """Attach one event to the active span (no-op-safe).

    Span-event attributes must stay flat: scalars pass through, nested
    containers become compact JSON strings. Every cap is REPORTED —
    both the per-value byte cap (a truncation event names the field and
    both sizes) and the per-span event ceiling, whose OTel BoundedList
    evicts the OLDEST events, i.e. the head of a run's lineage.
    """
    global _event_truncation_warned, _event_ceiling_warned
    if not span_is_recording():
        return
    attributes: dict[str, Any] = {}
    truncated: list[tuple[str, int, int]] = []
    for key, value in payload.items():
        if value is None:
            continue
        if isinstance(value, (str, int, float, bool)):
            attributes[str(key)] = value
            continue
        text, original = _clip_nested(value)
        attributes[str(key)] = text
        if original > _NESTED_ATTR_MAX_BYTES:
            truncated.append((str(key), original, len(text.encode("utf-8"))))
    span = _otel_trace.get_current_span()
    span.add_event(name, attributes)
    for field, original_size, capped_size in truncated:
        # The documented invariant: a capped value is findable, never
        # silently thin (same contract as the content-capture path).
        from inqtrix.observability import semconv

        span.add_event(
            semconv.TRUNCATION_EVENT,
            {
                semconv.TRUNCATION_LIMIT_NAME: f"{name}.{field}",
                semconv.TRUNCATION_ORIGINAL_SIZE: original_size,
                semconv.TRUNCATION_CAPPED_SIZE: capped_size,
            },
        )
        if not _event_truncation_warned:
            _event_truncation_warned = True
            log.warning(
                "Span event field %s.%s contained %d bytes and was capped at %d; the "
                "trace view is incomplete (INQTRIX_TRACE_MAX_ATTR_BYTES applies only to"
                " content attributes; this is the event limit).",
                name,
                field,
                original_size,
                capped_size,
            )
    dropped = getattr(span, "dropped_events", 0) or 0
    if dropped and not _event_ceiling_warned:
        _event_ceiling_warned = True
        log.warning(
            "Span event limit reached: %d events were discarded. OpenTelemetry removes "
            "the oldest events first, losing the beginning of the run lineage. Deep "
            "runs require a higher SpanLimits(max_events).",
            dropped,
        )


def mark_current_span_error(reason: str) -> None:
    """Set the active span's status to ERROR (no-op-safe).

    A failed or cancelled run segment must not look like a clean run in
    the waterfall; the algorithm swallows its own exception, so the
    outcome path marks the span here.
    """
    if _otel_trace is None:
        return
    span = _otel_trace.get_current_span()
    if not span.is_recording():
        return
    try:
        from opentelemetry.trace import Status, StatusCode

        span.set_status(Status(StatusCode.ERROR, reason))
    except Exception:  # noqa: BLE001 — telemetry must never raise
        # Fail-safe, never fail-SILENT: an unmarkable span means failed
        # runs would render as clean traces.
        log.warning(
            "Could not set span error status (%s).",
            reason,
            exc_info=True,
        )


def current_trace_id_hex() -> str | None:
    """Hex trace id of the active span context, or ``None``."""
    if _otel_trace is None:
        return None
    span_context = _otel_trace.get_current_span().get_span_context()
    if not span_context.is_valid:
        return None
    return format(span_context.trace_id, "032x")


def capture_trace_context() -> Any:
    """The caller's trace context, to re-enter in an executor thread.

    ``loop.run_in_executor`` copies no contextvars, so work handed to a pool
    thread would otherwise open a trace of its own: the access log's
    ``trace_id`` then names a request span without the model calls under
    it. Called in the async task (where the request span is current), it
    returns the context :func:`attached_trace_context` re-enters inside the
    thread. ``None`` without the extra.
    """
    if _otel_trace is None:
        return None
    from opentelemetry import context as otel_context

    return otel_context.get_current()


@contextmanager
def attached_trace_context(captured: Any) -> Iterator[None]:
    """Make a :func:`capture_trace_context` result current for one call.

    Detached again on exit: the pool reuses its threads, and a context left
    attached would put the next unrelated task into a finished request's
    trace. A ``None`` capture (no extra) attaches nothing.
    """
    if captured is None:
        yield
        return
    from opentelemetry import context as otel_context

    token = otel_context.attach(captured)
    try:
        yield
    finally:
        otel_context.detach(token)


def traced_thread_call(
    name: str,
    attributes: Mapping[str, Any] | None,
    fn: Any,
    enrich: Any | None = None,
    *,
    tracer_provider: Any | None = None,
    feature: str | None = None,
    usage_subject: tuple[Any, Any, Any] | None = None,
    withhold_content: bool = False,
) -> Any:
    """Wrap an executor callable in a span OPENED INSIDE the thread.

    ``loop.run_in_executor`` does not copy contextvars, so a span opened
    in the async caller would never reach the worker thread; opening it
    inside the callable makes every provider span of the execution nest
    under it. The caller's trace context is carried across the hop, so
    the span is a child of the request span and the request's trace
    holds the whole call. ``enrich(span, result)`` runs before the span closes
    (usage/outcome attributes); enrichment failures never mask the
    result. ``usage_subject`` is the raw ledger booking identity
    ``(tenant_id, user_id, workspace_id)`` — bound inside the thread for
    the same contextvar reason as the feature label.
    ``withhold_content`` keeps the content of the whole call out of its
    spans (an incognito request, see
    :func:`inqtrix.observability.content.withheld_content`).
    """

    # Snapshot the caller's correlation context HERE: this runs in the
    # async task where the request middleware bound it; the pool thread
    # would otherwise start blank.
    from inqtrix.observability.content import withheld_content
    from inqtrix.observability.context import current_log_context

    log_context = {
        key: value
        for key, value in current_log_context().items()
        if value
    }
    trace_context = capture_trace_context()

    def runner() -> Any:
        # Executor threads copy no contextvars, so the metrics feature
        # label must be bound INSIDE the thread — and cleared, because
        # the default executor reuses its threads.
        feature_token = None
        if feature:
            from inqtrix.observability.context import bind_feature

            feature_token = bind_feature(feature)
        if usage_subject is not None:
            from inqtrix.observability.context import bind_usage_subject

            bind_usage_subject(*usage_subject)
        # The correlation context (request_id/user/tenant/workspace) was
        # bound in the ASYNC task by the request middleware; the pool
        # thread inherits none of it. Without this re-bind every log
        # line and forensic event of the executed algorithm loses its
        # request_id — the very envelope package B exists for.
        from inqtrix.observability.context import (
            bind_log_context,
            reset_log_context,
        )

        log_tokens = bind_log_context(**(log_context or {}))
        try:
            with attached_trace_context(trace_context), (
                withheld_content() if withhold_content else nullcontext()
            ), operation_span(
                name, attributes, tracer_provider=tracer_provider
            ) as span:
                result = fn()
                if span is not None and enrich is not None:
                    try:
                        enrich(span, result)
                    except Exception:  # noqa: BLE001 — telemetry stays non-fatal
                        # WARNING, not debug: a failing enricher silently
                        # strips usage/outcome from every span of this
                        # kind.
                        log.warning(
                            "Span enrichment failed for %s.",
                            name,
                            exc_info=True,
                        )
                return result
        finally:
            if feature_token is not None:
                from inqtrix.observability.context import reset_feature

                reset_feature(feature_token)
            if usage_subject is not None:
                from inqtrix.observability.context import (
                    clear_usage_subject,
                )

                clear_usage_subject()
            reset_log_context(log_tokens)

    return runner


def _chat_turn_status(result: Any) -> str:
    """How a chat turn that returned ended, in the words of the run lines.

    A turn can report a provider failure in its result or return a client cancellation.
    """
    failure_code = getattr(result, "failure_code", "")
    if failure_code:
        return f"status=failed, failure_code={failure_code}"
    if getattr(result, "cancelled", False):
        return "status=cancelled"
    return "status=completed"


def chat_thread_call(
    fn: Any,
    *,
    mode: str,
    principal: Any,
    streamed: bool = False,
    incognito: bool = False,
    tracer_provider: Any | None = None,
) -> Any:
    """The ONE chat root-span wrapper for both chat mouths.

    Native (`chat_service`) and OpenAI-compatible streaming
    (`server/streaming.py`) produce the identical span: same name, same
    attribute set, same usage enrichment, same feature label and ledger
    subject — they differ only in ``inqtrix.streamed``. Keeping that in
    one place is what stops the two paths from drifting apart (they
    already had two hand-maintained copies of it). An incognito turn
    records no content in any of its spans and says so on this span.
    """
    from inqtrix.auth.log_redaction import stable_pseudonym
    from inqtrix.observability import semconv

    user_id = getattr(principal, "user_id", None)
    attributes: dict[str, Any] = {
        semconv.GEN_AI_OPERATION_NAME: semconv.OPERATION_INVOKE_AGENT,
        semconv.LANGFUSE_TRACE_NAME: f"chat:{mode}",
        semconv.INQTRIX_MODE: mode,
        semconv.trace_metadata_key("mode"): mode,
    }
    if streamed:
        attributes[semconv.INQTRIX_STREAMED] = True
    if incognito:
        attributes[semconv.INQTRIX_INCOGNITO] = True
        attributes[semconv.trace_metadata_key("incognito")] = True
    if user_id is not None:
        attributes[semconv.LANGFUSE_USER_ID] = stable_pseudonym(
            "usr", user_id
        )

    def _enrich(span: Any, agent_result: Any) -> None:
        # Langfuse drops usage on invoke_agent spans; the chat total is
        # exported as filterable trace metadata instead (see semconv).
        usage = (agent_result.raw or {}).get("usage", {}) or {}
        span.set_attribute(
            semconv.trace_metadata_key("usage_prompt_tokens"),
            int(usage.get("prompt_tokens", 0) or 0),
        )
        span.set_attribute(
            semconv.trace_metadata_key("usage_completion_tokens"),
            int(usage.get("completion_tokens", 0) or 0),
        )

    def _logged_turn() -> Any:
        # One start and one end line per chat turn, around ``fn`` itself:
        # the closure runs in the executor thread, where the turn happens.
        from inqtrix.execution_failures import classify_execution_failure

        log.info("Chat started (mode=%s).", mode)
        started = time.monotonic()
        ended = "status=failed"
        try:
            result = fn()
            ended = _chat_turn_status(result)
            return result
        except BaseException as exc:
            code = classify_execution_failure(exc)
            ended = (
                "status=cancelled"
                if code == "client_requested_cancel"
                else f"status=failed, failure_code={code}, error_type={type(exc).__name__}"
            )
            raise
        finally:
            log.info(
                "Chat ended (%s, mode=%s, seconds=%.1f).", ended, mode, time.monotonic() - started
            )

    return traced_thread_call(
        "inqtrix.chat",
        attributes,
        _logged_turn,
        enrich=_enrich,
        tracer_provider=tracer_provider,
        feature="chat",
        withhold_content=incognito,
        usage_subject=(
            (getattr(principal, "tenant_id", None), user_id, None)
            if user_id is not None
            else None
        ),
    )


def operation_root_span(name: str, **attributes: Any):
    """Decorator: open the operation span around a SYNC core.

    For entry points that ARE the service start but run as a plain
    function (the editor assist cores). Without it their provider spans
    become orphan roots — the same gap the chat wrapper closes for the
    executor-thread path. The span is a child of the request span when
    one is current (the executor hop carries it, see
    :func:`capture_trace_context`); its explicit ``langfuse.trace.name``
    keeps the operation's name on the trace either way.
    """

    def decorate(fn):
        from functools import wraps

        @wraps(fn)
        def wrapper(*args, **kwargs):
            from inqtrix.observability import semconv

            span_attributes = {
                semconv.GEN_AI_OPERATION_NAME: semconv.OPERATION_INVOKE_AGENT,
                semconv.LANGFUSE_TRACE_NAME: name,
                **attributes,
            }
            with operation_span(name, span_attributes):
                return fn(*args, **kwargs)

        return wrapper

    return decorate
