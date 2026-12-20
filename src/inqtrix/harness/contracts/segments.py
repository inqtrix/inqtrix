"""What one run segment is bound to, and what its body leaves for the segment's end.

A dispatch binds every segment it starts (:class:`SegmentBinding`). The body fills the
binding's :class:`SegmentClosing`; the run service's outermost frame runs it once,
after the segment's terminal write, also when the body raised. A stop of the run sets
its :class:`CancelSignal`; the frame then stops the body through :class:`BodyStop`.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from contextlib import AbstractContextManager
from typing import Any, Literal, NoReturn, Protocol

from inqtrix.harness.contracts.context import ExecutionContext, SegmentProgress
from inqtrix.harness.contracts.events import MessageRef, TurnOutcome
from inqtrix.harness.contracts.model import ModelRoute
from inqtrix.harness.contracts.narration import NarrationKind, RelatedKey
from inqtrix.harness.contracts.operations import GateState, PreviewContext
from inqtrix.harness.contracts.ports import InputInboxPort
from inqtrix.harness.contracts.sources import SourceCoverageRecord
from inqtrix.harness.contracts.workflows import PhaseReporter

#: How long the frame waits for the rest of a segment's end. The rest goes on after
#: that; the worker's drain and the API's shutdown wait for it.
FINALIZE_TIMEOUT_SECONDS = 10.0


class CancelSignal(threading.Event):
    """The one cancel entry of a run: set from any thread, heard on the process loop.

    The places that stop a run set it as they always set the run's cancel event. Its
    ``set`` also hands every watcher to the loop the watcher came from, once.
    """

    def __init__(self) -> None:
        super().__init__()
        self._watch_lock = threading.Lock()
        self._watchers: list[tuple[asyncio.AbstractEventLoop, Callable[[], None]]] = []

    def set(self) -> None:
        with self._watch_lock:
            super().set()
            watchers, self._watchers = self._watchers, []
        for loop, watcher in watchers:
            # A loop that has closed runs nothing any more; the stop has nothing left to reach.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(watcher)

    def watch(self, watcher: Callable[[], None]) -> Callable[[], None]:
        """Call *watcher* on the running loop once the signal is set; returns what ends the watch."""
        loop = asyncio.get_running_loop()
        entry = (loop, watcher)
        with self._watch_lock:
            if not self.is_set():
                self._watchers.append(entry)
                return lambda: self._unwatch(entry)
        loop.call_soon(watcher)
        return lambda: None

    def _unwatch(self, entry: tuple[asyncio.AbstractEventLoop, Callable[[], None]]) -> None:
        with self._watch_lock:
            if entry in self._watchers:
                self._watchers.remove(entry)


class BodyStop:
    """Stops a segment's body on the process loop once its run's signal is set.

    The frame binds the body's task and calls the stop from the signal. A body that waits
    on the transition lane is not cancelled there: the lane's thread reads the signal
    itself, and the stop follows when the body leaves the lane.

    Attributes:
        requested: The stop cancelled the body; the frame ends the segment as stopped.
    """

    def __init__(self) -> None:
        self._body: asyncio.Task[Any] | None = None
        self._lanes = 0
        self._deferred = False
        self.requested = False

    def bind(self, body: asyncio.Task[Any]) -> None:
        """Make *body* the task this stop cancels."""
        self._body = body

    def __call__(self) -> None:
        body = self._body
        if body is None or body.done() or self.requested:
            return
        if self._lanes:
            self._deferred = True
            return
        self.requested = True
        body.cancel()

    @contextlib.contextmanager
    def on_legacy_lane(self) -> Iterator[None]:
        """Mark the body as waiting on the transition lane while the block runs."""
        self._lanes += 1
        try:
            yield
        finally:
            self._lanes -= 1
            if not self._lanes and self._deferred:
                self._deferred = False
                self()


@dataclass
class SegmentClosing:
    """What a body leaves for the end of its segment.

    Attributes:
        events: The segment's event emitter (see the field).
        latest_sequence: Highest stored sequence the segment has observed.
        open_calls: Ends the calls, and a progress line, a stopped body had started
            and not ended.
        outcome_record: Sends the run's outcome record for a stop, with its ``final``,
            before the frame's terminal write: the run's event log ends with that write.
        stopped_answer: Gives, after a stop, the text of the answer the segment's answer
            writer was writing, through the run's reader guard; empty where it wrote none
            or its turn called a tool. The frame keeps it as the run's interrupted answer.
        close_thread: Ends the body's thread once the run's terminal write has landed:
            the transcript first, where the segment has not archived one, then the
            checkpoint.
    """

    events: Any = None
    """The segment's event emitter, set where the segment opens; the frame writes what it still
    holds and ends its flusher with the segment."""
    latest_sequence: int = 0
    progress: Callable[[bool], Awaitable[None]] | None = None
    """Ends the segment's progress, set where the segment opens, or where a run without model turns
    sends its finished answer: what still waits goes out and the sender stops; with ``True`` the run
    has ended, its progress state goes with it, and its answer stream runs out shortly after."""
    open_calls: Callable[[], Awaitable[None]] | None = None
    outcome_record: Callable[[str], Awaitable[None]] | None = None
    stopped_answer: Callable[[], str] | None = None
    close_thread: Callable[[], Awaitable[None]] | None = None
    full_answer: bool = False
    """Only a finished conversation with settled inputs can authorize a follow-up."""

    def landed(self, sequence: int) -> None:
        """Advance the anchor for live frames only after the durable write succeeds."""
        self.latest_sequence = max(self.latest_sequence, sequence)


@dataclass(frozen=True, slots=True)
class ProgressRoute:
    """Where the progress of a run's segments goes, as the run's claim read it.

    Attributes:
        tenant_id: The tenant the run's store keys its viewers under.
        ancestor_run_ids: The run's ancestors on its locked path, the parent first: its progress
            reaches each of them too.
        incognito: Whether the run is incognito: its progress then carries no titles and references.
    """

    tenant_id: str
    ancestor_run_ids: tuple[str, ...] = ()
    incognito: bool = False


CHECKPOINT_CLAIM = "__inqtrix_claim"
"""Private call configuration, excluded from checkpoint and trace metadata."""


@dataclass(frozen=True, slots=True)
class CheckpointClaim:
    """The thread and the dispatch attempt that can advance its durable state."""

    tenant_id: str
    run_id: str
    attempt: int


@dataclass(frozen=True)
class SegmentBinding:
    """What the dispatch and its claim say about one execution segment.

    Attributes:
        segment_id: The segment's stable id.
        attempt: The claim attempt of a durable run; the segment's count in the
            memory store.
        fence_attempt: The attempt a write must still hold; ``None`` where the
            run cannot be reclaimed.
        authority: The awaited authority probe of the segment. It checks the
            run also without an actor.
        note_loaded_skills: Hands the probe the skills earlier segments loaded,
            by revision; where another editor continues the run, it rechecks
            them for both subjects.
        progress_route: Where the segment's progress goes, as the claim read it
            from the run; ``None`` where no claim named it, and the segment then
            sends no progress.
        closing: What the body leaves for the end of the segment.
        stop: Stops the segment's body when its run is cancelled.
    """

    segment_id: str
    attempt: int
    fence_attempt: int | None
    authority: Callable[[], Awaitable[None]] = field(repr=False, compare=False)
    note_loaded_skills: Callable[[Mapping[str, int]], None] = field(repr=False, compare=False)
    progress_route: ProgressRoute | None = None
    closing: SegmentClosing = field(default_factory=SegmentClosing, repr=False, compare=False)
    stop: BodyStop = field(default_factory=BodyStop, repr=False, compare=False)


class Narrate(Protocol):
    """Writes one transcript line of the run: a template of the surface with its parameters
    (:class:`~inqtrix.harness.contracts.narration.NarrationPayload`), and what the line is about."""

    async def __call__(
        self,
        *,
        narration_id: str,
        kind: NarrationKind,
        template_key: str,
        params: Mapping[str, int | str] | None = None,
        related: Sequence[RelatedKey] = (),
        final: bool = True,
    ) -> None: ...


@dataclass(slots=True)
class SegmentCounters:
    """What a segment counts while it runs, on its loop: one state, which the product shares.

    ``compaction_hold_tokens`` is the view size below which the segment does not compact again,
    and ``compaction_stall_warned`` whether it already warned that a compaction could not shrink
    the view. The rest is what the stream of the segment's graph has counted and written.
    """

    compaction_hold_tokens: int = 0
    compaction_stall_warned: bool = False
    tool_calls_used: int = 0
    """All model-requested tool calls committed in the checkpoint, including non-source tools."""
    emitted_tool_start_ids: dict[str, str] = field(default_factory=dict)
    emitted_tool_finish_ids: set[str] = field(default_factory=set)
    """Logical tool invocations already represented in the durable event
    stream. Starts retain the tool name by invocation ID because middleware
    replies can omit it. Seeded from the checkpoint before every segment so approval,
    clarification, and child-wait resumes do not replay start/finish events."""
    tool_call_ordinals: dict[str, int] = field(default_factory=dict)
    """Each counted call's position in the run's sequence of calls, by
    invocation ID, taken when its start is emitted. Its finish event carries
    it: the counter in the finish snapshot says how many calls settled, not
    which one this is, and a batch of parallel calls shares one counter.
    Live only; a role never parks, and a resumed segment's earlier calls
    have settled already."""
    todo_in_progress_index: int | None = None
    """Index of the first ``in_progress`` item of the LAST emitted todo
    list; every following ``tool.started`` carries it as ``todo_index``
    so the transcript can fold tool rows under the todo they served."""


@dataclass(frozen=True, slots=True)
class SufficiencyAdvice:
    """The product's advice on the evidence before the next model turn, and the evidence state it judged."""

    text: str
    tool_uses: int


