"""The host side of one run segment: its authority probe and its frozen context.

A segment checks the run's authority at every safepoint, also without an actor. A
segment with an actor also checks the actor and every pinned dependency, and never
runs without a dependency authorizer. Without an actor no authorizer is needed; one
that is wired still rechecks the pinned dependencies.

The context of a segment is built here, from the binding its dispatch made and the
run request, never from a model argument. The principal and the visibility of the
actor and of the run's owner are resolved here once per segment and stay with the
host; the context names the subjects by their ids only.

Each segment gets its progress publisher here, started with the segment and ended
with it: it sends over the process's live channel into the progress of the run and
of each ancestor its claim read. A segment of an incognito run asks the channel
where it starts whether it keeps nothing on disk, and sends titles and references
only if so. A segment on a channel that keeps no progress has none, and its calls
report to their spans.

Beside it the segment gets the outlet of its answer writer, over the same channel:
each bundle goes into the answer stream of the segment's run alone, and its frames
follow the newest stored event the segment knows its run to have, the one its last
flush stored, else the run's newest where the segment opened. An incognito run's
segment gets an outlet only where the channel keeps nothing on disk; otherwise its
answer shows once it is published. The end of the segment that ended its run takes
the run's progress with it and lets its answer stream run out a minute later
(``ANSWER_KEPT_AFTER_END_SECONDS``), so the viewers that followed the run still get
the frames written just before the end.

A run without model turns (research, knowledge, a direct call) opens no segment
here; its finished answer gets an outlet of the same kind where its publication
starts (:func:`finished_answer_outlet`), whose frames follow that stored start.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from inqtrix.agents.run_access import (
    OWNER_UNRESOLVED,
    SAME_AS_ACTOR,
    arun_visible_to_both,
)
from inqtrix.harness.contracts.segments import ProgressRoute, SegmentBinding
from inqtrix.execution_authority import pinned_knowledge_collection_ids
from inqtrix.harness import EventCatalog, EventEmitter, KeyedLocks, ProgressPublisher
from inqtrix.harness.contracts.context import ExecutionContext, ScopePins
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.harness.contracts.events import EventOutcome, PendingEvent
from inqtrix.exceptions import RunNotFound
from inqtrix.services.agent_input_inbox import AgentInputInbox
from inqtrix.harness.contracts.ports import InputInboxPort
from inqtrix.runs.durable_store import DEFAULT_TENANT
from inqtrix.runs.harness_ports import ControlArtifactPort
from inqtrix.runs.live_channel import (
    AnswerChannel,
    ProgressChannel,
    active_live_channel,
    answer_sender,
    progress_sender,
)

if TYPE_CHECKING:
    import uuid

    from inqtrix.harness.contracts.context import AnswerOutlet
    from inqtrix.harness.contracts.events import AnswerDeltaPayload
    from inqtrix.harness.contracts.control import AgentControlStore
    from inqtrix.auth.permissions import AuthorizationService
    from inqtrix.auth.principal import Principal
    from inqtrix.core.context import RunContext
    from inqtrix.harness.contracts.results import RunRequest
    from inqtrix.runs.records import RunHandle
    from inqtrix.services.execution_dependency_authority import ExecutionDependencyAuthorizer

log = logging.getLogger(__name__)


def _owner_principal(principal: "Principal | None", owner_user_id: "uuid.UUID | None") -> "Principal | None":
    """The owner as a second subject of the checks, or ``None`` where the segment has one subject.

    The owner's principal carries no scopes, because no read uses them, and no
    session or token of the actor.
    """
    if principal is None or principal.user_id is None or owner_user_id is None:
        return None
    if owner_user_id == principal.user_id:
        return None
    return replace(
        principal,
        user_id=owner_user_id,
        role="member",
        scopes=frozenset(),
        display_name=None,
        email=None,
        session_id=None,
        pat_id=None,
    )


class SegmentAuthority:
    """The authority probe of one run segment, sync for legacy code and awaited on the loop.

    Where another editor continues a shared run, the segment reads only what the
    editor and the run's owner may both read: the probe rechecks the pinned
    dependencies, and the skills earlier segments loaded, for the owner too.

    Args:
        run_store: The run store; its run check comes first.
        run_id: The run of the segment.
        authorizer: The dependency authorizer; a segment with an actor refuses to run
            without one.
        request: The run request whose pinned dependencies are rechecked.
        principal: The segment's actor; ``None``, or one without a user, for a static
            or anonymous run.
        owner_user_id: The run's owner as the run row records it; ``None`` for a run
            without a recorded owner.
    """

    def __init__(
        self,
        *,
        run_store: Any,
        run_id: str,
        authorizer: "ExecutionDependencyAuthorizer | None",
        request: "RunRequest",
        principal: "Principal | None",
        owner_user_id: "uuid.UUID | None" = None,
    ) -> None:
        self._run_store = run_store
        self._run_id = run_id
        self._authorizer = authorizer
        self._request = request
        self._principal = principal
        self._owner = _owner_principal(principal, owner_user_id)
        self._loaded_skills: dict[str, int] = {}

    @property
    def narrowed(self) -> bool:
        """Whether another editor continues the run, so that the owner is a second subject."""
        return self._owner is not None

    def note_loaded_skills(self, revisions: Mapping[str, int]) -> None:
        """Remember the skills earlier segments loaded, by revision."""
        self._loaded_skills.update(revisions)

    @property
    def scoped(self) -> bool:
        """Whether the segment has an actor with an account."""
        return self._principal is not None and self._principal.user_id is not None

    def check(self) -> None:
        """Fail when the run, its actor or a pinned dependency may no longer continue.

        Raises:
            AuthorizationRevoked: The run or its actor lost its authority, or a segment
                with an actor has no authorizer.
        """
        self._run_store.check_execution_authority(self._run_id)
        if self._authorizer is not None:
            if self._owner is None:
                self._authorizer.check(self._request, self._principal)
            else:
                self._authorizer.check(
                    self._request, self._principal, owner=self._owner,
                    loaded_skills=dict(self._loaded_skills),
                )
        elif self.scoped:
            raise AuthorizationRevoked("run execution has no dependency authorizer")

    async def acheck(self) -> None:
        """The same probe, awaited on the loop."""
        await self._run_store.acheck_execution_authority(self._run_id)
        if self._authorizer is not None:
            if self._owner is None:
                await self._authorizer.acheck(self._request, self._principal)
            else:
                await self._authorizer.acheck(
                    self._request, self._principal, owner=self._owner,
                    loaded_skills=dict(self._loaded_skills),
                )
        elif self.scoped:
            raise AuthorizationRevoked("run execution has no dependency authorizer")


def segment_binding(handle: "RunHandle", authority: SegmentAuthority) -> SegmentBinding | None:
    """The binding of the segment *handle* runs, with the awaited form of *authority*.

    A handle that no dispatch made names no segment and gets no binding; an
    algorithm that needs one refuses to run without it.
    """
    if not handle.segment_id:
        return None
    binding = SegmentBinding(
        segment_id=handle.segment_id,
        attempt=handle.segment_attempt,
        fence_attempt=handle.publication_fence_attempt,
        authority=authority.acheck,
        note_loaded_skills=authority.note_loaded_skills,
        progress_route=handle.progress_route,
    )
    # The handle writes the segment's queued events before it ends or parks the run.
    handle.closing = binding.closing
    return binding


def segment_events(binding: SegmentBinding, run_id: str, store: Any, catalog: EventCatalog) -> EventEmitter:
    """Open one queue per segment, shared by budget, workflow and answer events."""
    if binding.closing.events is None:
        async def write_events(events: Sequence[PendingEvent]) -> Sequence[EventOutcome]:
            return await store.aflush_events(run_id, events, binding.fence_attempt, landed=binding.closing.landed)

        events = EventEmitter(write_events, catalog, segment_id=binding.segment_id, attempt=binding.attempt)
        events.start()
        binding.closing.events = events
    return binding.closing.events


class _AnswerOutlet:
    """The host's side of a segment's live answer (``AnswerOutlet``): each bundle goes into the answer stream of the
    segment's run, and its frames follow the stored event *stored* names."""

    def __init__(
        self,
        send: Callable[[Sequence["AnswerDeltaPayload"], bool], Awaitable[None]],
        stored: Callable[[], Awaitable[int]],
    ) -> None:
        self._send = send
        self._stored = stored

    async def send(self, frames: Sequence["AnswerDeltaPayload"], begins: bool) -> None:
        """Send one bundle; the channel takes a failure as an outage, which costs the live text only."""
        await self._send(frames, begins)

    async def durable_sequence(self) -> int:
        """The stored event of the run the frames follow (see ``AnswerOutlet``)."""
        return await self._stored()


