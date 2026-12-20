"""The ONE build of the kernel graph: LangChain ``create_agent`` with the kernel's state.

The kernel loop is the framework's agent loop; this module assembles it from
the kernel's middleware, composed by place (:func:`compose_middleware`), and
:class:`inqtrix.harness.runtime.state.KernelState`.
The rest of the agent runtime calls the seam functions below and can be tested
by monkeypatching them.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

AGENT_EXTRA_HINT = "The agent kernel requires the 'agent' extra (uv sync --extra agent)."
"""The one message for a missing ``agent`` extra; every place that needs the
agent runtime raises it."""

KERNEL_WORKFLOW = "agent_kernel"
"""The workflow whose graph :func:`build_kernel_agent` builds."""


class MiddlewareSlot(StrEnum):
    """The places a middleware takes in a graph, outermost first.

    A wrapping place encloses the model call or a tool call and adds no graph node. A node place adds
    the hook nodes before or after the model; their names stand in the checkpoint and so in the
    workflow contract.
    """

    TOOL_VISIBLE = "tool_visible"
    TOOL_RAW = "tool_raw"
    MODEL_LOGICAL = "model_logical"
    NODE_BEFORE_MODEL = "node_before_model"
    NODE_AFTER_MODEL = "node_after_model"
    MODEL_PHYSICAL = "model_physical"


WRAPPING_SLOTS = frozenset(
    {MiddlewareSlot.TOOL_VISIBLE, MiddlewareSlot.TOOL_RAW, MiddlewareSlot.MODEL_LOGICAL, MiddlewareSlot.MODEL_PHYSICAL}
)
"""The places that wrap a call."""

NODE_HOOKS = (
    "before_agent", "abefore_agent", "before_model", "abefore_model",
    "after_model", "aafter_model", "after_agent", "aafter_agent",
)
"""The hooks that add a graph node when a middleware overrides them."""


class MiddlewareSlotError(ValueError):
    """A middleware at a wrapping place overrides a hook that adds a graph node."""


@dataclass(frozen=True, slots=True)
class MiddlewareContribution:
    """One middleware of the runtime at its place.

    Attributes:
        contribution_id: The middleware's ``name``, the prefix of its graph nodes.
        slot: Its place.
        order: Ascending within the place. Among wraps the lower one is outer; in a node place the
            hooks stand in this order, and LangChain runs those after the model in reverse.
        workflows: The workflows whose graph it belongs to.
        factory: Builds the middleware, once per composed graph.
    """

    contribution_id: str
    slot: MiddlewareSlot
    order: int
    workflows: frozenset[str]
    factory: Callable[[], Any]


def check_slots(contributions: Iterable[MiddlewareContribution]) -> None:
    """Refuse a contribution at a wrapping place whose middleware adds a graph node.

    Every contribution is the runtime's own code, so the composition test runs this over the real
    list; composing checks nothing.

    Raises:
        MiddlewareSlotError: Names the contribution, its place and the hooks that would add nodes.
    """
    from langchain.agents.middleware import AgentMiddleware

    for contribution in contributions:
        built = type(contribution.factory())
        hooks = [hook for hook in NODE_HOOKS if getattr(built, hook) is not getattr(AgentMiddleware, hook)]
        if contribution.slot in WRAPPING_SLOTS and hooks:
            raise MiddlewareSlotError(
                f"{contribution.contribution_id} wraps at {contribution.slot.value} "
                f"but adds graph nodes through {', '.join(hooks)}."
            )


def compose_middleware(workflow_id: str, contributions: Iterable[MiddlewareContribution]) -> list[Any]:
    """The middleware of *workflow_id*'s graph: by place from the outside in, by order within a place."""
    places = list(MiddlewareSlot)
    chosen = sorted(
        (contribution for contribution in contributions if workflow_id in contribution.workflows),
        key=lambda contribution: (places.index(contribution.slot), contribution.order),
    )
    return [contribution.factory() for contribution in chosen]