class AttemptBudget(Protocol):
    """The provider attempts one model step may spend, shared by the transport's retries and the runtime's repairs."""

    used: int
    """The attempts spent so far; a call that did not count its attempt itself counts it here."""

    max_attempts: int
    """The attempts the step may spend in all."""

    admissions: int
    """Entries into managed admission, including waits that never reach the provider."""

    @property
    def remaining(self) -> int:
        """The attempts left."""
        ...

    def check(self) -> None:
        """Raise when the step's time is up or its attempts are spent."""
        ...


class SegmentProduct(Protocol):
    """What the product gives a segment's runtime: its services and words, never its types.

    The runtime reads the product only through these members; everything else of the product's
    state stays the product's.
    """

    def earlier_user_text(self) -> str:
        """The user-authored projection of the history, never a rendered prompt."""
        ...

    def skill_allows(self, tool_name: str) -> bool:
        """Whether the activated skills let the segment call *tool_name* now."""
        ...

    async def aemit(self, event_type: str, payload: dict[str, Any]) -> None:
        """Write one event of the run."""
        ...

    async def acheck_abort(self) -> None:
        """Stop the segment at a model call: a stop, then a revoked source."""
        ...

    async def acheck_source_authority(self) -> None:
        """Check again that the conversation sources the segment read are still authorized; raises if not."""
        ...

    async def require_tool_allowed(self, tool_name: str) -> None:
        """Refuse *tool_name* where the segment's rules do not let it run; raises ``PermissionError``."""
        ...

    def source_receipt(self) -> dict[str, Any]:
        """What the segment read of conversation sources, as its checkpoint keeps it."""
        ...

    async def keep_result(self, encoded: Mapping[str, Any]) -> str:
        """Keep one tool result that leaves the model's view in the run archive, in its public form; the part's id."""
        ...

    async def judge_sufficiency(self, judged: Sequence[int]) -> SufficiencyAdvice | None:
        """The advice on the evidence so far, or ``None``; *judged* are the states advised before."""
        ...

    def preview_context(self) -> PreviewContext:
        """What the preview of a tool row may read of the run: its id, its reader's language, the titles it knows."""
        ...

    def absorb_coverage(self, records: Sequence[SourceCoverageRecord]) -> None:
        """Take what one new tool result read of its sources into the run's ledger of what was covered."""
        ...

    def counted_input(self, tokens: int) -> AbstractContextManager[None]:
        """Let the model call inside the block carry the runtime's own count of its input, for the trace."""
        ...

    def summary_call(self) -> AbstractContextManager[Any]:
        """Let the model call inside the block bill, trace and retry as the summary of a compaction."""
        ...

    def attempt_scope(self, deadline: float) -> AbstractContextManager[AttemptBudget]:
        """The attempt budget of one model step, bound for the block: the one already bound, else a new one
        that ends at *deadline* (``time.monotonic()``)."""
        ...

    def hold_back(self, text: str) -> int:
        """How many characters at the end of *text* wait for the text that follows: the longest end that may still
        become a citation label or an identifier the run's reader guard knows."""
        ...

    def guard_reader_text(self, text: str) -> str:
        """*text* as a reader of the run may see it: the run's one reader guard, which replaces every identifier the
        user did not write with a visible marker."""
        ...

    def gate_state(self, knowledge_search_tool: str) -> GateState:
        """What an approval rule reads of the segment: its grants, its picked scope, its documents."""
        ...

    shown_gate: tuple[frozenset[str], frozenset[str]] | None
    """The calls the parked turn's card showed, and those it asked about; ``None`` on a fresh turn."""

    not_asked: set[str]
    """Calls of the resumed turn that a rule gates by now and nobody was asked about: held back."""

    async def clarifications(self) -> Sequence[Any]:
        """The run's clarification rounds as the run keeps them, newest first."""
        ...

    async def keep_history(self, encoded: Sequence[Mapping[str, Any]], text: str) -> str:
        """Keep the messages a compaction takes out of the view in the run archive; the part's id.

        *encoded* are their public forms, *text* how they read, one ``[role] text`` block each.
        """
        ...

    async def summary_hints(self, tools: frozenset[str], *, refresh: bool) -> tuple[str, bool]:
        """Current reading options for a compacted view and whether this call read the session list."""
        ...

    def summary_request(self, conversation: str) -> str:
        """The request to the model that condenses *conversation*, the history a compaction takes out."""
        ...

    def summary_message(
        self,
        *,
        assignment: str,
        clarifications: Sequence[Any],
        summary: str,
        archive_refs: Sequence[str],
        todos: Any,
        skills: Sequence[str],
    ) -> str:
        """The message that stands for the compacted history in the model's view."""
        ...


