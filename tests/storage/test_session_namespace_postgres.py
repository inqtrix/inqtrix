"""On Postgres too, a run joins a session only in the session's namespace.

The durable stores read a session by tenant and id; the service compares the
namespace the row carries with the one of the request, for both kinds of session.
"""

import os
import uuid

import pytest

from inqtrix.auth.principal import Principal, UserContext
from inqtrix.project.agent_sessions_ports import AgentSessionNotFound
from inqtrix.project.agent_sessions_postgres import PostgresAgentSessionStore
from inqtrix.project.knowledge_sessions_ports import KnowledgeSessionNotFound
from inqtrix.project.knowledge_sessions_postgres import PostgresKnowledgeSessionStore
from inqtrix.services.agent_sessions_service import AgentSessionsService
from inqtrix.services.knowledge_sessions_service import KnowledgeSessionsService
from inqtrix.storage.agent_sessions_orm import agent_sessions
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.knowledge_sessions_orm import knowledge_sessions
from inqtrix.storage.migrate import run_migrations
from tests._store_doubles import BothNames
from tests.storage._canonical_users import canonical_user_id, ensure_canonical_users

pytestmark = pytest.mark.postgres
URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")
OWNER = canonical_user_id("session-namespace-owner")


class _NoRuns(BothNames):
    def session_owners(self, session_id):
        del session_id
        return set()


def _owner() -> UserContext:
    return UserContext(principal=Principal(user_id=OWNER, kind="oidc_session", tenant_id="default", role="member"))


@pytest.fixture(scope="session", autouse=True)
def schema_migrated():
    # Outside the test's event loop: run_migrations drives its own.
    if URL:
        run_migrations(URL)
    yield


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("store_type", "service_type", "table", "not_found"),
    [
        (PostgresAgentSessionStore, AgentSessionsService, agent_sessions, AgentSessionNotFound),
        (PostgresKnowledgeSessionStore, KnowledgeSessionsService, knowledge_sessions, KnowledgeSessionNotFound),
    ],
)
async def test_a_run_joins_a_durable_session_only_in_its_namespace(store_type, service_type, table, not_found):
    engine = build_engine(URL)
    factory = build_session_factory(engine)
    async with factory() as session, session.begin():
        await ensure_canonical_users(session, (OWNER,))
    service = service_type(store=store_type(engine=engine, app_role="inqtrix_app"), run_store=_NoRuns())
    namespaced, legacy = f"ns-{uuid.uuid4()}", f"legacy-{uuid.uuid4()}"
    claim = dict(title="Q", caller_user_id=OWNER, visible_to=_owner())
    try:
        await service.claim_session(namespaced, workspace_id="ws-a", **claim)
        for other in ("ws-b", None):
            with pytest.raises(not_found):
                await service.claim_session(namespaced, workspace_id=other, **claim)
        assert (await service.claim_session(namespaced, workspace_id="ws-a", **claim)).workspace_id == "ws-a"

        await service.claim_session(legacy, workspace_id=None, **claim)
        assert (await service.claim_session(legacy, workspace_id="ws-b", **claim)).workspace_id is None
    finally:
        async with factory() as session, session.begin():
            await session.execute(table.delete().where(table.c.id.in_((namespaced, legacy))))