def kernel_contributions(
    *,
    conversation: bool,
    tool_budget: bool,
    uncounted_tools: frozenset[str],
    context_keep_messages: int | None,
    interrupt_on: Mapping[str, Any] | None,
    turn_middleware: Sequence[Any],
    catalog: Any = None,
    todo_texts: tuple[str, str],
) -> list[MiddlewareContribution]:
    """The kernel graph's middleware, each at its place.

    Outermost, the span encloses every tool layer that can change a result (a trace records the call
    it is handed), and the model turn's activity brackets everything the model boundary does, a
    compaction pass included; recovery retries the provider call innermost. Before the model, the
    plugins' turn hooks run, then the sufficiency nudge and the conversation's user inputs. The super-step
    price stays constant within a graph (the recursion ceilings are priced against it). After the model the approval
    gates run first, before any hook that can park the run before the tools; then the tool budget;
    then the child batch guard, which answers every halting call of a turn but one before anything
    dispatches; last the planner, with the kernel's own texts instead of the library's, which ask for
    a turn of its own per ticked step.

    Args:
        conversation: Whether the graph serves a conversation. A role graph (typed result) has no
            planner: its prompt asks for a closing text answer, which a role never gives, and without
            its node a role's turn costs one super-step less.
        tool_budget: Whether the graph holds the calls to the segment's run-wide limit, which the
            budget reads from the segment's context at every batch.
        uncounted_tools: Call names that spend no budget (a role's typed result).
        context_keep_messages: Newest messages a compaction keeps; ``None`` builds no compaction.
        interrupt_on: Tool name to approval config; ``None`` builds no approval gate. An empty
            table builds the gate that asks nothing, so the graph keeps its shape when no tool of
            a mode gates and a stored run resumes whatever the rules of the mode say.
        turn_middleware: The plugins' steps before every model turn, as the composition root built
            them from their turn hooks.
        catalog: The catalog the graph is compiled for; the batch guard reads from it which tools
            halt the segment.
        todo_texts: The system prompt and the tool description of a conversation's to-do planner.
    """
    from langchain.agents.middleware import TodoListMiddleware

    from inqtrix.harness.runtime.compaction import InqtrixCompactionMiddleware
    from inqtrix.harness.runtime.middleware.approval import KernelApprovalMiddleware
    from inqtrix.harness.runtime.middleware.child_batch import KernelChildBatchGuardMiddleware
    from inqtrix.harness.runtime.middleware.input_inbox import KernelInputInboxMiddleware
    from inqtrix.harness.runtime.middleware.model_turn import KernelModelTurnMiddleware
    from inqtrix.harness.runtime.middleware.sufficiency import KernelSufficiencyMiddleware
    from inqtrix.harness.runtime.middleware.tool_budget import KernelToolBudgetMiddleware
    from inqtrix.harness.runtime.middleware.spans import KernelToolSpanMiddleware
    from inqtrix.harness.runtime.recovery import KernelModelRecoveryMiddleware

    def placed(slot: MiddlewareSlot, order: int, contribution_id: str, factory: Callable[[], Any]) -> MiddlewareContribution:
        return MiddlewareContribution(contribution_id, slot, order, frozenset({KERNEL_WORKFLOW}), factory)

    contributions = [
        placed(MiddlewareSlot.TOOL_VISIBLE, 0, KernelToolSpanMiddleware.__name__, KernelToolSpanMiddleware),
        placed(MiddlewareSlot.MODEL_LOGICAL, 0, KernelModelTurnMiddleware.__name__, KernelModelTurnMiddleware),
        *(
            placed(MiddlewareSlot.NODE_BEFORE_MODEL, 0, middleware.name, partial(_given, middleware))
            for middleware in turn_middleware
        ),
        placed(MiddlewareSlot.NODE_BEFORE_MODEL, 1, KernelSufficiencyMiddleware.name, KernelSufficiencyMiddleware),
        placed(
            MiddlewareSlot.NODE_AFTER_MODEL, 1, KernelChildBatchGuardMiddleware.name,
            partial(KernelChildBatchGuardMiddleware, catalog=catalog),
        ),
        placed(MiddlewareSlot.MODEL_PHYSICAL, 1, KernelModelRecoveryMiddleware.__name__, KernelModelRecoveryMiddleware),
    ]
    if conversation:
        contributions.append(placed(
            MiddlewareSlot.NODE_BEFORE_MODEL, 2, KernelInputInboxMiddleware.name, KernelInputInboxMiddleware,
        ))
        todo_prompt, todo_tool_description = todo_texts
        planner = partial(TodoListMiddleware, system_prompt=todo_prompt, tool_description=todo_tool_description)
        contributions.append(placed(MiddlewareSlot.NODE_AFTER_MODEL, 0, TodoListMiddleware.__name__, planner))
    if tool_budget:
        budget = partial(KernelToolBudgetMiddleware, uncounted_tools=uncounted_tools)
        contributions.append(placed(MiddlewareSlot.NODE_AFTER_MODEL, 2, KernelToolBudgetMiddleware.name, budget))
    if context_keep_messages is not None:
        compaction = partial(InqtrixCompactionMiddleware, keep_messages=context_keep_messages)
        contributions.append(placed(MiddlewareSlot.MODEL_PHYSICAL, 0, InqtrixCompactionMiddleware.__name__, compaction))
    if interrupt_on is not None:
        approval = partial(KernelApprovalMiddleware, interrupt_on=dict(interrupt_on))
        contributions.append(placed(MiddlewareSlot.NODE_AFTER_MODEL, 3, KernelApprovalMiddleware.name, approval))
    return contributions