class AnswerStream(Protocol):
    """The answer writer of a segment, as the stream of its graph feeds it: the text of each model turn of the root
    while the model writes it."""

    async def begin(self, message: MessageRef) -> None:
        """Begin an attempt of a message; what still waits of the one before goes out first."""
        ...

    def stream_answer_text(self, text: str) -> None:
        """Take the next text the model wrote in the message; it goes out bundled, through the run's reader guard."""
        ...

    async def end_turn(self, outcome: TurnOutcome) -> None:
        """End the message's turn with *outcome*: the rest goes out, the last frame names the outcome."""
        ...

    def close(self) -> None:
        """Stop sending; the stream of the segment has ended."""
        ...


class ToolSpan(Protocol):
    """The trace observation of one executed tool call, as the product writes it.

    The runtime says how the call ended; recording never raises and never changes the call.
    """

    def completed(self, output: Any) -> None:
        """The call answered; *output* is the content of its result."""
        ...

    def failed(self, reason: str | None, output: Any) -> None:
        """The call answered with a visible failure: *reason* is the failure prefix its text starts with,
        ``None`` where only its error status says so; *output* is the content of its result."""
        ...

    def parked(self) -> None:
        """The call waits for an answer; its resumed execution is a second observation with the same call id."""
        ...

    def cancelled(self) -> None:
        """A stop ended the call."""
        ...

    def budget_exceeded(self) -> None:
        """The run's token budget ended the call."""
        ...

    def error(self, exc: BaseException) -> None:
        """Any other exception ended the call."""
        ...

    def unreadable(self) -> None:
        """The call's result holds no message that answers it, so nothing says how it ended."""
        ...

    def passed(self, exception_name: str) -> None:
        """The call raised *exception_name*, neither an interrupt nor a failure, which passes unchanged."""
        ...


