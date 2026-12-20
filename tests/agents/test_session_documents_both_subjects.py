"""A segment that another editor continues reaches a session document only
when the editor and the run's owner may both see the run that anchors it.

The owner shares one run of a session with an editor; the editor continues
it. Another run of the same session stays private to the owner. The model in
the editor's segment must not read, revise or list the private run's canvas
document, while the shared run's document stays fully usable. A document on
a run that only the editor may see is hidden too, because the owner must see
it as well. The owner's own segment keeps every document of the session.
"""

from __future__ import annotations

import contextlib
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("langchain")

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.agents.kernel.deps import KernelDeps, run_coro
from tests._catalog import bound_kernel_tools, kernel_segment
from inqtrix.agents.run_access import OWNER_UNRESOLVED, SAME_AS_ACTOR
from inqtrix.agents.session_context import build_session_context
from inqtrix.harness.contracts.segments import SegmentBinding
from inqtrix.auth.permissions import SharePermission
from inqtrix.auth.principal import Principal, UserContext
from inqtrix.runs.memory_store import RunStore
from inqtrix.harness.events import EventCatalog
from inqtrix.services.execution_context import SegmentOpener
from inqtrix.settings import AgentPlatformSettings
from tests._process_loop import run_on_configured_loop

OWNER = uuid.UUID("11111111-1111-4111-8111-111111111111")
EDITOR = uuid.UUID("22222222-2222-4222-8222-222222222222")
STRANGER = uuid.UUID("33333333-3333-4333-8333-333333333333")
SESSION = "sess_both_subjects"


def _principal(user_id: uuid.UUID) -> Principal:
    return Principal(
        user_id=user_id, kind="oidc_session", tenant_id="default", role="member"
    )


def _context(user_id: uuid.UUID) -> UserContext:
    return UserContext(principal=_principal(user_id))


class _World:
    """The owner's session with a shared, a private and a foreign run."""

    def __init__(self) -> None:
        self.runs = RunStore(
            max_concurrent=4,
            max_queue_size=8,
            completed_ttl_seconds=600,
            event_buffer_size=16,
        )
        self.shared_runs: set[str] = set()
        self.runs.bind_authorization(
            share_lookup=self._share_lookup,
            share_workspace_check=lambda **_: True,
            resource_access_guard=lambda *args, **kwargs: contextlib.nullcontext(),
            restrict_to_workspace_members=False,
        )
        self.shared_run = self._submit(OWNER, SESSION)
        self.private_run = self._submit(OWNER, SESSION)
        # A run of someone else, shared with the editor only: the owner
        # must see the run of a document as well, so its document is
        # hidden even though the editor may see the run.
        self.foreign_run = self._submit(STRANGER, "sess_stranger")
        self.shared_runs = {self.shared_run, self.foreign_run}
        self.control = MemoryAgentControlStore()
        self.shared_doc = self._document(self.shared_run, "art_shared", "# Geteilt")
        self.private_doc = self._document(self.private_run, "art_private", "# Privat")
        self.foreign_doc = self._document(self.foreign_run, "art_foreign", "# Fremd")

    def _share_lookup(self, *, tenant_id, resource_type, resource_id, recipient_user_id):
        if (
            resource_type == "run"
            and resource_id in self.shared_runs
            and recipient_user_id == EDITOR
        ):
            return SharePermission.EDIT
        return None

    def _submit(self, user_id: uuid.UUID, session_id: str) -> str:
        summary = self.runs.submit(
            mode="research",
            workflow_contract=1,
            question="Frage?",
            stack_name="default",
            work=lambda handle: handle.complete({"answer": "ok"}),
            created_by_user_id=user_id,
            created_by_tenant_id="default",
            session_id=session_id,
        )
        run_id = summary["run_id"]
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if self.runs.get(run_id, visible_to=_context(user_id))["status"] == "completed":
                return run_id
            time.sleep(0.01)
        pytest.fail(f"run {run_id} did not complete")

    def _document(self, run_id: str, artifact_id: str, body: str) -> str:
        run_coro(self.control.upsert_artifact(
            run_id=run_id, kind="deliverable", session_id=SESSION, title=artifact_id,
            status="ready", content_markdown=body, payload={}, refs=[],
            updated_by="agent", artifact_id=artifact_id,
        ))
        return artifact_id

    def deps(self, *, actor: uuid.UUID, owner_visible_to: Any) -> KernelDeps:
        deps = KernelDeps(
            run_id=self.shared_run, session_id=SESSION, control=self.control,
            platform=AgentPlatformSettings(), llm=None, model=None,
            reasoning_effort=None, timeout=5.0,
        )
        deps.run_service = SimpleNamespace(run_store=self.runs)
        deps.visible_to = _context(actor)
        deps.owner_visible_to = owner_visible_to
        return deps

    def registry_ids(self, *, actor: uuid.UUID, owner_visible_to: Any) -> set[str]:
        pack = run_on_configured_loop(build_session_context(
            SESSION,
            run_store=self.runs,
            control=self.control,
            visible_to=_context(actor),
            owner_visible_to=owner_visible_to,
            current_run_id=self.shared_run,
        ))
        return {entry["artifact_id"] for entry in pack.artifact_registry}


