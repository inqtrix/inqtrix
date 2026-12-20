"""Run the revision that deletes the stored rows of a published answer's text against a real, isolated schema.

The rows of the type go in every run, across the batches the revision deletes in; every other row keeps its place,
its type, its time and its payload, and each run keeps its counter, so the next event of a run takes a sequence no
deleted row held. A stream that resumes after a deleted row reads on with the next stored one, whose
``prev_sequence`` names the deleted row's sequence: the chain has no gap. The downgrade refuses, and the rows stay
deleted: the revision is irreversible.
"""

from __future__ import annotations

import importlib
import json
import os
import uuid
from contextlib import asynccontextmanager
from typing import Any

import pytest
import pytest_asyncio
from alembic import command
from sqlalchemy import text

from inqtrix.harness.contracts.events import RUN_COMPLETED_EVENT, PendingEvent
from inqtrix.runs.event_sink import LockedRunPath, append_events
from inqtrix.runs.event_tail import TailSubscription
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.migrate import build_alembic_config

URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.postgres
PREVIOUS = "0109_job_leases"
HEAD = "0110_drop_output_text_delta"
TEXT_ROW = "inqtrix.output_text.delta"
"""The type of the rows the revision deletes, as the code before it stored them."""

PUBLICATION = {"artifact_id": "art_answer", "publication_id": "pub_answer"}
LOG: tuple[tuple[int, str, dict[str, Any]], ...] = (
    (1, "inqtrix.run.queued", {"status": "queued", "queue_position": 1}),
    (2, "inqtrix.run.started", {"status": "running"}),
    (3, "inqtrix.answer.started", {**PUBLICATION, "status": "writing"}),
    (4, TEXT_ROW, {**PUBLICATION, "offset": 0, "delta": "Erster Teil, "}),
    (5, TEXT_ROW, {**PUBLICATION, "offset": 13, "delta": "zweiter Teil."}),
    (6, "inqtrix.answer.ready", {**PUBLICATION, "bytes": 26, "status": "ready"}),
)
"""A run's log as the code before the revision stored it: the answer's text in two rows inside its bracket."""
RUNS = ("run-text-a", "run-text-b")
CUT = "run-text-cut"
"""A run whose log ends in text rows: its publication stopped before its end was written."""
CUT_LOG = LOG[:5]


@pytest_asyncio.fixture()
async def isolated_schema():
    engine = build_engine(URL, null_pool=True)
    schema = f"inqtrix_text_rows_{uuid.uuid4().hex}"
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
        return [tuple(row) for row in result.all()] if result.returns_rows else []


@asynccontextmanager
async def _transaction(fixture):
    """A session of the code whose transaction works in the isolated schema."""
    engine, schema = fixture
    async with build_session_factory(engine)() as session:
        async with session.begin():
            await session.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            yield session


async def _store_the_old_logs(fixture) -> None:
    """Three runs whose logs the code before the revision stored, each with its counter at its last row: two whose
    publication ended, one whose log ends in text rows."""
    await _migrate(fixture, PREVIOUS)
    for run_id, log in ((RUNS[0], LOG), (RUNS[1], LOG), (CUT, CUT_LOG)):
        await _execute(
            fixture,
            "INSERT INTO runs (run_id, question, created_at, mode, workflow_contract, event_seq) "
            "VALUES (:run_id, 'q', 1, 'research', 1, :event_seq)",
            {"run_id": run_id, "event_seq": len(log)},
        )
        for sequence, event_type, data in log:
            await _execute(
                fixture,
                "INSERT INTO run_events (run_id, sequence, type, created_at, data) "
                "VALUES (:run_id, :sequence, :type, :created_at, CAST(:data AS json))",
                {
                    "run_id": run_id,
                    "sequence": sequence,
                    "type": event_type,
                    "created_at": float(sequence),
                    "data": json.dumps(data),
                },
            )


async def _rows(fixture) -> list[tuple[Any, ...]]:
    return await _execute(
        fixture,
        "SELECT run_id, sequence, type, created_at, data::text, schema_version FROM run_events "
        "ORDER BY run_id, sequence",
    )


@pytest.mark.asyncio
async def test_every_text_row_goes_and_every_other_row_keeps_its_place_its_time_and_its_payload(isolated_schema):
    if not URL:
        pytest.skip("needs INQTRIX_TEST_DATABASE_URL")
    await _store_the_old_logs(isolated_schema)
    before = await _rows(isolated_schema)
    assert sum(row[2] == TEXT_ROW for row in before) == 6, "the old logs hold no text rows"

    await _migrate(isolated_schema, HEAD)

    assert await _rows(isolated_schema) == [row for row in before if row[2] != TEXT_ROW]
    assert await _execute(isolated_schema, "SELECT run_id, event_seq FROM runs ORDER BY run_id") == [
        (RUNS[0], len(LOG)),
        (RUNS[1], len(LOG)),
        (CUT, len(CUT_LOG)),
    ], "a run's counter moved"


