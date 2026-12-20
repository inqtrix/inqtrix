"""The kernel's own context compaction, on public LangChain hooks.

A compaction never rewrites the thread. The state keeps every message; the
model call sees a computed view: one summary of the older history, then the
newest messages. The record of the latest compaction is the only state it
writes (``inqtrix_compaction``), and the summary message is rendered from it
once. Links derived from this segment's access are added only in the view,
so another actor never inherits those links through the compaction record.

Before any summary, tool results the model has already answered give way to
placeholders in the view once it reaches the clearing threshold (stage one):
each placeholder names how to read the original again and the evidence it
listed. It costs no model call and changes no state. Only when the view still
reaches the trigger after that does a summary follow (stage two). The
thresholds follow the LangChain and Anthropic defaults for clearing tool
results.

The order of one compaction is fixed, in both hooks: the summary request is
checked against the model's input budget, the evicted history goes to the run
archive verbatim, the summary call condenses it as the view showed it,
together with the prior summary, the model call runs on the new view, and
only then the visible event and the state update follow. A failure anywhere
before the model returns leaves no event and no record behind; the next
attempt is a new paid summary call. The archive is content-addressed, but a
kernel section's identity also carries its transcript descriptor, which holds
run-wide data such as the source receipts: when that data changed in between,
the retry writes the same text as a second section.

The hook is awaited on the process loop, as the whole kernel graph is
(``graph.astream``): the store read, the archive write and the summary call
are awaited there, around the pure steps below.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Annotated, Any, NamedTuple, NotRequired, TypedDict

from langchain.agents.middleware import AgentMiddleware, AgentState, ExtendedModelResponse
from langchain.agents.middleware.types import OmitFromSchema
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage, get_buffer_string
from langchain_core.messages.utils import count_tokens_approximately
from langgraph.constants import TAG_NOSTREAM
from langgraph.types import Command

from pydantic import ValidationError

from inqtrix.harness.contracts.compaction import CompactionSummary
from inqtrix.harness.contracts.markers import failed_tool_message
from inqtrix.harness.contracts.budget import (
    BudgetMeter, BudgetPurpose, current_budget_guard, current_budget_purpose,
)
from inqtrix.harness.contracts.sources import (
    SOURCE_COVERAGE,
    archive_prefix,
    archived_result_id,
    coverage_records_from_artifact,
)
from inqtrix.harness.contracts.errors import (
    AgentContextArchiveError,
    AgentModelCapacityError,
    AgentStructuredOutputError,
    BudgetExhausted,
    ModelCapacityReason,
)
from inqtrix.harness.contracts.events import CONTEXT_COMPACTED_EVENT
from inqtrix.harness.contracts.narration import RelatedKey
from inqtrix.harness.contracts.segments import RuntimeTexts, SegmentContext
from inqtrix.harness.contracts.model import INCOMPLETE_FINISH_REASONS
from inqtrix.harness.progress import current_progress
from inqtrix.harness.runtime.middleware.input_inbox import is_hint
from inqtrix.harness.runtime.middleware.model_turn import COMPACTING_STAGE, THINKING_STAGE
from inqtrix.harness.contracts.untrusted_content import (
    neutralize_fence_delimiters,
)

log = logging.getLogger(__name__)

COMPACTION_STATE = "inqtrix_compaction"
"""State key of the latest compaction record; part of the workflow fingerprint."""

COMPACTION_REGROWTH_FRACTION = 0.1
"""How far, as a share of the trigger, the view must grow past the size a
compaction left, or past a compaction that did not shrink it, before the
next one is tried. Without it a large kept tail would buy a paid summary on
every turn."""

COMPACTION_SUMMARY_FLAG = "inqtrix_compaction_generation"
"""Marks the summary message in the view with its generation."""

CLEAR_TRIGGER_TOKENS = 100_000
"""View size from which stage one clears tool results, unless the compaction
trigger lies lower."""

CLEAR_KEEP = 3
"""Newest tool results that stage one always leaves verbatim."""

NEVER_CLEARED_TOOLS = frozenset({"ask_user", "load_skill"})
"""Results that carry the user's words or instructions still in force."""

