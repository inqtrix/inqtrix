"""In-memory agent-session store (tier without Postgres + offline test).

Mirrors :class:`~inqtrix.project.agent_sessions_postgres.PostgresAgentSessionStore`:
``list_sessions`` and ``get_session`` return full rows with their small
``items_json`` settings body. Process-local, not durable.
"""

from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from itertools import islice
from typing import Any

from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.harness.contracts.ports import AgentInput, InputAction, ensure_run_attempt
from inqtrix.artifact_names import NAMED_ARTIFACT_KINDS
from inqtrix.project.agent_inputs import (
    MAX_INPUTS, MAX_TOTAL_INPUT_BYTES, InputSourceDenied, InputSpace, Submission, input_effect, withdraw,
)

from inqtrix.project.agent_sessions_ports import (
    FOLLOWUP_BATCH, Followup, input_events, input_hold_reason, input_transition,
    AgentSession,
    AgentSessionGroup,
    AgentSessionGroupNotFound,
    AgentSessionNotFound,
)
from inqtrix.runs.shared import finish_inline
from inqtrix.storage.scoped_upsert import ResourceScope, require_memory_scope
from inqtrix.project.session_titles import TitleSource, title_after_save


@dataclass
class _MemoryInput:
    row: AgentInput
    digest: str
    options: dict[str, Any] = field(repr=False)
    run_attempt: int | None = None


def _entry(items: dict[uuid.UUID, _MemoryInput], input_id: str) -> _MemoryInput:
    for entry in items.values():
        if entry.row.input_id == input_id:
            return entry
    raise AgentSessionNotFound(input_id)


def _remaining(items: dict[uuid.UUID, _MemoryInput], target: str, *, exclude: _MemoryInput | None = None) -> InputSpace:
    used = [
        entry.row for entry in items.values()
        if entry is not exclude and entry.row.target_run_id == target and entry.row.state != "cancelled"
    ]
    return InputSpace(MAX_INPUTS - len(used), MAX_TOTAL_INPUT_BYTES - sum(len(row.text.encode()) for row in used))