@pytest.mark.asyncio
async def test_the_text_rows_go_in_every_run_beyond_one_batch(isolated_schema):
    if not URL:
        pytest.skip("needs INQTRIX_TEST_DATABASE_URL")
    await _migrate(isolated_schema, PREVIOUS)
    batch = importlib.import_module(f"inqtrix.storage.migrations.versions.{HEAD}")._BATCH
    count = batch + 1
    await _execute(
        isolated_schema,
        "INSERT INTO runs (run_id, question, created_at, mode, workflow_contract, event_seq) "
        "SELECT 'run-bulk-' || lpad(n::text, 6, '0'), 'q', 1, 'research', 1, 2 FROM generate_series(1, :count) AS n",
        {"count": count},
    )
    await _execute(
        isolated_schema,
        "INSERT INTO run_events (run_id, sequence, type, created_at, data) "
        "SELECT 'run-bulk-' || lpad(n::text, 6, '0'), s, "
        "CASE s WHEN 1 THEN 'inqtrix.run.queued' ELSE CAST(:text_row AS text) END, 1, CAST('{}' AS json) "
        "FROM generate_series(1, :count) AS n, generate_series(1, 2) AS s",
        {"count": count, "text_row": TEXT_ROW},
    )

    await _migrate(isolated_schema, HEAD)

    assert await _execute(
        isolated_schema, "SELECT type, count(*) FROM run_events GROUP BY type ORDER BY type"
    ) == [("inqtrix.run.queued", count)]
    last = f"run-bulk-{count:06d}"
    assert await _execute(
        isolated_schema, "SELECT sequence, type FROM run_events WHERE run_id = :run_id", {"run_id": last}
    ) == [(1, "inqtrix.run.queued")]


@pytest.mark.asyncio
@pytest.mark.parametrize("cursor", [4, 5])
async def test_a_stream_that_resumes_after_a_deleted_row_reads_on_without_a_gap(isolated_schema, cursor):
    """A reader whose last row was a text row resumes after its sequence: the next stored row comes, and the chain
    of the delivery names the cursor, so no reader sees a gap where the text rows stood."""
    if not URL:
        pytest.skip("needs INQTRIX_TEST_DATABASE_URL")
    await _store_the_old_logs(isolated_schema)
    await _migrate(isolated_schema, HEAD)

    stored = await _execute(
        isolated_schema,
        "SELECT sequence, type FROM run_events WHERE run_id = :run_id AND sequence > :after ORDER BY sequence",
        {"run_id": RUNS[0], "after": cursor},
    )
    delivery = TailSubscription(
        RUNS[0],
        after=cursor,
        replay=[{"sequence": sequence, "type": event_type} for sequence, event_type in stored],
        terminal=True,
    )

    assert [(frame["prev_sequence"], frame["sequence"], frame["type"]) for frame in map(delivery.link, delivery.replay)] == [
        (cursor, 6, "inqtrix.answer.ready"),
    ]


@pytest.mark.asyncio
async def test_after_the_upgrade_the_next_event_of_a_run_takes_a_sequence_no_deleted_row_held(isolated_schema):
    """The run whose log ended in text rows keeps its counter: its next event comes after the deleted rows'
    sequences, which a reader's cursor may still name."""
    if not URL:
        pytest.skip("needs INQTRIX_TEST_DATABASE_URL")
    await _store_the_old_logs(isolated_schema)
    await _migrate(isolated_schema, HEAD)

    async with _transaction(isolated_schema) as session:
        await append_events(
            session,
            LockedRunPath.of_written_run(CUT),
            [PendingEvent(RUN_COMPLETED_EVENT, {"status": "completed"})],
            status="completed",
        )

    assert await _execute(
        isolated_schema, "SELECT sequence, type FROM run_events WHERE run_id = :run_id ORDER BY sequence",
        {"run_id": CUT},
    ) == [
        (1, "inqtrix.run.queued"),
        (2, "inqtrix.run.started"),
        (3, "inqtrix.answer.started"),
        (6, RUN_COMPLETED_EVENT),
    ]


@pytest.mark.asyncio
async def test_the_downgrade_refuses_and_the_text_rows_stay_deleted(isolated_schema):
    if not URL:
        pytest.skip("needs INQTRIX_TEST_DATABASE_URL")
    await _store_the_old_logs(isolated_schema)
    await _migrate(isolated_schema, HEAD)

    with pytest.raises(RuntimeError, match="irreversible"):
        await _migrate(isolated_schema, PREVIOUS, downgrade=True)

    assert await _execute(isolated_schema, "SELECT version_num FROM alembic_version") == [(HEAD,)]
    assert await _execute(
        isolated_schema, "SELECT count(*) FROM run_events WHERE type = :type", {"type": TEXT_ROW}
    ) == [(0,)]