def _given(middleware: Any) -> Any:
    """A middleware the composition root built already."""
    return middleware


def build_kernel_agent(
    chat_model: Any,
    *,
    tools: "Sequence[Any]",
    system_prompt: str,
    interrupt_on: "Mapping[str, Any] | None" = None,
    checkpointer: Any = None,
    tool_budget: bool = False,
    context_keep_messages: int | None = None,
    response_format: Any = None,
    turn_middleware: "Sequence[Any]" = (),
    catalog: Any = None,
    todo_texts: tuple[str, str],
) -> Any:
    """Assemble the kernel loop — the ONE ``create_agent`` call.

    Args:
        chat_model: Tool-calling bridge from
            :func:`inqtrix.harness.runtime.model_bridge.build_tool_chat_model`.
        tools: Sync LangChain tools; the Inqtrix tool surface. Anonymous
            sub-agent fan-out stays off — fan-out happens via budgeted
            child runs only.
        system_prompt: Full German kernel system prompt.
        interrupt_on: Tool-name -> HITL config mapping for policy gates;
            ``None``/empty omits the HITL middleware entirely (auto
            policy). Its node runs first after the model. Payload/resume
            shapes are frozen by the contract tests.
        checkpointer: LangGraph checkpointer; REQUIRED for park/resume
            (``thread_id=run_id``). ``None`` is only for throwaway
            in-test agents.
        tool_budget: Whether the graph holds the calls to the segment's
            run-wide limit (``SegmentContext.limits``), read at every batch.
            Counts are recovered from checkpointed AI messages, so
            park/resume is cumulative and idempotent. ``False`` is only for
            low-level harness tests that do not exercise the production
            kernel.
        context_keep_messages: Newest messages kept verbatim per
            compaction; enables the kernel summarization middleware
            (the run-time trigger comes from the segment's context).
            ``None`` builds an agent without compaction — only for
            low-level harness tests, mirroring ``tool_budget``.
        response_format: Typed final result of a role run (a framework
            ``ToolStrategy``). The loop then ends with the validated result
            in ``structured_response`` instead of answer text. Its call
            executes nothing, so it spends no tool budget, and the framework
            binds every model turn to call a tool. Such a graph gets no
            planner (``write_todos``): the planner's prompt asks for a
            closing text answer, which a role never gives. ``None`` for the
            conversational kernel, which keeps the planner.
        turn_middleware: The plugins' steps before every model turn, as the
            composition root built them from their turn hooks; each is a node
            under the name its hook gives.

    Returns:
        The compiled graph, driven only awaited (``astream``): its hooks,
        tools and model are coroutines on the process loop.

    Raises:
        RuntimeError: LangChain is not installed (missing ``agent`` extra).
    """
    try:
        from langchain.agents import create_agent
    except ImportError as exc:  # pragma: no cover - env-dependent
        raise RuntimeError(AGENT_EXTRA_HINT) from exc

    from inqtrix.harness.runtime.state import KernelState
    from inqtrix.harness.contracts.segments import SegmentContext

    middleware = compose_middleware(
        KERNEL_WORKFLOW,
        kernel_contributions(
            conversation=response_format is None,
            tool_budget=tool_budget,
            uncounted_tools=result_call_names(response_format),
            context_keep_messages=context_keep_messages,
            interrupt_on=interrupt_on,
            turn_middleware=turn_middleware,
            catalog=catalog,
            todo_texts=todo_texts,
        ),
    )
    return create_agent(
        chat_model,
        system_prompt=system_prompt,
        tools=list(tools),
        middleware=middleware,
        response_format=response_format,
        checkpointer=checkpointer,
        state_schema=KernelState,
        context_schema=SegmentContext,
    )


