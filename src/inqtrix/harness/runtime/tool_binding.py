"""The one place that turns an operation into a tool the model calls.

``build_model_tools`` binds every operation of the catalog that declares a model tool:
the model sees the tool's own arguments, the call goes through ``dispatch``, and the
result reaches the model as text, with the artifact the checkpoint keeps. The message
records how its call ended, with the facts and the warning codes of its result, for the
call's finished event (``markers.call_end_record``). A call that
waits for a person interrupts the run with what it waits for and runs again on resume;
if it then waits for a new round, it parks again; if it waits once more for the round the
resume answered, it ends as an error instead of an empty answer.
A failure reaches the model as an error result with the failure's text and the artifact
its call still carries (a call whose arguments quote a document keeps that dependency);
a revoked authority passes through and ends the run.

A bound tool runs only as a coroutine, on the process loop. The host still answers five
things the kernel decides today: whether a call may start, the input of a call whose
checks the kernel still makes, the text of the calls whose bodies moved here, and the text
and the artifact of a failure the kernel still words itself (:data:`TRANSITION_SEAMS`).
The list only shrinks.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from typing import Annotated, Any, NoReturn, Protocol

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, InjectedToolArg, InjectedToolCallId, StructuredTool, ToolException
from langchain.tools import ToolRuntime
from langgraph.types import interrupt
from pydantic import BaseModel, ValidationError, create_model

from inqtrix.harness import PluginRegistry, call_progress, check_guards, dispatch, invalid_input, tool_names_by_operation
from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.errors import (
    SOURCE_TOOL_FAILURE_PREFIXES,
    ErrorCode,
    OperationError,
    ToolCallFailed,
    failure_code,
)
from inqtrix.harness.contracts.markers import CALL_END_FLAG, call_end_record
from inqtrix.harness.contracts.operations import (
    Invocation,
    InvocationStatus,
    OperationResult,
    OperationSpec,
    render_tool_names,
)
from inqtrix.harness.contracts.progress import FactKey

log = logging.getLogger(__name__)

TRANSITION_SEAMS: tuple[str, ...] = (
    "ToolHost.refusal",
    "ToolHost.prepare",
    "ToolHost.project",
    "ToolHost.failure_text",
    "ToolHost.failure_artifact",
)
"""What the host still answers for the kernel; each goes when the plugins answer it."""


class ToolHost(Protocol):
    """What a bound tool asks the segment that runs it."""

    async def refusal(self, spec: OperationSpec) -> str | None:
        """The visible refusal of a call before it starts, or ``None`` when it may start.

        A refused call ends as an error with that text, as one the guards of the call path refuse.
        """
        ...

    async def prepare(
        self, spec: OperationSpec, tool_call_id: str, args: Mapping[str, object]
    ) -> Mapping[str, object] | str | None:
        """What the host still checks and builds for a call before it starts.

        *args* carry the defaults the model sees. A text refuses the call with that
        answer and ends it as an error, a mapping is the operation's input, and ``None``
        leaves the tool's own input.
        """
        ...

    def failure_text(self, spec: OperationSpec, error: OperationError) -> str | None:
        """The text the host still writes for a failure itself, or ``None`` for the failure's own text."""
        ...

    def failure_artifact(self, spec: OperationSpec, args: Mapping[str, object]) -> Mapping[str, object] | None:
        """The artifact a failed call still carries, or ``None``.

        A call whose arguments quote a document keeps that document as a dependency of the
        transcript whether it succeeds or not; *args* carry the defaults the model sees.
        """
        ...

    def invocation_for(self, spec: OperationSpec, tool_call_id: str, args: Mapping[str, object]) -> Invocation:
        """The call as ``dispatch`` takes it."""
        ...

    def context(self) -> ExecutionContext:
        """The context of the running segment."""
        ...

    async def project(
        self, spec: OperationSpec, result: OperationResult, args: Mapping[str, object]
    ) -> tuple[str, Mapping[str, object]] | None:
        """The text and artifact the host builds for a call itself, or ``None`` for :func:`project_result`.

        *args* carry the defaults the model sees, so a text can answer for every argument of the call.
        A :class:`~inqtrix.harness.contracts.errors.ToolCallFailed` fails the call with its text, like a failure
        of the operation.
        """
        ...

    async def archive_text(self, title: str, text: str) -> str:
        """Keep *text* in the run's archive; the reference to it."""
        ...

    def archive_pointer(self, ref: str) -> str:
        """How the model reads an archived text again."""
        ...

    async def offload_if_bulky(self, tool_name: str, text: str) -> str:
        """*text* as the model reads it when it is long: in full, with a pointer to its archived copy."""
        ...


