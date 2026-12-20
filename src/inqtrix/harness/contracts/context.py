"""The frozen context of one run segment: standard library only.

One :class:`ExecutionContext` is built per segment and shared by the segment's
parallel calls. Every value field is immutable, mappings included; the ports, the
cancellation probe and the locks are bound objects whose state belongs to the host.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AbstractContextManager
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, NoReturn, Protocol, runtime_checkable

from inqtrix.harness.contracts.tiers import WorkPlan
from inqtrix.harness.contracts.model import ModelPort
from inqtrix.harness.contracts.ports import (
    ArtifactPort,
    ChildRunPort,
    EventSinkPort,
    EvidenceStorePort,
    InteractionPort,
    ResearchReportsPort,
    RunArchivePort,
    SegmentHost,
)

if TYPE_CHECKING:
    from inqtrix.harness.contracts.events import AnswerDeltaPayload
    from inqtrix.harness.contracts.operations import Invocation
    from inqtrix.harness.contracts.progress import FinalProgress, ProgressReporter, ProgressScope


@runtime_checkable
class CancellationProbe(Protocol):
    """Whether a cancel was requested; a ``threading.Event`` satisfies it.

    Cancelling the segment's task stops the running work; this probe only keeps new
    work from starting. Reading it never blocks.
    """

    def is_set(self) -> bool:
        """Whether the run was asked to stop."""
        ...


class ResourceLocks(Protocol):
    """The segment's write locks: one lock per resource key, held across one write."""

    def hold(self, keys: Sequence[str]) -> AbstractAsyncContextManager[None]:
        """Hold every lock named by *keys* for the duration of the block."""
        ...


class SegmentProgress(Protocol):
    """The segment's progress publisher, as the host binds a reporter to one scope with it; state of the host."""

    def bind(
        self, scope: ProgressScope, scope_id: str, *, operation_id: str | None = None
    ) -> AbstractContextManager[ProgressReporter]:
        """A reporter of the scope for as long as the block runs; the end of the block ends the scope."""
        ...

    def invocation(self, invocation: Invocation) -> AbstractContextManager[ProgressReporter]:
        """The binding of one call, under its invocation id: what ``dispatch`` takes as its progress."""
        ...

    def phase(self, phase_id: str) -> AbstractContextManager[ProgressReporter]:
        """The binding of one phase, held while the phase is active; never the current reporter."""
        ...

    def final_progress(self, scope: ProgressScope, scope_id: str) -> FinalProgress | None:
        """The position of the scope's last frame, as a call's finished event keeps it; ``None`` where it sent none."""
        ...


class AnswerOutlet(Protocol):
    """Where a segment's answer writer sends: the live answer stream of the segment's run; state of the host.

    The host hands it to the segment's product when it opens the segment, never to a plugin: the answer is
    the product's, and a plugin's view (:class:`ExecutionContext`) holds no outlet.
    """

    async def send(self, frames: Sequence[AnswerDeltaPayload], begins: bool) -> None:
        """Send one bundle of frames of one attempt of a message; *begins* says that it is the attempt's first.

        The first bundle of an attempt takes the place of all the stream held. A failure costs the live text only.
        """
        ...

    async def durable_sequence(self) -> int:
        """The sequence of the run's newest stored event the segment knows, once the events it queued are stored:
        never older than any of its own."""
        ...


class ActiveSkills(Protocol):
    """The skills of the running segment, as the skills plugin reads and changes them; state of the host."""

    def user_text(self) -> tuple[str, str]:
        """The run's assignment and the user's own earlier messages: the only words a skill's inputs are read from."""
        ...

    def record_load(self, skill_id: str, revision: int, allowed_tools: Sequence[str]) -> None:
        """Hold a skill the model loaded; its tool list applies from the next model turn on.

        A skill that is already active or held stays as it is.
        """
        ...

    def apply_loaded(self) -> None:
        """At a turn boundary: the skills the model loaded in the turn that ended hold from here on."""
        ...


@dataclass(frozen=True, slots=True)
class ScopePins:
    """What the run was admitted for; a model argument can only narrow it.

    Attributes:
        knowledge_collection_ids: The collections the run may search; ``None`` means
            no run boundary, an empty set means no collection.
        skill_revisions: The attached skills with the revision admitted, checked again
            by the authority probe.
        target_document_id: The one editor document the run works on, if any.
        workspace_id: The workspace that narrows reads; it never grants.
    """

    knowledge_collection_ids: frozenset[str] | None
    skill_revisions: Mapping[str, int]
    target_document_id: str | None = None
    workspace_id: str | None = None

    def __post_init__(self) -> None:
        # frozen=True stops reassignment only; the mapping itself is frozen here.
        object.__setattr__(self, "skill_revisions", MappingProxyType(dict(self.skill_revisions)))


