"""The mechanics of one kernel segment: its input, its stream to the next stop, and what a stop leaves to end.

:func:`run_segment` runs one segment of a run's thread: it reads the thread's checkpoint, hands the
view to the product, chooses the input (:func:`segment_input`) and streams
the shared graph with the segment's own context (:func:`run_stream`); the run's frame calls
:func:`close_open_calls` after a stop. A call of the shared graph finds its segment through
:func:`segment_of_call`.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from langgraph.runtime import get_runtime

from inqtrix.harness.runtime.checkpoint_guard import ChildRuns, ensure_checkpoint_restart_safe
from inqtrix.harness.runtime.interrupts import parked_interrupt, resume_command
from inqtrix.harness.runtime.stream import SEGMENT_STREAM_MODES, AnswerMapping, observe_update, segment_update
from inqtrix.harness.runtime.supersteps import step_ceiling
from inqtrix.harness.runtime.transcript import (
    checkpoint_view,
    checkpointed_tool_calls,
    checkpointed_tool_event_ids,
)
from inqtrix.harness import PluginRegistry, UnknownOperation
from inqtrix.harness.contracts.context import SegmentProgress
from inqtrix.harness.contracts.control import AgentControlStore
from inqtrix.harness.contracts.events import TOOL_FINISHED_EVENT
from inqtrix.harness.contracts.errors import (
    AgentCancelled, BudgetExhausted, CheckpointInputUnsafe, CheckpointTypeBlocked, ErrorCode,
)
from inqtrix.harness.runtime.middleware.input_inbox import bind_assignment, delivery_ids, reconcile_inputs
from inqtrix.harness.contracts.operations import OperationSpec
from inqtrix.harness.contracts.ports import RunAttemptFenced
from inqtrix.harness.contracts.progress import ToolFinishedPayload
from inqtrix.harness.contracts.segments import (
    CheckpointView,
    GraphVariant,
    ParkedInterrupt,
    SegmentCounters,
    SegmentOutcome,
    SegmentRequest,
)

#: LangGraph checkpoint durability of every kernel segment. ``"sync"``
#: stores a superstep's checkpoint before the next superstep starts: a
#: tool step always finds the model step that requested it in the stored
#: state, and the loop cannot run ahead of LangGraph's background
#: checkpoint chain. Under the library default ``"async"`` that chain waits
#: on later delta-channel writes inside its own bounded thread pool; with
#: enough fast supersteps every worker waits and the run never ends.
CHECKPOINT_DURABILITY = "sync"


@dataclass(frozen=True, slots=True)
class KernelSegmentRunner:
    """The kernel's runtime as one handle (see :class:`~inqtrix.harness.contracts.segments.SegmentRunner`).

    The composition root builds it once, with the runtime's graph builder, the checkpointer, the
    stores the restart guard reads and the probe that watches a checkpoint read.
    """

    graphs: Any
    checkpointer: Any
    control: AgentControlStore
    run_store: ChildRuns | None
    probe: Callable[[], contextlib.AbstractContextManager[list[Any]]]

    async def __call__(self, request: SegmentRequest) -> SegmentOutcome:
        return await run_segment(
            request,
            graphs=self.graphs,
            checkpointer=self.checkpointer,
            control=self.control,
            run_store=self.run_store,
            probe=self.probe,
        )

    async def close_open_calls(
        self,
        counters: SegmentCounters,
        emit: Callable[[str, dict[str, Any]], Awaitable[None]],
        catalog: PluginRegistry | None,
        progress: SegmentProgress | None,
    ) -> None:
        await close_open_calls(counters, emit, catalog, progress)

    async def view(self, variant: GraphVariant, config: Mapping[str, Any]) -> CheckpointView:
        return checkpoint_view(await self.graphs.graph(variant, self.checkpointer).aget_state(config))


async def run_segment(
    request: SegmentRequest,
    *,
    graphs: Any,
    checkpointer: Any,
    control: AgentControlStore,
    run_store: ChildRuns | None,
    probe: Callable[[], contextlib.AbstractContextManager[list[Any]]],
) -> SegmentOutcome:
    """Run one segment of a run's thread to its next stop and say how it ended (see :class:`SegmentOutcome`).

    The runtime reads the thread's checkpoint and takes its own counters from it, and the calls
    still open in it to the run's phases, before it hands the view to the product's ``restore``.
    It then chooses the input (:func:`segment_input`), lets the product say the work begins, and
    streams (:func:`run_stream`). *probe* watches the checkpoint read.

    Raises:
        CheckpointTypeBlocked: The checkpoint holds raw data where the state expects objects; it is
            not the one the run wrote, and resuming would act on it.
    """
    graph = graphs.graph(request.variant, checkpointer)

    async def thread() -> CheckpointView:
        return checkpoint_view(await graph.aget_state(request.config))

    with probe() as blocked:
        saved = await graph.aget_state(request.config)
        view = checkpoint_view(saved)
    if blocked:
        raise CheckpointTypeBlocked()
    if checkpointer is not None and (
        view.checkpoint_id or view.values or view.pending or view.interrupts or saved.metadata is not None
    ):
        await checkpointer.ensure_checkpoint_order(view.checkpoint_id)
    inbox = request.context.inbox

    async def settle(head: CheckpointView) -> None:
        if inbox is None or not inbox.claimed:
            return
        with probe() as blocked:
            await reconcile_inputs(graph, checkpointer.saver(), request.config, head, inbox, blocked=blocked)

    if inbox is not None:
        delivered = await inbox.restore()
        if delivered and len(delivery_ids(view.values.get("messages", ()), delivered)) != len(delivered):
            raise CheckpointInputUnsafe()
        # A newly queued follow-up is bound before its first checkpoint exists.
        if view.values or any(row.delivery != "next_turn" for row in inbox.claimed):
            await settle(view)
    counters = request.context.counters
    counters.tool_calls_used = checkpointed_tool_calls(view, uncounted=request.result_calls)
    counters.emitted_tool_start_ids, counters.emitted_tool_finish_ids = checkpointed_tool_event_ids(view)
    # A call the checkpoint shows started and not finished holds its phase open until it ends.
    request.context.phases.resume_calls({
        invocation_id: _phase_hint(request.presentations.get(tool))
        for invocation_id, tool in counters.emitted_tool_start_ids.items()
        if invocation_id not in counters.emitted_tool_finish_ids
    })
    held = await request.restore(view)
    if held is not None:
        return SegmentOutcome(kind="held", thread=thread, held=held)
    graph_input = await segment_input(
        view,
        run_id=request.run_id,
        control=control,
        run_store=run_store,
        first_input=request.first_input,
        resume_value=request.resume_value,
    )
    if not view.values and inbox is not None:
        if inbox.claimed:
            if len(inbox.claimed) != 1 or inbox.claimed[0].delivery != "next_turn":
                raise CheckpointInputUnsafe()
            bind_assignment(graph_input["messages"], inbox.claimed[0])
        graph_input["session_user_words"] = request.context.product.earlier_user_text()
    await request.before_stream()
    context = request.context
    try:
        outcome = await run_stream(
            graph,
            graph_input,
            config={
                **request.config,
                # The account already includes earlier segments. Subtracting the
                # checkpoint step again would charge the same work twice.
                "recursion_limit": step_ceiling(
                    request.remaining_calls if request.remaining_calls is not None else context.limits.tool_call_limit
                ),
                "max_concurrency": context.limits.max_concurrency,
            },
            context=context,
            observe=lambda update: observe_update(
                context, update, request.execution_snapshot, request.presentations, result_calls=request.result_calls
            ),
            durability=CHECKPOINT_DURABILITY,
            thread=thread,
        )
    except (AgentCancelled, asyncio.CancelledError):
        # Shutdown leaves the claim for redelivery. A user stop goes terminal.
        if inbox is not None and inbox.claimed and context.execution.cancellation.is_set():
            await settle(await thread())
        raise
    if inbox is not None and inbox.claimed:
        await settle(await thread())
    return outcome


async def segment_input(
    view: CheckpointView,
    *,
    run_id: str,
    control: AgentControlStore,
    run_store: ChildRuns | None,
    first_input: Callable[[], Awaitable[Sequence[Any]]],
    resume_value: Callable[[ParkedInterrupt], Awaitable[Any]],
) -> Any:
    """The graph's input for the next segment of the thread *view* shows.

    A thread nothing ran on starts with the product's *first_input* once the restart guard found no
    trace of an earlier start; a parked thread resumes with the product's answer to the interrupt it
    waits on (*resume_value*); a thread that re-enters without one takes nothing and runs on from
    its checkpoint.
    """
    if not view.values:
        if run_store is None:
            raise RuntimeError(
                ("Checkpoint status cannot be safely checked without the run store; "
                "the run will not be restarted.")
            )
        await ensure_checkpoint_restart_safe(run_id, control=control, run_store=run_store)
        return {"messages": list(await first_input())}
    if view.interrupts:
        parked = view.interrupts[0]
        return resume_command(parked, await resume_value(parked))
    # Crash between segments without a pending interrupt: the
    # checkpoint fast-forwards past completed nodes on its own.
    return None


async def stream_segment(
    graph: Any,
    graph_input: Any,
    *,
    config: Mapping[str, Any],
    context: Any,
    observe: Callable[[dict[str, Any]], Awaitable[list[Any]]],
    durability: str,
) -> list[Any]:
    """Run a segment's graph to its next stop; return the interrupts it stopped at.

    *context* is the segment's own: the graph is shared across runs, and a fresh segment and a
    resumed one hand it over alike. The graph streams in :data:`SEGMENT_STREAM_MODES`; *observe*
    reads every update of the stream (:func:`segment_update`), and the segment's answer writer, where
    it has one, the text of its model turns (:class:`AnswerMapping`), a turn's end before *observe*
    reads its update. The stream is closed on every exit, so a stopped segment never leaves the
    graph's generator for the garbage collector to finish; the writer stops sending with it.
    """
    writer = getattr(context, "answer", None)
    answers = (
        AnswerMapping(
            writer,
            run_id=context.execution.run_id,
            segment_id=context.execution.segment_id,
            claim_attempt=context.execution.attempt,
        )
        if writer is not None
        else None
    )
    interrupts: list[Any] = []
    try:
        async with contextlib.aclosing(
            graph.astream(
                graph_input, config=config, context=context, stream_mode=list(SEGMENT_STREAM_MODES), durability=durability
            )
        ) as parts:
            async for part in parts:
                update = segment_update(part)
                if update is None:
                    if answers is not None:
                        await answers.message(*part[1])
                    continue
                if answers is not None:
                    await answers.update(update)
                interrupts.extend(await observe(update))
    finally:
        if writer is not None:
            writer.close()
    return interrupts


async def run_stream(
    graph: Any,
    graph_input: Any,
    *,
    config: Mapping[str, Any],
    context: Any,
    observe: Callable[[dict[str, Any]], Awaitable[list[Any]]],
    durability: str,
    thread: Callable[[], Awaitable[CheckpointView]],
) -> SegmentOutcome:
    """Stream a segment to its next stop and say how it ended (see :class:`SegmentOutcome`).

    *thread* reads the view of the segment's thread; the outcome hands it on. A stop of the run
    is no outcome: it leaves as the exception it is.
    """
    from langchain.agents.structured_output import StructuredOutputValidationError

    from inqtrix.harness.runtime.middleware.tool_budget import KernelToolBudgetExceeded

    try:
        interrupts = await stream_segment(
            graph, graph_input, config=config, context=context, observe=observe, durability=durability
        )
    except BudgetExhausted as exc:
        return SegmentOutcome(kind="limit", thread=thread, limit_kind="budget", error=exc)
    except (AgentCancelled, RunAttemptFenced, CheckpointInputUnsafe):
        # The frame handles a stop or a lost claim. A superseded segment must
        # never return its successor's thread as a failed outcome to archive.
        raise
    except KernelToolBudgetExceeded as exc:
        return SegmentOutcome(
            kind="limit", thread=thread, limit_kind="tool_calls",
            attempted=exc.attempted, batch_size=exc.batch_size, error=exc,
        )
    except StructuredOutputValidationError as exc:
        return SegmentOutcome(kind="schema_invalid", thread=thread, error=exc)
    except Exception as exc:
        return SegmentOutcome(kind="failed", thread=thread, error=exc)
    parked = tuple(parked_interrupt(str(interrupt.id), interrupt.value) for interrupt in interrupts)
    return SegmentOutcome(kind="parked" if parked else "completed", thread=thread, interrupts=parked)


async def close_open_calls(
    counters: SegmentCounters,
    emit: Callable[[str, dict[str, Any]], Awaitable[None]],
    catalog: PluginRegistry | None,
    progress: SegmentProgress | None,
) -> None:
    """End every call the stopped segment started and did not end, once.

    A call whose operation is not idempotent may have taken effect before the
    stop and ends ``outcome_unknown``; any other ends ``cancelled``, the kernel's
    own tools among them. The checkpoint keeps no result for these calls: the
    durable end event is their record, with the position of the last frame the
    segment's publisher (*progress*) sent of the call, and no facts. *catalog*
    says which operation each tool reaches, and which are idempotent.
    """
    for invocation_id, tool in list(counters.emitted_tool_start_ids.items()):
        if invocation_id in counters.emitted_tool_finish_ids:
            continue
        operation = _operation_of(catalog, tool)
        ended = ToolFinishedPayload(
            invocation_id=invocation_id,
            tool=tool,
            operation_id=operation.operation_id if operation is not None else None,
            call_ordinal=counters.tool_call_ordinals.get(invocation_id),
            outcome="cancelled" if operation is None or operation.idempotent else ErrorCode.OUTCOME_UNKNOWN,
            final_progress=progress.final_progress("invocation", invocation_id) if progress is not None else None,
        )
        await emit(TOOL_FINISHED_EVENT, ended.model_dump(mode="json", exclude_defaults=True))
        # Ended once its event is written, as in the stream: a failed write leaves the call to the next closing.
        counters.emitted_tool_finish_ids.add(invocation_id)


def _phase_hint(presentation: Any) -> str | None:
    """The phase a call of a tool with *presentation* serves; ``None`` for a tool nobody presents."""
    return presentation.phase_hint if presentation is not None else None


def _operation_of(catalog: PluginRegistry | None, tool: str) -> OperationSpec | None:
    """The operation a call of *tool* reaches; ``None`` for a tool no operation declares."""
    if catalog is None:
        return None
    try:
        return catalog.operation_for_tool(tool)
    except UnknownOperation:
        return None


def segment_of_call() -> Any:
    """The context of the segment whose graph runs the current call (``Runtime.context``).

    The compiled graph is shared across runs; every call carries the context of its own segment.

    Raises:
        RuntimeError: The call runs outside a graph.
    """
    return get_runtime().context
