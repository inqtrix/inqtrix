"""The port of the agent control store (stored plans, approvals,
clarifications, artifacts); its records, errors and value sets are contracts
in :mod:`inqtrix.harness.contracts.ports`.

The control tables are the SOURCE OF TRUTH for everything an agent run
negotiates with its user: human-in-the-loop approvals and
clarifications, and the artifact documents the canvas renders. Plan rows are
the stored plans of older mission runs; no run writes one.
Run events are signals only — clients reconcile via the REST reads over this
store.

Two implementations behind one port:
:class:`~inqtrix.agents.control_memory.MemoryAgentControlStore` (offline/test)
and
:class:`~inqtrix.storage.agent_control_postgres.PostgresAgentControlStore`.
Control rows remain principal-agnostic, but user mutations are composed with
the run store's live authorization callback. The router's first visibility
check is only an early indistinct-404 gate; the callback locks the canonical
run/share boundary again in the same transaction as the control write.

Session inputs belong to the session. The control store transitions the ones
that address its current claim; run deletion clears only their target.

Other control rows are children of their run row (``ON DELETE
CASCADE`` in Postgres, mirrored in memory) — the durable run retention window
is the single retention authority. A session-scoped artifact outlives the
turn that created it because every agent write re-anchors it onto the
writing run via :meth:`AgentControlStore.upsert_artifact`.
"""

from __future__ import annotations

import uuid
from typing import Any, Protocol, runtime_checkable

from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.ports import (
    AgentInput,
    InputAction,
    ApprovalRecord,
    ArtifactBatchRevision,
    ArtifactRecord,
    ArtifactRevisionRecord,
    ClarificationRecord,
    PlanRecord,
    PlanTaskRecord,
)
from inqtrix.harness.contracts.sources import ARCHIVE_READ_WINDOW_CHARS, ArchiveCatalogueEntry, ArchiveWindow