def _read(deps: KernelDeps, artifact_id: str) -> str:
    kernel_segment(deps)
    reader = next(tool for tool in bound_kernel_tools(deps) if tool.name == "read_canvas")
    message = reader.invoke({
        "type": "tool_call", "name": "read_canvas", "id": f"call_read_{artifact_id}",
        "args": {"artifact_id": artifact_id},
    })
    return str(message.content)


def _revise(deps: KernelDeps, artifact_id: str, body: str) -> str:
    kernel_segment(deps)
    canvas = next(tool for tool in bound_kernel_tools(deps) if tool.name == "write_canvas")
    message = canvas.invoke({
        "type": "tool_call", "name": "write_canvas", "id": f"call_{artifact_id}",
        "args": {
            "title": artifact_id, "content_markdown": body,
            "artifact_id": artifact_id, "expected_revision": 1,
        },
    })
    return str(message.content)


def _stored(world: _World, artifact_id: str) -> tuple[int, str]:
    record = run_coro(world.control.get_session_artifact_by_id(SESSION, artifact_id))
    return record.revision, record.content_markdown


def test_an_editor_reads_only_documents_both_may_see():
    world = _World()
    deps = world.deps(actor=EDITOR, owner_visible_to=_context(OWNER))

    assert "# Geteilt" in _read(deps, world.shared_doc)
    # The private run's document answers exactly like an unknown id.
    assert _read(deps, world.private_doc) == f"Canvas document not found: {world.private_doc}."
    assert _read(deps, world.foreign_doc) == f"Canvas document not found: {world.foreign_doc}."
    assert _read(deps, "art_unknown") == "Canvas document not found: art_unknown."


def test_an_editor_revises_only_documents_both_may_see():
    world = _World()
    deps = world.deps(actor=EDITOR, owner_visible_to=_context(OWNER))

    refused = _revise(deps, world.private_doc, "# Überschrieben")
    assert refused == f"Canvas document not found: {world.private_doc}."
    assert _stored(world, world.private_doc) == (1, "# Privat")
    assert _revise(deps, world.foreign_doc, "# Überschrieben").startswith(
        "Canvas document not found"
    )
    assert _stored(world, world.foreign_doc) == (1, "# Fremd")

    # The document of the run the editor continues stays writable.
    _revise(deps, world.shared_doc, "# Weitergeschrieben")
    assert _stored(world, world.shared_doc) == (2, "# Weitergeschrieben")


def test_the_session_listing_names_only_documents_both_may_see():
    world = _World()

    assert world.registry_ids(actor=EDITOR, owner_visible_to=_context(OWNER)) == {
        world.shared_doc
    }


def test_the_owner_keeps_every_document_of_the_session():
    world = _World()
    deps = world.deps(actor=OWNER, owner_visible_to=SAME_AS_ACTOR)

    assert "# Privat" in _read(deps, world.private_doc)
    assert "# Geteilt" in _read(deps, world.shared_doc)
    assert world.registry_ids(actor=OWNER, owner_visible_to=SAME_AS_ACTOR) == {
        world.shared_doc, world.private_doc,
    }


