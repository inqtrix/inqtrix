"""The declared workflows, and what a run asks of a child run and learns about it.

Every mode a run can have is a :class:`WorkflowDefinition` in the one :class:`WorkflowRegistry`; its
:class:`WorkflowRunner` runs it.

A run starts a child through the child-run port (:class:`inqtrix.harness.contracts.ports.ChildRunPort`):
it submits a :class:`ChildRequest` at most once per origin key and reads the child's :class:`ChildOutcome`.
While a child still runs, the caller cannot go on; :class:`DeferredChildren` says so, and the runtime parks
the run until its children are terminal.

The outcome names the child, its workflow, its state and why it stopped. What a child hands up beyond
that comes with the operations that read it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from inqtrix.harness.contracts.results import RunRequest, RunResult, WorkHandover

CHILDREN_INTERRUPT = "children"
"""The kind of the interrupt a run parks with while its children run."""

CHILD_RUNS_UNAVAILABLE = "Child runs are not set up on this server. Name the gap."
"""Why a call that would start a child fails where the host wires no child runs (an unavailable resource)."""


class WorkflowRunner(Protocol):
    """Runs one request of its workflow to the end, awaited by the run's segment on the process loop.

    A synchronous engine runs its body on the transition lane and takes its inputs,
    ``runtime`` and ``context``; it reads the segment context once it runs on the loop.
    """

    async def run(self, request: RunRequest, *, runtime: Any, context: Any) -> RunResult:
        """Run one request; the result carries the engine's raw result."""
        ...


@dataclass(frozen=True)
class WorkflowDefinition:
    """One declared workflow: its name, the contract its runs carry, what its readers need, and who runs it.

    Attributes:
        workflow_id: Stable id, the public ``mode`` of its runs.
        contract_version: Stamped on every run on acceptance; a change that breaks resuming a
            stored run raises it.
        display_name: Name in the public list of workflows.
        supports_chat_completions: Whether the chat routes may run it.
        terminal_node: The node a completed run's snapshot names.
        runner: What runs it.
        research_metrics: Whether its export carries the research metrics; an agent run
            measures only wall clock and tokens, so its export drops the others.
        child_workflows: The workflows its runs may start children in; a child in any other is refused.
    """

    workflow_id: str
    contract_version: int
    display_name: str
    supports_chat_completions: bool
    terminal_node: str
    runner: WorkflowRunner
    research_metrics: bool = True
    child_workflows: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        # An exact type check: ``True`` is an int, but no version.
        if type(self.contract_version) is not int or self.contract_version < 1:
            raise ValueError(f"Workflow {self.workflow_id} names no workflow contract")

    def manifest_entry(self) -> dict[str, object]:
        """The workflow's entry in the public list: only what a client reads."""
        return {
            "id": self.workflow_id,
            "display_name": self.display_name,
            "supports_chat_completions": self.supports_chat_completions,
        }


# The one registry of the declared workflows, in their presentation order. Registration is explicit at
# composition time (``build_container``): there is no discovery and no plugin loading.


class UnknownWorkflow(ValueError):
    """Raised when a requested workflow is not registered."""


class WorkflowRegistry:
    """Explicit, insertion-ordered registry of the declared workflows.

    Insertion order is part of the contract: operator-facing error messages and the
    public list of workflows name them in registration order, so the composition
    root controls the presentation order.
    """

    def __init__(self) -> None:
        self._items: dict[str, WorkflowDefinition] = {}

    def register(self, definition: WorkflowDefinition) -> None:
        """Add one workflow; a second one with the same id fails loudly.

        Raises:
            ValueError: A workflow with the same id is already registered: a
                composition bug, never something to resolve silently.
        """
        if definition.workflow_id in self._items:
            raise ValueError(f"Workflow already registered: {definition.workflow_id}")
        self._items[definition.workflow_id] = definition

    def workflow(self, workflow_id: str) -> WorkflowDefinition:
        """Resolve a workflow id or fail with the registered ones.

        Raises:
            UnknownWorkflow: Naming the registered ids, so the caller can build a
                precise message for the operator or the client.
        """
        try:
            return self._items[workflow_id]
        except KeyError as exc:
            available = ", ".join(self._items)
            raise UnknownWorkflow(f"Unknown workflow {workflow_id!r}. Available: {available}") from exc

    def ids(self) -> tuple[str, ...]:
        """Registered workflow ids in registration order."""
        return tuple(self._items)

    def workflow_contracts(self) -> dict[str, int]:
        """The workflow contract each registered mode carries.

        A claim compares a run's binding with this map; a mode missing from it is
        one this process cannot run.
        """
        return {workflow_id: definition.contract_version for workflow_id, definition in self._items.items()}

    def manifest(self) -> list[dict[str, object]]:
        """The public list of the workflows, in registration order."""
        return [definition.manifest_entry() for definition in self._items.values()]