@dataclass(frozen=True, slots=True)
class PolicySnapshot:
    """The rules of one segment that the guards read before a call starts; one fold is a value that never changes.

    Attributes:
        role: The role the run works in; ``""`` for the conversation itself.
        role_tools: The tools the role may call; ``None`` without a role.
        tier: The run's tier; ``""`` without one.
        clarification_rounds: Maximum question rounds in this run, excluding server limit decisions.
        tier_blocked_tools: The tools the tier takes away.
        source_access: Per kind of source whether the run may reach it, ``available`` or
            ``disabled``; a kind without an entry is disabled.
        skill_tools: The tools the activated skills allow; ``None`` while no skill restricts.
        autonomy: The run's autonomy mode, as its approval rules read it; ``""`` where the host
            names none, and a call that is neither the model's nor the host's then asks wherever
            its rule asks in any mode.
        child_workflows: The workflows a child of the segment may run in, as its workflow declares
            them; empty starts no child.
    """

    role: str = ""
    role_tools: frozenset[str] | None = None
    tier: str = ""
    clarification_rounds: int | None = None
    tier_blocked_tools: frozenset[str] = frozenset()
    source_access: Mapping[str, str] = field(default_factory=dict)
    skill_tools: frozenset[str] | None = None
    autonomy: str = ""
    child_workflows: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        # frozen=True stops reassignment only; the mapping and the sets themselves are frozen here.
        object.__setattr__(self, "source_access", MappingProxyType(dict(self.source_access)))
        object.__setattr__(self, "tier_blocked_tools", frozenset(self.tier_blocked_tools))
        object.__setattr__(self, "child_workflows", frozenset(self.child_workflows))
        for name in ("role_tools", "skill_tools"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, frozenset(value))


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    """Who runs the segment, for which run, with what bound to it.

    Attributes:
        tenant_id: The run's tenant.
        actor_user_id: The segment's actor; ``None`` for a static or anonymous principal,
            which never means "no checks".
        owner_user_id: The run's owner; equal to the actor in the owner's own segment.
        actor_scopes: The actor's scope ceiling.
        run_id: The run.
        session_id: The run's session, if it has one.
        segment_id: The segment of the run this context was built for.
        attempt: The run's claim attempt the segment runs under; the ports fence their writes with
            the binding's own fence attempt, not with this value.
        stack_name: The provider stack of the run.
        pins: What the run was admitted for.
        cancellation: Whether a stop was requested.
        authority_check: The awaited probe of the actor's and the run's authority;
            required, also without an actor.
        artifacts: The segment's artifact documents.
        events: The run's event stream.
        locks: The segment's write locks.
        progress: The segment's progress publisher; ``None`` where its claim named no route or the
            live channel keeps no progress, and its calls then report to their spans.
        children: The port the segment's operations start child runs through; ``None`` where the
            host wires none for the segment.
        evidence: The port the segment's operations read retained evidence through; ``None`` where
            the host wires none for the segment.
        interaction: The port the segment's operations ask the run's user through; ``None`` where
            the host wires none for the segment.
        archives: The port the segment's operations read the run's own archive through; ``None``
            where the host wires none for the segment.
        reports: The port the segment's operations read research reports through; ``None`` where
            the host wires none for the segment.
        model: The model the segment's operations call, each purpose on its own route; ``None``
            where the host wires none for the segment.
        skills: The segment's skills; ``None`` where the host wires none for the segment.
        host: What the segment's operations still ask the host for (``SegmentHost``); ``None``
            where the host wires none for the segment.
        policy: The segment's rules for the guards of the call path; ``None`` where the host
            folds none, and the kernel's guards then find nothing to refuse.
        plans: Read-only profiles and request caps by plugin for this segment.
    """

    tenant_id: str
    actor_user_id: str | None
    owner_user_id: str | None
    actor_scopes: frozenset[str]
    run_id: str
    session_id: str | None
    segment_id: str
    attempt: int
    stack_name: str
    pins: ScopePins
    cancellation: CancellationProbe
    authority_check: Callable[[], Awaitable[None]] = field(repr=False, compare=False)
    artifacts: ArtifactPort = field(repr=False, compare=False)
    events: EventSinkPort = field(repr=False, compare=False)
    locks: ResourceLocks = field(repr=False, compare=False)
    progress: SegmentProgress | None = field(default=None, repr=False, compare=False)
    children: ChildRunPort | None = field(default=None, repr=False, compare=False)
    evidence: EvidenceStorePort | None = field(default=None, repr=False, compare=False)
    interaction: InteractionPort | None = field(default=None, repr=False, compare=False)
    archives: RunArchivePort | None = field(default=None, repr=False, compare=False)
    reports: ResearchReportsPort | None = field(default=None, repr=False, compare=False)
    model: ModelPort | None = field(default=None, repr=False, compare=False)
    skills: ActiveSkills | None = field(default=None, repr=False, compare=False)
    host: SegmentHost | None = field(default=None, repr=False, compare=False)
    policy: PolicySnapshot | None = None
    plans: Mapping[str, WorkPlan] = field(default_factory=lambda: MappingProxyType({}))

    def __reduce__(self) -> NoReturn:
        raise TypeError("ExecutionContext is rebuilt per segment and is never serialized.")