class ToolSpanRecorder(Protocol):
    """Where a segment's tool node observes the calls it executes; the product owns the trace and its content."""

    def tool_call(self, call: Mapping[str, Any], *, registered: bool) -> AbstractContextManager[ToolSpan | None]:
        """Open the observation of one executed *call* (its ``name``, ``args`` and ``id``) for the block.

        ``None`` where nothing records, and the call runs unobserved. A call of a tool that is not
        *registered* is the model's invention: its name and arguments reach the trace only as
        captured input.
        """
        ...


@dataclass(frozen=True, slots=True)
class GraphVariant:
    """One compiled kernel graph as the product names it: what is fixed when it is compiled.

    ``key`` tells the variant from every other across runs. ``autonomy`` decides its approval
    gates; a role, which ends with ``result_model``, gates nothing. ``keep_messages`` is the newest
    messages a compaction keeps (``None``: no compaction). ``inputs`` builds the variant's bound
    tools and its system prompt, only when the variant is compiled.
    """

    key: tuple[str, ...]
    autonomy: str
    result_model: type | None
    keep_messages: int | None
    inputs: Callable[[], tuple[Sequence[Any], str]] = field(repr=False, compare=False)


@dataclass(slots=True)
class ParkedInterrupt:
    """One interrupt a segment's thread is parked at, as the runtime hands it to the product.

    ``interrupt_id`` stays the same across re-entry; ``value`` is the interrupt as the framework
    holds it. ``kind`` (a clarification, a tool approval, a wait for children) and ``payload`` are
    read from it at first use, so an interrupt of an unknown form fails where the product reads it.
    ``shown()`` gives a tool approval's parked turn as two sets of call ids, all its calls and those
    its card showed; it raises where the turn does not hold the calls the card showed.
    """

    interrupt_id: str
    value: Any
    read: Callable[[Any], tuple[str, dict[str, Any]]] = field(repr=False, compare=False)
    read_shown: Callable[[Mapping[str, Any]], tuple[frozenset[str], frozenset[str]]] | None = field(
        default=None, repr=False, compare=False
    )
    _read: tuple[str, dict[str, Any]] | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def kind(self) -> str:
        return self._translated()[0]

    @property
    def payload(self) -> dict[str, Any]:
        return self._translated()[1]

    def shown(self) -> tuple[frozenset[str], frozenset[str]]:
        if self.read_shown is None:
            raise RuntimeError("Only an interrupt read from its thread's checkpoint knows the turn it parked.")
        return self.read_shown(self.payload)

    def _translated(self) -> tuple[str, dict[str, Any]]:
        if self._read is None:
            self._read = self.read(self.value)
        return self._read