async def _keeps_a_disk_copy(channel: ProgressChannel | AnswerChannel, route: ProgressRoute) -> bool:
    """Whether what an incognito run's segment sends over *channel* might reach a disk: the channel is asked anew for
    each segment, a normal run's segment asks nothing."""
    return route.incognito and not await channel.keeps_nothing_on_disk()


async def _start_live(
    binding: SegmentBinding, run_id: str, events: EventEmitter, newest: Callable[[], int]
) -> tuple[ProgressPublisher | None, "AnswerOutlet | None"]:
    """The segment's progress publisher and the outlet of its answer writer, started with the segment; neither where
    its claim named no route or the process's live channel keeps no progress, and no outlet where the channel keeps no
    answer stream.

    A segment of an incognito run asks the channel here whether it keeps nothing on disk, anew for each segment; unless
    it does, the progress goes without titles and references, and the segment gets no outlet. A normal run's segment
    asks nothing. The outlet's frames follow the newest stored event the segment knows its run to have, once the
    events it queued are stored. Before the publisher starts, the segment removes the fields a segment of its run
    that died left in the progress of the run and of its ancestors. The segment's end ends the publisher
    (:attr:`SegmentClosing.progress`), and a segment that ended its run takes the run's progress with it and lets its
    answer stream run out a minute later.
    """
    route = binding.progress_route
    active = active_live_channel()
    if route is None or not isinstance(active, ProgressChannel):
        return None, None
    channel: ProgressChannel = active
    answers = active if isinstance(active, AnswerChannel) else None
    tenant_id = route.tenant_id
    disk_copy = await _keeps_a_disk_copy(channel, route)
    # Until the publisher starts, the segment has sent nothing: every field of its run is one an earlier segment
    # left, as a segment that died leaves its open scopes.
    await channel.drop_progress_of(tenant_id, (run_id, *route.ancestor_run_ids), run_id)
    publisher = ProgressPublisher(
        progress_sender(
            channel,
            tenant_id=tenant_id,
            run_id=run_id,
            ancestor_run_ids=route.ancestor_run_ids,
            segment_id=binding.segment_id,
            attempt=binding.attempt,
        ),
        withhold_references=disk_copy,
    )
    publisher.start()
    outlet = None
    if answers is not None and not disk_copy:
        send = answer_sender(
            answers, tenant_id=tenant_id, run_id=run_id, segment_id=binding.segment_id, attempt=binding.attempt
        )

        async def stored() -> int:
            await events.flush()
            return newest()

        outlet = _AnswerOutlet(send, stored)

    async def end(run_ended: bool) -> None:
        await publisher.aclose()
        if run_ended:
            await channel.clear_progress(tenant_id, run_id)
            if answers is not None:
                await answers.clear_answer(tenant_id, run_id)

    binding.closing.progress = end
    return publisher, outlet


