"""The statements of a job's lease, compiled for PostgreSQL without a database.

The gated suite proves the behaviour; this reads the same promises off the statements: a claim judges a lease, and a
renewal writes one, by the database clock alone; a renewal is fenced by holder and attempt, and it skips a row another
transaction holds instead of waiting for it; the reconcile looks for leases that ran out longer than a grace ago, by
the same clock, and never at a row without one.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from inqtrix.runs.durable_store import claim_condition, expired_leases, lease_renewal
from inqtrix.storage.runs_orm import runs

CLOCK = "date_part('epoch', now())"


def _sql(statement: Any) -> str:
    return " ".join(
        str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).split()
    )


def _claim_sql(**flags: bool) -> str:
    condition = claim_condition(runs.c.status, runs.c.lease_until, queued="queued", running=("running",), **flags)
    return _sql(select(runs.c.run_id).where(condition))


def test_a_claim_judges_a_running_row_by_its_lease_on_the_database_clock() -> None:
    fresh = _claim_sql(allow_takeover=False)
    redelivery = _claim_sql(allow_takeover=True)
    forced = _claim_sql(allow_takeover=True, force_takeover=True)

    assert f"WHERE runs.status = 'queued' OR runs.status IN ('running') AND runs.lease_until < {CLOCK}" in fresh
    assert "IS NULL" not in fresh
    assert f"runs.lease_until < {CLOCK} OR runs.lease_until IS NULL" in redelivery
    assert "lease_until" not in forced and "runs.status IN ('running')" in forced


def test_a_renewal_is_one_statement_fenced_by_holder_and_attempt_that_skips_a_locked_row() -> None:
    sql = _sql(
        lease_renewal(
            runs.c.run_id,
            {"run_a": 2, "run_b": 5},
            worker_id="worker-a",
            running=("running",),
            lease_seconds=75.0,
        )
    )

    assert sql == (
        f"UPDATE runs SET lease_until=({CLOCK} + 75.0) WHERE runs.run_id IN (SELECT runs.run_id FROM runs "
        "WHERE (runs.run_id, runs.attempt) IN (('run_a', 2), ('run_b', 5)) AND runs.claimed_by = 'worker-a' "
        "AND runs.status IN ('running') FOR UPDATE SKIP LOCKED) RETURNING runs.run_id"
    )


def test_the_feed_of_expired_leases_waits_the_grace_on_the_database_clock() -> None:
    """A row without a lease never compares as run out, so the feed never names it."""
    sql = _sql(expired_leases(runs.c.run_id, running=("running",), grace_seconds=120.0))

    assert sql == (
        "SELECT runs.run_id, runs.tenant_id, runs.attempt FROM runs "
        f"WHERE runs.status IN ('running') AND runs.lease_until < {CLOCK} - 120.0"
    )