ToolHostFactory = Callable[[Any], ToolHost]
"""The host of the segment that runs a call, built from the segment's context at the call.

The tools are bound once per process and shared by every run; what a call asks of its segment
comes with the call, as the context its graph runs with (``ToolRuntime.context``).
"""


def wait_for_answer(payload: dict[str, object]) -> None:
    """Park the run until the wait *payload* names is answered.

    Every wait of a node has its own interrupt index, and a resume value names the wait it answered. A
    value for another wait answered an earlier one of this node, which now waits for a new one: it parks
    again. Past a value for this very wait, or one that names none, it returns, and the caller that still
    waits fails.
    """
    while True:
        value = interrupt(payload)
        answered = value.get("id") if isinstance(value, Mapping) else None
        if answered is None or payload.get("id") is None or answered == payload["id"]:
            return


def build_model_tools(
    registry: PluginRegistry,
    compiled: Collection[str],
    host_for: ToolHostFactory,
    *,
    declared: PluginRegistry | None = None,
) -> list[BaseTool]:
    """A tool for every operation of *compiled* that declares a model tool, in catalog order.

    With *declared*, the tools come from its declarations: a plugin the start left out
    keeps its tools, so the model's list stays the same in every configuration, and a
    call of such a tool reaches ``dispatch`` on *registry*, which refuses it. A description
    names another operation's tool as that catalog declares it.

    Raises:
        ValueError: A description names an operation that declares no model tool there.
    """
    source = declared if declared is not None else registry
    names = tool_names_by_operation(source)
    return [
        _bind(spec, registry, host_for, names)
        for spec in source.operations()
        if spec.operation_id in compiled and spec.model_tool is not None
    ]


async def project_result(spec: OperationSpec, result: OperationResult, host: ToolHost) -> tuple[str, Mapping[str, object]]:
    """The text the model reads and the artifact the checkpoint keeps.

    The remarks follow the text, one line each. A text above the tool's limit is cut
    visibly: the model reads where it ends and how it reads the rest. Below the limit
    a long text stays whole and gains a pointer to its archived copy.
    """
    tool = spec.model_tool
    assert tool is not None
    text = result.model_text + "".join(f"\n{warning.model_line()}" for warning in result.warnings)
    cap = tool.max_model_chars
    if cap is not None and len(text) > cap:
        ref = await host.archive_text(f"Tool output {tool.name}", text)
        text = (
            text[:cap]
            + f"\n[truncated: {len(text) - cap} characters omitted; full text: {host.archive_pointer(ref)}]"
        )
    else:
        text = await host.offload_if_bulky(tool.name, text)
    return text, result.tool_artifact


