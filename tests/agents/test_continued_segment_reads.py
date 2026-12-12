"""Where another editor continues a shared run, the reads stay within what both may read.

A read without a pinned ceiling checks the owner when it happens; the private
stores of the editor (memory, the skill catalog, skills outside the pins) stay
off, the conversation sources stay with the owner, and a run-wide grant counts
only for the person who gave it. A child of such a segment is narrowed by its row.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
import uuid
from types import SimpleNamespace

import pytest

pytest.importorskip("langchain")

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.harness.contracts.ports import ApprovalRecord
from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
from inqtrix.agents.kernel.deps import KernelDeps, run_coro, set_kernel_deps
from inqtrix.agents.kernel.segment_host import KernelSegmentHost
from inqtrix.agents.limit_contract import effective_tool_grants, knowledge_batch_granted
from inqtrix.agents.run_access import OWNER_UNRESOLVED, SAME_AS_ACTOR
from inqtrix.auth.permissions import SharePermission
from inqtrix.auth.principal import Principal, UserContext
from inqtrix.harness.contracts.errors import OperationError
from inqtrix.plugins.editor.operations import (
    DocumentContextInput,
    EditorDocumentSearchInput,
    PatchProposeInput,
    build_document_handlers,
    build_patch_handlers,
)
from inqtrix.harness.contracts.segments import SegmentBinding
from inqtrix.project.editor_ports import DocumentNotFound
from inqtrix.plugins.skills.ports import SkillRefused
from inqtrix.runs.memory_store import RunStore
from inqtrix.services.execution_context import SegmentOpener
from inqtrix.services.skill_service import SkillCatalogAdapter
from inqtrix.settings import AgentPlatformSettings
from tests._catalog import kernel_tooling
from tests._segments import UNRESOLVED_OWNER, SegmentsHost
from tests._run_bodies import on_lane
from tests._process_loop import run_on_configured_loop

OWNER = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
EDITOR = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


def _principal(user_id: uuid.UUID) -> Principal:
    return Principal(user_id=user_id, kind="oidc_session", tenant_id="default", role="member")


def _context(user_id: uuid.UUID) -> UserContext:
    return UserContext(principal=_principal(user_id))


def _deps(*, narrowed: bool, **fields) -> KernelDeps:
    return KernelDeps(
        run_id="run_shared", control=None, platform=AgentPlatformSettings(), llm=None, model=None,
        reasoning_effort=None, timeout=1, principal=_principal(EDITOR), visible_to=_context(EDITOR),
        owner_visible_to=_context(OWNER) if narrowed else SAME_AS_ACTOR, **fields,
    )


class _Memory:
    def __init__(self) -> None:
        self.asked: list[uuid.UUID] = []

    async def opt_in_enabled(self, principal: Principal) -> bool:
        self.asked.append(principal.user_id)
        return True


@pytest.mark.parametrize("narrowed", [True, False], ids=["another-editor", "owner"])
def test_memory_is_neither_read_nor_fed_where_another_editor_continues(narrowed):
    algorithm = KernelAgentAlgorithm.__new__(KernelAgentAlgorithm)
    algorithm._memory = _Memory()
    deps = _deps(narrowed=narrowed)

    run_on_configured_loop(algorithm._resolve_memory(deps, SimpleNamespace(principal=_principal(EDITOR))))

    assert deps.memory_opt_in is (not narrowed)
    assert algorithm._memory.asked == ([] if narrowed else [EDITOR])


class _Skills:
    def __init__(self) -> None:
        self.listed = 0
        self.asked: list[str] = []

    async def list_visible(self, *, tenant_id, visible_to):
        del tenant_id, visible_to
        self.listed += 1
        return []

    async def get_visible(self, skill_id, *, tenant_id, visible_to):
        del tenant_id, visible_to
        self.asked.append(skill_id)
        raise LookupError(skill_id)


@pytest.mark.parametrize("narrowed", [True, False], ids=["another-editor", "owner"])
def test_the_skill_catalog_stays_closed_where_another_editor_continues(narrowed):
    algorithm = KernelAgentAlgorithm.__new__(KernelAgentAlgorithm)
    algorithm._platform = AgentPlatformSettings()
    skills = _Skills()
    deps = _deps(narrowed=narrowed, skill_service=skills)

    run_on_configured_loop(algorithm._skills_context(deps))

    assert skills.listed == (0 if narrowed else 1)


@pytest.mark.parametrize("narrowed", [True, False], ids=["another-editor", "owner"])
def test_load_skill_refuses_a_skill_outside_the_pins_where_another_editor_continues(narrowed):
    skills = _Skills()
    ctx = SegmentsHost().open(principal=_principal(EDITOR), run_id="run_shared")
    set_kernel_deps(_deps(narrowed=narrowed, execution=ctx))
    try:
        with pytest.raises(SkillRefused) as refused:
            run_on_configured_loop(SkillCatalogAdapter(skills, KernelSegmentHost()).get_activatable("sk_private", ctx))
    finally:
        set_kernel_deps(None)

    if narrowed:
        assert "another editor continues" in str(refused.value)
        assert skills.asked == []
    else:
        assert skills.asked == ["sk_private"]


@pytest.mark.parametrize(
    ("owner_visible_to", "available"),
    [(_context(OWNER), False), (OWNER_UNRESOLVED, False), (SAME_AS_ACTOR, True)],
    ids=["another-editor", "owner-unknown", "owner"],
)
def test_the_conversation_sources_stay_with_the_owner(owner_visible_to, available):
    algorithm = KernelAgentAlgorithm(
        control_store=None,  # type: ignore[arg-type]
        checkpointer=None,  # type: ignore[arg-type]
        platform=SimpleNamespace(),  # type: ignore[arg-type]
        source_service=object(),
        **kernel_tooling(),
    )
    context = SimpleNamespace(
        agent_settings=SimpleNamespace(time_zone=""), authority_check=None, cancel_token=None,
        event_sink=lambda *_: None, aevent_sink=None, principal=_principal(EDITOR), providers=SimpleNamespace(search=None),
        run_id="run_shared", token_budget=0, workspace_id="", child_workflows=frozenset(),
    )
    request = SimpleNamespace(
        attached_reports=[], document_id="", knowledge_filters={}, messages=[], handover=None,
        ui_language="", time_zone="", question="Weiter.",
    )
    opened = SimpleNamespace(context=None, visible_to=_context(EDITOR), owner_visible_to=owner_visible_to)

    deps = run_on_configured_loop(algorithm._build_deps("run_shared", None, context, request, opened=opened))

    assert deps.context_sources_available is available


def _grant(approval_id: str, tool: str, decided_by: uuid.UUID | None, **payload) -> ApprovalRecord:
    return ApprovalRecord(
        approval_id=approval_id, run_id="run_shared", kind="tool", status="approved",
        payload={"actions": [{"tool": tool, "args": {}, "summary": ""}], **payload},
        decision="approve", decision_payload={"approval_scope": "run"}, decided_by_user_id=decided_by,
    )


def test_a_run_wide_grant_counts_only_for_the_person_who_gave_it():
    from inqtrix.agents.source_policy import BATCH_TOOL_NAME

    store = MemoryAgentControlStore()
    knowledge_batch = {
        "tool": BATCH_TOOL_NAME,
        "args": {"assignments": [{"objective": "Welche Pflichten?", "mode": "knowledge"}]},
    }
    rows = [
        _grant("apr_owner", "web_instant", OWNER),
        _grant("apr_editor", "read_editor_document", EDITOR),
        ApprovalRecord(
            approval_id="apr_batch", run_id="run_shared", kind="tool", status="approved",
            payload={"actions": [{**knowledge_batch, "summary": ""}], "knowledge_scope": ["Richtlinien"]},
            decision="approve", decision_payload={"approval_scope": "run"}, decided_by_user_id=OWNER,
        ),
    ]
    with store._lock:
        for row in rows:
            store._approvals[row.approval_id] = row

    def grants(person):
        return run_on_configured_loop(effective_tool_grants(
            store, run_id="run_shared", decided_by=person, always_gated=frozenset()
        ))

    assert "web_instant" in grants(OWNER) and "read_editor_document" not in grants(OWNER)
    assert grants(EDITOR) == frozenset({"read_editor_document"})
    assert grants(None) == frozenset()
    assert run_on_configured_loop(knowledge_batch_granted(store, run_id="run_shared", decided_by=OWNER)) is True
    assert run_on_configured_loop(knowledge_batch_granted(store, run_id="run_shared", decided_by=EDITOR)) is False


class _ActorRead(Exception):
    """Raised where the actor's own read would begin: the owner's check let the call through."""


class _Documents:
    """The owner may read only the documents named; the actor's read is not part of the test."""

    def __init__(self, owner_reads: set[str]) -> None:
        self.owner_reads = owner_reads

    async def get_document(self, document_id, *, visible_to):
        if visible_to.principal.user_id != OWNER or document_id not in self.owner_reads:
            raise DocumentNotFound(document_id)

    async def assert_document_visible(self, document_id, *, visible_to):
        await self.get_document(document_id, visible_to=visible_to)

    async def get_document_context(self, document_id, **kwargs):
        raise _ActorRead(document_id)

    async def get_document_for_ai(self, document_id, **kwargs):
        raise _ActorRead(document_id)

    async def propose(self, **kwargs):
        raise _ActorRead(kwargs["document_id"])