@runtime_checkable
class AgentControlStore(Protocol):
    """Persistence port for agent run control data.

    Writes that resolve an interrupt (approval decision, clarification
    answer) do NOT resume the run here — the service composes them with the
    run store so the durable backend can put the decision write and the
    ``waiting -> queued`` flip into one transaction.
    """

    async def read_inputs(
        self, ctx: ExecutionContext, *, pending: bool,
    ) -> list[AgentInput]:
        """Hints waiting for this root, or its claimed and consumed hints for recovery."""
        ...

    async def transition_inputs(
        self, ctx: ExecutionContext, action: InputAction, input_ids: tuple[str, ...],
    ) -> tuple[set[str], int | None]:
        """Transition rows under the live run lock. Consumption and events share a commit.

        Returns the affected ids and the highest event sequence written, if any.
        """
        ...

    # -- plans --------------------------------------------------------- #

    async def get_plan(
        self, run_id: str, *, version: int | None = None
    ) -> tuple[PlanRecord, list[PlanTaskRecord]]:
        """One stored plan version of a mission run (latest when ``version``
        is None) with its tasks ordered by ordinal; :class:`PlanNotFound`
        when absent. Plans are read only: the kernel reads the readings of
        an older mission's plan, and no run writes one."""
        ...

    # -- approvals ------------------------------------------------------ #

    async def create_approval(self, approval: ApprovalRecord) -> ApprovalRecord:
        """Write one new approval; ``ValueError`` for a kind outside
        :data:`DECIDABLE_APPROVAL_KINDS` (:func:`check_creatable_approval`)."""
        ...

    async def list_approvals(self, run_id: str) -> list[ApprovalRecord]:
        """All approvals of the run, newest-first."""
        ...

    async def get_approval(self, run_id: str, approval_id: str) -> ApprovalRecord:
        """One approval; :class:`ApprovalNotFound` when absent (the run id
        must match — approvals are not addressable across runs)."""
        ...

    async def decide_approval_and_resume(
        self,
        *,
        run_id: str,
        approval_id: str,
        decision: str,
        decision_payload: dict[str, Any],
        note: str,
        decided_by_user_id: uuid.UUID | None,
        resume: Any,
    ) -> tuple[ApprovalRecord, dict[str, Any]]:
        """Record the decision AND resume the waiting run — atomically per
        backend.

        *resume* is an AWAITABLE callable ``await resume(control_write)
        -> run summary``
        supplied by the service (it wraps ``run_store.resume_run``): the
        memory store hands ``resume`` a synchronous writer executed under the
        shared authority/run lock; the Postgres store hands it a coroutine
        writer executed in the run transaction. Both perform the decision CAS
        INSIDE the run store's ``waiting -> queued`` boundary, so no observer
        can see one without the other.

        Raises:
            ApprovalNotFound: Unknown approval for the run.
            ApprovalAlreadyDecided: The approval is not pending (carries
                the stored record for the replay-idempotency check).
            Whatever *resume* raises when the run cannot resume (the
                decision is rolled back in that case).
        """
        ...

    # -- clarifications -------------------------------------------------- #

    async def create_clarification(
        self,
        clarification: ClarificationRecord,
        *,
        expected_run_attempt: int | None = None,
    ) -> ClarificationRecord:
        """Store the round, or return the one stored under its id for the same run unchanged.

        Raises:
            ClarificationNotFound: The id belongs to another run.
            RunAttemptFenced: With *expected_run_attempt* set, the run is no longer that attempt's
                to write (a newer attempt, a requested stop, or no longer running); the durable
                store checks it, the in-process store has no claim to check.
        """
        ...

    async def list_clarifications(self, run_id: str) -> list[ClarificationRecord]:
        """All clarifications of the run, newest-first."""
        ...

    async def get_clarification(
        self, run_id: str, clarification_id: str
    ) -> ClarificationRecord: ...

    async def answer_clarification_and_resume(
        self,
        *,
        run_id: str,
        clarification_id: str,
        answer: str,
        option_id: str,
        answers: dict[str, Any],
        answered_by_user_id: uuid.UUID | None,
        resume: Any,
    ) -> tuple[ClarificationRecord, dict[str, Any]]:
        """Record the answer AND resume the waiting run.

        Same composition contract as
        :meth:`decide_approval_and_resume` — exactly one of *answer* /
        *option_id* / *answers* is non-empty (the service validates
        that, including the per-question shape of *answers*).

        Raises:
            ClarificationNotFound: Unknown clarification for the run.
            ClarificationAlreadyAnswered: Not pending (carries the stored
                record for the replay check).
            Whatever *resume* raises (the answer is rolled back then).
        """
        ...

    # -- artifacts ------------------------------------------------------- #

    async def upsert_artifact(
        self,
        *,
        run_id: str,
        kind: str,
        session_id: str | None,
        title: str,
        status: str,
        content_markdown: str,
        payload: dict[str, Any],
        refs: list[dict[str, Any]],
        updated_by: str,
        artifact_id: str | None = None,
        expected_revision: int | None = None,
        expected_run_attempt: int | None = None,
        revision_status: str | None = None,
    ) -> ArtifactRecord:
        """Create or advance an artifact through the agent write path.

        Upsert key: explicit ``artifact_id`` when given, else
        ``(session_id, kind)`` for session-scoped kinds, else
        ``(run_id, kind)``. Every content change bumps ``revision`` and
        appends a revision row; the run anchor moves to *run_id*.

        Args:
            revision_status: What the revision row records
                (:data:`~inqtrix.harness.contracts.ports.REVISION_STATUSES`);
                ``None`` records the row's *status*. The answer's draft
                writes a ``writing`` row, locked while the review runs, and
                a ``draft`` revision.
            expected_revision: Optimistic-concurrency guard for the
                agent's write path. ``None`` (default) advances
                unconditionally — correct for write-once per-run kinds
                (evidence bundles, critic reports) the user never edits.
                An int makes the write conditional against an EXISTING row:
                if its revision differs (someone wrote since the caller
                read it), :class:`ArtifactRevisionConflict` is raised
                (carrying the current revision) instead of clobbering.
                The sentinel ``0`` means "I expect to CREATE" — a
                concurrently-inserted row is a conflict, not a silent
                advance (closes the fresh-session insert race). When no row
                exists the value is irrelevant: the insert proceeds.
            expected_run_attempt: Optional durable worker claim fence.  When
                set, the artifact mutation and the assertion that the run is
                still ``running`` under this exact attempt occur in one
                transaction.  In-memory execution has no reclaiming workers
                and therefore leaves it ``None``.
        """
        ...

    async def keep_interrupted_answer(
        self,
        *,
        run_id: str,
        artifact_id: str,
        title: str,
        content_markdown: str,
        expected_run_attempt: int | None = None,
    ) -> ArtifactRecord | None:
        """Keep the answer text a stop cut off as an ``interrupted`` revision of the run's answer.

        The stop path's own write, made while the stop is requested: its
        fence lets the requested stop pass and refuses a run another attempt
        owns or one that has ended (``ensure_run_attempt`` with
        ``stop_allowed``), where every other write of the run is refused.
        The artifact is the run's session-less ``answer``, created when no
        write made it yet. The write releases its row (``ready``): no write of
        the run follows it, so a reader that reads the answer when the run's
        terminal event arrives finds the text and its ``interrupted``
        revision. A complete answer wins: where the artifact holds a
        ``draft`` or ``ready`` revision, nothing is written and ``None``
        comes back.

        Raises:
            RunAttemptFenced: With *expected_run_attempt* set, another
                attempt owns the run or it has ended.
            ArtifactNotFound: *artifact_id* names an artifact that is not
                this run's answer.
            ArtifactRevisionConflict: A concurrent write created the
                artifact first.
        """
        ...

    async def put_context_archive(
        self, *, run_id: str, title: str, text: str,
        transcript: dict[str, Any] | None = None,
    ) -> list[ArtifactRecord]:
        """Atomically store exact text parts, or replay their identical rows.

        Captured parts are immutable and do not duplicate their bodies in the
        mutable-artifact revision history. Their one revision is the original
        row. Every part commits under the same live run-write authority.
        """
        ...

    async def read_context_archive(
        self, run_id: str, artifact_id: str, *, offset: int | None = None,
        content_hash: str = "", max_chars: int = ARCHIVE_READ_WINDOW_CHARS,
        include_private: bool = False,
    ) -> ArchiveWindow:
        """Read exact code-point coordinates within the run's archive only.

        A direct part id starts at that part when offset is omitted. An
        explicit continuation requires the fingerprint from a prior read.
        Metadata establishes a complete group; only overlapping bodies need
        loading. Missing, changed or corrupt data is an error, never a cut.
        """
        ...

    async def list_context_archive_sources(
        self, run_id: str, *, include_private: bool = False,
    ) -> list[ArchiveCatalogueEntry]:
        """One consistent metadata snapshot of logical run-archive sources.

        Bodies stay out. Grouped sources occur once; legacy rendered sections
        retain their separate identities and explicitly lower fidelity.
        """
        ...

    async def list_source_artifacts(self, run_ids: list[str]) -> list[ArtifactRecord]:
        """Metadata-only source inventory for already owner-authorized run ids.

        A reader takes only finished content: an artifact whose current
        revision is not ``ready`` (a draft, the answer text a stop cut off,
        a write the agent had not finished) is left out.
        """
        ...

    async def list_source_inputs(self, run_ids: list[str]) -> list[dict[str, Any]]:
        """Decision identities/timestamps only, never the user-authored bodies."""
        ...

    async def get_session_artifact_by_id(
        self, session_id: str, artifact_id: str, *, require_revision: int | None = None,
    ) -> ArtifactRecord:
        """Return one full session artifact addressed by id.

        An input can require its selected revision to remain available.
        The returned body is always the current one.
        This is the cross-run read used by the kernel's ``read_canvas``
        tool. Both keys are required so an id from another session cannot be
        used as a confused-deputy target.

        Raises:
            ArtifactNotFound: The id is unknown or belongs to another
                session.
        """
        ...

    async def revise_session_artifacts_atomically(
        self,
        *,
        run_id: str,
        session_id: str | None,
        revisions: list[ArtifactBatchRevision],
    ) -> list[ArtifactRecord]:
        """Apply a content-only multi-artifact CAS as one transaction.

        Every id must belong to ``session_id`` and every expected revision
        must match before any row changes. Payloads and evidence refs are
        immutable through this path.

        Raises:
            ArtifactNotFound: Any target is unknown or outside the session.
            ArtifactRevisionConflict: Any target revision has moved.
        """
        ...

    async def list_session_artifacts(
        self, session_id: str
    ) -> list[ArtifactRecord]:
        """ALL session-scoped artifacts of a session, oldest first,
        META-ONLY (``content_markdown`` empty).

        The session-context builder lists every deliverable of
        the session so a follow-up turn can name and target the right
        one; bodies stay out (the registry is a prompt-sized index, the
        body read stays :meth:`get_session_artifact_by_id`).
        """
        ...

    async def user_update_artifact(
        self,
        *,
        run_id: str,
        artifact_id: str,
        content_markdown: str,
        expected_revision: int,
        authorize: Any,
    ) -> ArtifactRecord:
        """Optimistic user edit under the run's live edit authority.

        ``authorize(control_write)`` executes the artifact CAS inside the
        same authorization boundary that locks the canonical run root and an
        accepted direct share. Revocation and this write therefore have one
        observable order.

        Raises :class:`ArtifactNotFound`, :class:`ArtifactLocked` (status
        ``writing``), or :class:`ArtifactRevisionConflict` (revision CAS
        miss, carries the current revision).
        """
        ...

    async def rename_artifact(
        self,
        *,
        run_id: str,
        artifact_id: str,
        title: str,
        authorize: Any,
    ) -> ArtifactRecord:
        """Metadata-only user rename: sets ``title`` +
        ``updated_at`` and NOTHING else — no revision bump, no revision
        row, so a rename never pollutes the content history or fakes a
        change badge. Same authorization boundary as
        :meth:`user_update_artifact`.

        Raises :class:`ArtifactNotFound` or :class:`ArtifactLocked`
        (status ``writing``). Title conflicts are last-write-wins by
        design (the name is display, the id is identity).
        """
        ...

    async def get_artifact(
        self, run_id: str, artifact_id: str, *, revision: int | None = None,
        include_private: bool = False,
    ) -> tuple[ArtifactRecord, list[ArtifactRevisionRecord]]:
        """One artifact plus its revision METADATA list (no bodies).

        With ``revision`` the returned record carries that revision's body
        (the row metadata stays current); :class:`ArtifactNotFound` for
        unknown ids or revisions.
        """
        ...

    async def list_artifacts(
        self,
        run_id: str,
        *,
        kind: str | None = None,
        limit: int = 50,
        after: tuple[float, str] | None = None,
        include_private: bool = False,
    ) -> tuple[list[ArtifactRecord], str | None]:
        """Metadata page (``content_markdown=""``), newest-first keyset
        pagination; returns ``(rows, next_cursor)``."""
        ...

    async def runs_with_open_control_rows(self) -> list[str]:
        """The runs that hold a ``pending`` approval or a ``writing`` artifact, in id order.

        The sweep reads them to settle the rows of every run among them that
        has ended (:meth:`settle_terminal_control_rows`).
        """
        ...

    async def settle_terminal_control_rows(
        self, run_id: str
    ) -> tuple[int, int]:
        """Idempotent CAS recovery for a run that cannot re-enter its graph.

        Releases every ``writing`` artifact to ``ready`` (content and
        revision unchanged — the last streamed state becomes
        user-editable) and settles every ``pending`` approval as
        ``rejected`` with an empty decision verb and a system note. A
        released artifact's ``draft`` revisions become ``interrupted``: a
        draft the run never published is the text it left, never its
        answer, and no reader of finished content takes it.
        Returns ``(artifacts_released, approvals_settled)``. Unanswered
        clarifications stay ``pending`` deliberately (see
        :data:`CLARIFICATION_STATUSES`).
        """
        ...