async def finished_answer_outlet(binding: SegmentBinding, run_id: str, follows: int) -> "AnswerOutlet | None":
    """The outlet for the finished answer of a run without model turns, whose frames follow the stored event
    *follows*: the start of the answer's publication.

    ``None`` where the segment's claim named no route or the process's live channel keeps no answer stream, and for an
    incognito run unless the channel keeps nothing on disk, as it answers now. Such a segment opens no live channel
    for its progress, so its end gets its hook here (:attr:`SegmentClosing.progress`): a segment that ended its run
    lets the run's answer stream run out a minute later, so the tails of its viewers still read the frames it just
    wrote.
    """
    route = binding.progress_route
    channel = active_live_channel()
    if route is None or not isinstance(channel, AnswerChannel) or await _keeps_a_disk_copy(channel, route):
        return None
    tenant_id = route.tenant_id
    send = answer_sender(
        channel, tenant_id=tenant_id, run_id=run_id, segment_id=binding.segment_id, attempt=binding.attempt
    )

    async def stored() -> int:
        return follows

    async def end(run_ended: bool) -> None:
        if run_ended:
            await channel.clear_answer(tenant_id, run_id)

    binding.closing.progress = end
    return _AnswerOutlet(send, stored)


def attempt_counts(markers: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str, str], int]:
    """How many attempt markers each call left: the next attempt of a call is its count plus one."""
    counts: dict[tuple[str, str, str], int] = {}
    for marker in markers:
        key = (
            str(marker.get("invocation_id") or ""),
            str(marker.get("operation_id") or ""),
            str(marker.get("args_sha256") or ""),
        )
        counts[key] = counts.get(key, 0) + 1
    return counts


