"""A segment another editor continues reads only what the editor and the run's owner may both read.

At every safepoint the pinned dependencies are rechecked for the owner too: the
owner's account, the pinned collections and skills, the skills earlier segments
loaded, the attached reports and the target document. The owner's own segment is
checked, and costs, as before. Both execution paths hand the owner in.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from inqtrix.auth.principal import Principal, UserContext
from inqtrix.harness.contracts.results import RunRequest
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.services.execution_context import SegmentAuthority
from inqtrix.services.execution_dependency_authority import ExecutionDependencyAuthorizer

OWNER = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
EDITOR = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


def _principal(user_id: uuid.UUID) -> Principal:
    return Principal(user_id=user_id, kind="oidc_session", tenant_id="default", role="member")


class _World:
    """Who may read which dependency, and who may still work at all."""

    def __init__(self, readable: dict[uuid.UUID, set[str]], *, disabled: tuple[uuid.UUID, ...] = ()) -> None:
        self.readable = readable
        self.disabled = set(disabled)
        self.resolved: list[uuid.UUID] = []

    def require(self, visible_to: UserContext, key: str) -> None:
        if key not in self.readable.get(visible_to.principal.user_id, set()):
            raise LookupError(key)

    async def resolve_user_context(self, principal: Principal) -> UserContext:
        self.resolved.append(principal.user_id)
        return UserContext(principal=principal)

    async def find_by_user_id(self, *, tenant_id: str, user_id: uuid.UUID):
        del tenant_id
        return SimpleNamespace(
            disabled_at=1.0 if user_id in self.disabled else None, erasure_operation_id=None
        )

    async def assert_collections_visible(self, collection_ids, *, visible_to) -> None:
        for collection_id in collection_ids:
            self.require(visible_to, f"collection:{collection_id}")

    async def get_visible(self, skill_id, *, tenant_id, visible_to):
        del tenant_id
        self.require(visible_to, f"skill:{skill_id}")
        return SimpleNamespace(revision=3), None

    async def aget(self, run_id, *, visible_to):
        self.require(visible_to, f"report:{run_id}")
        return {"run_id": run_id}

    async def get_document(self, document_id, *, visible_to):
        self.require(visible_to, f"document:{document_id}")


def _authorizer(world: _World) -> ExecutionDependencyAuthorizer:
    return ExecutionDependencyAuthorizer(
        authorization=world, knowledge_service=world, skill_service=world, user_lookup=world,
        run_store=world, editor_service=world,
    )


EVERYTHING = {"collection:col_a", "skill:sk_a", "skill:sk_loaded", "report:run_report", "document:ed_target"}


def _request(**changes) -> RunRequest:
    fields = {
        "mode": "agent_kernel",
        "question": "Weiter.",
        "knowledge_filters": {"collection_ids": ["col_a"]},
        "skill_ids": ("sk_a",),
        "skill_revisions": {"sk_a": 3},
        "attached_reports": ({"report_id": "run_report", "title": "Bericht"},),
        "document_id": "ed_target",
    }
    fields.update(changes)
    return RunRequest(**fields)


def _check(world: _World, request: RunRequest, *, owner: uuid.UUID | None, loaded=None) -> None:
    asyncio.run(
        _authorizer(world).acheck(
            request, _principal(EDITOR),
            owner=_principal(owner) if owner is not None else None,
            loaded_skills=loaded,
        )
    )


def test_the_owners_own_segment_is_checked_as_before():
    world = _World({EDITOR: set(EVERYTHING) - {"report:run_report", "document:ed_target"}})

    _check(world, _request(), owner=None, loaded={"sk_unseen": 3})

    # One subject, and neither the attached report, the target nor a load marker is read.
    assert world.resolved == [EDITOR]


def test_an_editor_continues_without_knowledge_and_with_everything_both_may_read():
    world = _World({EDITOR: set(EVERYTHING), OWNER: set(EVERYTHING)})

    _check(world, _request(knowledge_filters={}), owner=OWNER)

    assert world.resolved == [EDITOR, OWNER]


@pytest.mark.parametrize(
    ("missing_for", "lost", "reason"),
    [
        (EDITOR, "collection:col_a", "pinned knowledge collection"),
        (OWNER, "collection:col_a", "pinned knowledge collection"),
        (OWNER, "skill:sk_a", "pinned skill sk_a"),
        (OWNER, "report:run_report", "attached report"),
        (OWNER, "document:ed_target", "target document"),
    ],
    ids=["editor-lacks-collection", "owner-lost-collection", "owner-lost-skill", "owner-lost-report", "owner-lost-target"],
)
def test_a_dependency_one_subject_lost_ends_the_segment(missing_for, lost, reason):
    readable = {EDITOR: set(EVERYTHING), OWNER: set(EVERYTHING)}
    readable[missing_for].discard(lost)

    with pytest.raises(AuthorizationRevoked, match=reason):
        _check(_World(readable), _request(), owner=OWNER)


def test_a_disabled_owner_ends_the_segment_of_the_editor():
    world = _World({EDITOR: set(EVERYTHING), OWNER: set(EVERYTHING)}, disabled=(OWNER,))

    with pytest.raises(AuthorizationRevoked, match="owner is missing or disabled"):
        _check(world, _request(), owner=OWNER)


@pytest.mark.parametrize("lost_for", [EDITOR, OWNER], ids=["editor", "owner"])
def test_a_loaded_skill_either_subject_no_longer_sees_ends_the_segment(lost_for):
    readable = {EDITOR: set(EVERYTHING), OWNER: set(EVERYTHING)}
    readable[lost_for].discard("skill:sk_loaded")

    with pytest.raises(AuthorizationRevoked, match="sk_loaded"):
        _check(_World(readable), _request(), owner=OWNER, loaded={"sk_loaded": 3})


class _RecordingAuthorizer:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def acheck(self, request, principal, **kwargs) -> None:
        self.calls.append({"actor": principal.user_id, **kwargs})

    def check(self, request, principal, **kwargs) -> None:
        self.calls.append({"actor": principal.user_id, **kwargs})


class _Runs:
    def check_execution_authority(self, run_id: str) -> None:
        del run_id

    async def acheck_execution_authority(self, run_id: str) -> None:
        del run_id


def _authority(authorizer, *, owner_user_id):
    return SegmentAuthority(
        run_store=_Runs(), run_id="run_shared", authorizer=authorizer, request=_request(),
        principal=_principal(EDITOR), owner_user_id=owner_user_id,
    )


def test_the_probe_names_the_owner_and_the_load_markers_only_where_another_editor_continues():
    authorizer = _RecordingAuthorizer()
    continued = _authority(authorizer, owner_user_id=OWNER)
    continued.note_loaded_skills({"sk_loaded": 3})
    asyncio.run(continued.acheck())
    continued.check()
    own = _authority(authorizer, owner_user_id=EDITOR)
    asyncio.run(own.acheck())
    legacy = _authority(authorizer, owner_user_id=None)
    asyncio.run(legacy.acheck())

    assert continued.narrowed and not own.narrowed and not legacy.narrowed
    first, second, *rest = authorizer.calls
    assert first["owner"].user_id == OWNER and first["owner"].scopes == frozenset()
    assert first["loaded_skills"] == {"sk_loaded": 3} == second["loaded_skills"]
    # The owner's own segment and a run without a recorded owner have one subject.
    assert rest == [{"actor": EDITOR}, {"actor": EDITOR}]