@dataclass(frozen=True, slots=True)
class CheckpointView:
    """What a segment reads of its thread's last checkpoint, as plain data: what the product rehydrates from.

    ``values`` is the graph's state as it stands, its messages among them; a thread nothing ran on has
    none. ``step`` counts the super-steps the thread committed, ``pending`` names the nodes still to
    run, ``interrupts`` holds each interrupt the thread is parked at, and ``checkpoint_id`` names
    the checkpoint. ``requested_calls`` names every
    tool call the model requested on it, valid or not, in order.
    """

    values: Mapping[str, Any]
    step: int = 0
    pending: tuple[str, ...] = ()
    interrupts: tuple[ParkedInterrupt, ...] = ()
    checkpoint_id: str = ""
    requested_calls: tuple[str, ...] = ()

    def tool_calls(self, uncounted: frozenset[str] = frozenset()) -> int:
        """The tool calls the model requested on the thread, those named in *uncounted* aside."""
        return sum(1 for name in self.requested_calls if name not in uncounted)


@dataclass(frozen=True, slots=True)
class SegmentOutcome:
    """How a segment's stream ended, as the product reads it.

    ``completed`` and ``parked`` (with the ``interrupts`` it stopped at) end a stream that ran its
    course. ``limit`` names the limit that stopped it in ``limit_kind``: ``budget`` or
    ``tool_calls`` with the calls ``attempted`` and the ``batch_size`` of the turn that overflowed.
    ``schema_invalid`` is a role's typed result the model could not deliver, ``failed`` any other
    ``error``. ``held`` ends a segment before it runs: the product's ``restore`` returned the value
    the outcome hands back unread in ``held``. ``thread`` reads the view of the segment's thread as
    it stands then.
    """

    kind: Literal["completed", "parked", "limit", "schema_invalid", "failed", "held"]
    thread: Callable[[], Awaitable[CheckpointView]] = field(repr=False, compare=False)
    interrupts: tuple[ParkedInterrupt, ...] = ()
    limit_kind: Literal["tool_calls", "budget"] | None = None
    attempted: int = 0
    batch_size: int = 0
    error: BaseException | None = field(default=None, repr=False, compare=False)
    held: Any = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class SegmentLimits:
    """The limits a segment's calls are held to, read when a call is made, never compiled in.

    ``tool_call_limit`` is the run-wide count of tool calls the run may make, a raised limit
    included; the graph that enforces it is the same for every limit.
    """

    tool_call_limit: int
    max_concurrency: int
    tool_caps: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class RuntimeTexts:
    """The words of the runtime that the product decides: the way back to the run archive, the labels of evidence,
    and the tools whose result loads a skill.

    ``archive_reader`` is the tool that reads the run archive, as the catalog names it, and empty
    where the run offers none; ``archive_pointer`` writes the call of that tool for one part.
    ``evidence_pairs`` looks up a trusted result's reference ids in the current run. A placeholder
    can name its evidence without interpreting a source title. ``skill_loaders``
    are the tools the catalog trusts with ``TrustedArtifact.SKILL_ACTIVATION``: only their result
    counts as a loaded skill.
    """

    archive_reader: str
    archive_pointer: Callable[[str], str] = field(repr=False, compare=False)
    evidence_pairs: Callable[[Any], tuple[tuple[str, str], ...]] = field(repr=False, compare=False)
    skill_loaders: frozenset[str] = field(compare=False)