@dataclass(frozen=True)
class OpenedSegment:
    """What the host resolved when a segment started.

    Attributes:
        context: The segment's frozen context.
        principal: The segment's actor; ``None`` for a static or anonymous run.
        visible_to: The actor's visibility; ``None`` keeps the unfiltered view of
            those modes.
        owner_visible_to: The owner's visibility where the owner differs from the
            actor; :data:`SAME_AS_ACTOR` or :data:`OWNER_UNRESOLVED` otherwise.
        tool_attempts: How many attempt markers each call of the run left, by
            invocation id, operation id and argument digest.
        stored_phases: The run's phases as its snapshot held them when its last
            segment ended (its ``phases``); none for a run's first segment.
        answer: Where the segment's answer writer sends the text of its model
            turns while the model writes it; ``None`` where the segment has no
            channel that keeps answer streams, or is an incognito run's on a
            channel that may keep a copy on disk, and then sends no live text.
    """

    context: ExecutionContext
    principal: "Principal | None"
    visible_to: Any
    owner_visible_to: Any
    tool_attempts: Mapping[tuple[str, str, str], int] = field(default_factory=dict)
    stored_phases: Sequence[Mapping[str, Any]] = ()
    inbox: InputInboxPort | None = None
    answer: "AnswerOutlet | None" = None


