"""One call path: the operation is found and checked, runs once, and returns only what it declares.

``dispatch`` refuses an unknown operation and an invalid input before the handler, never
runs a repeated attempt of a call that may already have taken effect, starts nothing in a
stopped run, checks the run's authority right before and right after the handler, and checks
a copy of the output. A write whose output fails the check after its effect reports an unknown
outcome instead of an ordinary error, so the model does not repeat it. Any other exception of
the handler passes through untouched.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import logging
from types import SimpleNamespace

import pytest

from inqtrix.harness import KeyedLocks, dispatch, invocation_for
from inqtrix.harness.contracts.budget import BudgetPurpose, bind_budget_purpose, current_budget_purpose
from inqtrix.harness.contracts.errors import (
    AuthorizationRevoked,
    ErrorCode,
    OperationError,
    domain_error_code,
    restriction_text,
)
from inqtrix.harness.contracts.ports import RunAttemptFenced
from inqtrix.harness.contracts.events import TOOL_ATTEMPT_EVENT, EmittedEvent, EventOutcome
from inqtrix.harness.contracts.operations import Effect, InvocationStatus, OperationResult
from inqtrix.harness.contracts.telemetry import (
    INQTRIX_TOOL_CAPABILITY,
    INQTRIX_TOOL_FAILURE_CODE,
    INQTRIX_TOOL_SPEC_VERSION,
)
from tests.harness.dispatch_probe import (
    ProbeEvents,
    ProbeIn,
    ProbeOut,
    answering,
    catalog,
    completed,
    invocation,
    segment,
    spec,
)
from tests.harness.progress_probe import probe_publisher

UNKNOWN_OUTCOME = (
    "Tool error (outcome_unknown): This call may already have taken effect; check before repeating it. "
    "Mention this restriction in the answer."
)
# The facade exports the function under the module's name, so the module comes from importlib.
dispatch_module = importlib.import_module("inqtrix.harness.dispatch")


async def _refused(registry, operation_id, args, **options) -> OperationError:
    with pytest.raises(OperationError) as caught:
        await dispatch(registry, operation_id, args, invocation(operation_id, **options), segment())
    return caught.value


@pytest.mark.asyncio
async def test_an_unknown_operation_is_unavailable_in_the_words_of_today():
    error = await _refused(catalog(spec("probe.read", answering())), "probe.missing", {"text": "x"})

    assert error.code is ErrorCode.RESOURCE_UNAVAILABLE
    assert error.model_text() == "Tool unavailable: probe.missing is not set up on this server. Name the gap in the answer."


@pytest.mark.asyncio
async def test_an_invalid_input_never_reaches_the_handler():
    calls = []
    error = await _refused(catalog(spec("probe.read", answering(calls=calls))), "probe.read", {})

    assert error.code is ErrorCode.INVALID_INPUT
    assert error.model_text() == (
        "Tool error (invalid_input): Invalid input for probe.read: text (missing). Mention this restriction in the answer."
    )
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"), [("operation_id", "probe.other"), ("spec_version", 2), ("run_id", "run_other")]
)
async def test_a_call_named_for_another_operation_version_or_run_never_reaches_the_handler(field, value):
    """The attempt counter is keyed by the call's name: a foreign name would count under another key."""
    calls = []
    registry = catalog(spec("probe.read", answering(calls=calls)), spec("probe.other", answering()))
    named = dataclasses.replace(invocation("probe.read"), **{field: value})

    with pytest.raises(OperationError) as refused:
        await dispatch(registry, "probe.read", {"text": "x"}, named, segment())

    assert refused.value.code is ErrorCode.INVALID_INPUT
    assert refused.value.message == "The call of probe.read is named for another operation, version or run."
    assert calls == []