def test_an_unresolved_owner_or_a_missing_run_store_hides_every_document():
    world = _World()
    unresolved = world.deps(actor=EDITOR, owner_visible_to=OWNER_UNRESOLVED)
    assert _read(unresolved, world.shared_doc) == (
        f"Canvas document not found: {world.shared_doc}."
    )
    assert world.registry_ids(actor=EDITOR, owner_visible_to=OWNER_UNRESOLVED) == set()

    storeless = world.deps(actor=OWNER, owner_visible_to=SAME_AS_ACTOR)
    storeless.run_service = None
    assert _read(storeless, world.shared_doc) == (
        f"Canvas document not found: {world.shared_doc}."
    )


class _Permissions:
    """The membership resolver the segment asks for the owner's context."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.asked: list[Principal] = []

    async def resolve_user_context(self, principal: Principal) -> UserContext:
        self.asked.append(principal)
        if self.fail:
            raise RuntimeError("membership store down")
        return UserContext(principal=principal, workspace_ids=("ws_owner",))


async def _admitted() -> None:
    """A segment probe that admits every call."""


def _opened_segment(world: _World, *, actor: Principal | None, permissions: _Permissions):
    """Open a segment of the shared run as the host does when the kernel starts one."""
    opener = SegmentOpener(
        control_store=world.control, run_store=world.runs, permissions=permissions, event_catalog=EventCatalog.build([])
    )
    context = SimpleNamespace(
        principal=actor, run_id=world.shared_run, workspace_id=None, stack_name="default",
        cancel_token=threading.Event(),
        segment=SegmentBinding(
            segment_id="seg_shared_2", attempt=2, fence_attempt=None, authority=_admitted,
            note_loaded_skills=lambda revisions: None,
        ),
    )
    request = SimpleNamespace(session_id="", knowledge_filters={}, skill_revisions={}, document_id="")

    async def inspect_segment():
        try:
            return await opener.aopen(context, request)
        finally:
            if context.segment.closing.events is not None:
                await context.segment.closing.events.aclose()

    return run_coro(inspect_segment())


def test_the_segment_resolves_the_owner_when_another_editor_continues():
    world = _World()
    permissions = _Permissions()

    opened = _opened_segment(world, actor=_principal(EDITOR), permissions=permissions)

    assert opened.context.events.closed
    assert opened.visible_to.principal.user_id == EDITOR
    owner = opened.owner_visible_to.principal
    assert (owner.user_id, owner.tenant_id, owner.scopes) == (OWNER, "default", frozenset())
    assert [asked.user_id for asked in permissions.asked] == [EDITOR, OWNER]
    # The context names both subjects by their ids, never by their visibility.
    assert (opened.context.actor_user_id, opened.context.owner_user_id) == (str(EDITOR), str(OWNER))


def test_the_owners_own_segment_and_the_open_mode_have_one_subject():
    world = _World()

    own = _opened_segment(world, actor=_principal(OWNER), permissions=_Permissions())
    assert own.owner_visible_to is SAME_AS_ACTOR
    assert own.context.owner_user_id == own.context.actor_user_id == str(OWNER)
    anonymous = _opened_segment(world, actor=None, permissions=_Permissions())
    assert anonymous.owner_visible_to is SAME_AS_ACTOR
    assert (anonymous.context.actor_user_id, anonymous.context.owner_user_id) == (None, None)


def test_an_owner_whose_context_cannot_be_resolved_fails_closed(caplog):
    world = _World()
    permissions = _Permissions()
    # The actor's own context resolves; only the owner's read fails.
    original = permissions.resolve_user_context

    async def owner_fails(principal: Principal) -> UserContext:
        if principal.user_id == OWNER:
            raise RuntimeError("membership store down")
        return await original(principal)

    permissions.resolve_user_context = owner_fails  # type: ignore[method-assign]
    with caplog.at_level("WARNING", logger="inqtrix.services.execution_context"):
        opened = _opened_segment(world, actor=_principal(EDITOR), permissions=permissions)

    assert opened.owner_visible_to is OWNER_UNRESOLVED
    assert "owner's visibility could not be resolved" in caplog.text
