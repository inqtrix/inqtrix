"""A frozen catalog of probe operations and a segment context for the dispatch tests."""

from __future__ import annotations

import threading
from collections.abc import Awaitable, Callable

from pydantic import BaseModel, PrivateAttr

from inqtrix.harness import KeyedLocks, PluginRegistry
from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.harness.contracts.context import ExecutionContext, ScopePins
from inqtrix.harness.contracts.events import EmittedEvent, EventOutcome
from inqtrix.harness.contracts.operations import (
    ApprovalRule,
    Effect,
    ExecutionKind,
    GateMode,
    Invocation,
    InvocationStatus,
    OperationResult,
    OperationSpec,
    Presentation,
)
from inqtrix.harness.contracts.plugins import PLUGIN_CONTRACT_VERSION, PluginManifest


class ProbeIn(BaseModel):
    text: str


class ProbeOut(BaseModel):
    text: str = ""
    count: int = 0
    _receipt: str = PrivateAttr(default="")


FREE = ApprovalRule(strict=GateMode.FREE, balanced=GateMode.FREE, autonomous=GateMode.FREE)
GATED_IN_STRICT = ApprovalRule(strict=GateMode.GATE, balanced=GateMode.FREE, autonomous=GateMode.FREE)


def completed(output: object) -> OperationResult:
    return OperationResult(status=InvocationStatus.COMPLETED, output=output, model_text="")  # type: ignore[arg-type]


def answering(produce: Callable[[ProbeIn], object] | None = None, *, calls: list | None = None):
    """A handler that records its call and returns *produce(payload)* as a completed result."""

    async def handler(payload, call):
        if calls is not None:
            calls.append(call)
        return completed(produce(payload) if produce else ProbeOut(text=payload.text))

    return handler


def spec(operation_id: str, handler, *, effect: Effect = Effect.READ, idempotent: bool = True) -> OperationSpec:
    return OperationSpec(
        operation_id=operation_id,
        budget_purpose=BudgetPurpose.EXTRACTION,
        version=1,
        summary="A probe.",
        input_model=ProbeIn,
        output_model=ProbeOut,
        effect=effect,
        idempotent=idempotent,
        execution_kind=ExecutionKind.INLINE,
        approval=FREE if effect is Effect.READ else GATED_IN_STRICT,
        handler=handler,
        presentation=Presentation(label_key=f"agent.tools.{operation_id}"),
        source_kind=None,
    )


def catalog(*specs: OperationSpec) -> PluginRegistry:
    registry = PluginRegistry()
    registry.register_plugin(
        PluginManifest(
            plugin_id="probe",
            version="1.0.0",
            contract_version=PLUGIN_CONTRACT_VERSION,
            namespaces=("probe",),
            requires=(),
            operations=specs,
        )
    )
    registry.freeze()
    return registry


async def _authorized() -> None:
    return None


class ProbeEvents:
    """The event port of a probe segment; it keeps every event in order and the order of its flushes.

    *outcome* is what each flush says became of the events queued before it.
    """

    def __init__(self, outcome: EventOutcome = EventOutcome.LANDED) -> None:
        self.emitted: list[tuple[str, dict]] = []
        self.flushed = 0
        """How many of the emitted events a flush has written so far."""
        self.outcome = outcome
        self._tickets: list[EmittedEvent] = []

    def emit(self, event_type: str, data) -> EmittedEvent:
        self.emitted.append((event_type, dict(data)))
        ticket = EmittedEvent()
        self._tickets.append(ticket)
        return ticket

    async def flush(self) -> list[EventOutcome]:
        pending = self._tickets[self.flushed :]
        self.flushed = len(self._tickets)
        for ticket in pending:
            ticket.outcome = self.outcome
        return [self.outcome] * len(pending)


def segment(
    *,
    stopped: bool = False,
    authority: Callable[[], Awaitable[None]] = _authorized,
    locks: KeyedLocks | None = None,
    events: object | None = None,
) -> ExecutionContext:
    probe = threading.Event()
    if stopped:
        probe.set()
    return ExecutionContext(
        tenant_id="tenant_1",
        actor_user_id="user_1",
        owner_user_id="user_1",
        actor_scopes=frozenset(),
        run_id="run_1",
        session_id=None,
        segment_id="segment_1",
        attempt=1,
        stack_name="default",
        pins=ScopePins(knowledge_collection_ids=None, skill_revisions={}),
        cancellation=probe,
        authority_check=authority,
        artifacts=object(),  # type: ignore[arg-type]
        events=events or ProbeEvents(),  # type: ignore[arg-type]
        locks=locks or KeyedLocks(),
    )


def invocation(operation_id: str, *, call_id: str = "call_1", attempt: int = 1) -> Invocation:
    return Invocation(
        run_id="run_1",
        operation_id=operation_id,
        spec_version=1,
        args_sha256="",
        invocation_id=call_id,
        origin="model",
        attempt=attempt,
    )
