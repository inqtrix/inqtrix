"""Shared core contracts of the Inqtrix platform.

This package holds the algorithm-neutral vocabulary every execution
mode (web research, direct LLM, and the future knowledge/RAG and agent
task modes) speaks:

* :mod:`inqtrix.core.context` — the app-level ``RuntimeContext`` and
  the per-run ``RunContext`` (resolved providers, settings, cancel
  token, event sink).
* :mod:`inqtrix.core.events` — the event-sink contract shared with the
  run store.

The architectural line for agent executions: ``HTTP router ->
application service -> WorkflowRegistry -> WorkflowDefinition.runner ->
providers/stores -> run events/result``. Streamed chat now follows this
same line — ``inqtrix.server.streaming`` dispatches ``workflow.runner.run_sync``
with a per-request ``RunContext`` rather than binding the graph itself.
Known exceptions, kept deliberately and to be migrated with their own
phases: the editor and text routers orchestrate single LLM calls inline
(no agent run involved).
"""

from inqtrix.core.context import RunContext, RuntimeContext
from inqtrix.core.events import EventSink

__all__ = [
    "EventSink",
    "RunContext",
    "RuntimeContext",
]