_INPUT_OF = {
    "editor.document.read": DocumentContextInput,
    "editor.document.search": EditorDocumentSearchInput,
    "editor.patch.propose": PatchProposeInput,
}


def _editor_calls(documents):
    host = SegmentsHost()
    handlers = {**build_document_handlers(documents, host), **build_patch_handlers(documents, host)}
    calls = {
        "editor.document.read": {"document_id": "ed_x"},
        "editor.document.search": {"document_id": "ed_x", "query": "Frist"},
        "editor.patch.propose": {
            "document_id": "ed_x", "edits": [{"find": "a", "position": "replace", "text": "b"}], "summary": "s",
        },
    }
    return host, handlers, calls


@pytest.mark.parametrize("capability", ["editor.document.read", "editor.document.search", "editor.patch.propose"])
def test_an_editor_document_without_a_target_needs_the_owners_read_too(capability):
    host, handlers, calls = _editor_calls(_Documents(owner_reads=set()))
    handler = handlers[capability]
    payload = _INPUT_OF[capability].model_validate(calls[capability])
    narrowed = host.open(principal=_principal(EDITOR), visible_to=_context(EDITOR), owner_visible_to=_context(OWNER))
    unknown_owner = host.open(principal=_principal(EDITOR), visible_to=_context(EDITOR), owner_visible_to=UNRESOLVED_OWNER)
    pinned = host.open(
        principal=_principal(EDITOR), visible_to=_context(EDITOR), owner_visible_to=_context(OWNER),
        target_document_id="ed_x",
    )

    for ctx in (narrowed, unknown_owner):
        with pytest.raises(OperationError) as refused:
            asyncio.run(handler(payload, ctx))
        assert refused.value.detail_code == "editor.document_not_found"
    # A pinned target is the ceiling the probe rechecks for the owner at every safepoint.
    with pytest.raises(_ActorRead):
        asyncio.run(handler(payload, pinned))
    # Any other document is none of this run's: the operation refuses it itself, also for a caller
    # that is not the model and passes no preparation of the kernel.
    elsewhere = host.open(
        principal=_principal(EDITOR), visible_to=_context(EDITOR), owner_visible_to=_context(OWNER),
        target_document_id="ed_other",
    )
    with pytest.raises(OperationError) as wrong:
        asyncio.run(handler(payload, elsewhere))
    assert wrong.value.detail_code == "editor.wrong_target"


