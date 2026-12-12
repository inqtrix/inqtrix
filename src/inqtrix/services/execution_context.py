"""The host side of one run segment: its authority probe and its frozen context.

A segment checks the run's authority at every safepoint, also without an actor. A
segment with an actor also checks the actor and every pinned dependency, and never
runs without a dependency authorizer. Without an actor no authorizer is needed; one
that is wired still rechecks the pinned dependencies.

The context of a segment is built here, from the binding its dispatch made and the
run request, never from a model argument. The principal and the visibility of the
actor and of the run's owner are resolved here once per segment and stay with the
host; the context names the subjects by their ids only.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from inqtrix.agents.run_access import (
    OWNER_UNRESOLVED,
    SAME_AS_ACTOR,
    arun_visible_to_both,
)
from inqtrix.harness.contracts.segments import SegmentBinding
from inqtrix.execution_authority import pinned_knowledge_collection_ids
from inqtrix.harness import KeyedLocks
from inqtrix.harness.contracts.context import ExecutionContext, ScopePins
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.runs.durable_store import DEFAULT_TENANT
from inqtrix.runs.harness_ports import ControlArtifactPort, RunEventSinkPort

if TYPE_CHECKING:
    import uuid

    from inqtrix.agents.control_ports import AgentControlStore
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
    return SegmentBinding(
        segment_id=handle.segment_id,
        attempt=handle.segment_attempt,
        fence_attempt=handle.publication_fence_attempt,
        authority=authority.acheck,
        note_loaded_skills=authority.note_loaded_skills,
    )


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
    """

    context: ExecutionContext
    principal: "Principal | None"
    visible_to: Any
    owner_visible_to: Any
    tool_attempts: Mapping[tuple[str, str, str], int] = field(default_factory=dict)


class SegmentOpener:
    """Builds the context of each run segment and resolves its subjects.

    Args:
        control_store: The control store; the segment's documents live there.
        run_store: The run store: the run's owner, its events, and the test of
            which runs a subject may see.
        permissions: Resolves a principal's visibility; ``None`` leaves every
            visibility unfiltered, as in the static and anonymous modes.
    """

    def __init__(
        self,
        *,
        control_store: "AgentControlStore",
        run_store: Any,
        permissions: "AuthorizationService | None",
    ) -> None:
        self._control = control_store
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
            ),
            events=RunEventSinkPort(
                self._run_store, run_id=context.run_id, fence_attempt=binding.fence_attempt
            ),
            locks=KeyedLocks(),
        )
        markers = await self._run_store.aattempt_markers(context.run_id)
        return OpenedSegment(
            context=execution,
            principal=principal,
            visible_to=visible_to,
            owner_visible_to=owner_visible_to,
            tool_attempts=attempt_counts(markers),
        )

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