def _bind(
    spec: OperationSpec, registry: PluginRegistry, host_for: ToolHostFactory, tool_names: Mapping[str, str]
) -> BaseTool:
    tool = spec.model_tool
    assert tool is not None
    schema = create_model(
        f"{tool.name}_args",
        __base__=tool.args_model or spec.input_model,
        tool_call_id=(Annotated[str, InjectedToolCallId], ...),
        # The graph injects the call's runtime as an argument; declared here, a model that forbids
        # extra fields lets it through, and the model's schema leaves it out like the call id.
        runtime=(Annotated[Any, InjectedToolArg], None),
    )

    async def _dispatch(
        host: ToolHost, invocation: Invocation, args: Mapping[str, object], prepared: Mapping[str, object] | None
    ) -> OperationResult:
        payload: Mapping[str, object] | BaseModel
        if prepared is not None:
            payload = prepared
        elif tool.to_input and tool.args_model:
            try:
                payload = tool.to_input(_model(tool.args_model, args))
            except ValidationError as exc:
                # The tool's own arguments carry no bounds, the input model does: what it refuses
                # fails the call in the words of dispatch, never as a raw exception of the tool.
                error = invalid_input(spec, exc)
                raise ToolException(host.failure_text(spec, error) or error.model_text()) from error
        else:
            payload = args
        ctx = host.context()
        try:
            # The call reports through its segment's publisher, where the segment has one.
            return await dispatch(registry, spec.operation_id, payload, invocation, ctx, progress=call_progress(ctx))
        except OperationError as exc:
            raise ToolException(host.failure_text(spec, exc) or exc.model_text()) from exc

    def _guarded(host: ToolHost, tool_call_id: str, args: Mapping[str, object]) -> Invocation:
        # A rule's refusal comes before anything the host's preparation says or does; dispatch
        # asks the guards again, for a call of any origin.
        invocation = host.invocation_for(spec, tool_call_id, args)
        try:
            check_guards(registry, spec, invocation, host.context())
        except OperationError as exc:
            raise ToolException(host.failure_text(spec, exc) or exc.model_text()) from exc
        return invocation

    def _arguments(args: Mapping[str, object]) -> Mapping[str, object]:
        # The host reads a call's arguments with the defaults the model sees.
        return _model(tool.args_model, args).model_dump() if tool.args_model else dict(args)

    def _waits_again(host: ToolHost) -> NoReturn:
        # Past the interrupt, the run was resumed and the call waits once more; read as
        # an answer, it would be an empty success.
        log.warning("Operation %s deferred again after the resume (detail_code=invalid_result).", spec.operation_id)
        error = OperationError(
            ErrorCode.INVALID_RESULT,
            f"{spec.operation_id} is still waiting after the resume; the call did not complete.",
        )
        raise ToolException(host.failure_text(spec, error) or error.model_text()) from error

    def _refused(tool_call_id: str, text: str) -> ToolMessage:
        # A refusal before the call ran is a failure named by its text.
        end = call_end_record(failure_code(text), operation_id=spec.operation_id)
        return _message(tool.name, tool_call_id, text, None, end, failed=True)

    def _failed(
        host: ToolHost, tool_call_id: str, args: Mapping[str, object], error: ToolException | ToolCallFailed
    ) -> ToolMessage:
        # A failure keeps what its call carries: the arguments may quote a document.
        end = call_end_record(_failure_code(error), operation_id=spec.operation_id)
        return _message(tool.name, tool_call_id, str(error), host.failure_artifact(spec, _arguments(args)), end, failed=True)

    async def _acall(tool_call_id: str, runtime: ToolRuntime, **args: object) -> ToolMessage:
        # The graph hands the call its segment's context; the call builds its host from it.
        host = host_for(runtime.context)
        refused = await host.refusal(spec)
        if refused is not None:
            return _refused(tool_call_id, refused)
        try:
            invocation = _guarded(host, tool_call_id, args)
            prepared = await host.prepare(spec, tool_call_id, _arguments(args))
            if isinstance(prepared, str):
                return _refused(tool_call_id, prepared)
            result = await _dispatch(host, invocation, args, prepared)
            if result.status is InvocationStatus.DEFERRED:
                wait_for_answer(dict(result.interrupt_payload or {}))
                _waits_again(host)
            projected = await host.project(spec, result, _arguments(args))
        except (ToolException, ToolCallFailed) as error:
            return _failed(host, tool_call_id, args, error)
        text, artifact = projected if projected is not None else await project_result(spec, result, host)
        return _message(tool.name, tool_call_id, text, artifact, _completed(spec, result, text))

    return StructuredTool.from_function(
        coroutine=_acall,
        name=tool.name,
        description=render_tool_names(tool.description, tool_names),
        args_schema=schema,
        handle_tool_error=True,
    )


def _message(
    name: str,
    tool_call_id: str,
    text: str,
    artifact: Mapping[str, object] | None,
    end: Mapping[str, Any],
    *,
    failed: bool = False,
) -> ToolMessage:
    """The tool's message, built here so that a failure can keep its artifact; no artifact reads as none.

    It records how its call ended (*end*, ``markers.call_end_record``), which the call's finished event reads.
    """
    return ToolMessage(
        content=text,
        artifact=dict(artifact) if artifact else None,
        tool_call_id=tool_call_id,
        name=name,
        status="error" if failed else "success",
        additional_kwargs={CALL_END_FLAG: dict(end)},
    )


def _completed(spec: OperationSpec, result: OperationResult, text: str) -> dict[str, Any]:
    """How a call that completed ended, with the facts and the warning codes of its result.

    A text that starts as a failure under the one contract of the tool texts is the failure its text names;
    otherwise the call ended empty where its result counts no results, else ok.
    """
    if text.startswith(SOURCE_TOOL_FAILURE_PREFIXES):
        outcome: str = failure_code(text)
    else:
        outcome = "empty" if result.facts.get(FactKey.RESULTS) == 0 else "ok"
    return call_end_record(
        outcome,
        operation_id=spec.operation_id,
        facts=result.facts,
        warnings=[warning.code for warning in result.warnings],
    )


def _failure_code(error: ToolException | ToolCallFailed) -> ErrorCode:
    """The code of a failed call: of the operation's failure behind it, else the one its text names."""
    cause = error.__cause__
    return cause.code if isinstance(cause, OperationError) else failure_code(str(error))


def _model(model: type[BaseModel], args: Mapping[str, object]) -> BaseModel:
    return model.model_validate(dict(args))