@dataclass(frozen=True, slots=True)
class SegmentContext:
    """What a kernel segment's graph reads at call time: its context, never checkpointed.

    The kernel hands it to the graph as the run's context (``context_schema``), for a fresh
    segment and for a resumed one alike, so two segments on one loop and one shared graph
    never read each other's. ``execution`` carries every port a plugin sees, ``route`` the
    segment's model route, ``limits`` what its calls are held to, ``counters`` what it counts,
    ``phases`` the run's phases, which the stream tells of each call's start and end,
    ``texts`` the words the product decides and ``spans`` where its tool node observes the calls it
    executes. ``product`` is the product's side of the segment: the runtime reads it only through
    :class:`SegmentProduct`. ``narrate`` writes one transcript line by its template. ``inbox`` delivers
    session hints for a conversation root and is absent on child and role runs. ``answer`` is the
    segment's answer writer, which the stream feeds the text of the root's model turns; ``None`` where
    the segment sends no live text.
    """

    execution: ExecutionContext
    route: ModelRoute
    limits: SegmentLimits
    counters: SegmentCounters = field(repr=False, compare=False)
    phases: PhaseReporter = field(repr=False, compare=False)
    texts: RuntimeTexts
    spans: ToolSpanRecorder = field(repr=False, compare=False)
    product: SegmentProduct = field(repr=False, compare=False)
    narrate: Narrate = field(repr=False, compare=False)
    inbox: InputInboxPort | None = field(default=None, repr=False, compare=False)
    answer: AnswerStream | None = field(default=None, repr=False, compare=False)

    def __reduce__(self) -> NoReturn:
        raise TypeError("SegmentContext is rebuilt per segment and is never serialized.")


@dataclass(frozen=True, slots=True)
class SegmentRequest:
    """One segment of a run's thread, as the product asks the runtime to run it.

    ``variant`` names the graph and ``config`` the thread; ``context`` is the segment's own context
    and ``remaining_calls`` the current model headroom for the graph backstop. ``result_calls`` are a
    role's result calls, which count as no tool call; ``execution_snapshot`` and ``presentations``
    feed what the stream reports of each call. The product's hooks: ``restore`` rebuilds its state
    from the view of the thread and returns a value where the segment ends before it runs (the
    outcome ``held`` hands it back); ``first_input`` starts a fresh thread and ``resume_value``
    answers the interrupt a parked thread waits on; ``before_stream`` runs once the input is chosen.
    """

    run_id: str
    variant: GraphVariant
    config: Mapping[str, Any]
    context: SegmentContext
    remaining_calls: int | None
    result_calls: frozenset[str]
    execution_snapshot: Callable[[], dict[str, Any]] = field(repr=False, compare=False)
    presentations: Mapping[str, Any] = field(repr=False, compare=False)
    restore: Callable[[CheckpointView], Awaitable[Any]] = field(repr=False, compare=False)
    first_input: Callable[[], Awaitable[Sequence[Any]]] = field(repr=False, compare=False)
    resume_value: Callable[[ParkedInterrupt], Awaitable[Any]] = field(repr=False, compare=False)
    before_stream: Callable[[], Awaitable[None]] = field(repr=False, compare=False)


class SegmentRunner(Protocol):
    """The runtime's side of a run's thread, which the composition root hands to the product.

    Calling it runs one segment of the thread (see :class:`SegmentRequest`). ``close_open_calls``
    ends, after a stop, every call a segment started and did not end, once, where the last frame the
    segment's publisher sent of it stood; ``view`` reads the view of a thread through the graph of a
    variant.
    """

    async def __call__(self, request: SegmentRequest) -> SegmentOutcome: ...

    async def close_open_calls(
        self,
        counters: SegmentCounters,
        emit: Callable[[str, dict[str, Any]], Awaitable[None]],
        catalog: Any,
        progress: SegmentProgress | None,
    ) -> None: ...

    async def view(self, variant: GraphVariant, config: Mapping[str, Any]) -> CheckpointView: ...
