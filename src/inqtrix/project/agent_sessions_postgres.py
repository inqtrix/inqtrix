"""Postgres-backed agent-session store (durable Agent-Desk tier).

Sessions persist relationally, scoped per ``(tenant_id, created_by_user_id,
workspace_id)`` with the inherited tenant-session lifecycle
(:class:`BaseSessionStore`). Session history includes the settings
body. Metadata-only access checks do not read it.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from typing import Any

from sqlalchemy import and_, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from inqtrix.harness.contracts.ports import AgentInput
from inqtrix.storage.agent_control_orm import run_artifact_revisions, run_artifacts
from inqtrix.storage.identity_orm import active_account, users
from inqtrix.storage.resource_access import append_resource_effects
from inqtrix.storage.runs_orm import runs
from inqtrix.artifact_names import NAMED_ARTIFACT_KINDS
from inqtrix.project.agent_inputs import (
    MAX_INPUTS, MAX_TOTAL_INPUT_BYTES, InputSourceDenied, InputSpace, Submission, input_effect, withdraw,
)

from inqtrix.project.base_session_store import (
    BaseSessionStore,
    DEFAULT_TENANT as _DEFAULT_TENANT,
)
from inqtrix.project.deletion_fence import reject_retained_deletion_target
from inqtrix.project.agent_sessions_ports import (
    AgentSession,
    AgentSessionGroup,
    AgentSessionGroupNotFound,
    FOLLOWUP_BATCH,
    Followup,
    AgentSessionNotFound,
)
from inqtrix.project.session_titles import TitleSource, check_legacy_title_conflict, generated_title_update, legacy_title_condition, title_update_columns
from inqtrix.storage.scoped_upsert import (
    ResourceScope,
    delete_scoped_postgres,
    require_scoped_parent,
    scoped_postgres_upsert,
)
from inqtrix.storage.agent_sessions_orm import (
    agent_inputs,
    stored_input,
    first_turn_id,
    waiting_turns,
    agent_session_groups,
    agent_sessions,
)

# Metadata columns (everything EXCEPT the heavy items_json) for the list path.
_META_COLUMNS = (
    agent_sessions.c.id,
    agent_sessions.c.tenant_id,
    agent_sessions.c.created_by_user_id,
    agent_sessions.c.workspace_id,
    agent_sessions.c.title,
    agent_sessions.c.title_revision,
    agent_sessions.c.title_source,
    agent_sessions.c.group_id,
    agent_sessions.c.lifecycle_status,
    agent_sessions.c.deletion_operation_id,
    agent_sessions.c.deletion_stage,
    agent_sessions.c.deletion_error,
    agent_sessions.c.created_at,
    agent_sessions.c.updated_at,
)


class PostgresAgentSessionStore(BaseSessionStore):
    """Durable
    :class:`~inqtrix.project.agent_sessions_ports.AgentSessionStore`."""

    @staticmethod
    async def _lock_input_owner(db, owner: AgentSession, target: str | None = None, *, reading: bool = False):
        """Lock the live author, then the addressed root, then the private session.

        A missing target still permits a retry: retention leaves the digest on the receipt.
        """
        author = owner.created_by_user_id
        if author is not None and not await db.scalar(
            select(users.c.id).where(
                users.c.tenant_id == owner.tenant_id, users.c.id == author, active_account(),
            ).with_for_update(read=True)
        ):
            raise AgentSessionNotFound(owner.id)
        root = None
        if target is not None:
            root = (await db.execute(
                select(runs.c.status, runs.c.cancel_requested).where(
                    runs.c.run_id == target, runs.c.tenant_id == owner.tenant_id,
                    runs.c.session_id == owner.id, runs.c.kind == "agent", runs.c.mode == "agent_kernel",
                    runs.c.parent_run_id.is_(None),
                    runs.c.created_by_user_id.is_not_distinct_from(author),
                    func.coalesce(runs.c.created_by_tenant_id, "default") == owner.tenant_id,
                    runs.c.workspace_id.is_not_distinct_from(owner.workspace_id),
                ).with_for_update()
            )).first()
        current = (await db.execute(
            select(agent_sessions.c.input_seq, agent_sessions.c.followup_after_run_id).where(
                *_session_filters(owner),
            ).with_for_update(read=reading)
        )).first()
        if current is None:
            raise AgentSessionNotFound(owner.id)
        return current, root

    @staticmethod
    async def _receipt(db, owner: AgentSession, submission: Submission) -> AgentInput | None:
        previous = (await db.execute(
            select(agent_inputs).where(*_input_filters(owner), agent_inputs.c.client_key == submission.client_key)
        )).first()
        if previous is None:
            return None
        return submission.replay(stored_input(previous), previous.request_digest)

    async def due_followups(self, session_id: str | None) -> list[Followup]:
        query = select(
            agent_inputs, agent_sessions.c.workspace_id, agent_sessions.c.followup_after_run_id,
        ).select_from(agent_inputs).join(
            agent_sessions, agent_sessions.c.id == agent_inputs.c.session_id,
        ).where(
            *waiting_turns(_DEFAULT_TENANT, agent_sessions.c.id),
            agent_inputs.c.input_id == first_turn_id(_DEFAULT_TENANT, agent_sessions.c.id),
            agent_sessions.c.tenant_id == _DEFAULT_TENANT, agent_sessions.c.lifecycle_status == "active",
            agent_sessions.c.followup_after_run_id.is_not(None),
            agent_inputs.c.author_user_id.is_not_distinct_from(agent_sessions.c.created_by_user_id),
        )
        if session_id is not None:
            query = query.where(agent_sessions.c.id == session_id)
        async with self._session() as db:
            rows = await db.execute(query.order_by(agent_inputs.c.created_at, agent_inputs.c.input_id).limit(FOLLOWUP_BATCH))
            return [Followup(stored_input(row), row.followup_after_run_id, row.tenant_id,
                             row.author_user_id, row.workspace_id, row.options) for row in rows]

    async def hold_followups(self, order: Followup, reason: str) -> None:
        sid = order.row.session_id
        async with self._session() as db:
            previous = await db.scalar(select(agent_sessions.c.followup_after_run_id).where(
                agent_sessions.c.tenant_id == order.tenant_id, agent_sessions.c.id == sid,
                agent_sessions.c.created_by_user_id.is_not_distinct_from(order.author),
                agent_sessions.c.lifecycle_status == "active",
            ).with_for_update())
            if previous != order.predecessor:
                return
            changed = await db.execute(update(agent_inputs).where(
                *waiting_turns(order.tenant_id, sid),
                first_turn_id(order.tenant_id, sid) == order.row.input_id,
            ).values(hold_reason=reason))
            if changed.rowcount:
                await append_resource_effects(db, **input_effect(sid, order.author, "agent_input.held"))

    async def replay_input(self, owner: AgentSession, submission: Submission) -> AgentInput | None:
        async with self._session() as db:
            await self._lock_input_owner(db, owner, reading=True)
            return await self._receipt(db, owner, submission)

    async def submit_input(
        self, owner: AgentSession, submission: Submission, options: dict[str, Any],
    ) -> AgentInput:
        async with self._session() as db:
            current, root = await self._lock_input_owner(db, owner, submission.target_run_id)
            previous = await self._receipt(db, owner, submission)
            if previous is not None:
                return previous
            if root is None:
                raise AgentSessionNotFound(owner.id)
            for ref in submission.source_refs:
                readable = await db.scalar(
                    select(run_artifacts.c.artifact_id)
                    .join(runs, runs.c.run_id == run_artifacts.c.run_id)
                    .join(run_artifact_revisions, run_artifact_revisions.c.artifact_id == run_artifacts.c.artifact_id)
                    .where(
                        run_artifact_revisions.c.tenant_id == owner.tenant_id,
                        run_artifact_revisions.c.revision == ref.revision,
                        run_artifacts.c.artifact_id == ref.artifact_id, run_artifacts.c.session_id == owner.id,
                        run_artifacts.c.tenant_id == owner.tenant_id, run_artifacts.c.kind.in_(NAMED_ARTIFACT_KINDS),
                        runs.c.tenant_id == owner.tenant_id,
                        runs.c.created_by_user_id.is_not_distinct_from(owner.created_by_user_id),
                        runs.c.session_id == owner.id, runs.c.workspace_id.is_not_distinct_from(owner.workspace_id),
                    )
                )
                if readable is None:
                    raise InputSourceDenied("The document is not readable in this session.")
            if submission.replaces_input_id:
                await self._withdraw(db, owner, submission.replaces_input_id, replacing=True)
            row = submission.admit(
                session_id=owner.id, sequence=current.input_seq + 1, status=root.status,
                stopping=root.cancel_requested, predecessor=current.followup_after_run_id,
                remaining=await _remaining(db, owner, submission.target_run_id),
            )
            await db.execute(update(agent_sessions).where(*_session_filters(owner)).values(input_seq=row.sequence))
            await db.execute(agent_inputs.insert().values(
                **asdict(row), tenant_id=owner.tenant_id, author_user_id=owner.created_by_user_id,
                request_digest=submission.digest(), options=options,
            ))
            await append_resource_effects(db, **input_effect(owner.id, owner.created_by_user_id, "agent_input.saved"))
            return row

    @staticmethod
    async def _withdraw(db, owner: AgentSession, input_id: str, *, replacing: bool = False) -> AgentInput:
        filters = (*_input_filters(owner), agent_inputs.c.input_id == input_id)
        stored = (await db.execute(select(agent_inputs).where(*filters).with_for_update())).first()
        previous = stored_input(stored) if stored is not None else None
        row = withdraw(previous, replacing=replacing)
        if row is not previous:
            await db.execute(update(agent_inputs).where(*filters).values(state=row.state, hold_reason=None))
            if not replacing:
                await append_resource_effects(db, **input_effect(owner.id, owner.created_by_user_id, "agent_input.cancelled"))
        return row

    async def cancel_input(self, owner: AgentSession, input_id: str) -> AgentInput:
        async with self._session() as db:
            await self._lock_input_owner(db, owner)
            return await self._withdraw(db, owner, input_id)

    async def list_inputs(
        self, owner: AgentSession, after: int, limit: int, target_run_id: str | None,
    ) -> tuple[list[AgentInput], InputSpace | None]:
        async with self._session() as db:
            await self._lock_input_owner(db, owner, reading=True)
            query = select(agent_inputs).where(*_input_filters(owner), agent_inputs.c.sequence > after)
            remaining = None
            if target_run_id:
                query = query.where(agent_inputs.c.target_run_id == target_run_id)
                remaining = await _remaining(db, owner, target_run_id)
            rows = await db.execute(query.order_by(agent_inputs.c.sequence).limit(limit))
            return [stored_input(row) for row in rows], remaining

    async def claim_session(
        self, *, id: str, title: str, created_at: float,
        created_by_user_id: uuid.UUID | None, workspace_id: str | None,
        title_source: TitleSource = "manual",
    ) -> AgentSession:
        values = dict(
            id=id,
            tenant_id=_DEFAULT_TENANT,
            created_by_user_id=created_by_user_id,
            workspace_id=workspace_id,
            title=title,
            title_source=title_source,
            group_id=None,
            items_json="[]",
            created_at=created_at,
            updated_at=created_at,
        )
        async with self._session() as session:
            await reject_retained_deletion_target(
                session,
                target_kind="agent_session",
                target_id=id,
                tenant_id=_DEFAULT_TENANT,
                not_found=AgentSessionNotFound,
            )
            row = (
                await session.execute(
                    pg_insert(agent_sessions)
                    .values(**values)
                    .on_conflict_do_nothing(index_elements=[agent_sessions.c.id])
                    .returning(agent_sessions)
                )
            ).first()
            if row is None:
                row = (
                    await session.execute(
                        select(agent_sessions).where(
                            agent_sessions.c.tenant_id == _DEFAULT_TENANT,
                            agent_sessions.c.id == id,
                            agent_sessions.c.lifecycle_status == "active",
                        )
                    )
                ).first()
                if row is None:
                    raise AgentSessionNotFound(id)
        return _from_row(row)

    async def upsert_session(
        self, *, id: str, title: str, items_json: str, group_id: str | None,
        created_at: float,
        updated_at: float,
        created_by_user_id: uuid.UUID | None,
        workspace_id: str | None,
        title_revision: int | None = None,
        title_source: TitleSource = "manual",
    ) -> AgentSession:
        values = dict(
            id=id, tenant_id=_DEFAULT_TENANT, created_by_user_id=created_by_user_id,
            workspace_id=workspace_id, title=title, group_id=group_id,
            title_revision=0, title_source=title_source,
            items_json=items_json,
            created_at=created_at, updated_at=updated_at,
        )
        mutable = ["title", "title_revision", "title_source", "group_id", "items_json", "updated_at"]
        stmt = scoped_postgres_upsert(
            pg_insert(agent_sessions),
            agent_sessions,
            values,
            mutable,
            extra_condition=and_(agent_sessions.c.lifecycle_status == "active",
                legacy_title_condition(agent_sessions, pg_insert(agent_sessions).excluded.title, title_revision)),
            column_updates=title_update_columns(
                agent_sessions, title=pg_insert(agent_sessions).excluded.title,
                revision=title_revision, source=title_source,
            ),
        ).returning(agent_sessions)
        async with self._session() as session:
            await reject_retained_deletion_target(
                session,
                target_kind="agent_session",
                target_id=id,
                tenant_id=_DEFAULT_TENANT,
                not_found=AgentSessionNotFound,
            )
            if group_id is not None:
                await require_scoped_parent(
                    session,
                    table=agent_session_groups,
                    parent_id=group_id,
                    tenant_id=_DEFAULT_TENANT,
                    created_by_user_id=created_by_user_id,
                    workspace_id=workspace_id,
                    not_found=AgentSessionGroupNotFound,
                )
            row = (await session.execute(stmt)).first()
            if row is None and title_revision is None:
                await check_legacy_title_conflict(session, agent_sessions, id, ResourceScope(created_by_user_id, workspace_id), title, tenant_id=_DEFAULT_TENANT)
        if row is None:
            raise AgentSessionNotFound(id)
        return _from_row(row)

    async def apply_generated_title(
        self, session_id: str, *, title: str, revision: int, scope: ResourceScope
    ) -> bool:
        async with self._session() as session:
            await require_scoped_parent(session, table=agent_sessions, parent_id=session_id,
                tenant_id=_DEFAULT_TENANT, created_by_user_id=scope.created_by_user_id,
                workspace_id=scope.workspace_id, not_found=AgentSessionNotFound,
                extra_condition=agent_sessions.c.lifecycle_status == "active")
            result = await session.execute(generated_title_update(
                agent_sessions, resource_id=session_id, tenant_id=_DEFAULT_TENANT,
                scope=scope, title=title, revision=revision,
            ))
            return result.scalar_one_or_none() is not None

    async def list_sessions(
        self, *, created_by_user_id: uuid.UUID | None, workspace_id: str | None
    ) -> list[AgentSession]:
        query = _scoped_query(
            select(*_META_COLUMNS, agent_sessions.c.items_json),
            agent_sessions, created_by_user_id, workspace_id,
        )
        query = query.order_by(
            agent_sessions.c.updated_at.desc(), agent_sessions.c.id.desc()
        )
        async with self._session() as session:
            rows = (await session.execute(query)).all()
        return [_from_row(row) for row in rows]

    async def get_session(self, session_id: str, *, metadata_only: bool = False) -> AgentSession:
        query = (select(*_META_COLUMNS) if metadata_only else select(agent_sessions)).where(
            agent_sessions.c.tenant_id == _DEFAULT_TENANT,
            agent_sessions.c.id == session_id,
        )
        async with self._session() as session:
            row = (await session.execute(query)).first()
        if row is None:
            raise AgentSessionNotFound(session_id)
        return _from_row(row)

    async def delete_session(
        self, session_id: str, *, scope: ResourceScope
    ) -> None:
        async with self._session() as session:
            await delete_scoped_postgres(
                session, table=agent_sessions, resource_id=session_id,
                tenant_id=_DEFAULT_TENANT, scope=scope,
                not_found=AgentSessionNotFound,
            )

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
        async with self._session() as session:
            changed = await session.scalar(
                update(agent_sessions)
                .where(
                    agent_sessions.c.tenant_id == _DEFAULT_TENANT,
                    agent_sessions.c.id == session_id,
                    agent_sessions.c.created_by_user_id.is_not_distinct_from(
                        scope.created_by_user_id
                    ),
                    agent_sessions.c.workspace_id.is_not_distinct_from(
                        scope.workspace_id
                    ),
                )
                .values(
                    lifecycle_status=lifecycle_status,
                    deletion_operation_id=deletion_operation_id,
                    deletion_stage=deletion_stage,
                    deletion_error=deletion_error,
                )
                .returning(agent_sessions.c.id)
            )
            if changed is None:
                raise AgentSessionNotFound(session_id)

    async def count_session_residuals(
        self, session_id: str, *, scope: ResourceScope
    ) -> int:
        async with self._session() as session:
            return int(
                await session.scalar(
                    select(func.count())
                    .select_from(agent_sessions)
                    .where(
                        agent_sessions.c.tenant_id == _DEFAULT_TENANT,
                        agent_sessions.c.id == session_id,
                        agent_sessions.c.created_by_user_id.is_not_distinct_from(
                            scope.created_by_user_id
                        ),
                        agent_sessions.c.workspace_id.is_not_distinct_from(
                            scope.workspace_id
                        ),
                    )
                )
                or 0
            )

    async def upsert_group(
        self, *, id: str, title: str, created_at: float, updated_at: float,
        created_by_user_id: uuid.UUID | None, workspace_id: str | None,
    ) -> AgentSessionGroup:
        values = dict(
            id=id, tenant_id=_DEFAULT_TENANT, created_by_user_id=created_by_user_id,
            workspace_id=workspace_id, title=title, created_at=created_at,
            updated_at=updated_at,
        )
        stmt = scoped_postgres_upsert(
            pg_insert(agent_session_groups),
            agent_session_groups,
            values,
            ["title", "updated_at"],
        ).returning(agent_session_groups)
        async with self._session() as session:
            row = (await session.execute(stmt)).first()
        if row is None:
            raise AgentSessionGroupNotFound(id)
        return _group_from_row(row)

    async def claim_group(
        self, *, id: str, title: str, created_at: float,
        created_by_user_id: uuid.UUID | None, workspace_id: str | None,
    ) -> AgentSessionGroup:
        values = dict(
            id=id, tenant_id=_DEFAULT_TENANT,
            created_by_user_id=created_by_user_id, workspace_id=workspace_id,
            title=title, created_at=created_at, updated_at=created_at,
        )
        async with self._session() as session:
            row = (
                await session.execute(
                    pg_insert(agent_session_groups)
                    .values(**values)
                    .on_conflict_do_nothing(
                        index_elements=[agent_session_groups.c.id]
                    )
                    .returning(agent_session_groups)
                )
            ).first()
            if row is None:
                row = (
                    await session.execute(
                        select(agent_session_groups).where(
                            agent_session_groups.c.tenant_id
                            == _DEFAULT_TENANT,
                            agent_session_groups.c.id == id,
                        )
                    )
                ).one()
        return _group_from_row(row)

    async def list_groups(
        self, *, created_by_user_id: uuid.UUID | None, workspace_id: str | None
    ) -> list[AgentSessionGroup]:
        query = _scoped_query(
            select(agent_session_groups), agent_session_groups,
            created_by_user_id, workspace_id,
        )
        query = query.order_by(
            agent_session_groups.c.created_at.desc(),
            agent_session_groups.c.id.desc(),
        )
        async with self._session() as session:
            rows = (await session.execute(query)).all()
        return [_group_from_row(row) for row in rows]

    async def delete_group(
        self, group_id: str, *, scope: ResourceScope
    ) -> None:
        async with self._session() as session:
            await delete_scoped_postgres(
                session, table=agent_session_groups, resource_id=group_id,
                tenant_id=_DEFAULT_TENANT, scope=scope,
                not_found=AgentSessionGroupNotFound,
            )


def _from_row(row) -> AgentSession:
    return AgentSession(
        id=row.id,
        title=row.title,
        title_revision=row.title_revision,
        title_source=row.title_source,
        group_id=row.group_id,
        items_json=getattr(row, "items_json", "[]") or "[]",
        created_at=row.created_at,
        updated_at=row.updated_at,
        tenant_id=row.tenant_id,
        created_by_user_id=row.created_by_user_id,
        workspace_id=row.workspace_id,
        lifecycle_status=getattr(row, "lifecycle_status", "active") or "active",
        deletion_operation_id=getattr(row, "deletion_operation_id", None),
        deletion_stage=getattr(row, "deletion_stage", None),
        deletion_error=getattr(row, "deletion_error", None),
    )


def _group_from_row(row) -> AgentSessionGroup:
    return AgentSessionGroup(
        id=row.id,
        title=row.title,
        created_at=row.created_at,
        updated_at=row.updated_at,
        tenant_id=row.tenant_id,
        created_by_user_id=row.created_by_user_id,
        workspace_id=row.workspace_id,
    )


def _scoped_query(
    query, table, created_by_user_id: uuid.UUID | None, workspace_id
):
    query = query.where(table.c.tenant_id == _DEFAULT_TENANT)
    if created_by_user_id is not None:
        query = query.where(table.c.created_by_user_id == created_by_user_id)
    if workspace_id is not None:
        query = query.where(table.c.workspace_id == workspace_id)
    return query


def _session_filters(owner: AgentSession):
    return (
        agent_sessions.c.id == owner.id, agent_sessions.c.tenant_id == owner.tenant_id,
        agent_sessions.c.created_by_user_id.is_not_distinct_from(owner.created_by_user_id),
        agent_sessions.c.workspace_id.is_not_distinct_from(owner.workspace_id),
        agent_sessions.c.lifecycle_status == "active",
    )


def _input_filters(owner: AgentSession):
    return (
        agent_inputs.c.tenant_id == owner.tenant_id, agent_inputs.c.session_id == owner.id,
        agent_inputs.c.author_user_id.is_not_distinct_from(owner.created_by_user_id),
    )


async def _remaining(db, owner: AgentSession, target: str) -> InputSpace:
    count, size = (await db.execute(
        select(func.count(), func.sum(func.octet_length(agent_inputs.c.text))).where(
            *_input_filters(owner), agent_inputs.c.target_run_id == target, agent_inputs.c.state != "cancelled",
        )
    )).one()
    return InputSpace(MAX_INPUTS - count, MAX_TOTAL_INPUT_BYTES - (size or 0))