CLEARED_RESULT_FLAG = "inqtrix_cleared_result"
"""The plain placeholder before this view's evidence links, for the next summary."""

class CompactionRecord(TypedDict):
    """The latest compaction of a run.

    Attributes:
        cutoff: Index of the first state message the view keeps.
        summary: Text of the latest summary; the next compaction folds it.
        message: Rendered content of the summary message the view starts with.
        archive_refs: Archive sections of every compaction so far, oldest first.
        generation: Number of compactions so far.
        size_after: Tokens of the view right after this compaction.
    """

    cutoff: int
    summary: str
    message: str
    archive_refs: list[str]
    generation: int
    size_after: int


class CompactionState(AgentState):
    """The compaction record, kept out of the graph's input and output."""

    inqtrix_compaction: NotRequired[
        Annotated[CompactionRecord | None, OmitFromSchema(input=True, output=True)]
    ]


@dataclass(frozen=True)
class CompactionPlan:
    """What the next model call sees, and whether it compacts first.

    Attributes:
        view: The messages the model sees without a new compaction.
        tokens: Tokens of that view, counted like the trigger.
        compact: Whether this call compacts.
        stalled: The view crossed the trigger, but nothing new can be evicted.
        cutoff: Index of the first state message the new view keeps.
        evicted: State messages a compaction now moves into the archive, verbatim.
        summarized: The same messages without the view-only reference links.
    """

    view: list[Any]
    tokens: int
    compact: bool
    stalled: bool = False
    cutoff: int = 0
    evicted: tuple[Any, ...] = ()
    summarized: tuple[Any, ...] = ()


def count_view_tokens(messages: list[Any], system_message: Any = None, tools: Any = None) -> int:
    """Approximate input tokens of one model call: tool schemas, system, messages.

    The one count for the compaction trigger, its shrink check and the input
    budget of the model call, so the three never disagree near a boundary.
    """
    from langchain_core.utils.function_calling import convert_to_openai_tool

    schemas = [convert_to_openai_tool(tool) for tool in tools or []]
    overhead = count_tokens_approximately(
        [SystemMessage(content=json.dumps(schemas, ensure_ascii=False))]
        + ([system_message] if system_message else [])
    )
    return overhead + count_tokens_approximately(messages)


def view_counter(system_message: Any = None, tools: Any = None) -> Callable[[list[Any]], int]:
    """:func:`count_view_tokens` for many views of one call; the schemas count once."""
    overhead = count_view_tokens([], system_message, tools)
    return lambda messages: overhead + count_tokens_approximately(messages)


def safe_cutoff(messages: list[Any], keep: int) -> int:
    """Index from which the newest ``keep`` messages stay, never splitting a tool call.

    A cutoff on a tool result moves back to the model turn that asked for it,
    so call and results stay together; without that turn it moves past the
    results. Returns 0 when there is nothing to cut.
    """
    if len(messages) <= keep:
        return 0
    cutoff = len(messages) - keep
    # A burst of user updates can be longer than the ordinary retention
    # window. Keep the whole unanswered turn until a model reply is saved.
    fresh = False
    for pos in range(len(messages) - 1, -1, -1):
        if isinstance(messages[pos], AIMessage):
            if fresh:
                cutoff = min(cutoff, pos)
            break
        if is_hint(messages[pos]):
            fresh = True
    else:
        if fresh:
            return 0
    if not isinstance(messages[cutoff], ToolMessage):
        return cutoff
    call_ids: set[str] = set()
    index = cutoff
    while index < len(messages) and isinstance(messages[index], ToolMessage):
        if messages[index].tool_call_id:
            call_ids.add(messages[index].tool_call_id)
        index += 1
    for position in range(cutoff - 1, -1, -1):
        message = messages[position]
        if isinstance(message, AIMessage) and message.tool_calls:
            if call_ids & {call.get("id") for call in message.tool_calls if call.get("id")}:
                return position
    return index


