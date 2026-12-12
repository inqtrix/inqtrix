"""The API deletes an agent run in a process that has not run a segment yet.

The lifespan opens the Postgres checkpointer on the process loop. A saver built
only by the first segment would fail every deletion before it, retention's
included, with ``RunCleanupFailed``.
"""

from __future__ import annotations

import asyncio
import os
import time
from functools import partial
from types import SimpleNamespace

import pytest

pytest.importorskip("langgraph.checkpoint.postgres")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from inqtrix.server.app import serving_lifespan
from inqtrix.server.routes import create_router, register_routes
from inqtrix.settings import (
    AgentPlatformSettings,
    AgentSettings,
    ServerSettings,
    Settings,
    StorageSettings,
)
from inqtrix.storage.migrate import run_migrations
from tests.test_server_multi_stack import _StubLLM, _StubSearch

TEST_DATABASE_URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module", autouse=True)
def schema_migrated():
    if TEST_DATABASE_URL:
        run_migrations(TEST_DATABASE_URL)
    yield


def test_the_api_deletes_an_agent_run_before_any_segment_of_its_process() -> None:
    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="postgres", database_url=TEST_DATABASE_URL),
    )
    settings.agent_platform = AgentPlatformSettings(INQTRIX_AGENT_KERNEL_ENABLED=True)
    router = create_router()
    container = register_routes(
        router,
        providers=SimpleNamespace(llm=_StubLLM(), search=_StubSearch()),
        strategies=SimpleNamespace(),
        settings=settings,
        semaphore_factory=lambda: asyncio.Semaphore(2),
    )
    app = FastAPI(
        lifespan=partial(
            serving_lifespan, settings=settings, starting=lambda: None, stopping=lambda: None
        )
    )
    app.include_router(router)
    app.state.container = container

    with TestClient(app) as client:
        store = container.run_store
        # A claimed agent run whose body is no kernel segment: nothing in
        # this process has touched the checkpointer before the deletion.
        run_id = store.submit(
            question="Alte Frage",
            stack_name="default",
            work=lambda handle: handle.complete({"answer": "fertig"}),
            mode="agent_kernel",
            workflow_contract=1,
        )["run_id"]
        deadline = time.monotonic() + 10
        while store.get(run_id)["status"] != "completed":
            assert time.monotonic() < deadline
            time.sleep(0.02)

        deleted = client.delete(f"/v1/runs/{run_id}")

        assert deleted.status_code == 204, deleted.text
        assert client.get(f"/v1/runs/{run_id}").status_code == 404
