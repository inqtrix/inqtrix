"""App-level runtime context and per-run execution context.

Two scopes, deliberately separated:

* :class:`RuntimeContext` is built once per application (or per
  ``ResearchAgent`` instance) and carries the default providers,
  strategies and settings.
* :class:`RunContext` is built per request by an application service
  and carries everything one execution actually uses: the RESOLVED
  provider/strategy/settings bundle (multi-stack deployments swap
  these per request, which is why they cannot live on the app-level
  context), the verified principal, and the cancel/event seams.

Algorithms receive both and must read execution state from
``RunContext`` only.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from queue import Queue
from typing import Any, Awaitable, Callable, TYPE_CHECKING

from inqtrix.harness.contracts.segments import SegmentBinding

if TYPE_CHECKING:
    from inqtrix.auth.principal import Principal
    from inqtrix.harness.contracts.workflows import PhaseReporter, WorkflowPhase
    from inqtrix.providers.base import ProviderContext
    from inqtrix.settings import AgentSettings, Settings
    from inqtrix.strategies import StrategyContext

log = logging.getLogger(__name__)


EventSink = Callable[[str, dict[str, Any]], None]
"""Callable emitting one ``(event_type, payload)`` event for a run.

The shape of ``RunHandle.emit``, so an algorithm's events reach the run's
log by passing the handle's method through.
"""

AsyncEventSink = Callable[[str, dict[str, Any]], Awaitable[None]]
"""The :data:`EventSink` of a body on the process loop: the emission is awaited."""


@dataclass(frozen=True)
class RuntimeContext:
    """Application-scoped wiring shared by all requests.

    Attributes:
        settings: The resolved root settings of the deployment.
        providers: The default provider bundle (single-stack identity;
            multi-stack requests resolve their own bundle into the
            :class:`RunContext`).
        strategies: The default strategy bundle, same caveat as
            ``providers``.
    """

    settings: "Settings"
    providers: "ProviderContext"
    strategies: "StrategyContext"


@dataclass(frozen=True)
class RunContext:
    """Everything one algorithm execution needs, resolved per request.

    Attributes:
        providers: The provider bundle for THIS request (stack-aware).
        strategies: The strategy bundle for this request.
        agent_settings: Agent settings after stack, override, and mode
            resolution. Algorithms never re-apply overrides.
        principal: The verified request identity for HTTP-served
            executions (anonymous/static in the legacy modes). ``None``
            only for callers outside the HTTP surface (library mode,
            i.e. ``ResearchAgent``); streamed chat is HTTP-served and
            carries the resolved principal like every other registry
            dispatch.
        run_id: Native run id when executing under ``/v1/runs``;
            ``None`` for request/response protocols.
        workspace_id: Client-side project namespace persisted on a native
            run. Agent children inherit this value from their parent so
            authenticated event and result reads stay in the same namespace.
            ``None`` for request/response and library protocols.
        cancel_token: Threading event observed by the graph at node
            boundaries; ``None`` when the protocol offers no cancel.
        event_sink: Structured event emitter for native runs; ``None``
            for protocols without an event stream.
        progress_queue: Legacy coarse progress channel used by the
            streaming chat protocol; ``None`` elsewhere.
        aevent_sink: The awaited :attr:`event_sink` of a body on the process
            loop, where the synchronous one refuses; ``None`` where
            *event_sink* is.
        park: Optional awaited park hook (``await park(status)``) — the
            run-store handle's ``wait`` threaded in by
            ``execute_run_request``. A segmented algorithm
            (agent_kernel) awaits it to park the run in a waiting
            status and then RETURNS a parked result; ``None`` on
            surfaces that cannot park (chat completions), where an
            algorithm that needs interrupts must fail loudly instead of
            running without them.
    """

    providers: "ProviderContext"
    strategies: "StrategyContext"
    agent_settings: "AgentSettings"
    principal: "Principal | None" = None
    run_id: str | None = None
    workspace_id: str | None = None
    cancel_token: threading.Event | None = None
    event_sink: EventSink | None = None
    aevent_sink: AsyncEventSink | None = None
    progress_queue: Queue | None = field(default=None, repr=False)
    park: Any = None
    authority_check: Callable[[], None] | None = field(
        default=None, repr=False
    )
    """Live effective-actor check used at capability/tool safepoints."""
    segment: SegmentBinding | None = field(default=None, repr=False)
    """The segment this execution runs, set where a run store dispatched it;
    ``None`` for request/response and library protocols."""
    stack_name: str = ""
    """Provider stack this execution was resolved on (``""`` = default).

    Agent child submissions thread it back into the resolver so a parent
    admitted on stack X never silently fans out on the default stack
    — the same inheritance rule as ``workspace_id``."""
    child_workflows: frozenset[str] = frozenset()
    """The workflows the running workflow declares for its children; empty
    where no run starts a child (request/response and library protocols)."""

    def phases(self, declared: Sequence["WorkflowPhase"]) -> "PhaseReporter":
        """The run's phase reporter over the phases its workflow *declares*.

        Its rows go where the run's events go (:attr:`event_sink`), and
        nowhere on a protocol without an event stream; like the research
        graph's own events they are observability only, so a sink that fails
        costs the row, logged, never the run. Each block of a phase runs in
        its span, whose attributes carry the phase's count: a workflow of
        this kind has no progress publisher.
        """
        from inqtrix.harness import EventPhaseReporter, phase_progress, phase_rows
        from inqtrix.observability.otel import phase_span

        sink = self.event_sink

        def emit(event_type: str, payload: dict[str, Any]) -> None:
            if sink is None:
                return
            try:
                sink(event_type, payload)
            except Exception as exc:  # noqa: BLE001 - phase rows are observability only
                log.warning("Phase row sink failed (error_code=%s)", type(exc).__name__)

        return EventPhaseReporter(declared, emit=phase_rows(emit), progress=phase_progress(None), span=phase_span)