@pytest.mark.asyncio
async def test_a_repeated_attempt_of_a_write_does_not_run_again():
    writes, reads = [], []
    registry = catalog(
        spec("probe.write", answering(calls=writes), effect=Effect.WRITE, idempotent=False),
        spec("probe.read", answering(calls=reads)),
    )

    error = await _refused(registry, "probe.write", {"text": "x"}, attempt=2)
    result = await dispatch(registry, "probe.read", {"text": "x"}, invocation("probe.read", attempt=2), segment())

    assert error.code is ErrorCode.OUTCOME_UNKNOWN
    assert error.model_text() == UNKNOWN_OUTCOME
    assert writes == []
    assert result.output == ProbeOut(text="x") and len(reads) == 1


@pytest.mark.asyncio
async def test_a_stopped_run_starts_no_new_call():
    calls = []
    registry = catalog(spec("probe.read", answering(calls=calls)))

    with pytest.raises(OperationError) as caught:
        await dispatch(registry, "probe.read", {"text": "x"}, invocation("probe.read"), segment(stopped=True))

    assert caught.value.code is ErrorCode.CANCELLED
    assert calls == []


@pytest.mark.asyncio
async def test_the_run_is_checked_right_before_and_right_after_the_handler():
    order = []

    async def authority():
        order.append("authority")

    async def handler(payload, call):
        order.append("handler")
        return completed(ProbeOut(text=payload.text))

    await dispatch(catalog(spec("probe.read", handler)), "probe.read", {"text": "x"}, invocation("probe.read"), segment(authority=authority))

    assert order == ["authority", "handler", "authority"]


@pytest.mark.asyncio
async def test_a_revocation_during_the_call_ends_it_as_no_tool_text():
    checks = []

    async def authority():
        checks.append(1)
        if len(checks) == 2:
            raise AuthorizationRevoked("The run's owner lost access.")

    with pytest.raises(AuthorizationRevoked):
        await dispatch(
            catalog(spec("probe.read", answering())), "probe.read", {"text": "x"}, invocation("probe.read"), segment(authority=authority)
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "ends_as"), [("cancel_requested", OperationError), ("running", RunAttemptFenced)])
async def test_a_write_the_store_refused_for_a_stop_ends_as_a_stopped_call(status, ends_as):
    """The stop can reach the store before the process: read as any other failure, the run would end failed, not stopped."""

    async def handler(payload, call):
        raise RunAttemptFenced(expected_attempt=1, current_attempt=1, status=status)

    with pytest.raises(ends_as) as caught:
        await dispatch(catalog(spec("probe.read", handler)), "probe.read", {"text": "x"}, invocation("probe.read"), segment())

    assert getattr(caught.value, "code", None) is (ErrorCode.CANCELLED if ends_as is OperationError else None)


@pytest.mark.asyncio
async def test_a_handlers_own_exception_passes_through_untouched():
    failure = RuntimeError("The store went away.")

    async def handler(payload, call):
        raise failure

    with pytest.raises(RuntimeError) as caught:
        await dispatch(catalog(spec("probe.read", handler)), "probe.read", {"text": "x"}, invocation("probe.read"), segment())

    assert caught.value is failure


@pytest.mark.asyncio
async def test_a_read_with_a_foreign_output_is_an_invalid_result():
    error = await _refused(catalog(spec("probe.read", answering(lambda payload: ProbeIn(text="x")))), "probe.read", {"text": "x"})

    assert error.code is ErrorCode.INVALID_RESULT