def test_a_document_both_may_read_reaches_the_actors_read():
    host, handlers, calls = _editor_calls(_Documents(owner_reads={"ed_x"}))
    narrowed = host.open(principal=_principal(EDITOR), visible_to=_context(EDITOR), owner_visible_to=_context(OWNER))
    for capability, args in calls.items():
        with pytest.raises(_ActorRead):
            asyncio.run(handlers[capability](_INPUT_OF[capability].model_validate(args), narrowed))


def test_the_kernel_host_names_both_subjects_only_where_another_editor_continues():
    host = KernelSegmentHost()
    ctx = SegmentsHost().open(principal=_principal(EDITOR), run_id="run_shared")
    expected = {
        "owner": (SAME_AS_ACTOR, (_context(EDITOR),)),
        "another-editor": (_context(OWNER), (_context(EDITOR), _context(OWNER))),
        "owner-unknown": (OWNER_UNRESOLVED, None),
    }
    for owner_visible_to, subjects in expected.values():
        deps = _deps(narrowed=False, execution=ctx)
        deps.owner_visible_to = owner_visible_to
        set_kernel_deps(deps)
        try:
            assert host.subjects(ctx) == subjects
        finally:
            set_kernel_deps(None)


def test_the_source_check_after_the_model_loop_reads_the_segment_it_checks():
    # The review pass runs after the model loop has cleared the segment binding. Its abort probe rechecks the
    # sources the run read, and the source service reaches the segment's values through the real host.
    host = KernelSegmentHost()
    ctx = SegmentsHost().open(principal=_principal(EDITOR), run_id="run_shared")
    seen: list[object] = []

    class _Sources:
        async def validate_receipt(self, context, receipt):
            seen.append(host.visible_to(context))

    deps = _deps(narrowed=False, execution=ctx, source_service=_Sources())
    deps.remember_source_receipt({"collection_ids": ["kc_rules"]})
    set_kernel_deps(None)
    run_on_configured_loop(deps.acheck_source_authority())

    assert seen == [_context(EDITOR)]