class SegmentOpener:
    """Builds the context of each run segment and resolves its subjects.

    Args:
        control_store: The control store; the segment's documents live there.
        run_store: The run store: the run's owner, its events, and the test of
            which runs a subject may see.
        permissions: Resolves a principal's visibility; ``None`` leaves every
            visibility unfiltered, as in the static and anonymous modes.
        event_catalog: The event types a segment may send; its emitter refuses any other.
    """

    def __init__(
        self,
        *,
        control_store: "AgentControlStore",
        run_store: Any,
        permissions: "AuthorizationService | None",
        event_catalog: EventCatalog,
    ) -> None:
        self._control = control_store
        self._event_catalog = event_catalog
        self._run_store = run_store
        self._permissions = permissions

    async def aopen(self, context: "RunContext", request: "RunRequest") -> OpenedSegment:
        """Resolve the subjects of the segment *context* runs and build its context.

        Raises:
            RuntimeError: The execution names no run, no segment binding or no
                cancellation probe: only a run store's dispatch starts a segment.
        """
        binding = context.segment
        if context.run_id is None or binding is None or context.cancel_token is None:
            raise RuntimeError(
                "A run segment needs its run, its binding and its cancellation probe; "
                "only a run store's dispatch starts one."
            )
        principal = context.principal
        scoped = principal is not None and principal.user_id is not None
        visible_to = (
            await self._permissions.resolve_user_context(principal)
            if self._permissions is not None and principal is not None
            else None
        )
        owner_user_id, owner_visible_to = await self._owner(context.run_id, principal)

        async def run_readable(run_id: str) -> bool:
            return await arun_visible_to_both(
                self._run_store,
                run_id,
                actor_visible_to=visible_to,
                owner_visible_to=owner_visible_to,
            )

        session_id = request.session_id or None
        run_id = context.run_id
        summary = await self._summary(run_id, visible_to)
        if session_id and not summary:
            raise AuthorizationRevoked("The run of the input session is no longer visible.")
        session_root = (
            session_id is not None and summary.get("kind") == "agent"
            and not summary.get("parent_run_id") and not request.work_profile
        )
        if session_root and (
            summary.get("session_id") != session_id
            or (scoped and (owner_user_id is None or owner_visible_to is OWNER_UNRESOLVED))
        ):
            raise AuthorizationRevoked("The owner of the input session could not be verified.")
        binding.closing.landed(int(summary.get("last_event_sequence") or 0))
        events = segment_events(binding, run_id, self._run_store, self._event_catalog)
        progress, answer = await _start_live(binding, run_id, events, lambda: binding.closing.latest_sequence)
        execution = ExecutionContext(
            tenant_id=principal.tenant_id if principal is not None else DEFAULT_TENANT,
            actor_user_id=str(principal.user_id) if scoped else None,
            owner_user_id=owner_user_id,
            actor_scopes=frozenset(principal.scopes) if principal is not None else frozenset(),
            run_id=context.run_id,
            session_id=session_id,
            segment_id=binding.segment_id,
            attempt=binding.attempt,
            stack_name=context.stack_name,
            pins=ScopePins(
                knowledge_collection_ids=pinned_knowledge_collection_ids(
                    request.knowledge_filters, scoped_principal=scoped
                ),
                skill_revisions=request.skill_revisions,
                target_document_id=request.document_id or None,
                workspace_id=context.workspace_id,
            ),
            cancellation=context.cancel_token,
            authority_check=binding.authority,
            artifacts=ControlArtifactPort(
                self._control,
                run_id=context.run_id,
                session_id=session_id,
                fence_attempt=binding.fence_attempt,
                run_readable=run_readable,
                before_write=events.flush,
            ),
            events=events,
            locks=KeyedLocks(),
            progress=progress,
        )
        markers = await self._run_store.aattempt_markers(context.run_id)
        return OpenedSegment(
            context=execution,
            principal=principal,
            visible_to=visible_to,
            owner_visible_to=owner_visible_to,
            tool_attempts=attempt_counts(markers),
            stored_phases=tuple((summary.get("snapshot") or {}).get("phases") or ()),
            inbox=AgentInputInbox(self._control, execution, binding.closing.landed) if session_root else None,
            answer=answer,
        )

    async def _summary(self, run_id: str, visible_to: Any) -> Mapping[str, Any]:
        """The run as the actor reads it where the segment opens: the phases its snapshot held when its last segment
        ended, none for its first, and its newest stored event; nothing where the actor cannot read the run."""
        try:
            return await self._run_store.aget(run_id, visible_to=visible_to)
        except RunNotFound:
            return {}

    async def _owner(self, run_id: str, principal: "Principal | None") -> tuple[str | None, Any]:
        """The run's owner and, where it is not the actor, the owner's visibility.

        A segment that another editor continues reads only what the editor and
        the owner may both read. The owner's own segment, a run without a
        recorded owner and the anonymous or static modes have one subject. The
        owner's principal carries no scopes, because no read uses them. An owner
        whose visibility cannot be resolved fails closed.
        """
        if principal is None or principal.user_id is None:
            return None, SAME_AS_ACTOR
        try:
            owner = await self._run_store.aowner_user_id(run_id)
        except Exception as exc:  # noqa: BLE001 — an unknown owner hides, never reveals
            log.warning(
                "The run owner's visibility could not be resolved (run=%s, error_type=%s); "
                "session documents stay hidden in this segment.",
                run_id,
                type(exc).__name__,
            )
            return None, OWNER_UNRESOLVED
        if owner is None or owner == principal.user_id:
            return (str(owner) if owner is not None else None), SAME_AS_ACTOR
        if self._permissions is None:
            return str(owner), OWNER_UNRESOLVED
        owner_principal = replace(
            principal,
            user_id=owner,
            role="member",
            scopes=frozenset(),
            display_name=None,
            email=None,
            session_id=None,
            pat_id=None,
        )
        try:
            return str(owner), await self._permissions.resolve_user_context(owner_principal)
        except Exception as exc:  # noqa: BLE001 — an unknown owner hides, never reveals
            log.warning(
                "The run owner's visibility could not be resolved (run=%s, error_type=%s); "
                "session documents stay hidden in this segment.",
                run_id,
                type(exc).__name__,
            )
            return str(owner), OWNER_UNRESOLVED
