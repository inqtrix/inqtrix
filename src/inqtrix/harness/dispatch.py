"""The one call path of an operation: check, run, check again, under the segment's write lock.

``dispatch`` is a fixed pipeline, not an extensible chain. It finds the operation,
validates the input, asks the guards of the catalog, refuses a repeated attempt of a
call that may already have taken effect, holds the lock a write needs, checks the run
before and after the handler and checks what the handler returned. Guards only refuse:
plugins add rules to the pipeline, never steps. A failure the pipeline finds leaves it as one
:class:`~inqtrix.harness.contracts.errors.OperationError`, and so does one the handler
raises as such. A revoked authority leaves it as
:class:`~inqtrix.harness.contracts.errors.AuthorizationRevoked`, which ends the run. Any
other exception of the handler, a cancellation among them, passes through untouched:
``dispatch`` neither wraps it nor turns it into a tool text.

Every write holds the segment's one write lock for its length; reads take none. The
locks belong to one segment and are never serialized.

A call that is not idempotent leaves its attempt marker on the run's event stream right
before its handler, after the checks of the run. The handler runs only once the port says
that the marker landed: when writing it raises, or when the stream did not take it, as for a
run another worker attempt holds or one that already ended, the call ends without an effect.
A write the store refuses because the run was stopped meanwhile ends the call as a stopped one.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, Literal

from pydantic import BaseModel, TypeAdapter, ValidationError

from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.events import TOOL_ATTEMPT_EVENT
from inqtrix.harness.contracts.ports import ArtifactPublicationFenced
from inqtrix.harness.approval import AUTONOMY_MODES, requires_gate
from inqtrix.harness.contracts.operations import (
    Effect,
    GateState,
    HandlerContext,
    Invocation,
    InvocationStatus,
    OperationResult,
    OperationSpec,
    ToolCallView,
)
from inqtrix.harness.contracts.telemetry import (
    INQTRIX_TOOL_CAPABILITY,
    INQTRIX_TOOL_FAILURE_CODE,
    INQTRIX_TOOL_GUARD,
    INQTRIX_TOOL_SPEC_VERSION,
)
from inqtrix.harness.contracts.workflows import CHILDREN_INTERRUPT, DeferredChildren
from inqtrix.harness.children import BoundChildren
from inqtrix.harness.registry import PluginRegistry, UnknownOperation

try:  # Tracing is an optional extra; without it a call writes no span attributes.
    from opentelemetry import trace as _trace
except ImportError:  # pragma: no cover - depends on the installed extras
    _trace = None

log = logging.getLogger(__name__)

_JSON_FORM: TypeAdapter[Any] = TypeAdapter(Any)
"""Reads any value in its JSON form: a model by its fields, an enum by its value, a date as text."""

OUTCOME_UNKNOWN_TEXT = "This call may already have taken effect; check before repeating it."
"""What the model reads when a call may have taken effect: a repeated attempt of a call
that is not idempotent, or a write whose result failed the check after its effect."""

CANCELLED_TEXT = "The run was stopped before this call started."
MARKER_DROPPED_TEXT = "The run has ended or continues elsewhere; this call did not start."
STOPPED_DURING_CALL_TEXT = "The run was stopped while this call ran; its write was refused."
"""What the model reads when the run was stopped before the call could start."""

_RUN_LOCK = ("run",)
"""The one key every write holds: writes are exclusive within the segment."""


class KeyedLocks:
    """One lock per resource key, for one segment.

    A holder takes its keys in sorted order, so two writes that share keys
    wait for each other and never cross.
    """

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def hold(self, keys: Sequence[str]) -> AsyncIterator[None]:
        """Hold the lock of every key in *keys* until the block ends, also when it fails."""
        async with AsyncExitStack() as stack:
            for key in sorted(set(keys)):
                await stack.enter_async_context(self._locks.setdefault(key, asyncio.Lock()))
            yield


class _CallProgress:
    """The progress of one call, bound to its invocation.

    Until progress frames exist, it keeps the newest state of its call and nothing else.
    """

    __slots__ = ("invocation_id", "stage", "done", "total", "warnings")

    def __init__(self, invocation_id: str) -> None:
        self.invocation_id = invocation_id
        self.stage: str | None = None
        self.done: int | None = None
        self.total: int | None = None
        self.warnings: list[str] = []

    def update(
        self,
        *,
        stage: str | None = None,
        done: int | None = None,
        total: int | None = None,
    ) -> None:
        """Keep the newest stage and counts."""
        if stage is not None:
            self.stage = stage
        if done is not None:
            self.done = done
        if total is not None:
            self.total = total

    def warn(self, code: str) -> None:
        """Keep one more warning code."""
        self.warnings.append(code)


async def dispatch(
    registry: PluginRegistry,
    operation_id: str,
    raw_args: Mapping[str, object] | BaseModel,
    invocation: Invocation,
    ctx: ExecutionContext,
) -> OperationResult:
    """Run one call of *operation_id* for the segment *ctx*.

    Any other exception of the handler than the two below passes through unchanged.

    Raises:
        OperationError: The operation is unknown, the input is invalid, a guard refused
            the call, the call may already have taken effect, the run was stopped before
            the call started, the handler raised one, or the result is not what the
            operation declares.
        AuthorizationRevoked: The actor or the run lost its authority.
    """
    _mark(INQTRIX_TOOL_CAPABILITY, operation_id)
    try:
        try:
            spec = registry.operation(operation_id)
        except UnknownOperation:
            raise OperationError(
                ErrorCode.RESOURCE_UNAVAILABLE,
                f"{operation_id} is not set up on this server. Name the gap in the answer.",
            ) from None
        _mark(INQTRIX_TOOL_SPEC_VERSION, spec.version)
        named = (invocation.operation_id, invocation.spec_version, invocation.run_id)
        if named != (spec.operation_id, spec.version, ctx.run_id):
            # The attempt counter and its markers are keyed by the call's name: a call named for
            # another operation, version or run would be counted under someone else's key.
            log.warning(
                "Call of %s refused: it is named for %s version %s (detail_code=invocation_mismatch).",
                spec.operation_id,
                invocation.operation_id,
                invocation.spec_version,
            )
            raise OperationError(
                ErrorCode.INVALID_INPUT,
                f"The call of {spec.operation_id} is named for another operation, version or run.",
            )
        model_in = _validate_input(spec, raw_args)
        # A refused call takes no lock and writes no attempt marker.
        check_guards(registry, spec, invocation, ctx)
        _check_origin(spec, invocation, ctx, model_in)
        if invocation.attempt > 1 and not spec.idempotent:
            raise OperationError(ErrorCode.OUTCOME_UNKNOWN, OUTCOME_UNKNOWN_TEXT)
        call = HandlerContext(
            ctx=ctx,
            invocation=invocation,
            progress=_CallProgress(invocation.invocation_id),
            children=BoundChildren(ctx, ctx.children) if ctx.children is not None else None,
        )
        # Everything above is synchronous: the lock is the first await, so writes take
        # the lock in the order their calls started.
        async with ctx.locks.hold(_write_keys(spec)):
            await _check_start(ctx)
            if not spec.idempotent:
                # Written before the effect begins. Without a marker that landed no handler runs: a
                # write that raises ends the call, and so does one the stream did not take, because
                # the run has ended or belongs to another attempt. Only True says the marker stands.
                if await ctx.events.emit(TOOL_ATTEMPT_EVENT, _attempt_marker(spec, invocation)) is not True:
                    log.warning("Operation %s not started: its attempt marker did not land.", spec.operation_id)
                    raise OperationError(ErrorCode.CANCELLED, MARKER_DROPPED_TEXT)
            try:
                result = await spec.handler(model_in, call)
            except ArtifactPublicationFenced as exc:
                # The stop reached the store before this process saw it: the write was refused, and the
                # call ends as the stopped call it is. A superseded attempt keeps its own error.
                if exc.status != "cancel_requested":
                    raise
                raise OperationError(ErrorCode.CANCELLED, STOPPED_DURING_CALL_TEXT) from exc
            except DeferredChildren:
                # The call's children still run: it ends for now, and runs again once they are terminal.
                result = OperationResult(
                    status=InvocationStatus.DEFERRED,
                    output=None,
                    model_text="",
                    interrupt_payload={"kind": CHILDREN_INTERRUPT},
                )
        # The second and last check; a stop asked for meanwhile does not undo a call that ran.
        await ctx.authority_check()
        return _checked_result(spec, result)
    except OperationError as exc:
        _mark(INQTRIX_TOOL_FAILURE_CODE, exc.failure_code)
        raise


def check_guards(registry: PluginRegistry, spec: OperationSpec, invocation: Invocation, ctx: ExecutionContext) -> None:
    """Ask the guards of the catalog about one call, in their order; the first refusal ends it, and none can allow what another refuses.

    ``dispatch`` asks them for every call. A host that still prepares a call itself asks them
    first as well, so that a rule's refusal comes before anything the preparation says or does.

    Raises:
        OperationError: A guard refused the call; the span names the guard.
    """
    for guard in registry.guards_for(spec):
        reason = guard.deny(spec, invocation, ctx)
        # Only None lets a call pass: a guard that answers with an empty text still refuses.
        if reason is not None:
            _mark(INQTRIX_TOOL_GUARD, guard.guard_id)
            _mark(INQTRIX_TOOL_FAILURE_CODE, ErrorCode.POLICY_DENIED.value)
            raise OperationError(ErrorCode.POLICY_DENIED, reason)


def invalid_input(spec: OperationSpec, error: ValidationError) -> OperationError:
    """The failure of an input the operation's model refuses: one sentence naming the first
    field and the rule it broke (the validation's error type), never a value."""
    first = error.errors()[0] if error.errors() else {}
    where = ".".join(str(part) for part in first.get("loc", ()))
    rule = f" ({first['type']})" if "type" in first else ""
    return OperationError(
        ErrorCode.INVALID_INPUT,
        f"Invalid input for {spec.operation_id}" + (f": {where}" if where else "") + f"{rule}.",
    )


def _validate_input(spec: OperationSpec, raw_args: Mapping[str, object] | BaseModel) -> BaseModel:
    if isinstance(raw_args, spec.input_model):
        return raw_args
    raw = raw_args.model_dump() if isinstance(raw_args, BaseModel) else raw_args
    try:
        return spec.input_model.model_validate(raw)
    except ValidationError as exc:
        raise invalid_input(spec, exc) from exc


def _check_origin(spec: OperationSpec, invocation: Invocation, ctx: ExecutionContext, model_in: BaseModel) -> None:
    """Refuse a call that owes an approval by who made it.

    The model's calls are decided by the approval middleware of the graph; asking the rule here
    again would ask twice. The host's own calls ask nobody, so they may only read, again and
    again without harm. A workflow's calls are asked here, under the operation's rule.

    Raises:
        OperationError: ``ErrorCode.POLICY_DENIED`` for a host call that is no idempotent read;
            ``ErrorCode.APPROVAL_REQUIRED`` for a workflow call the rule gates.
    """
    if invocation.origin == "host":
        if spec.effect is not Effect.READ or not spec.idempotent:
            raise OperationError(
                ErrorCode.POLICY_DENIED,
                f"{spec.operation_id} changes something or must not repeat; the host may only read on its own.",
            )
        return
    if invocation.origin == "workflow" and _workflow_gated(spec, ctx, model_in):
        log.warning(
            "Operation %s needs the user's approval and was called by a workflow (detail_code=approval_required).",
            spec.operation_id,
        )
        raise OperationError(
            ErrorCode.APPROVAL_REQUIRED,
            f"{spec.operation_id} needs the user's approval in this mode, and this call cannot ask for it.",
        )


def _workflow_gated(spec: OperationSpec, ctx: ExecutionContext, model_in: BaseModel) -> bool:
    """Whether the operation's rule gates a workflow's call of it in the run's mode.

    No grant for the run counts: a grant is given at a card, and no card is shown for such a
    call yet. Without the run's mode the call is gated wherever the rule gates in any mode.
    """
    tool = spec.model_tool.name if spec.model_tool is not None else spec.operation_id
    view = ToolCallView(name=tool, args=model_in.model_dump(mode="json"))
    autonomy = ctx.policy.autonomy if ctx.policy is not None else ""
    modes = (autonomy,) if autonomy in AUTONOMY_MODES else AUTONOMY_MODES
    return any(requires_gate(spec.approval, view, GateState(), mode) for mode in modes)


def _attempt_marker(spec: OperationSpec, invocation: Invocation) -> dict[str, object]:
    """What the attempt marker of one call records: the call, never its arguments."""
    return {
        "invocation_id": invocation.invocation_id,
        "operation_id": spec.operation_id,
        "spec_version": spec.version,
        "args_sha256": invocation.args_sha256,
        "origin": invocation.origin,
        "attempt": invocation.attempt,
    }


def _write_keys(spec: OperationSpec) -> tuple[str, ...]:
    """The locks a call holds: none for a read, the segment's for every write."""
    return () if spec.effect is Effect.READ else _RUN_LOCK


async def _check_start(ctx: ExecutionContext) -> None:
    """Refuse to start when the run was stopped; check the run's authority."""
    if ctx.cancellation.is_set():
        raise OperationError(ErrorCode.CANCELLED, CANCELLED_TEXT)
    await ctx.authority_check()


def _checked_result(spec: OperationSpec, result: object) -> OperationResult:
    """*result* as the handler returned it, after a strict check of a copy of its output."""
    problem = _result_problem(spec, result)
    if problem is None:
        return result  # type: ignore[return-value]
    if spec.effect is not Effect.READ:
        # The effect stands already: an ordinary error would invite the model to
        # repeat it under a new call id, past the receipt.
        log.error(
            "Operation %s returned an invalid result after its effect (detail_code=invalid_result): %s.",
            spec.operation_id,
            problem,
        )
        raise OperationError(ErrorCode.OUTCOME_UNKNOWN, OUTCOME_UNKNOWN_TEXT)
    raise OperationError(
        ErrorCode.INVALID_RESULT,
        f"{spec.operation_id} returned a result its declaration does not allow: {problem}.",
    )


def _result_problem(spec: OperationSpec, result: object) -> str | None:
    if not isinstance(result, OperationResult):
        return f"a {type(result).__name__} instead of an operation result"
    if result.status is InvocationStatus.DEFERRED:
        # A call that waits for a person has no output yet; it says what it waits for. The run
        # resumes by the payload's kind: without one, the resume fails or reads it as a tool approval.
        if result.output is not None:
            return "a deferral that already carries an output"
        kind = (result.interrupt_payload or {}).get("kind")
        return None if isinstance(kind, str) and kind else "a deferral that names nothing it waits for"
    if result.status is not InvocationStatus.COMPLETED:
        return f"the status {result.status.value}, where a failure is raised and never returned"
    output = result.output
    if not isinstance(output, spec.output_model):
        return f"a {type(output).__name__} instead of a {spec.output_model.__name__}"
    try:
        # The check reads a copy; the caller gets the instance the handler built.
        spec.output_model.model_validate(output.model_dump(by_alias=True, warnings=False), strict=True)
    except ValidationError as exc:
        return f"{exc.error_count()} field values that fail the strict check"
    return None


def _mark(key: str, value: str | int) -> None:
    """Write one attribute on the span the call runs in, when there is one."""
    if _trace is None:
        return
    span = _trace.get_current_span()
    if span.is_recording():
        span.set_attribute(key, value)


def args_sha256(args: Mapping[str, object] | BaseModel) -> str:
    """The digest of *args* as canonical JSON: keys sorted, no spaces, non-ASCII kept.

    The values count in their JSON form, because a bound tool gets its arguments checked:
    a nested model arrives as an instance, an enum as a member, a date as a date.
    """
    raw = _JSON_FORM.dump_python(args, mode="json", by_alias=True)
    text = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def invocation_for(
    registry: PluginRegistry,
    operation_id: str,
    args: Mapping[str, object] | BaseModel,
    *,
    run_id: str,
    tool_call_id: str = "",
    purpose: str = "",
) -> Invocation:
    """One call of *operation_id* as :func:`dispatch` takes it, in its first attempt.

    A call the model made keeps its tool call id and is the model's. Any other call is the
    host's own (origin ``host``) and is named ``host:<purpose>:<run_id>:<digest of the
    arguments>``, so that every attempt of the same call carries the same name; without a
    *purpose* the operation id stands in. The
    version is the one the operation declares; an operation no plugin registered keeps
    version 0, and ``dispatch`` refuses it. The digest reads the arguments in their JSON
    form before ``dispatch`` checks them (:func:`args_sha256`).
    """
    digest = args_sha256(args)
    try:
        version = registry.operation(operation_id).version
    except UnknownOperation:
        version = 0
    origin: Literal["model", "host"] = "model" if tool_call_id else "host"
    return Invocation(
        run_id=run_id,
        operation_id=operation_id,
        spec_version=version,
        args_sha256=digest,
        invocation_id=tool_call_id or f"host:{purpose or operation_id}:{run_id}:{digest}",
        origin=origin,
        attempt=1,
    )
