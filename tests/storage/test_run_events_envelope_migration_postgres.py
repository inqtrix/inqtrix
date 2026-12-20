"""Run the revision that gives the rows of a run's log their envelope against a real, isolated schema.

Rows stored before it keep their place and their payload, read 1 as their version and no segment, attempt or
call; the downgrade drops the columns and keeps the rows. A stored child row gets its place in the child tree,
and the downgrade takes exactly that again. After the upgrade the code reads the old rows and writes new ones
with their envelope: the cutover.
"""

from __future__ import annotations

import json
import os
import uuid
from contextlib import asynccontextmanager
from typing import Any

import pytest
import pytest_asyncio
from alembic import command
from sqlalchemy import select, text

from inqtrix.harness.contracts.events import RUN_CANCEL_REQUESTED_EVENT, TOOL_STARTED_EVENT, PendingEvent
from inqtrix.runs.event_sink import LockedRunPath, append_events
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.migrate import build_alembic_config
from inqtrix.storage.runs_orm import run_events

URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.postgres
PREVIOUS = "0106_runs_terminal_finished"
HEAD = "0107_run_events_envelope_v2"

CHILD_PROGRESS = "inqtrix.agent.child.progress"
QUEUED = '{"status": "queued", "queue_position": 1}'
"""A row's payload as the old code stored it, byte for byte."""
DELEGATED = {
    "task_id": "call_9:0",
    "child_run_id": "run-child",
    "run_status": "running",
    "event_type": "inqtrix.run.started",
    "updated_at": 2.5,
}
UNNAMED = {
    "child_run_id": "run-child",
    "run_status": "running",
    "event_type": "inqtrix.node.started",
    "updated_at": 3.5,
}
"""A stored child row without ``task_id``."""
PLACE = {"path": ["run-child"], "depth": 1, "origin_sequence": None}
ENVELOPE = ("schema_version", "segment_id", "attempt", "invocation_id")


@pytest_asyncio.fixture()
async def isolated_schema():
    engine = build_engine(URL, null_pool=True)
    schema = f"inqtrix_envelope_{uuid.uuid4().hex}"
    async with engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        yield engine, schema
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()


async def _migrate(fixture, revision, *, downgrade=False):
    engine, schema = fixture
    async with engine.begin() as connection:
        await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))

        def apply(sync):
            config = build_alembic_config(URL)
            config.attributes["connection"] = sync
            config.attributes["version_table_schema"] = schema
            (command.downgrade if downgrade else command.upgrade)(config, revision)

        await connection.run_sync(apply)


async def _execute(fixture, statement, parameters=None):
    engine, schema = fixture
    async with engine.begin() as connection:
        await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        result = await connection.execute(text(statement), parameters or {})
        return result.all() if result.returns_rows else []


@asynccontextmanager
async def _transaction(fixture):
    """A session of the code whose transaction works in the isolated schema."""
    engine, schema = fixture
    async with build_session_factory(engine)() as session:
        async with session.begin():
            await session.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            yield session


async def _store_the_old_log(fixture) -> None:
    """A parent's log as the code before the revision stored it: a lifecycle row and two child rows."""
    await _migrate(fixture, PREVIOUS)
    await _execute(
        fixture,
        "INSERT INTO runs (run_id, question, created_at, mode, workflow_contract, kind, event_seq) "
        "VALUES ('run-parent', 'q', 1, 'agent_kernel', 1, 'agent', 3)",
    )
    await _execute(
        fixture,
        "INSERT INTO run_events (run_id, sequence, type, created_at, data) VALUES "
        "('run-parent', 1, 'inqtrix.run.queued', 1.5, CAST(:queued AS json)), "
        "('run-parent', 2, :child, 2.5, CAST(:delegated AS json)), "
        "('run-parent', 3, :child, 3.5, CAST(:unnamed AS json))",
        {
            "queued": QUEUED,
            "child": CHILD_PROGRESS,
            "delegated": json.dumps(DELEGATED),
            "unnamed": json.dumps(UNNAMED),
        },
    )


async def _payloads(fixture) -> dict[int, dict[str, Any]]:
    rows = await _execute(fixture, "SELECT sequence, data::text FROM run_events ORDER BY sequence")
    return {sequence: json.loads(data) for sequence, data in rows}