@dataclass(frozen=True)
class RoleProfile:
    """One bounded role of the kernel: a child run with its own tools, instruction and typed result.

    Attributes:
        name: Stable role id, persisted on the child's request.
        allowed_tools: Kernel tools the role may call; every name must be a
            real kernel tool (checked loudly at kernel construction).
        result_model: The typed result the role run ends with.
        role_prompt: Role section of the system prompt.
        routing_node: Model-routing node the role resolves its model under.
        operation: Operation code of the delegation row the parent shows.
    """

    name: str
    allowed_tools: frozenset[str]
    result_model: type[BaseModel]
    role_prompt: str
    routing_node: str
    operation: str


class ChildRequest(BaseModel):
    """One child a run asks for.

    Attributes:
        origin_key: The key that makes the submission idempotent within the parent: the tool call id, or
            ``"<tool_call_id>:<index>"`` for one assignment of a batch.
        workflow_id: The workflow the child runs, for example ``"research"`` or ``"knowledge"``.
        question: The child's question or assignment, in the words the parent gave it.
        workflow_input: The child workflow's own input, for example ``{"web_recency": "month"}``.
        role: The role a child of the kernel works in (empty for a plain workflow child).
        handover: What a role receives from its parent.
        tier: The child's tier when it differs from the parent's (``None`` inherits it).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    origin_key: str
    workflow_id: str
    question: str
    workflow_input: dict[str, JsonValue] = Field(default_factory=dict)
    role: str = ""
    handover: WorkHandover | None = None
    tier: str | None = None


class ChildStatus(StrEnum):
    """Where a child stands; everything but ``PENDING`` is terminal."""

    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


_TERMINAL_STATUS = {
    "completed": ChildStatus.COMPLETED,
    "failed": ChildStatus.FAILED,
    "cancelled": ChildStatus.CANCELLED,
}
"""The run states that end a child; every other state of its run reads as pending."""


class ChildOutcome(BaseModel):
    """What a run learns about one of its children, read in one place (:meth:`from_row`).

    Attributes:
        child_run_id: The child's run id.
        status: The child's state.
        stop_reason: Why a child that did not complete stopped: the type of its failure, else its state.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    child_run_id: str
    status: ChildStatus
    stop_reason: str = ""

    @classmethod
    def from_row(cls, child_run_id: str, row: Mapping[str, Any]) -> ChildOutcome:
        """The outcome the child's run row shows: every state but completed, failed and cancelled is pending.

        The reason names the type of the failure, never its message: the message can quote the model and stays
        on the child's own run. A cancelled child stays cancelled.
        """
        status = _TERMINAL_STATUS.get(str(row.get("status") or ""), ChildStatus.PENDING)
        stop_reason = ""
        if status in (ChildStatus.FAILED, ChildStatus.CANCELLED):
            stop_reason = str((row.get("error") or {}).get("type") or row["status"])
        return cls(child_run_id=child_run_id, status=status, stop_reason=stop_reason)


class DeferredChildren(Exception):
    """Children of the run still run; the runtime parks the run until they are terminal.

    Attributes:
        child_run_ids: The children that are not terminal yet.
    """

    def __init__(self, child_run_ids: tuple[str, ...]) -> None:
        super().__init__(f"{len(child_run_ids)} child run(s) still running")
        self.child_run_ids = child_run_ids


class ChildCalls(Protocol):
    """The children of one call, as its handler starts and awaits them; the dispatcher binds them to the call."""

    async def submit(self, request: ChildRequest) -> str:
        """Submit the child of *request* once and return its run id.

        Raises:
            OperationError: ``ErrorCode.RESOURCE_UNAVAILABLE`` when the run queue is full; nothing was submitted.
        """
        ...

    async def wait(self, child_run_ids: Sequence[str]) -> tuple[ChildOutcome, ...]:
        """Where the children stand, once all of them are terminal.

        Raises:
            DeferredChildren: Some of the children still run.
        """
        ...