@pytest.mark.asyncio
async def test_a_write_with_a_foreign_output_reports_an_unknown_outcome(caplog):
    registry = catalog(spec("probe.write", answering(lambda payload: ProbeIn(text="x")), effect=Effect.WRITE, idempotent=False))

    with caplog.at_level(logging.ERROR, logger="inqtrix.harness.dispatch"):
        error = await _refused(registry, "probe.write", {"text": "x"})

    assert error.code is ErrorCode.OUTCOME_UNKNOWN
    assert error.model_text() == UNKNOWN_OUTCOME
    assert any("detail_code=invalid_result" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_the_check_reads_a_copy_and_the_caller_gets_the_handlers_instance():
    built = ProbeOut(text="x")
    built._receipt = "receipt"

    result = await dispatch(
        catalog(spec("probe.read", answering(lambda payload: built))), "probe.read", {"text": "x"}, invocation("probe.read"), segment()
    )

    assert result.output is built
    assert result.output._receipt == "receipt"


@pytest.mark.asyncio
async def test_an_output_with_a_wrong_field_value_fails_the_strict_check():
    error = await _refused(
        catalog(spec("probe.read", answering(lambda payload: ProbeOut.model_construct(text=3)))), "probe.read", {"text": "x"}
    )

    assert error.code is ErrorCode.INVALID_RESULT


@pytest.mark.asyncio
async def test_a_failure_returned_instead_of_raised_is_an_invalid_result():
    async def handler(payload, call):
        return OperationResult(status=InvocationStatus.FAILED, output=ProbeOut(), model_text="Tool error (x): y")

    error = await _refused(catalog(spec("probe.read", handler)), "probe.read", {"text": "x"})

    assert error.code is ErrorCode.INVALID_RESULT


@pytest.mark.asyncio
async def test_each_call_reports_progress_under_its_own_invocation():
    publisher, _clock, sent = probe_publisher()

    async def handler(payload, call):
        call.progress.update(done=len(payload.text))
        return completed(ProbeOut(text=payload.text))

    registry = catalog(spec("probe.read", handler))
    ctx = segment()

    await asyncio.gather(
        dispatch(registry, "probe.read", {"text": "a"}, invocation("probe.read", call_id="call_a"), ctx, progress=publisher.invocation),
        dispatch(registry, "probe.read", {"text": "bb"}, invocation("probe.read", call_id="call_b"), ctx, progress=publisher.invocation),
    )
    await publisher.pump()

    assert sorted((frame.scope_id, frame.operation_id, frame.done) for frame in sent.frames) == [
        ("call_a", "probe.read", 1),
        ("call_b", "probe.read", 2),
    ]


class _Span:
    def __init__(self) -> None:
        self.attributes: dict[str, object] = {}

    def is_recording(self) -> bool:
        return True

    def set_attribute(self, key: str, value: object) -> None:
        self.attributes[key] = value


@pytest.mark.asyncio
async def test_the_call_marks_its_span(monkeypatch):
    span = _Span()
    monkeypatch.setattr(dispatch_module, "_trace", SimpleNamespace(get_current_span=lambda: span))
    registry = catalog(spec("probe.read", answering()))

    await dispatch(registry, "probe.read", {"text": "x"}, invocation("probe.read"), segment())
    assert span.attributes == {INQTRIX_TOOL_CAPABILITY: "probe.read", INQTRIX_TOOL_SPEC_VERSION: 1}

    failed = _Span()
    monkeypatch.setattr(dispatch_module, "_trace", SimpleNamespace(get_current_span=lambda: failed))
    with pytest.raises(OperationError):
        await dispatch(registry, "probe.read", {}, invocation("probe.read"), segment())
    assert failed.attributes[INQTRIX_TOOL_FAILURE_CODE] == "invalid_input"


@pytest.mark.parametrize(
    ("detail_code", "category"),
    [
        ("editor.document_not_found", ErrorCode.RESOURCE_UNAVAILABLE),
        ("knowledge.document_not_found", ErrorCode.RESOURCE_UNAVAILABLE),
        ("knowledge.collection_not_found", ErrorCode.RESOURCE_UNAVAILABLE),
        ("context.not_found", ErrorCode.RESOURCE_UNAVAILABLE),
        ("knowledge.store_unavailable", ErrorCode.RESOURCE_UNAVAILABLE),
        ("context.material_unavailable", ErrorCode.RESOURCE_UNAVAILABLE),
        ("context.scan_stalled", ErrorCode.RESOURCE_UNAVAILABLE),
        ("context.version_changed", ErrorCode.REVISION_CONFLICT),
        ("editor.patch_revision_conflict", ErrorCode.REVISION_CONFLICT),
        ("context.cursor_changed", ErrorCode.REVISION_CONFLICT),
        ("editor.patch_already_decided", ErrorCode.REVISION_CONFLICT),
        ("invalid_input", ErrorCode.INVALID_INPUT),
        ("context.invalid_read", ErrorCode.INVALID_INPUT),
        ("editor.search_query_invalid", ErrorCode.INVALID_INPUT),
        ("editor.patch_invalid", ErrorCode.INVALID_INPUT),
        ("editor.wrong_target", ErrorCode.INVALID_INPUT),
        ("editor.read_required", ErrorCode.INVALID_INPUT),
        ("context.protected_content", ErrorCode.POLICY_DENIED),
        ("editor.collaboration_document", ErrorCode.POLICY_DENIED),
    ],
)
def test_a_domain_code_falls_into_its_category(detail_code, category):
    assert domain_error_code(detail_code) is category


@pytest.mark.asyncio
async def test_a_handlers_domain_error_reaches_the_model_word_for_word():
    async def handler(payload, call):
        raise OperationError.domain("editor.wrong_target", "This run works on another document.")

    error = await _refused(catalog(spec("probe.read", handler)), "probe.read", {"text": "x"})

    assert (error.code, error.detail_code) == (ErrorCode.INVALID_INPUT, "editor.wrong_target")
    assert error.model_text() == restriction_text("editor.wrong_target", "This run works on another document.")


def test_a_model_call_keeps_its_tool_call_id_and_a_host_call_names_its_purpose():
    registry = catalog(spec("probe.read", answering()))

    model = invocation_for(registry, "probe.read", {"text": "x"}, run_id="run_1", tool_call_id="call_7")
    host = invocation_for(registry, "probe.read", {"text": "x"}, run_id="run_1", purpose="collection_catalog")

    assert (model.invocation_id, model.origin, model.spec_version, model.attempt) == ("call_7", "model", 1, 1)
    assert host.invocation_id == f"host:collection_catalog:run_1:{host.args_sha256}"
    assert host.origin == "host" and host.args_sha256 == model.args_sha256


def test_the_same_host_call_keeps_its_name_and_another_argument_changes_it():
    registry = catalog(spec("probe.read", answering()))

    first = invocation_for(registry, "probe.read", {"text": "x", "count": 1}, run_id="run_1", purpose="list")
    again = invocation_for(registry, "probe.read", {"count": 1, "text": "x"}, run_id="run_1", purpose="list")
    other = invocation_for(registry, "probe.read", {"text": "y", "count": 1}, run_id="run_1", purpose="list")

    assert first.invocation_id == again.invocation_id != other.invocation_id


def test_the_digest_reads_checked_values_in_their_json_form():
    """A bound tool gets its arguments checked: a nested model as an instance, an enum as
    a member, a date as a date. The call is named by the digest of their JSON form."""
    import datetime
    import enum

    from pydantic import BaseModel

    class Kind(enum.Enum):
        NOTE = "note"

    class Where(BaseModel):
        anchor: str
        on: datetime.date

    registry = catalog(spec("probe.read", answering()))
    checked = {"text": "x", "where": Where(anchor="a", on=datetime.date(2026, 11, 28)), "kind": Kind.NOTE}
    as_json = {"text": "x", "where": {"anchor": "a", "on": "2026-11-28"}, "kind": "note"}

    named = invocation_for(registry, "probe.read", checked, run_id="run_1", purpose="list")

    assert named.args_sha256 == invocation_for(registry, "probe.read", as_json, run_id="run_1", purpose="list").args_sha256


def test_an_unknown_operation_keeps_version_zero_for_dispatch_to_refuse():
    unknown = invocation_for(catalog(spec("probe.read", answering())), "probe.missing", {}, run_id="run_1")

    assert unknown.spec_version == 0
    assert unknown.invocation_id.startswith("host:probe.missing:run_1:")


@pytest.mark.asyncio
async def test_a_call_that_is_not_idempotent_leaves_its_marker_right_before_the_handler():
    events = ProbeEvents()
    seen_by_the_handler = []

    async def handler(payload, call):
        # The marker is written, not only queued, when the handler starts.
        seen_by_the_handler.append(list(events.emitted[: events.flushed]))
        return completed(ProbeOut(text=payload.text))

    registry = catalog(spec("probe.write", handler, effect=Effect.WRITE, idempotent=False))
    await dispatch(registry, "probe.write", {"text": "x"}, invocation("probe.write", call_id="call_9"), segment(events=events))

    marker = {
        "invocation_id": "call_9",
        "operation_id": "probe.write",
        "spec_version": 1,
        "args_sha256": "",
        "origin": "model",
        "attempt": 1,
    }
    assert seen_by_the_handler == [[(TOOL_ATTEMPT_EVENT, marker)]]
    assert events.emitted == [(TOOL_ATTEMPT_EVENT, marker)]


@pytest.mark.asyncio
async def test_an_idempotent_call_leaves_no_marker():
    events = ProbeEvents()
    registry = catalog(
        spec("probe.read", answering()),
        spec("probe.write", answering(), effect=Effect.WRITE, idempotent=True),
    )
    ctx = segment(events=events)

    await dispatch(registry, "probe.read", {"text": "x"}, invocation("probe.read"), ctx)
    await dispatch(registry, "probe.write", {"text": "x"}, invocation("probe.write"), ctx)

    assert events.emitted == []


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [EventOutcome.SUPERSEDED, EventOutcome.DROPPED_TERMINAL])
async def test_a_marker_the_stream_did_not_take_runs_no_handler(outcome):
    """A superseded worker's marker is dropped without an error; run anyway, its write would repeat under the new attempt."""
    calls = []
    registry = catalog(spec("probe.write", answering(calls=calls), effect=Effect.WRITE, idempotent=False))

    with pytest.raises(OperationError) as refused:
        await dispatch(
            registry, "probe.write", {"text": "x"}, invocation("probe.write"), segment(events=ProbeEvents(outcome))
        )

    assert (refused.value.code, calls) == (ErrorCode.CANCELLED, [])


