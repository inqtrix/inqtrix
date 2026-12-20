"""The trace observation of the tool calls a kernel segment executes: the product's half of the tool span.

The runtime's tool node opens one observation per executed call through the segment context
(:class:`~inqtrix.harness.contracts.segments.ToolSpanRecorder`) and says how the call ended. This
module writes the span: an ``execute_tool <name>`` span (Langfuse type tool) carrying the call id,
so its timeline row finds it, the phase its tool serves, the captured input and output under the
content policy, and the outcome.

The span never changes the call, and a telemetry failure warns once per process instead of
failing the tool. Arguments and result text reach the span only through the content policy,
read only behind a recording span. The SDK's exception recording is off; an unexpected exception
is recorded projected (type, stable code, frame locations), never with its text.

Outcomes: ``completed``; ``failed`` at WARNING for a visible failure (a
:data:`~inqtrix.harness.contracts.errors.SOURCE_TOOL_FAILURE_PREFIXES` text or an error-status
ToolMessage); ``parked`` for an interrupt (the resumed execution is a second span with the same
call id); ``cancelled``; ``budget_exceeded`` at WARNING; ``error`` with ERROR status for any other
exception.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from inqtrix.observability import content, semconv
from inqtrix.observability.otel import operation_span, record_projected_exception

log = logging.getLogger(__name__)


_tool_span_warned: set[str] = set()
"""Tool-span WARNINGs already logged in this process (each once)."""


def _tool_span_first_warning(key: str) -> bool:
    """``True`` the first time the tool-span WARNING *key* is due."""
    if key in _tool_span_warned:
        return False
    _tool_span_warned.add(key)
    return True


def _tool_span_safely(work: Any, *args: Any) -> Any:
    """Run span telemetry; a failure warns once and never reaches the call."""
    try:
        return work(*args)
    except Exception:  # noqa: BLE001 — telemetry never breaks a tool call
        if _tool_span_first_warning("telemetry"):
            log.warning(
                "Tool span telemetry failed; the tool call proceeds but its trace "
                "observation may be incomplete.",
                exc_info=True,
            )
        return None


def _tool_span_bubble_up_warning(exception_name: str) -> None:
    if _tool_span_first_warning("bubble_up"):
        log.warning(
            "Tool span recorded no outcome: the tool call raised %s, which is "
            "neither an interrupt nor a failure, and it passes unchanged.",
            exception_name,
        )


def _tool_span_capture_policy() -> Any:
    """The content policy when it captures content, else ``None``."""
    policy = content.active_content_policy()
    return policy if policy.capture_content else None


def _tool_span_outcome(span: Any, outcome: str, status_message: str | None = None) -> None:
    span.set_attribute(semconv.INQTRIX_OUTCOME, outcome)
    if status_message is not None:
        span.set_attribute(
            semconv.LANGFUSE_OBSERVATION_LEVEL, semconv.OBSERVATION_LEVEL_WARNING
        )
        span.set_attribute(semconv.LANGFUSE_OBSERVATION_STATUS_MESSAGE, status_message)


def _tool_span_error(span: Any, exc: BaseException) -> None:
    span.set_attribute(semconv.INQTRIX_OUTCOME, semconv.OUTCOME_ERROR)
    span.set_attribute(semconv.ERROR_TYPE, type(exc).__name__)
    record_projected_exception(span, exc)


def _tool_span_unreadable(span: Any) -> None:
    span.set_attribute(semconv.INQTRIX_TOOL_RESULT_UNREADABLE, True)
    if _tool_span_first_warning("result_unreadable"):
        log.warning(
            "Tool span could not read a ToolMessage for its call in the tool "
            "result; the trace observation records no outcome (%s).",
            semconv.INQTRIX_TOOL_RESULT_UNREADABLE,
        )


class _KernelToolSpan:
    """One recording span of an executed call, with the content policy it captures under (``None``: none)."""

    def __init__(self, span: Any, policy: Any) -> None:
        self._span = span
        self._policy = policy

    def _output(self, output: Any) -> None:
        if self._policy is not None:
            _tool_span_safely(
                content.record_content,
                self._span,
                semconv.LANGFUSE_OBSERVATION_OUTPUT,
                output,
                self._policy,
            )

    def completed(self, output: Any) -> None:
        _tool_span_safely(_tool_span_outcome, self._span, semconv.OUTCOME_COMPLETED)
        self._output(output)

    def failed(self, reason: str | None, output: Any) -> None:
        _tool_span_safely(
            _tool_span_outcome,
            self._span,
            semconv.OUTCOME_FAILED,
            reason if reason is not None else semconv.STATUS_MESSAGE_ERROR_STATUS,
        )
        self._output(output)

    def parked(self) -> None:
        _tool_span_safely(_tool_span_outcome, self._span, semconv.OUTCOME_PARKED)

    def cancelled(self) -> None:
        _tool_span_safely(_tool_span_outcome, self._span, semconv.OUTCOME_CANCELLED)

    def budget_exceeded(self) -> None:
        _tool_span_safely(
            _tool_span_outcome,
            self._span,
            semconv.OUTCOME_BUDGET_EXCEEDED,
            semconv.STATUS_MESSAGE_BUDGET_EXHAUSTED,
        )

    def error(self, exc: BaseException) -> None:
        _tool_span_safely(_tool_span_error, self._span, exc)

    def unreadable(self) -> None:
        _tool_span_safely(_tool_span_unreadable, self._span)

    def passed(self, exception_name: str) -> None:
        _tool_span_safely(_tool_span_bubble_up_warning, exception_name)


class KernelToolSpans:
    """The kernel's tool span recorder: one ``execute_tool`` span per executed call.

    *phases* names the phase each tool's calls serve, by tool name, as the tool's operation hints it
    (``Presentation.phase_hint``). The span of such a call carries it in ``inqtrix.phase``, as the span of
    a phase block does: a phase the calls open has no span of its own.
    """

    def __init__(self, phases: Mapping[str, str] | None = None) -> None:
        self._phases = dict(phases or {})

    @contextmanager
    def tool_call(self, call: Mapping[str, Any], *, registered: bool) -> Iterator[_KernelToolSpan | None]:
        # A name the model invented is model output: it stays out of the
        # span name and attributes, and reaches the trace only as captured
        # input.
        name = str(call.get("name") or "") if registered else semconv.UNKNOWN_TOOL_NAME
        call_id = call.get("id")
        attributes: dict[str, Any] = {
            semconv.GEN_AI_OPERATION_NAME: semconv.OPERATION_EXECUTE_TOOL,
            semconv.GEN_AI_TOOL_NAME: name,
            semconv.GEN_AI_TOOL_TYPE: semconv.TOOL_TYPE_FUNCTION,
        }
        if call_id:
            attributes[semconv.GEN_AI_TOOL_CALL_ID] = str(call_id)
        phase = self._phases.get(name)
        if phase is not None:
            attributes[semconv.INQTRIX_PHASE] = phase
        with operation_span(
            semconv.execute_tool_span_name(name),
            attributes,
            record_exceptions=False,
        ) as span:
            if span is None or not span.is_recording():
                yield None
                return
            policy = _tool_span_safely(_tool_span_capture_policy)
            if policy is not None:
                _tool_span_safely(
                    content.record_content,
                    span,
                    semconv.LANGFUSE_OBSERVATION_INPUT,
                    call.get("args")
                    if registered
                    else {"name": call.get("name"), "args": call.get("args")},
                    policy,
                )
            yield _KernelToolSpan(span, policy)
