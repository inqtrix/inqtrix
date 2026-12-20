"""The segment's stream as the reader and the answer writer follow it: tool calls, todo list, the turns' text.

A segment streams its graph in two modes (:data:`SEGMENT_STREAM_MODES`); :func:`segment_update`
says which of its parts the reader follows. THE one place the raw update stream of the kernel's
graph is interpreted (:func:`observe_update`): a call's start with the preview of its row, its end
with how it ended, and the todo list. A call counts as started and as ended once its event is
written; a stop in the writing leaves the rest to the segment's end.

The messages stream reaches the segment's answer writer alone (:class:`AnswerMapping`): the text
of the root's model turns while the model writes it, each model run of a turn an attempt of the
turn's message, and the end of each turn before the reader writes the starts of its calls.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from langchain_core.messages import AIMessageChunk, BaseMessage, get_notification_metadata

from inqtrix.harness.contracts.sources import coverage_records_from_artifact, is_run_archive
from inqtrix.harness.runtime.model_bridge import REJECTED_TOOL_ARGUMENTS_FLAG
from inqtrix.harness.runtime.transcript import tool_call_invocation_id
from inqtrix.harness.contracts.errors import failure_code
from inqtrix.harness.contracts.markers import call_end_record, failed_tool_message, recorded_call_end, tool_message_text
from inqtrix.harness import intent_preview
from inqtrix.harness.contracts.events import (
    MessageRef,
    TODO_UPDATED_EVENT,
    TOOL_FINISHED_EVENT,
    TOOL_STARTED_EVENT,
    answer_message_id,
    message_attempt,
)
from inqtrix.harness.contracts.operations import Presentation
from inqtrix.harness.contracts.progress import FinalProgress, ToolFinishedPayload
from inqtrix.harness.contracts.segments import AnswerStream, SegmentContext

APPROVAL_ANSWER_SOURCE = "hitl_interrupt_decision"
"""How the approval middleware marks the message it answers a call with in place of the call's result
(LangChain's notification metadata); its data names the user's decision."""

SEGMENT_STREAM_MODES = ("updates", "messages")
"""The modes a segment streams its graph in: the updates the reader follows, and the messages, on which
a model turn's text arrives while it is written. LangGraph pairs each part with its mode only when the
modes come as a list."""

ANSWER_NODE = "model"
"""The node of the root graph whose model turns write the run's answer."""

NAMESPACE_SEPARATOR = "|"
"""What separates the levels of a task's checkpoint namespace: a namespace with one belongs to a nested graph."""


def segment_update(part: tuple[str, Any]) -> dict[str, Any] | None:
    """The update one part of the segment's stream carries; ``None`` for a part of the messages stream.

    An update reaches the reader unchanged; a part of the messages stream reaches the answer writer alone.
    """
    mode, payload = part
    return payload if mode == "updates" else None


class AnswerMapping:
    """Hands the segment's answer writer the text of the root's model turns, as the messages stream carries it.

    Only the text (``.text``) of a streamed part of a model run in the root graph's :data:`ANSWER_NODE` reaches
    the writer: no thinking block, no tool call, no whole message, nothing of a model a tool or a nested graph
    calls, nothing without the id of its model run. Each model run of a turn is one attempt of the turn's message,
    counted in the turn's step: a recovery that runs the turn again runs it in the same step. The execution's claim
    attempt (*claim_attempt*) puts its attempts above those of every execution of the segment before it
    (:func:`~inqtrix.harness.contracts.events.message_attempt`). A model run without text begins no attempt. The
    update of the node ends the turn, before the reader writes the starts of its calls.
    """

    def __init__(self, writer: AnswerStream, *, run_id: str, segment_id: str, claim_attempt: int) -> None:
        self._writer = writer
        self._run_id = run_id
        self._segment_id = segment_id
        self._claim_attempt = claim_attempt
        self._step: Any = None
        self._runs: list[str] = []
        self._writing: str | None = None

    async def message(self, chunk: Any, metadata: Mapping[str, Any]) -> None:
        """Take one part of the messages stream with the metadata of its run."""
        if not isinstance(chunk, AIMessageChunk) or not chunk.id:
            return
        namespace = str(metadata.get("langgraph_checkpoint_ns") or "")
        if metadata.get("langgraph_node") != ANSWER_NODE or NAMESPACE_SEPARATOR in namespace:
            return
        step = metadata.get("langgraph_step")
        if step != self._step:
            self._step, self._runs = step, []
        if chunk.id not in self._runs:
            self._runs.append(chunk.id)
        text = str(chunk.text)
        if not text:
            return
        if chunk.id != self._writing:
            self._writing = chunk.id
            await self._writer.begin(
                MessageRef(
                    message_id=answer_message_id(self._run_id, self._segment_id, step),
                    attempt=message_attempt(self._claim_attempt, self._runs.index(chunk.id) + 1),
                )
            )
        self._writer.stream_answer_text(text)

    async def update(self, update: Mapping[str, Any]) -> None:
        """Take one update of the stream: the update of :data:`ANSWER_NODE` ends the turn whose text the writer holds."""
        delta = update.get(ANSWER_NODE)
        if self._writing is None or not isinstance(delta, dict):
            return
        replies = [message for message in delta.get("messages") or [] if getattr(message, "type", "") == "ai"]
        if not replies:
            return
        self._writing = None
        await self._writer.end_turn("tool_call" if replies[-1].tool_calls else "answer")


def _call_end(message: Any) -> Mapping[str, Any]:
    """How the call of a tool result ended (``markers.call_end_record``).

    As its producer recorded it; else ``declined`` where the approval middleware answered the user's
    rejection; else, for a failed result, the code its text names; else ``ok``.
    """
    recorded = recorded_call_end(message)
    if recorded is not None:
        return recorded
    answer = get_notification_metadata(message) if isinstance(message, BaseMessage) else None
    if answer is not None and answer["source"] == APPROVAL_ANSWER_SOURCE and answer.get("data", {}).get("decision") == "reject":
        return call_end_record("declined")
    if failed_tool_message(message):
        return call_end_record(failure_code(tool_message_text(message)))
    return call_end_record("ok")


def _final_progress(ctx: SegmentContext, invocation_id: str) -> FinalProgress | None:
    """Where the last frame of a call stood, as the segment's publisher kept it; ``None`` where it sent none."""
    progress = ctx.execution.progress
    return progress.final_progress("invocation", invocation_id) if progress is not None else None


def _row_preview(presentation: Presentation | None, args: dict[str, Any], ctx: SegmentContext) -> str:
    """The words a tool's row shows while it runs: its operation's own preview, else its intent argument.

    The run is read only for an operation that names what only the run knows (a title, the
    archive, the reader's language).
    """
    if presentation is None or presentation.preview is None:
        return intent_preview(args)
    return presentation.preview(args, ctx.product.preview_context())


def _row_document_id(presentation: Presentation | None, args: dict[str, Any], ctx: SegmentContext) -> str:
    """The document a tool's row names, from the argument its operation declares; an archive id names none."""
    name = presentation.artifact_arg if presentation is not None else ""
    artifact_id = args.get(name) if name else None
    if not isinstance(artifact_id, str) or is_run_archive(artifact_id, ctx.product.preview_context().run_id):
        return ""
    return artifact_id


def _todo_in_progress_index(todos: list[Any]) -> int | None:
    """Index of the first ``in_progress`` item — ONE rule for the list the
    graph reports and the list a turn's ``write_todos`` call carries."""
    return next(
        (
            index
            for index, item in enumerate(todos)
            if isinstance(item, dict)
            and str(item.get("status", "")) == "in_progress"
        ),
        None,
    )


async def observe_update(
    ctx: SegmentContext,
    update: dict[str, Any],
    execution_snapshot: Callable[[], dict[str, Any]],
    presentations: Mapping[str, Presentation],
    *,
    result_calls: frozenset[str],
) -> list[Any]:
    """Emit follow-the-agent events from one stream update; return interrupts.

    *ctx* is the segment's context, whose counters the stream advances; *result_calls* are the
    names under which a role delivers its typed result, which count as no call.

    THE one place the raw update stream is interpreted: tool identity ->
    deterministic localized narration and started event (redacted args
    preview), tool results -> finished (how the call ended, where its last
    frame stood and the facts and warnings of its result, with the fresh
    execution snapshot, so the desk's limit readouts advance at tool
    boundaries instead of only at phase changes), todo state ->
    todo.updated. Model prose never becomes narration. Events are signals —
    clients refetch, so a replayed duplicate is harmless.
    """
    if "__interrupt__" in update:
        return list(update["__interrupt__"])
    for delta in update.values():
        if not isinstance(delta, dict):
            continue
        for message in delta.get("messages") or []:
            role = getattr(message, "type", "")
            if role == "ai":
                tool_calls = getattr(message, "tool_calls", None) or []
                message_id = str(getattr(message, "id", "") or "")
                # No intent sentence here (was: four fixed phrases chosen
                # by tool set, re-appended every turn). The tool row below
                # carries tool identity and the argument preview — the same
                # facts, once, derived from the accepted call, never from
                # provider prose.
                #
                # A todo update travels in the SAME turn as the call it
                # frames (the doctrine asks for exactly that), so the list
                # the sibling rows should point at is in this message's
                # write_todos arguments — not in the list the graph will
                # only report after the tool node ran.
                for call in tool_calls:
                    if not isinstance(call, dict):
                        continue
                    if str(call.get("name", "")) != "write_todos":
                        continue
                    todo_args = call.get("args", {})
                    listed = (
                        todo_args.get("todos")
                        if isinstance(todo_args, dict)
                        else None
                    )
                    if isinstance(listed, list):
                        ctx.counters.todo_in_progress_index = _todo_in_progress_index(
                            listed
                        )
                for index, call in enumerate(tool_calls):
                    if not isinstance(call, dict):
                        continue
                    invocation_id = tool_call_invocation_id(
                        message_id, call, index
                    )
                    if invocation_id in ctx.counters.emitted_tool_start_ids:
                        continue
                    # Derivation-true live advance: each NEW invocation
                    # in the update stream is one checkpointed model tool
                    # call. Segment starts overwrite this from the
                    # checkpoint, and the dedup set (seeded from the same
                    # checkpoint) keeps replays from double-counting.
                    if str(call.get("name", "") or "") not in result_calls:
                        ctx.counters.tool_calls_used += 1
                        ctx.counters.tool_call_ordinals[invocation_id] = ctx.counters.tool_calls_used
                    args = call.get("args", {})
                    args = args if isinstance(args, dict) else {}
                    presentation = presentations.get(str(call.get("name", "") or ""))
                    preview = _row_preview(presentation, args, ctx)
                    document_id = _row_document_id(presentation, args, ctx)
                    await ctx.product.aemit(
                        TOOL_STARTED_EVENT,
                        {
                            "tool": str(call.get("name", "")),
                            "tool_call_id": invocation_id,
                            "invocation_id": invocation_id,
                            "args_preview": preview,
                            # The client names a canvas document by the
                            # title it knows; the id travels as data.
                            **({"artifact_id": document_id} if document_id else {}),
                            # Which todo this call serves — the first
                            # in_progress item of the last reported list.
                            **(
                                {"todo_index": ctx.counters.todo_in_progress_index}
                                if ctx.counters.todo_in_progress_index is not None
                                else {}
                            ),
                        },
                    )
                    # Started once its event is written: a stop in the writing leaves no call to end.
                    ctx.counters.emitted_tool_start_ids[invocation_id] = str(
                        call.get("name", "") or ""
                    )
                    # The call opens the phase its tool serves, beside any other the turn opened.
                    ctx.phases.on_tool_started(
                        invocation_id, presentation.phase_hint if presentation is not None else None
                    )
            elif role == "tool":
                if (getattr(message, "additional_kwargs", None) or {}).get(REJECTED_TOOL_ARGUMENTS_FLAG):
                    continue
                invocation_id = str(
                    getattr(message, "tool_call_id", "") or ""
                )
                if not invocation_id:
                    invocation_id = str(getattr(message, "id", "") or "")
                if invocation_id in ctx.counters.emitted_tool_finish_ids:
                    continue
                # Coverage travels in the checkpointed tool artifact, never
                # in relayed text: the ledger the judge and the snapshot
                # read advances here for NEW results; segment starts
                # rebuild it from the checkpoint (same dedup as above).
                ctx.product.absorb_coverage(
                    coverage_records_from_artifact(getattr(message, "artifact", None))
                )
                finished_tool = str(
                    getattr(message, "name", "")
                    or ctx.counters.emitted_tool_start_ids.get(invocation_id, "")
                )
                end = _call_end(message)
                # Its phase counts the call first: the finished row's snapshot holds the count. The phase
                # ends here where nothing else runs in it and another phase began since.
                ctx.phases.on_tool_finished(invocation_id)
                finished = ToolFinishedPayload(
                    invocation_id=invocation_id,
                    tool=finished_tool,
                    operation_id=end.get("operation_id"),
                    # Which call this is, so a delegating parent samples a batch of parallel calls
                    # by position, not by the one counter they share.
                    call_ordinal=ctx.counters.tool_call_ordinals.get(invocation_id),
                    # A role's typed result is no step of its work: a delegating parent never shows
                    # it as one.
                    result_call=finished_tool in result_calls,
                    outcome=end["outcome"],
                    final_progress=_final_progress(ctx, invocation_id),
                    result_facts=end.get("facts") or {},
                    warnings=tuple(end.get("warnings") or ()),
                    snapshot=execution_snapshot(),
                )
                await ctx.product.aemit(
                    TOOL_FINISHED_EVENT, finished.model_dump(mode="json", exclude_defaults=True)
                )
                # Ended once its event is written: a stop in the writing leaves the call to the stop,
                # which ends it (``close_open_calls``).
                ctx.counters.emitted_tool_finish_ids.add(invocation_id)
        todos = delta.get("todos")
        if isinstance(todos, list):
            ctx.counters.todo_in_progress_index = _todo_in_progress_index(todos)
            await ctx.product.aemit(
                TODO_UPDATED_EVENT,
                {
                    "todos": [
                        {
                            "content": str(item.get("content", "")),
                            "status": str(item.get("status", "")),
                        }
                        for item in todos
                        if isinstance(item, dict)
                    ]
                },
            )
    return []
