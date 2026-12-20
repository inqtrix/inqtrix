"""Dienststart-Index terminal rows + AuditService envelope."""

from __future__ import annotations

import asyncio
import re
import threading
import time
import uuid
from contextlib import contextmanager

from inqtrix.harness.contracts.events import USER_CANCEL_REASONS
from inqtrix.runs.memory_store import RunStore
from inqtrix.runs.records import RunStatus
from inqtrix.runs.shared import (
    ADMIN_CANCEL_REASON,
    terminal_audit_outcome,
)
from inqtrix.auth.audit_entries import build_audit_entry
from inqtrix.services.audit_service import AuditService
from tests._run_bodies import on_lane


class _RecordingAuthority:
    """Captures append_audit_row calls (memory-authority double)."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def append_audit_row(self, **kwargs) -> None:
        self.rows.append(kwargs)

    def append_registered_resource_effects(self, **kwargs) -> None:
        pass

    @contextmanager
    def creation_guard(self, **kwargs):
        yield


def _store(**kwargs) -> tuple[RunStore, _RecordingAuthority]:
    kwargs.setdefault("max_concurrent", 1)
    store = RunStore(
        max_queue_size=4,
        completed_ttl_seconds=30,
        event_buffer_size=50,
        **kwargs,
    )
    authority = _RecordingAuthority()
    store._authority = authority  # test seam: coordinator double
    return store, authority


def _wait_terminal(store: RunStore, run_id: str) -> None:
    deadline = time.time() + 10
    while time.time() < deadline:
        if store._records[run_id].status in (
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        ):
            return
        time.sleep(0.05)
    raise AssertionError("run never reached a terminal state")


def test_completed_run_writes_index_row_with_metadata():
    store, authority = _store()

    def work(handle):
        handle.emit("inqtrix.run.trace", {"trace_id": "c" * 32})
        handle.emit_answer("done")

    summary = store.submit(
        mode="research",
        workflow_contract=1,
        question="index", stack_name="default", work=on_lane(work)
    )
    _wait_terminal(store, summary["run_id"])
    rows = [r for r in authority.rows if r["action"] == "run.completed"]
    assert len(rows) == 1
    row = rows[0]
    assert row["outcome"] == "success"
    assert row["resource_type"] == "run"
    assert row["resource_id"] == summary["run_id"]
    assert row["correlation"]["run_id"] == summary["run_id"]
    assert row["correlation"]["trace_id"] == "c" * 32
    assert "mode" in row["detail"]
    # Content never leaks into the index row.
    assert "index" not in str(row["detail"])


def test_failed_run_writes_failure_index_row():
    store, authority = _store()

    def work(handle):
        raise RuntimeError("boom")

    summary = store.submit(mode="research", workflow_contract=1, question="x", stack_name="default", work=on_lane(work))
    _wait_terminal(store, summary["run_id"])
    rows = [r for r in authority.rows if r["action"] == "run.failed"]
    assert len(rows) == 1
    assert rows[0]["outcome"] == "failure"
    assert rows[0]["detail"].get("error_type")


def _cancelled_outcomes(authority: _RecordingAuthority, run_id: str) -> list[str]:
    return [
        row["outcome"]
        for row in authority.rows
        if row["action"] == "run.cancelled" and row["resource_id"] == run_id
    ]


def _until_cancelled(handle) -> None:
    assert handle.cancel_event.wait(timeout=10)
    handle.cancel("client_requested_cancel")


def test_a_stop_the_user_asked_for_writes_a_success_row():
    """The stop a user asks for did what was asked, whether the run worked, waited or still queued.

    The action ``run.cancelled`` keeps the stop apart from a completion.
    """
    store, authority = _store()
    release = threading.Event()
    running = store.submit(
        mode="research", workflow_contract=1, question="x", stack_name="default",
        work=on_lane(_until_cancelled),
    )["run_id"]
    queued = store.submit(
        mode="research", workflow_contract=1, question="x", stack_name="default",
        work=on_lane(lambda handle: release.wait(10)),
    )["run_id"]
    try:
        store.cancel(queued)
        store.cancel(running)
        _wait_terminal(store, running)
    finally:
        release.set()
    waiting = store.submit(
        mode="research", workflow_contract=1, question="x", stack_name="default",
        work=on_lane(lambda handle: handle.wait(RunStatus.WAITING_FOR_INPUT)),
    )["run_id"]
    deadline = time.time() + 10
    while store._records[waiting].status is not RunStatus.WAITING_FOR_INPUT:
        assert time.time() < deadline, "the run never parked"
        time.sleep(0.05)
    store.cancel(waiting)
    # The user's choice at a kernel limit question ends the run without a
    # request: the run reports the choice itself.
    limited = store.submit(
        mode="research", workflow_contract=1, question="x", stack_name="default",
        work=on_lane(lambda handle: handle.cancel("limit_cancelled_by_user")),
    )["run_id"]
    _wait_terminal(store, limited)

    for run_id in (running, queued, waiting, limited):
        assert _cancelled_outcomes(authority, run_id) == ["success"]


def test_the_stops_a_user_asks_for_are_these_and_no_others():
    """The reasons of a stop the user asked for; every reason an end of the system carries stays a failure."""
    assert USER_CANCEL_REASONS == {
        "client_requested_cancel",
        "cancelled_before_start",
        "cancelled_while_waiting",
        "limit_cancelled_by_user",
    }
    for reason in USER_CANCEL_REASONS:
        assert terminal_audit_outcome("cancelled", reason) == "success"
    for reason in (
        ADMIN_CANCEL_REASON,
        "parent_cancelled",
        "parent_failed",
        "approval_timeout",
        "children_timeout",
        "session_deleting",
        "workflow_contract_changed",
        "workflow_retired",
        None,
    ):
        assert terminal_audit_outcome("cancelled", reason) == "failure"
    assert terminal_audit_outcome("completed", None) == "success"
    assert terminal_audit_outcome("failed", "client_requested_cancel") == "failure"


def test_an_end_the_system_made_stays_a_failure_row():
    """A cascade and an expired wait are no stop the user asked for: the request's reason decides.

    The child's engine reports the generic ``client_requested_cancel`` for any stop it observes; the
    reason of the request (``parent_failed``) is what the row reads.
    """
    store, authority = _store(max_concurrent=2, waiting_ttl_seconds=0.2)
    child_ids: list[str] = []

    def failing_parent(handle) -> None:
        child_ids.append(store.submit(
            mode="research", workflow_contract=1, question="x", stack_name="default",
            work=on_lane(_until_cancelled), kind="agent_child",
            parent_run_id=handle.run_id, root_run_id=handle.run_id,
        )["run_id"])
        deadline = time.time() + 10
        while store._records[child_ids[0]].status is not RunStatus.RUNNING:
            assert time.time() < deadline, "the child never ran"
            time.sleep(0.05)
        raise RuntimeError("boom")

    store.submit(
        mode="research", workflow_contract=1, question="x", stack_name="default",
        work=on_lane(failing_parent), kind="agent",
    )
    waiting = store.submit(
        mode="research", workflow_contract=1, question="x", stack_name="default",
        work=on_lane(lambda handle: handle.wait(RunStatus.WAITING_FOR_INPUT)),
    )["run_id"]
    deadline = time.time() + 10
    while not child_ids:
        assert time.time() < deadline, "the parent never started its child"
        time.sleep(0.05)
    _wait_terminal(store, child_ids[0])
    # The waiting TTL fires on the next touch of the store.
    while store.get(waiting)["status"] != "cancelled":
        assert time.time() < deadline, "the wait never expired"
        time.sleep(0.05)

    assert _cancelled_outcomes(authority, child_ids[0]) == ["failure"]
    assert _cancelled_outcomes(authority, waiting) == ["failure"]


def test_toggle_disables_index_rows():
    store, authority = _store(audit_service_starts=False)
    summary = store.submit(
        mode="research",
        workflow_contract=1,
        question="quiet",
        stack_name="default",
        work=lambda handle: handle.emit_answer("ok"),
    )
    _wait_terminal(store, summary["run_id"])
    assert [
        r
        for r in authority.rows
        if r["action"].startswith("run.") and r["action"] != "run.created"
    ] == []


def test_build_audit_entry_fills_envelope(monkeypatch):
    from inqtrix.observability import context as obs_context

    tokens = obs_context.bind_log_context(
        request_id="req-1", run_id="run-9"
    )
    try:
        actor = uuid.uuid4()
        entry = build_audit_entry(
            tenant_id="default",
            action="file.uploaded",
            resource_type="file",
            resource_id="file-1",
            actor_user_id=actor,
            detail={"size": "42"},
        )
    finally:
        obs_context.reset_log_context(tokens)
    assert entry.correlation["request_id"] == "req-1"
    assert entry.correlation["run_id"] == "run-9"
    assert entry.actor_pseudonym is not None
    assert entry.actor_pseudonym.startswith("usr_")
    assert entry.outcome == "success"


def _auth_client(max_attempts: int = 3):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from inqtrix.auth.api_key import build_local_provider
    from inqtrix.auth.principal_generation import (
        bind_principal_generation,
        install_principal_generation_error_handler,
    )
    from inqtrix.server.request_context import RequestContextMiddleware
    from inqtrix.server.routers.auth import build_auth_router
    from inqtrix.settings import AuthSettings, Settings

    settings = Settings(
        auth=AuthSettings(
            mode="local",
            session_secret="s" * 32,
            pat_pepper="p" * 32,
            pseudonym_pepper="pep" * 12,
            oidc_insecure_dev_cookies=True,
            login_rate_limit_max_attempts=max_attempts,
        )
    )
    provider = build_local_provider(settings)

    class _RecordingSink:
        def __init__(self) -> None:
            self.entries = []

        async def record(self, entry) -> None:
            self.entries.append(entry)

    sink = _RecordingSink()
    app = FastAPI()
    principal_dep = bind_principal_generation(
        provider.build_principal_dependency()
    )
    install_principal_generation_error_handler(app)
    app.add_middleware(RequestContextMiddleware, trusted_proxy_hops=0)
    app.include_router(
        build_auth_router(provider, principal_dep, audit=sink)
    )
    client = TestClient(app, base_url="http://127.0.0.1:5100")
    client.post(
        "/api/setup/owner",
        json={
            "email": "owner@example.com",
            "password": "correct-horse-battery",
            "display_name": "Owner",
        },
    )
    return client, sink


def test_login_failure_and_lockout_write_audit_rows():
    client, sink = _auth_client(max_attempts=2)
    for _ in range(2):
        response = client.post(
            "/api/auth/login/local",
            json={"email": "owner@example.com", "password": "wrong"},
        )
        assert response.status_code == 401
    failures = [e for e in sink.entries if e.action == "auth.login_failed"]
    lockouts = [e for e in sink.entries if e.action == "auth.lockout"]
    assert len(failures) == 2
    assert len(lockouts) == 1
    entry = failures[0]
    assert entry.outcome == "failure"
    assert entry.resource_id == "owner@example.com"
    assert entry.origin.get("auth_method") == "local"
    # Middleware bound the socket peer + user agent for the origin.
    assert entry.origin.get("ip")
    assert entry.correlation.get("request_id")
    assert lockouts[0].outcome == "denied"
    # No password anywhere in the trail.
    assert "wrong" not in str(sink.entries)


def test_logout_writes_audit_row():
    client, sink = _auth_client()
    client.post(
        "/api/auth/login/local",
        json={
            "email": "owner@example.com",
            "password": "correct-horse-battery",
        },
    )
    raw_session_id = client.cookies.get("inqtrix_session")
    assert raw_session_id is not None and len(raw_session_id) == 43
    csrf = client.get("/api/auth/session").json()["csrf_token"]
    response = client.post(
        "/api/auth/logout", headers={"X-CSRF-Token": csrf}
    )
    assert response.status_code == 200
    logouts = [e for e in sink.entries if e.action == "auth.logout"]
    assert len(logouts) == 1
    assert logouts[0].actor_user_id is not None
    assert logouts[0].actor_pseudonym.startswith("usr_")
    resource_id = logouts[0].resource_id
    assert re.fullmatch(r"ses_[0-9a-f]{16}", resource_id)
    assert raw_session_id not in resource_id
    assert raw_session_id[:12] not in resource_id
    assert raw_session_id[-12:] not in resource_id


def test_audit_service_record_is_fail_safe_but_loud(caplog):
    class _BrokenSink:
        async def record(self, entry):
            raise RuntimeError("sink down")

    service = AuditService(_BrokenSink())
    entry = build_audit_entry(
        tenant_id="default",
        action="file.uploaded",
        resource_type="file",
        resource_id="f1",
    )
    with caplog.at_level("WARNING", logger="inqtrix"):
        asyncio.run(service.record(entry))
    assert any(
        "Audit entry" in message for message in caplog.messages
    )