async def _envelope_columns(fixture) -> list[str]:
    rows = await _execute(
        fixture,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'run_events' "
        "AND column_name IN ('schema_version', 'segment_id', 'attempt', 'invocation_id') ORDER BY column_name",
    )
    return [row[0] for row in rows]


@pytest.mark.asyncio
async def test_rows_stored_before_keep_their_place_and_payload_and_read_version_one_and_no_segment(isolated_schema):
    if not URL:
        pytest.skip("needs INQTRIX_TEST_DATABASE_URL")
    await _store_the_old_log(isolated_schema)

    await _migrate(isolated_schema, HEAD)

    rows = await _execute(
        isolated_schema,
        "SELECT run_id, sequence, type, created_at, data::text, schema_version, segment_id, attempt, invocation_id "
        "FROM run_events ORDER BY sequence",
    )
    assert [tuple(row[:4]) for row in rows] == [
        ("run-parent", 1, "inqtrix.run.queued", 1.5),
        ("run-parent", 2, CHILD_PROGRESS, 2.5),
        ("run-parent", 3, CHILD_PROGRESS, 3.5),
    ]
    assert rows[0][4] == QUEUED, "a row that is no child row was rewritten"
    assert [tuple(row[5:]) for row in rows] == [(1, None, None, None)] * 3

    await _migrate(isolated_schema, PREVIOUS, downgrade=True)

    assert await _envelope_columns(isolated_schema) == []
    kept = await _execute(isolated_schema, "SELECT sequence, data::text FROM run_events ORDER BY sequence")
    assert [row[0] for row in kept] == [1, 2, 3] and kept[0][1] == QUEUED


@pytest.mark.asyncio
async def test_a_stored_child_row_gets_its_place_in_the_tree_and_the_downgrade_takes_it_again(isolated_schema):
    if not URL:
        pytest.skip("needs INQTRIX_TEST_DATABASE_URL")
    await _store_the_old_log(isolated_schema)

    await _migrate(isolated_schema, HEAD)

    assert await _payloads(isolated_schema) == {
        1: json.loads(QUEUED),
        2: {**DELEGATED, **PLACE, "parent_invocation_id": "call_9"},
        3: {**UNNAMED, **PLACE},
    }

    await _migrate(isolated_schema, PREVIOUS, downgrade=True)
    assert await _payloads(isolated_schema) == {1: json.loads(QUEUED), 2: DELEGATED, 3: UNNAMED}

    await _migrate(isolated_schema, HEAD)
    assert (await _payloads(isolated_schema))[2] == {**DELEGATED, **PLACE, "parent_invocation_id": "call_9"}


@pytest.mark.asyncio
async def test_after_the_upgrade_the_code_reads_the_old_rows_and_writes_new_ones_with_their_envelope(isolated_schema):
    if not URL:
        pytest.skip("needs INQTRIX_TEST_DATABASE_URL")
    await _store_the_old_log(isolated_schema)
    await _migrate(isolated_schema, HEAD)

    async with _transaction(isolated_schema) as session:
        await append_events(
            session,
            LockedRunPath.of_written_run("run-parent"),
            [
                PendingEvent(
                    TOOL_STARTED_EVENT,
                    {"tool": "web_instant", "tool_call_id": "call_1", "invocation_id": "call_1"},
                    segment_id="seg_parent_2",
                    attempt=2,
                    invocation_id="call_1",
                ),
                PendingEvent(RUN_CANCEL_REQUESTED_EVENT, {"status": "running", "reason": "client_requested_cancel"}),
            ],
            status="running",
        )
    async with _transaction(isolated_schema) as session:
        rows = (
            await session.execute(
                select(run_events).where(run_events.c.run_id == "run-parent").order_by(run_events.c.sequence)
            )
        ).mappings().all()

    assert [(row["sequence"], row["type"], *(row[name] for name in ENVELOPE)) for row in rows] == [
        (1, "inqtrix.run.queued", 1, None, None, None),
        (2, CHILD_PROGRESS, 1, None, None, None),
        (3, CHILD_PROGRESS, 1, None, None, None),
        (4, TOOL_STARTED_EVENT, 1, "seg_parent_2", 2, "call_1"),
        (5, RUN_CANCEL_REQUESTED_EVENT, 1, None, None, None),
    ]
    assert rows[1]["data"] == {**DELEGATED, **PLACE, "parent_invocation_id": "call_9"}
