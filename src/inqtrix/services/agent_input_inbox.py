"""Bind the control store's durable inputs to a single execution of a session root."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace

from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.control import AgentControlStore
from inqtrix.harness.contracts.errors import AuthorizationRevoked, CheckpointInputUnsafe
from inqtrix.harness.contracts.ports import AgentInput, ArtifactNotFound, InputAction, RunAttemptFenced
from inqtrix.urls import scrub_credential_urls


class AgentInputInbox:
    """The graph owns delivery proof. The store owns transitions and the event receipt."""

    def __init__(
        self, store: AgentControlStore, ctx: ExecutionContext, landed: Callable[[int], None],
    ) -> None:
        self._store = store
        self._ctx = ctx
        self._landed = landed
        self._restored = False
        self._claims: dict[str, AgentInput] = {}
        self._delivered: dict[str, AgentInput] = {}

    @property
    def settled(self) -> bool:
        return self._restored and not self._claims

    @property
    def claimed(self) -> tuple[AgentInput, ...]:
        return tuple(self._claims.values())

    @property
    def user_words(self) -> tuple[str, ...]:
        return tuple(
            row.text for row in sorted(self._delivered.values(), key=lambda row: row.sequence)
            if row.delivery == "next_step"
        )

    async def _authorize(self, rows: Sequence[AgentInput]) -> None:
        await self._ctx.authority_check()
        for ref in dict.fromkeys(ref for row in rows for ref in row.source_refs):
            try:
                await self._ctx.artifacts.get(ref.artifact_id, require_revision=ref.revision)
            except ArtifactNotFound as exc:
                raise AuthorizationRevoked("A session input document is no longer readable.") from exc

    async def _apply(self, action: InputAction, rows: Sequence[AgentInput]) -> set[str]:
        if not rows:
            return set()
        if action == "consume":
            await self._ctx.events.flush()
        ids = tuple(row.input_id for row in rows)
        try:
            changed, sequence = await self._store.transition_inputs(self._ctx, action, ids)
        except (AuthorizationRevoked, RunAttemptFenced):
            raise
        except Exception as exc:
            raise CheckpointInputUnsafe() from exc
        if sequence is not None:
            self._landed(sequence)
        if action != "claim" and changed != set(ids):
            raise CheckpointInputUnsafe()
        return changed

    async def _read(self, *, pending: bool) -> list[AgentInput]:
        rows = await self._store.read_inputs(self._ctx, pending=pending)
        if rows:
            await self._authorize(rows)
        # Apply the same URL treatment as the opening question before the
        # model, checkpoint and authorship projection see a message.
        return [replace(row, text=scrub_credential_urls(row.text)) for row in rows]

    async def restore(self) -> tuple[AgentInput, ...]:
        rows = await self._read(pending=False)
        self._claims = {row.message_id: row for row in rows if row.state == "claimed"}
        self._delivered = {row.message_id: row for row in rows if row.state == "consumed"}
        self._restored = True
        return tuple(self._delivered.values())

    async def claim_next_step(self) -> tuple[AgentInput, ...]:
        rows = await self._read(pending=True)
        claimed = await self._apply("claim", rows)
        batch = tuple(row for row in rows if row.input_id in claimed)
        self._claims.update((row.message_id, row) for row in batch)
        return batch

    async def mark_consumed(self, message_ids: frozenset[str]) -> None:
        if not self._claims.keys() <= message_ids:
            raise CheckpointInputUnsafe()
        await self._consume(message_ids)

    async def _consume(self, message_ids: frozenset[str]) -> None:
        rows = tuple(row for key, row in self._claims.items() if key in message_ids)
        await self._apply("consume", rows)
        for row in rows:
            self._delivered[row.message_id] = self._claims.pop(row.message_id)

    async def reconcile(self, committed: frozenset[str], projected: frozenset[str]) -> None:
        await self._consume(committed)
        outstanding = tuple(row for key, row in self._claims.items() if key in projected)
        await self._apply("adopt", outstanding)
        await self.release_claimed(frozenset(self._claims.keys() - projected))

    async def release_claimed(self, message_ids: frozenset[str]) -> None:
        missing = tuple(row for key, row in self._claims.items() if key in message_ids)
        if any(row.delivery == "next_turn" for row in missing):
            # A bound assignment must never go back to the queue as a new order.
            raise CheckpointInputUnsafe()
        await self._apply("release", missing)
        for row in missing:
            del self._claims[row.message_id]
