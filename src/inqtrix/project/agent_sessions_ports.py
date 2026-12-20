"""Contracts of the agent-session store (Agent-Desk saved sessions).

Mirrors :mod:`inqtrix.project.asset_records_ports`: the store owns persistence
only; scoping lives in
:class:`~inqtrix.services.agent_sessions_service.AgentSessionsService`
and the wire shape in the router. Two implementations behind one port:
:class:`~inqtrix.project.agent_sessions_memory.MemoryAgentSessionStore`
(offline/test) and
:class:`~inqtrix.project.agent_sessions_postgres.PostgresAgentSessionStore`.

A session carries a small ``items_json`` settings body (source policy,
knowledge switch, model pick); ``list_sessions`` and ``get_session`` both return
it, so a client compares its sessions against the real rows.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from inqtrix.harness.contracts.events import INPUT_CONSUMED_EVENT, PendingEvent
from inqtrix.harness.contracts.ports import INPUT_MESSAGE_PREFIX, InputAction
from inqtrix.storage.scoped_upsert import ResourceScope
from inqtrix.project.session_titles import TitleSource


if TYPE_CHECKING:
    from inqtrix.harness.contracts.ports import AgentInput
    from inqtrix.project.agent_inputs import InputSpace, Submission


class AgentSessionNotFound(KeyError):
    """Raised when a session id is unknown to the store (HTTP 404)."""


class AgentSessionGroupNotFound(KeyError):
    """Raised when a session group id is unknown to the store (HTTP 404)."""


@dataclass(frozen=True)
class AgentSessionGroup:
    """One grouping of a user's agent sessions.

    Attributes:
        id: Client-supplied id (``agent-session-group-...``), the primary
            key.
        title: User-facing folder label in the Agent Desk history panel.
        created_at/updated_at: Unix timestamps.
        tenant_id/created_by_user_id/workspace_id: The owner scope.
    """

    id: str
    title: str
    created_at: float
    updated_at: float
    tenant_id: str = "default"
    created_by_user_id: uuid.UUID | None = None
    workspace_id: str | None = None


@dataclass(frozen=True)
class AgentSession:
    """One saved agent-desk session: a titled assignment timeline.

    Attributes:
        id: Client-supplied id (``as_...``), the primary key.
        title: Session label shown in the history panel.
        group_id: Owning :class:`AgentSessionGroup` id, or ``None`` when
            ungrouped.
        items_json: The ordered timeline items serialized as a JSON array
            (question + the rendered answer record). ``"[]"`` on list rows
            (load-on-open); the full array on get.
        created_at/updated_at: Unix timestamps.
        tenant_id/created_by_user_id/workspace_id: The owner scope.
    """

    id: str
    title: str
    created_at: float
    updated_at: float
    group_id: str | None = None
    items_json: str = field(repr=False, default="[]")
    tenant_id: str = "default"
    created_by_user_id: uuid.UUID | None = None
    workspace_id: str | None = None
    lifecycle_status: str = "active"
    deletion_operation_id: str | None = None
    deletion_stage: str | None = None
    deletion_error: str | None = None
    title_revision: int = 0
    title_source: TitleSource = "manual"


FOLLOWUP_BATCH = 32


@dataclass(frozen=True)
class Followup:
    """Oldest pending assignment and the exact completion that permits its admission."""

    row: AgentInput
    predecessor: str
    tenant_id: str
    author: uuid.UUID | None
    workspace_id: str | None
    options: dict[str, Any] = field(repr=False)

    def matches(self, kind, mode, parent_id, session_id, tenant, author, workspace) -> bool:
        return (kind == "agent" and mode == "agent_kernel" and not parent_id
                and session_id == self.row.session_id and tenant == self.tenant_id
                and author == self.author and workspace == self.workspace_id)

    @property
    def charge_id(self) -> str:
        return f"agent-input:{self.row.input_id}:runs"


@runtime_checkable
class AgentSessionStore(Protocol):
    """Persistence port for agent sessions."""

    async def due_followups(self, session_id: str | None) -> list[Followup]:
        """One eligible order per session, bounded for recovery."""
        ...

    async def hold_followups(self, order: Followup, reason: str) -> None:
        """Hold this chain only if the same order still leads it."""
        ...

    async def submit_input(
        self, owner: AgentSession, submission: Submission, options: dict[str, Any],
    ) -> AgentInput:
        """Append or replay one message under the session's admission lock."""
        ...

    async def replay_input(self, owner: AgentSession, submission: Submission) -> AgentInput | None:
        """Recover an existing receipt before resolving mutable follow-up settings."""
        ...

    async def cancel_input(self, owner: AgentSession, input_id: str) -> AgentInput: ...

    async def list_inputs(
        self, owner: AgentSession, after: int, limit: int, target_run_id: str | None,
    ) -> tuple[list[AgentInput], InputSpace | None]: ...

    async def claim_session(
        self,
        *,
        id: str,
        title: str,
        created_at: float,
        created_by_user_id: uuid.UUID | None,
        workspace_id: str | None,
        title_source: TitleSource = "manual",
    ) -> AgentSession:
        """Insert a session when absent and otherwise return it unchanged.

        The operation is atomic at the store boundary.  In particular, a
        losing concurrent claimant must never rewrite ownership, title, or
        the saved timeline of the row that won.
        """
        ...

    async def upsert_session(
        self,
        *,
        id: str,
        title: str,
        items_json: str,
        group_id: str | None,
        created_at: float,
        updated_at: float,
        created_by_user_id: uuid.UUID | None,
        workspace_id: str | None,
        title_revision: int | None = None,
        title_source: TitleSource = "manual",
    ) -> AgentSession: ...

    async def apply_generated_title(
        self, session_id: str, *, title: str, revision: int, scope: ResourceScope
    ) -> bool:
        """Replace an active initial title at its revision, without creating."""
        ...

    async def list_sessions(
        self, *, created_by_user_id: uuid.UUID | None, workspace_id: str | None
    ) -> list[AgentSession]:
        """Sessions for the scope (newest-updated first), each with its
        ``items_json`` settings body."""
        ...

    async def get_session(self, session_id: str, *, metadata_only: bool = False) -> AgentSession:
        """One session, omitting ``items_json`` for metadata reads, or
        :class:`AgentSessionNotFound`."""
        ...

    async def delete_session(
        self, session_id: str, *, scope: ResourceScope
    ) -> None: ...

    async def set_session_deletion_state(
        self,
        session_id: str,
        *,
        scope: ResourceScope,
        lifecycle_status: str,
        deletion_operation_id: str,
        deletion_stage: str,
        deletion_error: str | None,
    ) -> None: ...

    async def count_session_residuals(
        self, session_id: str, *, scope: ResourceScope
    ) -> int: ...

    async def upsert_group(
        self,
        *,
        id: str,
        title: str,
        created_at: float,
        updated_at: float,
        created_by_user_id: uuid.UUID | None,
        workspace_id: str | None,
    ) -> AgentSessionGroup: ...

    async def claim_group(
        self,
        *,
        id: str,
        title: str,
        created_at: float,
        created_by_user_id: uuid.UUID | None,
        workspace_id: str | None,
    ) -> AgentSessionGroup:
        """Insert a group when absent and otherwise return it unchanged."""
        ...

    async def list_groups(
        self, *, created_by_user_id: uuid.UUID | None, workspace_id: str | None
    ) -> list[AgentSessionGroup]:
        """Groups for the scope, newest-created first."""
        ...

    async def delete_group(
        self, group_id: str, *, scope: ResourceScope
    ) -> None:
        """Delete a group; its sessions orphan to ungrouped."""
        ...


def input_hold_reason(status: str, stopping: bool, *, hint: bool, eligible: bool) -> str | None:
    """Classify a message the same way on either side of the terminal commit."""
    if stopping or status == "cancelled":
        return "stopped"
    if status == "failed":
        return "failed"
    if status == "completed":
        if hint:
            return "too_late"
        if not eligible:
            return "no_confirmed_predecessor"
    return None


def input_transition(action: InputAction, attempt: int, now: float) -> dict[str, Any]:
    """The columns of an attempt-bound transition, shared by both stores."""
    if action == "release":
        return {"state": "pending", "run_attempt": None}
    if action == "consume":
        return {"state": "consumed", "run_attempt": attempt, "consumed_at": now}
    return {"state": "claimed", "run_attempt": attempt}


def input_events(ctx, ids: tuple[str, ...], changed: set[str]) -> list[PendingEvent]:
    """One receipt per saved hint in the original order, without the message body."""
    return [
        PendingEvent(
            INPUT_CONSUMED_EVENT, {"input_id": key, "message_id": INPUT_MESSAGE_PREFIX + key},
            segment_id=ctx.segment_id, attempt=ctx.attempt,
        )
        for key in ids if key in changed
    ]