class MemoryAgentSessionStore:
    """Process-local
    :class:`~inqtrix.project.agent_sessions_ports.AgentSessionStore`."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, AgentSession] = {}
        self._groups: dict[str, AgentSessionGroup] = {}

        self._run_lock = None
        self._run = None
        self._authority = None
        self._document = None
        self._inputs: dict[str, dict[uuid.UUID, _MemoryInput]] = {}
        self._followup_after: dict[str, str] = {}

    def bind_inputs(self, run_lock, lookup, authority, document) -> None:
        """Share live run facts under the same lock that excludes retention and actor changes."""
        self._run_lock = run_lock
        self._run = lookup
        self._authority = authority
        self._document = document

    def _next_order(self, session_id: str) -> Followup | None:
        owner = self._sessions.get(session_id)
        previous = self._followup_after.get(session_id)
        if not previous or not owner or owner.lifecycle_status != "active" or self._session_run(owner, previous) is None:
            return None
        for entry in self._inputs.get(session_id, {}).values():
            row = entry.row
            if (row.delivery == "next_turn" and row.state == "pending"
                    and row.hold_reason is None and row.target_run_id is not None):
                return Followup(row, previous, owner.tenant_id, owner.created_by_user_id, owner.workspace_id, entry.options)
        return None

    async def due_followups(self, session_id: str | None) -> list[Followup]:
        with self._run_lock, self._lock:
            ids = (session_id,) if session_id else self._followup_after
            return list(islice((order for sid in ids if (order := self._next_order(sid))), FOLLOWUP_BATCH))

    async def hold_followups(self, order: Followup, reason: str) -> None:
        sid = order.row.session_id
        with self._run_lock, self._lock:
            if self._next_order(sid) != order:
                return
            for entry in self._inputs[sid].values():
                row = entry.row
                if row.delivery == "next_turn" and row.state == "pending" and row.hold_reason is None:
                    entry.row = replace(row, hold_reason=reason)
            if self._authority:
                self._authority.append_resource_effects(**input_effect(sid, order.author, "agent_input.held"))

    def can_start(self, session_id: str, order: Followup | None) -> bool:
        """Run lock held by the caller through root_started, excluding cancellation and competing starts."""
        with self._lock:
            return self._next_order(session_id) == order

    def root_started(self, session_id: str, order: Followup | None, run_id: str) -> None:
        with self._lock:
            self._followup_after.pop(session_id, None)
            if order is not None:
                entry = self._inputs[session_id][order.row.client_key]
                entry.row = replace(entry.row, state="claimed", followup_run_id=run_id)
                if self._authority:
                    self._authority.append_resource_effects(**input_effect(session_id, order.author, "agent_input.claim"))

    def root_deleted(self, root) -> None:
        """Detach original targets and keep a broken chain from following an unrelated root."""
        sid = root.session_id
        with self._lock:
            ended = self._followup_after.get(sid) == root.run_id
            if ended:
                self._followup_after.pop(sid)
            changed = False
            for entry in self._inputs.get(sid, {}).values():
                row = entry.row
                lost = row.target_run_id == root.run_id
                if lost:
                    entry.row = replace(row, target_run_id=None)
                    changed = True
                if (lost or (ended and row.delivery == "next_turn")) and row.state == "pending" and not row.hold_reason:
                    entry.row = replace(entry.row, hold_reason="no_confirmed_predecessor")
                    changed = True
            if changed and self._authority:
                self._authority.append_resource_effects(**input_effect(sid, root.created_by_user_id, "agent_input.held"))

    def root_ended(self, root, *, full_answer: bool) -> None:
        """The dispatch holds the run lock until the final event is written."""
        with self._lock:
            owner = self._sessions.get(root.session_id)
            if owner is None or self._session_run(owner, root.run_id) is None:
                return
            stopping = root.cancel_event.is_set()
            eligible = (full_answer and root.mode == "agent_kernel" and owner.lifecycle_status == "active"
                        and root.status == "completed" and not stopping)
            if eligible and self._authority:
                try:
                    self._authority.require_active_actor(tenant_id=owner.tenant_id, actor_user_id=owner.created_by_user_id)
                except AuthorizationRevoked:
                    eligible = False
            if eligible:
                self._followup_after[owner.id] = root.run_id
            changed = False
            for entry in self._inputs.get(owner.id, {}).values():
                row = entry.row
                if row.hold_reason or row.state not in ("pending", "claimed"):
                    continue
                hint = row.delivery == "next_step"
                if row.state == "claimed":
                    if (row.target_run_id if hint else row.followup_run_id) != root.run_id:
                        continue
                    reason = "unconfirmed"
                else:
                    if hint and row.target_run_id != root.run_id:
                        continue
                    reason = input_hold_reason(root.status, stopping, hint=hint, eligible=eligible)
                if reason:
                    entry.row = replace(row, hold_reason=reason)
                    changed = True
            if changed and self._authority:
                self._authority.append_resource_effects(**input_effect(owner.id, owner.created_by_user_id, "agent_input.held"))

    @contextmanager
    def _owned_inputs(self, owner: AgentSession):
        if self._run_lock is None:
            raise AgentSessionNotFound(owner.id)
        with self._run_lock, self._lock:
            if self._authority is not None:
                try:
                    self._authority.require_active_actor(tenant_id=owner.tenant_id, actor_user_id=owner.created_by_user_id)
                except AuthorizationRevoked as exc:
                    raise AgentSessionNotFound(owner.id) from exc
            session = require_memory_scope(
                self._sessions.get(owner.id), created_by_user_id=owner.created_by_user_id,
                workspace_id=owner.workspace_id, resource_id=owner.id, not_found=AgentSessionNotFound,
            )
            if session.lifecycle_status != "active" or session.tenant_id != owner.tenant_id:
                raise AgentSessionNotFound(owner.id)
            yield self._inputs.setdefault(owner.id, {})

    def _session_run(self, owner: AgentSession, run_id: str):
        row = self._run(run_id)
        if (row is None or row.session_id != owner.id or row.workspace_id != owner.workspace_id
                or row.created_by_user_id != owner.created_by_user_id
                or (row.created_by_tenant_id or "default") != owner.tenant_id):
            return None
        return row

    @contextmanager
    def _delivery(self, ctx):
        if self._run_lock is None:
            raise AuthorizationRevoked("Session storage is unavailable.")
        with self._run_lock, self._lock:
            owner = self._sessions.get(ctx.session_id)
            if (owner is None or owner.tenant_id != ctx.tenant_id or owner.lifecycle_status != "active"
                    or owner.workspace_id != ctx.pins.workspace_id
                    or owner.created_by_user_id != (uuid.UUID(ctx.owner_user_id) if ctx.owner_user_id else None)):
                raise AuthorizationRevoked("The agent session is no longer active.")
            if self._authority:
                self._authority.require_active_actor(tenant_id=ctx.tenant_id, actor_user_id=owner.created_by_user_id)
            root = self._session_run(owner, ctx.run_id)
            if (root is None or root.kind != "agent" or root.mode != "agent_kernel" or root.parent_run_id is not None
                    or root.current_segment_id != ctx.segment_id
                    or root.execution_actor_user_id != (uuid.UUID(ctx.actor_user_id) if ctx.actor_user_id else None)):
                raise AuthorizationRevoked("Input does not belong to this session root.")
            hints = [
                entry for entry in self._inputs.get(owner.id, {}).values()
                if entry.row.hold_reason is None and (
                    (entry.row.delivery == "next_step" and entry.row.target_run_id == ctx.run_id)
                    or entry.row.followup_run_id == ctx.run_id
                )
            ]
            yield root, hints

    def read_inputs(self, ctx, *, pending: bool) -> list[AgentInput]:
        states = ("pending",) if pending else ("claimed", "consumed")
        with self._delivery(ctx) as (_, hints):
            return [entry.row for entry in hints if entry.row.state in states]

    def transition_inputs(self, ctx, action: InputAction, input_ids: tuple[str, ...], flush):
        with self._delivery(ctx) as (root, hints):
            ensure_run_attempt(
                status=root.status, attempt=root.segment_count, expected_attempt=ctx.attempt,
                cancel_requested=root.cancel_event.is_set(), stop_allowed=True,
            )
            if action == "claim" and root.cancel_event.is_set():
                return set(), None
            source = "pending" if action == "claim" else "claimed"
            batch = [entry for entry in hints if entry.row.input_id in input_ids and entry.row.state == source]
            changed = {entry.row.input_id for entry in batch}
            sequence = None
            if changed and action == "consume":
                finish_inline(flush(ctx.run_id, input_events(ctx, input_ids, changed)))
                sequence = root.event_seq
            fields = input_transition(action, ctx.attempt, time.time())
            for entry in batch:
                entry.row = replace(entry.row, state=fields["state"], consumed_at=fields.get("consumed_at"))
                entry.run_attempt = fields["run_attempt"]
            if changed and action != "adopt" and self._authority:
                self._authority.append_resource_effects(**input_effect(
                    ctx.session_id, root.created_by_user_id, f"agent_input.{action}",
                ))
            return changed, sequence

    async def replay_input(self, owner: AgentSession, submission: Submission) -> AgentInput | None:
        with self._owned_inputs(owner) as items:
            entry = items.get(submission.client_key)
            return submission.replay(entry.row, entry.digest) if entry else None

    async def submit_input(
        self, owner: AgentSession, submission: Submission, options: dict[str, Any],
    ) -> AgentInput:
        with self._owned_inputs(owner) as items:
            previous = items.get(submission.client_key)
            if previous:
                return submission.replay(previous.row, previous.digest)
            root = self._session_run(owner, submission.target_run_id)
            if root is None or root.kind != "agent" or root.mode != "agent_kernel" or root.parent_run_id is not None:
                raise AgentSessionNotFound(owner.id)
            for ref in submission.source_refs:
                artifact = self._document(owner.id, ref.artifact_id, ref.revision) if self._document else None
                if (artifact is None or artifact.kind not in NAMED_ARTIFACT_KINDS
                        or self._session_run(owner, artifact.run_id) is None):
                    raise InputSourceDenied("The document is not readable in this session.")
            old = None
            if submission.replaces_input_id:
                old = _entry(items, submission.replaces_input_id)
                cancelled = withdraw(old.row, replacing=True)
            row = submission.admit(
                session_id=owner.id, sequence=len(items) + 1, status=root.status,
                stopping=root.cancel_event.is_set(), predecessor=self._followup_after.get(owner.id),
                remaining=_remaining(items, submission.target_run_id, exclude=old),
            )
            if self._authority is not None:
                self._authority.append_resource_effects(**input_effect(owner.id, owner.created_by_user_id, "agent_input.saved"))
            if old:
                old.row = cancelled
            items[submission.client_key] = _MemoryInput(row, submission.digest(), options)
            return row

    async def cancel_input(self, owner: AgentSession, input_id: str) -> AgentInput:
        with self._owned_inputs(owner) as items:
            entry = _entry(items, input_id)
            row = withdraw(entry.row)
            if row is not entry.row:
                if self._authority is not None:
                    self._authority.append_resource_effects(**input_effect(owner.id, owner.created_by_user_id, "agent_input.cancelled"))
                entry.row = row
            return row

    async def list_inputs(
        self, owner: AgentSession, after: int, limit: int, target_run_id: str | None,
    ) -> tuple[list[AgentInput], InputSpace | None]:
        with self._owned_inputs(owner) as items:
            rows = (
                entry.row for entry in items.values() if entry.row.sequence > after
                and (not target_run_id or entry.row.target_run_id == target_run_id)
            )
            return list(islice(rows, limit)), _remaining(items, target_run_id) if target_run_id else None

    async def claim_session(
        self, *, id: str, title: str, created_at: float,
        created_by_user_id: uuid.UUID | None, workspace_id: str | None,
        title_source: TitleSource = "manual",
    ) -> AgentSession:
        with self._lock:
            existing = self._sessions.get(id)
            if existing is not None:
                if existing.lifecycle_status != "active":
                    raise AgentSessionNotFound(id)
                return existing
            session = AgentSession(
                id=id,
                title=title,
                items_json="[]",
                title_source=title_source,
                created_at=created_at,
                updated_at=created_at,
                created_by_user_id=created_by_user_id,
                workspace_id=workspace_id,
            )
            self._sessions[id] = session
            return session

    def retains_run_context(self, *, session_id, tenant_id, owner_user_id, workspace_id) -> bool:
        """Saved conversations own their run lifetime, including deletion retries."""
        with self._lock:
            session = self._sessions.get(session_id)
            return bool(
                session is not None and session.tenant_id == tenant_id
                and session.created_by_user_id == owner_user_id
                and session.workspace_id == workspace_id
            )

    async def upsert_session(
        self, *, id: str, title: str, items_json: str, group_id: str | None,
        created_at: float,
        updated_at: float,
        created_by_user_id: uuid.UUID | None,
        workspace_id: str | None,
        title_revision: int | None = None,
        title_source: TitleSource = "manual",
    ) -> AgentSession:
        with self._lock:
            if group_id is not None:
                require_memory_scope(
                    self._groups.get(group_id),
                    created_by_user_id=created_by_user_id,
                    workspace_id=workspace_id,
                    resource_id=group_id,
                    not_found=AgentSessionGroupNotFound,
                )
            existing = self._sessions.get(id)
            if existing is not None:
                require_memory_scope(
                    existing,
                    created_by_user_id=created_by_user_id,
                    workspace_id=workspace_id,
                    resource_id=id,
                    not_found=AgentSessionNotFound,
                )
                if existing.lifecycle_status != "active":
                    raise AgentSessionNotFound(id)
                session = replace(
                    existing, **asdict(title_after_save(existing, title=title, revision=title_revision, source=title_source)),
                    items_json=items_json, group_id=group_id,
                    updated_at=updated_at,
                )
            else:
                session = AgentSession(
                    id=id, title=title, title_source=title_source, items_json=items_json, created_at=created_at,
                    group_id=group_id, updated_at=updated_at, created_by_user_id=created_by_user_id,
                    workspace_id=workspace_id,
                )
            self._sessions[id] = session
            return session

    async def apply_generated_title(
        self, session_id: str, *, title: str, revision: int, scope: ResourceScope
    ) -> bool:
        with self._lock:
            current = self._sessions.get(session_id)
            require_memory_scope(current, created_by_user_id=scope.created_by_user_id,
                                 workspace_id=scope.workspace_id, resource_id=session_id,
                                 not_found=AgentSessionNotFound)
            if current.lifecycle_status != "active":
                raise AgentSessionNotFound(session_id)
            if current.title_revision != revision or current.title_source != "initial":
                return False
            self._sessions[session_id] = replace(current, title=title, title_revision=revision + 1, title_source="generated")
            return True

    async def list_sessions(
        self, *, created_by_user_id: uuid.UUID | None, workspace_id: str | None
    ) -> list[AgentSession]:
        with self._lock:
            items = _scoped(self._sessions.values(), created_by_user_id, workspace_id)
        items.sort(key=lambda s: (s.updated_at, s.id), reverse=True)
        return items

    async def get_session(self, session_id: str, *, metadata_only: bool = False) -> AgentSession:
        with self._lock:
            session = self._sessions.get(session_id)
        if session is None:
            raise AgentSessionNotFound(session_id)
        return replace(session, items_json="[]") if metadata_only else session

    async def delete_session(
        self, session_id: str, *, scope: ResourceScope
    ) -> None:
        with self._lock:
            require_memory_scope(
                self._sessions.get(session_id),
                created_by_user_id=scope.created_by_user_id,
                workspace_id=scope.workspace_id,
                resource_id=session_id,
                not_found=AgentSessionNotFound,
            )
            self._sessions.pop(session_id, None)
            self._inputs.pop(session_id, None)
            self._followup_after.pop(session_id, None)

    async def set_session_deletion_state(
        self,
        session_id: str,
        *,
        scope: ResourceScope,
        lifecycle_status: str,
        deletion_operation_id: str,
        deletion_stage: str,
        deletion_error: str | None,
    ) -> None:
        with self._lock:
            session = require_memory_scope(
                self._sessions.get(session_id),
                created_by_user_id=scope.created_by_user_id,
                workspace_id=scope.workspace_id,
                resource_id=session_id,
                not_found=AgentSessionNotFound,
            )
            self._sessions[session_id] = replace(
                session,
                lifecycle_status=lifecycle_status,
                deletion_operation_id=deletion_operation_id,
                deletion_stage=deletion_stage,
                deletion_error=deletion_error,
            )

    async def count_session_residuals(
        self, session_id: str, *, scope: ResourceScope
    ) -> int:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return 0
            try:
                require_memory_scope(
                    session,
                    created_by_user_id=scope.created_by_user_id,
                    workspace_id=scope.workspace_id,
                    resource_id=session_id,
                    not_found=AgentSessionNotFound,
                )
            except AgentSessionNotFound:
                return 0
            return 1

    async def upsert_group(
        self, *, id: str, title: str, created_at: float, updated_at: float,
        created_by_user_id: uuid.UUID | None, workspace_id: str | None,
    ) -> AgentSessionGroup:
        with self._lock:
            existing = self._groups.get(id)
            if existing is not None:
                require_memory_scope(
                    existing,
                    created_by_user_id=created_by_user_id,
                    workspace_id=workspace_id,
                    resource_id=id,
                    not_found=AgentSessionGroupNotFound,
                )
                group = replace(existing, title=title, updated_at=updated_at)
            else:
                group = AgentSessionGroup(
                    id=id, title=title, created_at=created_at,
                    updated_at=updated_at, created_by_user_id=created_by_user_id,
                    workspace_id=workspace_id,
                )
            self._groups[id] = group
            return group

    async def claim_group(
        self, *, id: str, title: str, created_at: float,
        created_by_user_id: uuid.UUID | None, workspace_id: str | None,
    ) -> AgentSessionGroup:
        with self._lock:
            existing = self._groups.get(id)
            if existing is not None:
                return existing
            group = AgentSessionGroup(
                id=id, title=title, created_at=created_at,
                updated_at=created_at, created_by_user_id=created_by_user_id,
                workspace_id=workspace_id,
            )
            self._groups[id] = group
            return group

    async def list_groups(
        self, *, created_by_user_id: uuid.UUID | None, workspace_id: str | None
    ) -> list[AgentSessionGroup]:
        with self._lock:
            items = _scoped(
                self._groups.values(), created_by_user_id, workspace_id
            )
        items.sort(key=lambda group: (group.created_at, group.id), reverse=True)
        return items

    async def delete_group(
        self, group_id: str, *, scope: ResourceScope
    ) -> None:
        with self._lock:
            require_memory_scope(
                self._groups.get(group_id),
                created_by_user_id=scope.created_by_user_id,
                workspace_id=scope.workspace_id,
                resource_id=group_id,
                not_found=AgentSessionGroupNotFound,
            )
            self._groups.pop(group_id, None)
            for session_id, session in list(self._sessions.items()):
                if session.group_id == group_id:
                    self._sessions[session_id] = replace(
                        session, group_id=None
                    )


def _scoped(
    values,
    created_by_user_id: uuid.UUID | None,
    workspace_id: str | None,
):
    items = list(values)
    if created_by_user_id is not None:
        items = [i for i in items if i.created_by_user_id == created_by_user_id]
    if workspace_id is not None:
        items = [i for i in items if i.workspace_id == workspace_id]
    return items