def compacted_view(messages: list[Any], record: CompactionRecord | None, scope: RereadScope) -> list[Any]:
    """The messages a model call sees after the latest compaction."""
    if not record:
        return list(messages)
    pairs = dict.fromkeys(
        pair
        for message in messages[:record["cutoff"]]
        if isinstance(message, ToolMessage) and not failed_tool_message(message)
        for pair in scope.texts.evidence_pairs(message)
    )
    parts = (record["message"], evidence_note(pairs), scope.summary_hints)
    summary = HumanMessage(
        content="\n\n".join(filter(None, parts)),
        additional_kwargs={COMPACTION_SUMMARY_FLAG: record["generation"]},
    )
    return [summary, *messages[record["cutoff"]:]]


def tool_calls_by_id(messages: list[Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    """Name and arguments of every tool call in *messages*, by call id."""
    calls: dict[str, tuple[str, dict[str, Any]]] = {}
    for message in messages:
        if isinstance(message, AIMessage):
            for call in message.tool_calls or []:
                if call.get("id"):
                    calls[call["id"]] = (str(call.get("name") or ""), dict(call.get("args") or {}))
    return calls


class Reread(NamedTuple):
    """How the model reads a cleared tool result again: the tool, and the call."""

    tool: str
    hint: str


@dataclass(frozen=True)
class RereadScope:
    """What a placeholder may point to in one model call.

    Attributes:
        archive_prefix: The run archive whose parts a placeholder may name.
        tools: The tools the call offers; a placeholder names only one of them.
        texts: How the run's catalog names the way back to its archive.
        summary_hints: This segment's document headers and search hint for the current model view.
    """

    archive_prefix: str
    tools: frozenset[str]
    texts: RuntimeTexts
    summary_hints: str = ""


def tool_names(tools: Any) -> frozenset[str]:
    """Names of the tools a model call offers, in either form a request holds them."""
    names = set()
    for tool in tools or []:
        if isinstance(tool, dict):
            names.add(str(tool.get("name") or (tool.get("function") or {}).get("name") or ""))
        else:
            names.add(str(getattr(tool, "name", "") or ""))
    return frozenset(names - {""})


def reread_scope(request: Any) -> RereadScope:
    """What the placeholders of one model call may point to: the offered tools the activated skills allow now.

    A skill's tool list refuses at the call, not in the offer: a placeholder that named a tool it
    refuses would point the model at a call it cannot make while the skill is active.
    """
    ctx = request.runtime.context
    offered = tool_names(request.tools)
    return RereadScope(
        archive_prefix(ctx.execution.run_id),
        frozenset(name for name in offered if ctx.product.skill_allows(name)),
        ctx.texts,
    )


def archive_reread(texts: RuntimeTexts, artifact_id: str) -> Reread:
    """The way back to a tool result the run archive keeps in full."""
    return Reread(texts.archive_reader, f"Full text: {texts.archive_pointer(artifact_id)}.")


def unwritten_section(prefix: str) -> str:
    """A section id as long as the archive's own, to size a pointer before anything is written."""
    return f"{prefix}_{'0' * 20}"


def rereadable_original(
    message: Any, calls: dict[str, tuple[str, dict[str, Any]]], scope: RereadScope
) -> Reread | None:
    """How the model reads a tool result again, or ``None`` when it cannot.

    Two kinds of results can be read again: a result the run archive keeps
    in full, which names its archive part in its own last line, and a window
    of a source whose every coverage record names the version it read, which
    the same call reads again. Either way the reading tool must be one this
    call offers.
    """
    artifact_id = archived_result_id(message_text(message), scope.archive_prefix)
    if artifact_id:
        return archive_reread(scope.texts, artifact_id) if scope.texts.archive_reader in scope.tools else None
    artifact = getattr(message, "artifact", None)
    if not isinstance(artifact, dict) or SOURCE_COVERAGE not in artifact:
        return None
    records = coverage_records_from_artifact(artifact)
    call = calls.get(getattr(message, "tool_call_id", "") or "")
    if not records or not call or not all(record.version for record in records):
        return None
    name, args = call
    if name not in scope.tools:
        return None
    arguments = neutralize_fence_delimiters(
        ", ".join(f"{key}={json.dumps(value, ensure_ascii=False)}" for key, value in sorted(args.items()))
    )
    versions = ", ".join(dict.fromkeys(record.version for record in records))
    return Reread(name, f"Read it again with {name}({arguments}); it read source version {versions}.")


def evidence_note(pairs: Iterable[tuple[str, str]]) -> str:
    """Format registered labels with their ids in the run's label space."""
    listed = ", ".join(f"[{label}] = {rid}" for label, rid in pairs)
    return f"Run evidence: {listed}." if listed else ""


def placeholder_for(message: Any, reread: str, texts: RuntimeTexts, *, seen: bool = True) -> Any:
    """A cleared tool result: how to read it again, and the evidence it listed.

    A result the model has not seen yet names no evidence, so nothing of it is
    cited before it is read.
    """
    name = message.name or "a tool"
    if seen:
        pairs = texts.evidence_pairs(message)
        text = f"[Result of {name} cleared from this view to save input. {reread}"
    else:
        text = f"[Result of {name} not shown: the input would not fit with it, and you have not seen it yet. {reread}"
        pairs = ()
    bare = text + "]"
    return message.model_copy(
        update={
            "content": text + " " + evidence_note(pairs) + "]" if pairs else bare,
            "additional_kwargs": {**message.additional_kwargs, CLEARED_RESULT_FLAG: bare},
        }
    )


def clearing_threshold(trigger: int) -> int:
    """View size from which stage one clears; 0, like the trigger, disables it."""
    return min(CLEAR_TRIGGER_TOKENS, trigger) if trigger > 0 else 0


def clear_tool_results(
    view: list[Any],
    calls: dict[str, tuple[str, dict[str, Any]]],
    *,
    threshold: int,
    count: Callable[[list[Any]], int],
    scope: RereadScope,
    keep: int = CLEAR_KEEP,
) -> list[Any]:
    """Stage one: tool results the model has answered give way to placeholders.

    Below *threshold*, counted on the view before clearing, the view stays
    as it is. From it on every result gives way except the newest *keep*
    results, results the model has not answered yet, results that carry the
    user's words or instructions in force, and results that cannot be read
    again. The view before clearing only grows until the next summary, so
    the cleared set only grows too: each turn changes the view only where a
    result leaves the newest few, and the cached prompt up to there holds.
    """
    if threshold <= 0 or count(view) < threshold:
        return view
    answered = max((index for index, message in enumerate(view) if isinstance(message, AIMessage)), default=-1)
    results = [
        index
        for index, message in enumerate(view)
        if isinstance(message, ToolMessage)
        and message.name not in NEVER_CLEARED_TOOLS
        and not message.additional_kwargs.get(CLEARED_RESULT_FLAG)
    ]
    newest = set(results[-keep:]) if keep > 0 else set()
    cleared = list(view)
    for index in results:
        if index > answered or index in newest or failed_tool_message(view[index]):
            continue
        reread = rereadable_original(view[index], calls, scope)
        if reread:
            cleared[index] = placeholder_for(view[index], reread.hint, scope.texts)
    return cleared


def visible_view(
    messages: list[Any],
    record: CompactionRecord | None,
    *,
    trigger: int,
    count: Callable[[list[Any]], int],
    scope: RereadScope,
) -> list[Any]:
    """What a model call sees: the latest compaction's view after stage one."""
    return clear_tool_results(
        compacted_view(messages, record, scope),
        tool_calls_by_id(messages),
        threshold=clearing_threshold(trigger),
        count=count,
        scope=scope,
    )


def plan_compaction(
    messages: list[Any],
    record: CompactionRecord | None,
    *,
    trigger: int,
    keep: int,
    scope: RereadScope,
    hold: int = 0,
    count: Callable[[list[Any]], int] = count_view_tokens,
) -> CompactionPlan:
    """Decide whether the next model call compacts, and what it would evict.

    Args:
        messages: The run's state messages, never rewritten.
        record: The latest compaction, or ``None``.
        trigger: Tokens of the view at which a compaction starts; 0 disables
            both stages.
        keep: Newest messages a compaction keeps verbatim.
        scope: What a placeholder of stage one may point to.
        hold: Tokens below which this segment does not try again after a
            compaction that did not shrink the view.
        count: Token count of a view, the trigger's count.
    """
    view = visible_view(messages, record, trigger=trigger, count=count, scope=scope)
    tokens = count(view)
    if trigger <= 0:
        return CompactionPlan(view=view, tokens=tokens, compact=False)
    threshold = max(trigger, hold)
    if record:
        threshold = max(threshold, record["size_after"] + regrowth(trigger))
    if tokens < threshold:
        return CompactionPlan(view=view, tokens=tokens, compact=False)
    prior = record["cutoff"] if record else 0
    cutoff = max(prior, safe_cutoff(messages, keep))
    if cutoff <= prior:
        # Only the kept part is left above the trigger: a summary would
        # condense nothing new and lose the archive pointer.
        return CompactionPlan(view=view, tokens=tokens, compact=False, stalled=True)
    start = 1 if record else 0
    return CompactionPlan(
        view=view,
        tokens=tokens,
        compact=True,
        cutoff=cutoff,
        evicted=tuple(messages[prior:cutoff]),
        summarized=tuple(
            item.model_copy(update={"content": bare})
            if isinstance(item, ToolMessage) and (bare := item.additional_kwargs.get(CLEARED_RESULT_FLAG))
            else item
            for item in view[start : start + cutoff - prior]
        ),
    )


def regrowth(trigger: int) -> int:
    """Tokens a view must grow by before another compaction is tried."""
    return max(1, int(trigger * COMPACTION_REGROWTH_FRACTION))


def condensed_conversation(prior: str, evicted: tuple[Any, ...]) -> str:
    """The history a compaction condenses, as the summary model reads it: the prior summary first."""
    conversation = list(evicted)
    if prior:
        conversation.insert(0, HumanMessage(content="Summary of the conversation before this part:\n" + prior))
    return get_buffer_string(conversation, format="xml")


def loaded_skills(messages: list[Any], loaders: frozenset[str]) -> list[str]:
    """The instructions of every skill the model loaded, verbatim, oldest first.

    Only the result of a tool in *loaders* (the segment's ``texts.skill_loaders``) loads a skill. A
    refused load loaded nothing; restated as an instruction that still applies, it would contradict
    the run's state.
    """
    from inqtrix.harness.contracts.markers import loaded_skill_result

    return [message_text(message) for message in messages if loaded_skill_result(message, loaders)]


def warn_if_the_assignment_crowds_the_trigger(assignment: str, trigger: int) -> None:
    """The assignment travels uncondensed; say when it takes half the trigger."""
    if trigger <= 0 or not assignment:
        return
    tokens = count_tokens_approximately([HumanMessage(content=assignment)])
    if tokens * 2 > trigger:
        log.warning(
            "The run's assignment (~%d tokens) takes more than half of the compaction "
            "trigger (%d tokens); it stays verbatim, so the run may compact on almost "
            "every turn.",
            tokens,
            trigger,
        )


def narration_id(generation: int, archive_refs: list[str]) -> str:
    """Stable id of the compaction's narration: its generation and first new section.

    A retry after a failure rebuilds the same state, so it reaches the same
    generation and, while the run-wide data in the transcript descriptor is
    unchanged, the same section; the desk then replaces the line in place
    instead of showing it twice.
    """
    first = archive_refs[0] if archive_refs else ""
    return f"ctx_{generation}_{hashlib.sha1(first.encode('utf-8')).hexdigest()[:8]}"


def _summary_text(reply: Any, model: str) -> str:
    """The summary from the model's reply, or a loud failure."""
    finish_reason = str((getattr(reply, "response_metadata", None) or {}).get("finish_reason") or "")
    if finish_reason in INCOMPLETE_FINISH_REASONS:
        if finish_reason == "content_filter":
            raise AgentStructuredOutputError(
                model, "context_compaction", "The provider filtered the compaction summary."
            )
        raise AgentModelCapacityError(
            model,
            "context_compaction",
            f"The compaction summary was cut off ({finish_reason}); nothing was compacted.",
            reason=ModelCapacityReason.OUTPUT_LIMIT,
        )
    calls = reply.tool_calls
    if len(calls) != 1 or calls[0]["name"] != CompactionSummary.__name__ or reply.invalid_tool_calls:
        raise AgentStructuredOutputError(
            model, "context_compaction", "Expected one structured conversation summary."
        )
    try:
        return CompactionSummary.model_validate(calls[0]["args"]).model_dump_json()
    except ValidationError:
        raise AgentStructuredOutputError(
            model, "context_compaction", "The conversation summary did not match its schema."
        ) from None


class InqtrixCompactionMiddleware(AgentMiddleware):
    """The kernel's one compaction: archived, folded, visible and loud.

    Everything per run comes from the segment's context (``runtime.context``): the trigger
    and the input budget from its model route (the compiled graph is shared across runs and
    models; a trigger of 0 disables it), the hold of a segment whose last compaction did not
    shrink the view and the one warning for a view that only its kept part fills from its
    counters, and the product's words and stores through its product side.
    """

    state_schema = CompactionState

    def __init__(self, *, keep_messages: int) -> None:
        super().__init__()
        self.keep_messages = int(keep_messages)

    @staticmethod
    def _trigger(ctx: SegmentContext) -> int:
        return int(ctx.route.context_trigger or 0)

    def _plan(self, request: Any, ctx: SegmentContext, scope: RereadScope) -> CompactionPlan:
        return plan_compaction(
            list(request.messages),
            request.state.get(COMPACTION_STATE),
            trigger=self._trigger(ctx),
            keep=self.keep_messages,
            scope=scope,
            hold=int(ctx.counters.compaction_hold_tokens or 0),
            count=view_counter(request.system_message, request.tools),
        )

    def _warn_stalled(self, ctx: SegmentContext, plan: CompactionPlan) -> None:
        if ctx.counters.compaction_stall_warned:
            return
        ctx.counters.compaction_stall_warned = True
        log.warning(
            "Kernel compaction skipped: only the newest messages are left above the trigger "
            "(%d tokens of view, trigger %d); nothing older is left to condense.",
            plan.tokens,
            self._trigger(ctx),
        )

    @staticmethod
    async def _archive(ctx: SegmentContext, evicted: tuple[Any, ...]) -> list[str]:
        from inqtrix.harness.contracts.model import public_message_dump

        try:
            reference = await ctx.product.keep_history(
                [public_message_dump(message) for message in evicted],
                "\n\n".join(f"[{getattr(message, 'type', '?')}] {message_text(message)}" for message in evicted),
            )
        except Exception as exc:
            raise AgentContextArchiveError(
                "Context archive is unavailable; the original history was preserved."
            ) from exc
        if not reference:
            raise AgentContextArchiveError("Context archive returned no readable reference.")
        return [reference]

    @staticmethod
    def _check_request(ctx: SegmentContext, prompt: str) -> None:
        budget = int(ctx.route.input_budget or 0)
        if budget and count_view_tokens([HumanMessage(content=prompt)], tools=[CompactionSummary]) > budget:
            raise AgentModelCapacityError(
                ctx.route.model or "kernel",
                "context_compaction",
                "The history to condense does not fit the model's input budget; nothing was compacted.",
                reason=ModelCapacityReason.CONTEXT_WINDOW,
            )

    def _fold(
        self,
        request: Any,
        ctx: SegmentContext,
        plan: CompactionPlan,
        summary: str,
        refs: list[str],
        clarifications: Sequence[Any],
    ) -> CompactionRecord:
        record = request.state.get(COMPACTION_STATE)
        messages = list(request.messages)
        archive_refs = [*(record["archive_refs"] if record else []), *refs]
        message = ctx.product.summary_message(
            assignment=run_assignment(messages),
            clarifications=clarifications,
            summary=summary,
            archive_refs=archive_refs,
            todos=request.state.get("todos"),
            skills=loaded_skills(messages[: plan.cutoff], ctx.texts.skill_loaders),
        )
        return {
            "cutoff": plan.cutoff,
            "summary": summary,
            "message": message,
            "archive_refs": archive_refs,
            "generation": (record["generation"] if record else 0) + 1,
            "size_after": 0,
        }

    def _view_after(
        self, request: Any, ctx: SegmentContext, new: CompactionRecord, scope: RereadScope
    ) -> tuple[list[Any], int]:
        """The view a call would see after *new*, and its size."""
        count = view_counter(request.system_message, request.tools)
        view = visible_view(
            list(request.messages),
            new,
            trigger=self._trigger(ctx),
            count=count,
            scope=scope,
        )
        return view, count(view)

    def _hold(self, ctx: SegmentContext, plan: CompactionPlan) -> None:
        ctx.counters.compaction_hold_tokens = plan.tokens + regrowth(self._trigger(ctx))

    def _can_shrink(
        self,
        request: Any,
        ctx: SegmentContext,
        plan: CompactionPlan,
        clarifications: Sequence[Any],
        scope: RereadScope,
    ) -> bool:
        """Whether a summary could shrink the view: the summary message without one must.

        Checked before the archive and the paid call, so a compaction that
        cannot land costs neither; the segment then holds as after one that
        did not shrink.
        """
        warn_if_the_assignment_crowds_the_trigger(run_assignment(list(request.messages)), self._trigger(ctx))
        floor = self._fold(
            request, ctx, plan, "", [unwritten_section(archive_prefix(ctx.execution.run_id))], clarifications
        )
        _, size = self._view_after(request, ctx, floor, scope)
        if size < plan.tokens:
            return True
        self._hold(ctx, plan)
        log.warning(
            "Kernel compaction would not shrink the view even without a summary (%d tokens "
            "before, %d after); no summary is requested, the uncompacted view goes out and this "
            "segment waits for %d tokens.",
            plan.tokens,
            size,
            ctx.counters.compaction_hold_tokens,
        )
        return False

    def _settle(
        self, request: Any, ctx: SegmentContext, plan: CompactionPlan, new: CompactionRecord, scope: RereadScope
    ) -> list[Any] | None:
        """The new view, or ``None`` when it would not be smaller than the old one.

        A compaction that shrinks the view ends the hold an earlier one left.
        """
        view, size = self._view_after(request, ctx, new, scope)
        if size >= plan.tokens:
            self._hold(ctx, plan)
            log.warning(
                "Kernel compaction did not shrink the view (%d tokens before, %d after); the "
                "uncompacted view goes out and this segment waits for %d tokens.",
                plan.tokens,
                size,
                ctx.counters.compaction_hold_tokens,
            )
            return None
        ctx.counters.compaction_hold_tokens = 0
        new["size_after"] = size
        return view

    async def _emit(
        self, ctx: SegmentContext, before: CompactionRecord | None, new: CompactionRecord, refs: list[str]
    ) -> None:
        payload = {
            "archive_artifact_id": refs[0],
            "archive_section_ids": list(refs),
            "generation": new["generation"],
            "messages_summarized": new["cutoff"] - (before["cutoff"] if before else 0),
            "summary_chars": len(new["summary"]),
            "trigger_tokens": self._trigger(ctx),
        }
        log.info(
            "Kernel context compacted: %d messages summarized (generation %d, archive %s, "
            "trigger %d tokens).",
            payload["messages_summarized"],
            new["generation"],
            refs[0],
            self._trigger(ctx),
        )
        await ctx.product.aemit(CONTEXT_COMPACTED_EVENT, payload)
        # The line says how much went where: the count, and the archive part as what it is about.
        await ctx.narrate(
            narration_id=narration_id(new["generation"], refs),
            kind="change",
            template_key="kernel_context_compacted",
            params={"count": payload["messages_summarized"]},
            related=(RelatedKey(kind="entity", key=refs[0]),),
        )

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        ctx = request.runtime.context
        scope = reread_scope(request)
        fetched = False
        if request.state.get(COMPACTION_STATE):
            hints, fetched = await ctx.product.summary_hints(scope.tools, refresh=False)
            scope = replace(scope, summary_hints=hints)
        plan = self._plan(request, ctx, scope)

        async def send(view: list[Any], tokens: int) -> Any:
            # The call's trace shows this count beside the input the provider reports.
            with ctx.product.counted_input(tokens):
                return await handler(request.override(messages=view))

        if plan.stalled:
            self._warn_stalled(ctx, plan)
        if not plan.compact:
            return await send(plan.view, plan.tokens)
        answering = current_budget_purpose() is BudgetPurpose.ANSWER
        if answering:
            remaining = current_budget_guard().headroom(BudgetMeter.MODEL_CALLS)
            if remaining is not None and remaining < 2:
                return await send(plan.view, plan.tokens)
        # Read from the control store, once per compaction: the record keeps
        # the user's own words apart from the wording of a chosen option,
        # which a transcript of the answered questions does not.
        clarifications = await ctx.product.clarifications()
        if not fetched:
            hints, _ = await ctx.product.summary_hints(scope.tools, refresh=True)
            scope = replace(scope, summary_hints=hints)
        if not self._can_shrink(request, ctx, plan, clarifications, scope):
            return await send(plan.view, plan.tokens)
        before = request.state.get(COMPACTION_STATE)
        prompt = ctx.product.summary_request(
            condensed_conversation(before["summary"] if before else "", plan.summarized)
        )
        self._check_request(ctx, prompt)
        # The model turn's progress says that it compacts until the summary is folded.
        turn = current_progress()
        if turn is not None:
            turn.update(stage=COMPACTING_STAGE)
        # Strictly one after the other: a failed archive must not leave a
        # paid summary call running beside it.
        refs = await self._archive(ctx, plan.evicted)
        try:
            with ctx.product.summary_call():
                # Keep the summary out of the run's live answer stream.
                model = request.model.bind_tools([CompactionSummary], tool_choice="required")
                reply = await model.ainvoke(prompt, config={"tags": [TAG_NOSTREAM]}, stream=False)
        except BudgetExhausted as exc:
            if not answering or exc.meter is not BudgetMeter.MODEL_CALLS:
                raise
            if turn is not None:
                turn.update(stage=THINKING_STAGE)
            return await send(plan.view, plan.tokens)
        new = self._fold(request, ctx, plan, _summary_text(reply, ctx.route.model or "kernel"), refs, clarifications)
        view = self._settle(request, ctx, plan, new, scope)
        if turn is not None:
            turn.update(stage=THINKING_STAGE)
        if view is None:
            return await send(plan.view, plan.tokens)
        response = await send(view, new["size_after"])
        await self._emit(ctx, before, new, refs)
        return ExtendedModelResponse(
            model_response=response, command=Command(update={COMPACTION_STATE: new})
        )


def run_assignment(messages: Any) -> str:
    """The run's assignment: its thread's leading messages, verbatim.

    Everything before the first model turn — the first user message and
    the skill block the skill middleware adds before the first call. Read
    from the thread state, which compaction never mutates, so every
    compaction of a run finds the same assignment, never a prior summary.
    """
    lead: list[str] = []
    for message in messages or []:
        if getattr(message, "type", "") == "ai":
            break
        if getattr(message, "type", "") == "human" and not is_hint(message):
            text = message_text(message).strip()
            if text:
                lead.append(text)
    return "\n\n".join(lead)


def message_text(message: Any) -> str:
    """Plain text of a LangChain message (string or content blocks)."""
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(block.get("text", "")) if isinstance(block, dict) else str(block)
            for block in content
        )
    return str(content or "")
