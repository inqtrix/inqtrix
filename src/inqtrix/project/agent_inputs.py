"""Shared admission rules for immediate hints and explicit follow-up assignments."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal

from inqtrix.harness.contracts.ports import AgentInput, InputSource
from inqtrix.project.agent_sessions_ports import AgentSessionNotFound, input_hold_reason

MAX_INPUTS = 16
MAX_INPUT_BYTES = 16 * 1024
MAX_TOTAL_INPUT_BYTES = 64 * 1024
MAX_INPUT_SOURCES = 1  # The composer selects one canvas document.


class InputConflict(ValueError):
    """The request conflicts with an existing submission or delivery."""


class InputSourceDenied(ValueError):
    """An attachment is outside the session's readable documents."""


@dataclass(frozen=True)
class InputSpace:
    """Free space on one target, including everything before the current page."""

    messages: int = MAX_INPUTS
    bytes: int = MAX_TOTAL_INPUT_BYTES


@dataclass(frozen=True)
class Submission:
    """Original author choices, separate from the server's resolved options."""

    client_key: uuid.UUID
    target_run_id: str
    delivery: Literal["next_step", "next_turn"]
    text: str = field(repr=False)
    source_refs: tuple[InputSource, ...]
    options: dict[str, Any] = field(repr=False)
    replaces_input_id: str | None = None

    def digest(self) -> str:
        # Keep the original target in the comparison after retention clears its foreign key.
        body = asdict(self)
        del body["client_key"]
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def replay(self, previous: AgentInput, digest: str) -> AgentInput:
        if self.digest() != digest:
            raise InputConflict("This client_key already identifies a different message.")
        return previous

    def admit(
        self, *, session_id: str, sequence: int, status: str, stopping: bool,
        predecessor: str | None, remaining: InputSpace,
    ) -> AgentInput:
        if remaining.messages <= 0:
            raise InputConflict(f"At most {MAX_INPUTS} messages per target run.")
        if len(self.text.encode()) > remaining.bytes:
            raise InputConflict(f"Only {remaining.bytes} bytes of message text remain on this run.")
        reason = input_hold_reason(
            status, stopping, hint=self.delivery == "next_step", eligible=predecessor == self.target_run_id,
        )
        return AgentInput(
            input_id=f"inp_{uuid.uuid4().hex}", session_id=session_id, sequence=sequence,
            target_run_id=self.target_run_id, client_key=self.client_key, delivery=self.delivery,
            text=self.text, source_refs=self.source_refs, state="pending", hold_reason=reason,
            followup_run_id=None, created_at=time.time(), consumed_at=None,
        )


def withdraw(row: AgentInput | None, *, replacing: bool = False) -> AgentInput:
    """Only unscheduled pending work can be replaced; an ordinary withdrawal is idempotent."""
    if row is None:
        raise AgentSessionNotFound("input")
    if row.state == "cancelled" and not replacing:
        return row
    if row.state != "pending" or (replacing and not (row.hold_reason or row.target_run_id is None)):
        raise InputConflict("The message is no longer available for this action.")
    return replace(row, state="cancelled", hold_reason=None)


def input_effect(session_id: str, author: uuid.UUID | None, action: str) -> dict[str, Any]:
    """Invalidate the owner's view without sending message content to run subscribers."""
    return dict(
        tenant_id="default", owner_user_id=author, actor_user_id=author,
        action=action, resource_type="agent_session", resource_id=session_id, scope="agent_inputs",
    )
