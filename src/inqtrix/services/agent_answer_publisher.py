"""Atomic persistence and event publication for native agent answers.

The agent algorithms produce answer Markdown and evidence references, but they
do not own the transport lifecycle.  This publisher is the single boundary
that keeps the durable ``answer`` artifact and the run event stream in one
observable order:

1. persist an empty ``writing`` artifact;
2. signal the committed artifact revision;
3. emit the answer start;
4. CAS-finalize the same artifact with the exported references;
5. signal the committed revision and emit ``answer.ready``.

The run's log carries no row of the answer's text: the finalized revision holds
it, and the run's live answer stream showed it while the model wrote it.

The durable worker's claim attempt is carried into both artifact writes.  A
reclaimed worker can therefore neither restart nor finalize an answer after a
new attempt owns the run.

A stop mid-sentence leaves the text the model had written as an
``interrupted`` revision of the same artifact (:meth:`AgentAnswerPublisher.interrupt`),
with its artifact signal: the stop path's own write, which the requested stop
lets through, while a draft or a published answer standing there wins.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from inqtrix.harness.contracts.events import artifact_event_payload
from inqtrix.harness.contracts.ports import (
    ArtifactNotFound,
    RunAttemptFenced,
    ArtifactRevisionConflict,
)
from inqtrix.harness.contracts.errors import AgentCancelled
from inqtrix.execution_failures import RunExecutionFailure
from inqtrix.i18n import t
from inqtrix.prompt_language import resolve_answer_language
from inqtrix.runs.shared import answer_artifact_id, answer_publication_id
from inqtrix.harness.contracts.events import (
    ANSWER_INTERRUPTED_EVENT,
    ARTIFACT_CREATED_EVENT,
    ARTIFACT_UPDATED_EVENT,
)

if TYPE_CHECKING:
    from inqtrix.harness.contracts.control import AgentControlStore
    from inqtrix.harness.contracts.ports import ArtifactRecord
    from inqtrix.runs.records import RunHandle


def _answer_title(question: str, ui_language: str) -> str:
    """The name of a run's answer row, in the language the run's answer is written in."""
    return t(
        {"language": resolve_answer_language(question, ui_language=ui_language or None).code},
        "memo_title_answer",
    )


class AgentAnswerPublisher:
    """Publish one agent answer through its durable artifact and event log."""

    def __init__(self, store: "AgentControlStore") -> None:
        self._store = store

    async def has_terminal_choice(self, run_id: str) -> bool:
        """A saved cancellation or partial answer only needs the cost-free closing path."""
        from inqtrix.agents.limit_contract import latest_terminal_limit_choice

        return await latest_terminal_limit_choice(self._store, run_id=run_id) is not None

    async def publish(
        self,
        handle: "RunHandle",
        answer: str,
        *,
        references: list[dict[str, Any]],
        question: str = "",
        ui_language: str = "",
    ) -> None:
        """Persist and publish one final answer without visibility before its publication.

        ``references`` is the exact list already exported in the native run
        result.  It is copied only to detach caller-owned containers; no
        filtering, re-ranking, or second citation interpretation happens here.
        """
        artifact_id = answer_artifact_id(handle.run_id)
        publication_id = answer_publication_id(handle.run_id)
        refs = self._copy_references(references)
        # Citation validation belongs to the producing algorithm because it
        # has the complete task context.  This shared transport boundary must
        # never reinterpret or discard an already completed answer.
        #
        # The question and the interface language are read for ONE thing:
        # the language the row is named in.  A fixed German title would
        # reach every reader of an English run, and the answer's own name
        # has a translation pair.  They are what this boundary has; the
        # algorithm's resolved answer language never travels with the
        # answer.
        #
        # Resolved by the rule the kernel decides its run's language with
        # (``resolve_answer_language`` over the same question and interface
        # language), so an agent run's row speaks the language of the run.
        # The streams of the research and chat routes still name their
        # error lines by the provisional rule (``detect_ui_language`` in
        # ``server/streaming.py``), which ``classify()`` replaces.
        #
        # What is NOT fixed here: the research classifier's decision does
        # not travel with the answer, so a research run whose question
        # carries no signal can name this row "Answer" while its memo row,
        # named from the resolved state, says "Antwort".  Carrying the
        # language on the export payload is a change to the wire and a cut
        # of its own.
        title = _answer_title(question, ui_language)
        try:
            staged = await self._stage(
                handle,
                artifact_id=artifact_id,
                publication_id=publication_id,
                title=title,
            )
        except (RunAttemptFenced, ArtifactRevisionConflict) as exc:
            # No start event has been emitted yet, so make the failed
            # publication attempt visible explicitly instead of silently
            # completing with a result but no answer artifact.
            await handle.aemit(
                ANSWER_INTERRUPTED_EVENT,
                {
                    "artifact_id": artifact_id,
                    "publication_id": publication_id,
                    "offset": 0,
                    "status": "interrupted",
                    "stage": "staging",
                },
            )
            raise self._typed_conflict(handle, exc) from exc

        await self._emit_artifact_signal(handle, staged)

        async def _finalize() -> None:
            finalized = await self._store.upsert_artifact(
                run_id=handle.run_id,
                kind="answer",
                session_id=None,
                title=title,
                status="ready",
                content_markdown=answer,
                payload={"publication_id": publication_id},
                refs=refs,
                updated_by="agent",
                artifact_id=artifact_id,
                expected_revision=staged.revision,
                expected_run_attempt=handle.publication_fence_attempt,
            )
            await self._emit_artifact_signal(handle, finalized)

        try:
            await handle.emit_answer(
                answer,
                reference_labels=[
                    label
                    for ref in refs
                    if (label := str(ref.get("label", "") or "").strip())
                ],
                before_ready=_finalize,
            )
        except (RunAttemptFenced, ArtifactRevisionConflict) as exc:
            # RunHandle has already emitted ``answer.interrupted`` with the
            # ``finalizing`` stage.
            raise self._typed_conflict(handle, exc) from exc

    async def interrupt(
        self,
        handle: "RunHandle",
        text: str,
        *,
        question: str = "",
        ui_language: str = "",
    ) -> None:
        """Keep *text*, the answer a stop cut off, as the run's ``interrupted`` revision, and signal it.

        *text* is the live text of the answer the model was writing, as the run's reader
        guard let it out. Nothing is written for a stop before the first word, nor where a
        draft or the published answer stands: the complete answer wins. The write's fence
        lets the requested stop through and refuses a run another attempt owns or one
        that has ended.

        Raises:
            RunAttemptFenced: Another attempt owns the run, or it has ended.
            ArtifactRevisionConflict: A concurrent write created the answer first.
        """
        if not text.strip():
            return
        title = _answer_title(question, ui_language)
        # The live text passed the run's reader guard bundle by bundle before a reader saw
        # it, and the stop keeps exactly that text.
        kept = await self._store.keep_interrupted_answer(
            run_id=handle.run_id,
            artifact_id=answer_artifact_id(handle.run_id),
            title=title,
            content_markdown=text,
            expected_run_attempt=handle.publication_fence_attempt,
        )
        if kept is not None:
            await self._emit_artifact_signal(handle, kept)

    async def _stage(
        self,
        handle: "RunHandle",
        *,
        artifact_id: str,
        publication_id: str,
        title: str,
    ) -> "ArtifactRecord":
        try:
            current, _revisions = await self._store.get_artifact(handle.run_id, artifact_id)
            expected_revision = current.revision
        except ArtifactNotFound:
            expected_revision = 0
        return await self._store.upsert_artifact(
            run_id=handle.run_id,
            kind="answer",
            session_id=None,
            title=title,
            status="writing",
            content_markdown="",
            payload={"publication_id": publication_id},
            refs=[],
            updated_by="agent",
            artifact_id=artifact_id,
            expected_revision=expected_revision,
            expected_run_attempt=handle.publication_fence_attempt,
        )

    @staticmethod
    def _copy_references(
        references: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if not all(isinstance(reference, dict) for reference in references):
            raise RunExecutionFailure(
                "answer_publication_invalid_references",
                "The exported answer references cannot be serialized.",
            )
        return [dict(reference) for reference in references]

    @staticmethod
    async def _emit_artifact_signal(
        handle: "RunHandle", artifact: "ArtifactRecord"
    ) -> None:
        await handle.aemit(
            (
                ARTIFACT_CREATED_EVENT
                if artifact.revision == 1
                else ARTIFACT_UPDATED_EVENT
            ),
            artifact_event_payload(artifact),
        )

    @staticmethod
    def _typed_conflict(
        handle: "RunHandle",
        exc: RunAttemptFenced | ArtifactRevisionConflict,
    ) -> Exception:
        if isinstance(exc, RunAttemptFenced):
            if (
                handle.cancel_event.is_set()
                or exc.status == "cancel_requested"
            ):
                # The fence fired because a requested cancel superseded
                # this attempt mid-publication. ``exc.status`` is the
                # store's answer from the same transaction that refused
                # the write, so this classification does not depend on
                # the cancel poller having already set the local event.
                # Reporting the race as a failure would contradict the
                # user's own action — the honest terminal is cancelled.
                return AgentCancelled(
                    "Answer publication stopped because cancellation was requested."
                )
            return RunExecutionFailure(
                "answer_publication_fenced",
                ("Publication was no longer possible because the run no longer belongs "
                "to this execution attempt."),
            )
        return RunExecutionFailure(
            "answer_publication_conflict",
            ("The answer could not be published because of a concurrent artifact "
            "revision."),
        )