@pytest.mark.asyncio
async def test_a_marker_that_cannot_be_written_runs_no_handler():
    class _StoreDown:
        def emit(self, event_type, data):
            return EmittedEvent()

        async def flush(self):
            raise RuntimeError("The event store did not answer.")

    calls = []
    registry = catalog(spec("probe.write", answering(calls=calls), effect=Effect.WRITE, idempotent=False))

    with pytest.raises(RuntimeError):
        await dispatch(registry, "probe.write", {"text": "x"}, invocation("probe.write"), segment(events=_StoreDown()))

    assert calls == []


@pytest.mark.asyncio
async def test_a_deferred_call_names_what_it_waits_for():
    async def waiting(payload, call):
        return OperationResult(
            status=InvocationStatus.DEFERRED, output=None, model_text="", interrupt_payload={"kind": "children"}
        )

    async def silent(payload, call):
        return OperationResult(status=InvocationStatus.DEFERRED, output=None, model_text="")

    registry = catalog(spec("probe.wait", waiting), spec("probe.silent", silent))

    result = await dispatch(registry, "probe.wait", {"text": "x"}, invocation("probe.wait"), segment())
    error = await _refused(registry, "probe.silent", {"text": "x"})

    assert (result.status, dict(result.interrupt_payload)) == (InvocationStatus.DEFERRED, {"kind": "children"})
    assert error.code is ErrorCode.INVALID_RESULT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [{}, {"waits_for": "approval"}, {"kind": ""}, {"action_requests": [{"name": "x", "args": {}}]}],
    ids=["empty", "without-kind", "empty-kind", "shaped-like-a-tool-approval"],
)
async def test_a_deferral_without_a_kind_is_an_invalid_result(payload):
    """The run resumes by the payload's kind: without one the resume fails, or reads it as a tool approval."""

    async def waiting(_payload, call):
        return OperationResult(status=InvocationStatus.DEFERRED, output=None, model_text="", interrupt_payload=payload)

    error = await _refused(catalog(spec("probe.wait", waiting)), "probe.wait", {"text": "x"})

    assert error.code is ErrorCode.INVALID_RESULT
    assert "a deferral that names nothing it waits for" in error.message