def result_call_names(response_format: Any) -> frozenset[str]:
    """Call names under which the framework delivers a typed final result."""
    if response_format is None:
        return frozenset()
    return frozenset(spec.name for spec in response_format.schema_specs)


def runtime_available() -> bool:
    """Whether the optional ``agent`` extra's agent runtime imports."""
    try:
        import langchain.agents  # noqa: F401
    except ImportError:
        return False
    return True


class KernelGraphs:
    """The compiled kernel graphs of one process: one per variant, compiled on first use, shared by every run.

    *chat* is the product's model turn (``messages, *, segment_of, tools, tool_choice``) and *stream* the
    same turn in parts while the model writes, which the graph takes whenever its messages stream; a call
    finds its segment through *segment_of*. *catalog*,
    *turn_middleware* and *todo_texts* are the same for every variant; the catalog also says which tools
    write a document.
    """

    def __init__(
        self,
        *,
        chat: Any,
        stream: Any,
        segment_of: Any,
        catalog: Any,
        turn_middleware: "Sequence[Any]",
        todo_texts: tuple[str, str],
    ) -> None:
        import threading

        self._chat = chat
        self._stream = stream
        self._segment_of = segment_of
        self._catalog = catalog
        self._turn_middleware = tuple(turn_middleware)
        self._todo_texts = todo_texts
        self._graphs: dict[tuple[str, ...], Any] = {}
        self._lock = threading.Lock()

    def graph(self, variant: Any, checkpointer: Any) -> Any:
        """The compiled graph of *variant*, checkpointed through *checkpointer*'s saver."""
        with self._lock:
            if variant.key not in self._graphs:
                self._graphs[variant.key] = self._compile(variant, checkpointer)
            return self._graphs[variant.key]

    def _compile(self, variant: Any, checkpointer: Any) -> Any:
        from inqtrix.harness.approval import document_tools
        from inqtrix.harness.runtime.model_bridge import build_tool_chat_model
        from inqtrix.harness.runtime.middleware.approval import decided_as_shown, interrupt_config_for

        tools, system_prompt = variant.inputs()
        response_format = None
        if variant.result_model is not None:
            from langchain.agents.structured_output import ToolStrategy

            # The framework would retry a schema violation without
            # bound; the kernel's bounded recovery owns the repair.
            response_format = ToolStrategy(variant.result_model, handle_errors=False)
        segment_of = self._segment_of
        return build_kernel_agent(
            build_tool_chat_model(
                partial(self._chat, segment_of=segment_of),
                stream=partial(self._stream, segment_of=segment_of),
                document_tools=document_tools(self._catalog),
            ),
            tools=tools,
            system_prompt=system_prompt,
            # A role re-reads what its parent already reached and never asks the user: it gates nothing.
            interrupt_on=(
                decided_as_shown(interrupt_config_for(variant.autonomy, self._catalog))
                if variant.result_model is None
                else None
            ),
            checkpointer=checkpointer.saver(),
            # The limit is the segment's, read at every batch: one graph serves every limit.
            tool_budget=True,
            # Which tools halt the segment stands in the catalog the graph is compiled for.
            catalog=self._catalog,
            response_format=response_format,
            turn_middleware=self._turn_middleware,
            # Summarization is graph-compile-time; its TRIGGER is per-run via the segment's
            # context, so the cache key stays model-independent.
            context_keep_messages=variant.keep_messages,
            todo_texts=self._todo_texts,
        )
