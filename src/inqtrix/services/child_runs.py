"""The host's child-run port: children start as runs of the run service and inherit what their parent may.

:class:`ServiceChildRunPort` answers :class:`inqtrix.harness.contracts.ports.ChildRunPort` for one parent run.
A child never sees more than its parent: it runs on the parent's provider stack, within the parent's pinned
knowledge boundary and source policy, for the same identity, workspace and session, priced at the parent's
tier. A knowledge child also reads the parent's answer language as its interface language, because its
report appears on the parent's surface.

What the parent's context carries, the port reads from it: the parent run, its session, its provider stack,
its workspace, its pinned knowledge boundary, and from the rules of the call its tier, its autonomy and its
source access. What the context does not carry yet, the kernel hands over when it builds the port.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from inqtrix.execution_authority import inherited_knowledge_filters
from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.workflows import ChildOutcome, ChildRequest, ChildStatus
from inqtrix.runs.records import RunQueueFull

log = logging.getLogger(__name__)

QUEUE_FULL_TEXT = (
    "Subtask not scheduled: the run queue is currently full. Try again later or reduce the parallelism."
)
"""What the caller reads when the run queue has no room; nothing was submitted, a later call may try again."""

@dataclass(frozen=True)
class ServiceChildRunPort:
    """Starts and reads the children of one parent run through the run service.

    Attributes:
        run_service: The run service the children are queued with.
        resolver: Resolves a child's mode, stack and models.
        principal: The identity the children run for.
        visible_to: The visibility the parent reads its children with.
        model_overrides: The parent's selected model settings, which a knowledge child and a role honour.
        knowledge_scope_explicit: Whether the parent's knowledge boundary was set explicitly.
        knowledge_scope: The parent's knowledge scope word.
        answer_language_code: The parent's decided answer language (``de``, ``en`` or empty).
        time_zone: The zone of the parent's date, which every child dates its prompts in.
        fence_attempt: The claim attempt of the parent's segment; the run store checks it where the
            child is created. ``None`` where the parent cannot be reclaimed.
    """

    run_service: Any
    resolver: Any
    principal: Any
    visible_to: Any
    model_overrides: Mapping[str, str]
    knowledge_scope_explicit: bool
    knowledge_scope: str | None
    answer_language_code: str
    time_zone: str = ""
    fence_attempt: int | None = None

    async def submit_once(self, ctx: ExecutionContext, request: ChildRequest) -> str:
        """Submit the child of *request* once and return its run id; a second call finds the first child.

        Raises:
            OperationError: ``ErrorCode.POLICY_DENIED`` for a kernel child without a role;
                ``ErrorCode.RESOURCE_UNAVAILABLE`` when the run queue is full.
            RunAttemptFenced: The parent run is no longer this segment's to write; no child was created.
        """
        if request.workflow_id == "agent_kernel" and not request.role:
            # The kernel declares itself as a child workflow for its roles only; the batch hands out
            # research and knowledge assignments.
            raise OperationError(
                ErrorCode.POLICY_DENIED, "A kernel child runs only in a role; this request names none."
            )
        existing = await self.find(ctx, request.origin_key)
        if existing is not None:
            return existing
        mode = request.workflow_id
        # What a child inherits of its parent's rules, the port reads from the rules of the call.
        policy = ctx.policy
        overrides: dict[str, Any] = {"tier": policy.tier}
        report_profile = request.workflow_input.get("report_profile")
        if report_profile:
            overrides["report_profile"] = report_profile
        if mode == "knowledge" or request.role:
            # A role honours the parent's selected model settings, and so does a knowledge child: it answers a
            # question of this run. Research owns its separate roles.
            overrides = {**self.model_overrides, **overrides}
        resolve_payload: dict[str, Any] = {"mode": mode, "agent_overrides": overrides}
        knowledge_profile = request.workflow_input.get("knowledge_profile")
        if knowledge_profile:
            resolve_payload["knowledge_filters"] = {"profile": knowledge_profile}
        if ctx.stack_name:
            # Children run on the parent's provider stack: a run admitted on stack X never fans out on the
            # default stack's models or search.
            resolve_payload["stack"] = ctx.stack_name
        resolved = self.resolver.resolve(resolve_payload, child=True)
        resolved.knowledge_filters.update(
            inherited_knowledge_filters(
                ctx.pins.knowledge_collection_ids,
                explicit=self.knowledge_scope_explicit,
                scope=self.knowledge_scope,
            )
        )
        web_recency = request.workflow_input.get("web_recency")
        try:
            child = await self.run_service.asubmit(
                question=request.question,
                history="",
                messages=[],
                resolved=resolved,
                workspace_id=ctx.pins.workspace_id,
                principal=self.principal,
                child_batch_size=request.batch_size,
                kind="agent_child",
                parent_run_id=ctx.run_id,
                root_run_id=ctx.run_id,
                expected_parent_attempt=self.fence_attempt,
                session_id=ctx.session_id or None,
                # A role gates nothing and asks nobody; a workflow child inherits the parent's autonomy.
                autonomy="autonomous" if request.role else policy.autonomy,
                parent_task_id=request.origin_key,
                parent_task_attempt=1,
                origin_key=request.origin_key,
                source_policy={kind: policy.source_access.get(kind, "disabled") for kind in ("web", "knowledge")},
                **({"workflow_input": request.workflow_input} if mode == "document_analysis" else {}),
                work_profile=request.role,
                handover=request.handover,
                time_zone=self.time_zone,
                **({"web_recency": web_recency} if web_recency else {}),
                # A child reading documents inherits the answer language.
                **(
                    {"ui_language": self.answer_language_code}
                    if mode in {"knowledge", "document_analysis"} and self.answer_language_code
                    else {}
                ),
            )
        except RunQueueFull as exc:
            log.warning(
                "Child run not scheduled because the run queue is full (mode=%s, origin_key=%s).",
                mode,
                request.origin_key,
            )
            raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, QUEUE_FULL_TEXT, http_status=429) from exc
        return str(child["run_id"])

    async def find(self, ctx: ExecutionContext, origin_key: str) -> str | None:
        """The child this run submitted under *origin_key*, or ``None``; it submits nothing."""
        for row in await self.run_service.run_store.achildren(ctx.run_id):
            if row.get("origin_key") == origin_key:
                return str(row["run_id"])
        return None

    async def outcome(self, ctx: ExecutionContext, child_run_id: str) -> ChildOutcome:
        """Where the child stands now (:meth:`ChildOutcome.from_row`).

        Raises:
            OperationError: ``ErrorCode.INVALID_INPUT`` for a run that is no child of the context's run.
        """
        row = await self.run_service.run_store.aget(child_run_id, visible_to=self.visible_to)
        if row.get("parent_run_id") != ctx.run_id:
            raise OperationError(ErrorCode.INVALID_INPUT, "The run is no child of this run.")
        outcome = ChildOutcome.from_row(child_run_id, row)
        if outcome.status is ChildStatus.COMPLETED and row.get("mode") == "document_analysis":
            payload = await self.run_service.run_store.aresult(child_run_id, visible_to=self.visible_to)
            return outcome.model_copy(update={"workflow_output": payload["workflow_output"]})
        return outcome
