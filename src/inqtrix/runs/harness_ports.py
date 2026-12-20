"""The host ports of one run segment over the stores of the platform.

Each adapter is bound to one segment when the segment starts: its run, its
session and the durable claim attempt that must still own the run. It awaits
the store directly on the process loop and has no bridge of its own. Code that
still runs on a thread of the transition lane reaches it through
:func:`inqtrix.aio.call_from_thread`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING

from inqtrix.harness.contracts.ports import ArtifactNotFound, ArtifactRecord

if TYPE_CHECKING:
    from inqtrix.harness.contracts.control import AgentControlStore

RunReadable = Callable[[str], Awaitable[bool]]
"""Whether the segment may read the documents a run anchors, by the run's id."""


class ControlArtifactPort:
    """The documents of one run segment over the agent control store.

    Args:
        control: The control store of the process.
        run_id: The run of the segment; every write anchors the document on it.
        session_id: The run's session; ``None`` keeps the documents with the run.
        fence_attempt: The claim attempt a write must still hold. In-process
            execution cannot be reclaimed and passes ``None``.
        run_readable: Decides per anchoring run whether the segment may read a
            document. A refusal reads like absence.
        before_write: Awaited before a document is written, outside the event log's transaction;
            the segment's event flush.
    """

    def __init__(
        self,
        control: "AgentControlStore",
        *,
        run_id: str,
        session_id: str | None,
        fence_attempt: int | None,
        run_readable: RunReadable,
        before_write: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        self._before_write = before_write
        self._control = control
        self._run_id = run_id
        self._session_id = session_id or None
        self._fence_attempt = fence_attempt
        self._run_readable = run_readable

    async def upsert(
        self,
        *,
        kind: str,
        title: str,
        content_markdown: str,
        payload: Mapping[str, object],
        refs: Sequence[Mapping[str, object]],
        artifact_id: str,
        expected_revision: int | None,
    ) -> ArtifactRecord:
        """Create or revise one document under its id; an update first reads it as the segment.

        A create under the id of a document the segment may not read answers as missing, as
        one under the id of another session's document does: a conflict would name the
        document's revision. Without an id the store would pick a document by its kind,
        unchecked, so a call without one is refused.
        """
        if not artifact_id:
            raise ValueError("A document is created and revised under its id; the call named none.")
        if expected_revision != 0:
            await self.get(artifact_id)
        elif self._session_id is not None:
            try:
                existing = await self._control.get_session_artifact_by_id(self._session_id, artifact_id)
            except ArtifactNotFound:
                existing = None
            if existing is not None and not await self._run_readable(existing.run_id):
                raise ArtifactNotFound(artifact_id)
        if self._before_write is not None:
            # The write is its own transaction: the events that came before it are in the log first.
            await self._before_write()
        return await self._control.upsert_artifact(
            run_id=self._run_id,
            kind=kind,
            session_id=self._session_id,
            title=title,
            status="ready",
            content_markdown=content_markdown,
            payload=dict(payload),
            refs=[dict(ref) for ref in refs],
            updated_by="agent",
            artifact_id=artifact_id,
            expected_revision=expected_revision,
            expected_run_attempt=self._fence_attempt,
        )

    async def get(self, artifact_id: str, *, require_revision: int | None = None) -> ArtifactRecord:
        """One document of the session, with its body."""
        if self._session_id is None:
            raise ArtifactNotFound(artifact_id)
        record = await self._control.get_session_artifact_by_id(
            self._session_id, artifact_id, require_revision=require_revision,
        )
        if not await self._run_readable(record.run_id):
            raise ArtifactNotFound(artifact_id)
        return record

    async def list_for_session(self) -> tuple[ArtifactRecord, ...]:
        """The session's documents the segment may read, oldest first, without bodies."""
        if self._session_id is None:
            return ()
        records = await self._control.list_session_artifacts(self._session_id)
        readable: dict[str, bool] = {}
        kept: list[ArtifactRecord] = []
        for record in records:
            if record.run_id not in readable:
                readable[record.run_id] = await self._run_readable(record.run_id)
            if readable[record.run_id]:
                kept.append(record)
        return tuple(kept)