@pytest.mark.asyncio
async def test_a_deferral_that_already_carries_an_output_is_an_invalid_result():
    """A call that waits has no output yet; one that hands one over with its deferral
    would leave the binding an answer it never projects."""

    async def carrying(payload, call):
        return OperationResult(
            status=InvocationStatus.DEFERRED,
            output=ProbeOut(text=payload.text),
            model_text="",
            interrupt_payload={"kind": "children"},
        )

    error = await _refused(catalog(spec("probe.wait", carrying)), "probe.wait", {"text": "x"})

    assert error.code is ErrorCode.INVALID_RESULT
    assert "a deferral that already carries an output" in error.message


@pytest.mark.asyncio
async def test_a_stopped_run_leaves_no_marker_and_runs_no_write():
    """The start check comes before the marker: a write of a stopped run leaves no trace of an attempt."""
    calls, events = [], ProbeEvents()
    registry = catalog(spec("probe.write", answering(calls=calls), effect=Effect.WRITE, idempotent=False))

    with pytest.raises(OperationError) as caught:
        await dispatch(
            registry, "probe.write", {"text": "x"}, invocation("probe.write"), segment(stopped=True, events=events)
        )

    assert caught.value.code is ErrorCode.CANCELLED
    assert (calls, events.emitted) == ([], [])