async def _admitted() -> None:
    """A segment probe that admits every call."""


class _Permissions:
    async def resolve_user_context(self, principal: Principal) -> UserContext:
        return UserContext(principal=principal)


def test_a_child_of_a_continued_segment_is_narrowed_by_its_row():
    store = RunStore(max_concurrent=4, max_queue_size=8, completed_ttl_seconds=60, event_buffer_size=20)
    # The root is shared with the editor for editing; the guard of the store admits it.
    store.bind_authorization(
        share_lookup=lambda **kwargs: SharePermission.EDIT if kwargs["recipient_user_id"] == EDITOR else None,
        share_workspace_check=lambda **_: True,
        resource_access_guard=lambda *args, **kwargs: contextlib.nullcontext(),
        restrict_to_workspace_members=False,
    )
    hold = threading.Event()
    root = store.submit(
        mode="research", workflow_contract=1, question="Wurzel", stack_name="default",
        work=on_lane(lambda handle: hold.wait(10.0)), kind="agent", created_by_user_id=OWNER,
        created_by_tenant_id="default",
    )
    root_id = root["run_id"]
    deadline = time.monotonic() + 5
    while store._records[root_id].status.value != "running" and time.monotonic() < deadline:
        time.sleep(0.01)
    # The editor resumed the shared root; the child belongs to that segment.
    store._records[root_id].execution_actor_user_id = EDITOR
    try:
        child = store.submit(
            mode="research", workflow_contract=1, question="Kind", stack_name="default",
            work=on_lane(lambda handle: None), kind="agent_child", parent_run_id=root_id,
            created_by_user_id=EDITOR, created_by_tenant_id="default",
        )
        opener = SegmentOpener(control_store=MemoryAgentControlStore(), run_store=store, permissions=_Permissions())
        context = SimpleNamespace(
            principal=_principal(EDITOR), run_id=child["run_id"], workspace_id=None, stack_name="default",
            cancel_token=threading.Event(),
            segment=SegmentBinding(
                segment_id="seg_child_1", attempt=1, fence_attempt=None, authority=_admitted,
                note_loaded_skills=lambda revisions: None,
            ),
        )
        request = SimpleNamespace(session_id="", knowledge_filters={}, skill_revisions={}, document_id="")
        opened = run_coro(opener.aopen(context, request))
    finally:
        hold.set()

    assert store.owner_user_id(child["run_id"]) == OWNER
    assert opened.context.owner_user_id == str(OWNER) and opened.context.actor_user_id == str(EDITOR)
    assert opened.owner_visible_to.principal.user_id == OWNER