@pytest.mark.asyncio
async def test_a_stop_while_a_write_waits_for_its_lock_starts_no_call():
    """The start check comes after the lock: a stop asked for while the call waited is seen."""
    calls, events, locks = [], ProbeEvents(), KeyedLocks()
    context = segment(events=events, locks=locks)
    registry = catalog(spec("probe.write", answering(calls=calls), effect=Effect.WRITE, idempotent=False))

    async with locks.hold(dispatch_module._RUN_LOCK):
        waiting = asyncio.create_task(dispatch(registry, "probe.write", {"text": "x"}, invocation("probe.write"), context))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        context.cancellation.set()
    with pytest.raises(OperationError) as caught:
        await waiting

    assert caught.value.code is ErrorCode.CANCELLED
    assert (calls, events.emitted) == ([], [])


@pytest.mark.asyncio
async def test_parallel_handlers_charge_their_own_purpose_and_restore_the_caller():
    async def echo(payload, call):
        await asyncio.sleep(0)
        return completed(ProbeOut(text=current_budget_purpose().value))

    reads = dataclasses.replace(spec("probe.read", echo), budget_purpose=BudgetPurpose.EXTRACTION)
    finds = dataclasses.replace(spec("probe.find", echo), budget_purpose=BudgetPurpose.SEARCH)
    registry = catalog(reads, finds)
    with bind_budget_purpose(BudgetPurpose.REVIEW):
        ctx = segment()
        results = await asyncio.gather(*(
            dispatch(registry, op, {"text": "x"}, invocation(op, call_id=op), ctx)
            for op in ("probe.read", "probe.find")
        ))
        assert [result.output.text for result in results] == ["extraction", "search"]
        assert current_budget_purpose() is BudgetPurpose.REVIEW
