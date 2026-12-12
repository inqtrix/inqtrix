"""The kernel segment as the host of the tools generated from their operations.

It answers what a bound tool asks the segment that runs it (``ToolHost`` of the
harness runtime), always for the segment bound to the calling context. Five of its
answers are the kernel's own until the plugins give them: whether a call may start
(the run's authority and the tier's search budget; the rules of role, tier, sources and
skills are guards of the call path), the input of a call whose checks the kernel still
makes (:data:`KERNEL_PREPARATIONS`), the text and material of the calls whose tool bodies
moved (:data:`KERNEL_PROJECTIONS`), the text of the failures the kernel still words
itself (:data:`KERNEL_FAILURE_TEXTS`), and the artifact a failed call still carries
(:data:`KERNEL_FAILURE_ARTIFACTS`). It also lists the kernel's tools in the order the
model is given them (:func:`build_kernel_tools`).
"""

from __future__ import annotations

import dataclasses
import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from inqtrix import harness
from inqtrix.agents.harness import AGENT_EXTRA_HINT
from inqtrix.agents.kernel.deps import kernel_deps, kernel_policy
from inqtrix.agents.kernel.evidence_read import KernelEvidencePort
from inqtrix.agents.kernel.projections.canvas import (
    KernelArchivePort,
    canvas_read_input,
    canvas_read_text,
    canvas_write_input,
)
from inqtrix.agents.kernel.projections.children import (
    delegate_input,
    delegate_text,
    kernel_child_port,
    web_research_input,
    web_research_text,
)
from inqtrix.agents.kernel.projections.common import (
    _AGENT_EXTRA_ERROR,
    _offload_bulky_result,
    _require_call_allowed,
)
from inqtrix.agents.kernel.projections.context import (
    read_context_input,
    read_context_text,
    search_context_text,
)
from inqtrix.agents.kernel.projections.documents import analyze_document_input, analyze_document_text
from inqtrix.agents.kernel.projections.editor import (
    editor_propose_input,
    editor_propose_material,
    editor_propose_text,
    editor_read_input,
    editor_read_text,
    editor_search_input,
    editor_search_text,
)
from inqtrix.agents.kernel.projections.evidence import evidence_input, evidence_read_text
from inqtrix.agents.kernel.projections.interaction import (
    ask_user_input,
    ask_user_text,
    kernel_interaction_port,
)
from inqtrix.agents.kernel.projections.knowledge import (
    KNOWLEDGE_OUTAGE_TEXTS,
    cite_passages_input,
    cite_passages_text,
    knowledge_read_input,
    knowledge_read_text,
    knowledge_search_text,
)
from inqtrix.agents.kernel.projections.reports import KernelReportsPort, report_read_input, report_read_text
from inqtrix.agents.kernel.projections.web_research import web_instant_text
from inqtrix.agents.kernel.segment_ports import KernelActiveSkills, KernelModelPort

KERNEL_OPERATIONS: tuple[str, ...] = (
    "knowledge.search", "web.search.instant", "canvas.write", "agent.delegate", "evidence.read", "interaction.ask_user",
    "context.search", "context.read", "canvas.read", "research.report.read",
    "editor.document.read", "editor.document.search", "editor.patch.propose", "knowledge.document.read",
    "knowledge.document.cite", "documents.analyze", "web.research", "skills.load",
)
"""The operations whose tools the kernel binds from their declarations; the container and the tests read them here."""


Projected = tuple[str, Mapping[str, object]]

Projection = Callable[[Any, Mapping[str, object]], Projected | Awaitable[Projected]]
"""The text and material the kernel builds from an operation's output and the arguments of its call.

A projection that writes to the run's stores (its evidence ledger, its archive) is a coroutine function.
"""


def _text_only(project: Callable[[Any], Awaitable[str]]) -> Projection:
    """A projection that writes text from the output and keeps no material."""

    async def text(output: Any, args: Mapping[str, object]) -> Projected:
        return await project(output), {}

    return text


def _output_only(project: Callable[[Any], Projected | Awaitable[Projected]]) -> Projection:
    """A projection that builds text and material from the output alone."""
    return lambda output, args: project(output)


KERNEL_PROJECTIONS: Mapping[str, Projection] = {
    "knowledge.search": _output_only(knowledge_search_text),
    "web.search.instant": _text_only(web_instant_text),
    "agent.delegate": _output_only(delegate_text),
    "evidence.read": _output_only(evidence_read_text),
    "interaction.ask_user": _output_only(ask_user_text),
    "context.search": _output_only(search_context_text),
    "context.read": _output_only(read_context_text),
    "canvas.read": _output_only(canvas_read_text),
    "research.report.read": _output_only(report_read_text),
    "editor.document.read": _output_only(editor_read_text),
    "editor.document.search": _output_only(editor_search_text),
    "editor.patch.propose": _output_only(editor_propose_text),
    "knowledge.document.read": _output_only(knowledge_read_text),
    "knowledge.document.cite": cite_passages_text,
    "documents.analyze": _output_only(analyze_document_text),
    "web.research": _output_only(web_research_text),
}
"""The text and material the kernel still builds for an operation's output and its call; they go when the plugin builds them."""

Prepared = Mapping[str, object] | str

KERNEL_PREPARATIONS: Mapping[str, Callable[[str, Mapping[str, Any]], Prepared | Awaitable[Prepared]]] = {
    "canvas.write": canvas_write_input,
    "agent.delegate": delegate_input,
    "evidence.read": evidence_input,
    "interaction.ask_user": ask_user_input,
    "context.read": read_context_input,
    "canvas.read": canvas_read_input,
    "research.report.read": report_read_input,
    "editor.document.read": editor_read_input,
    "editor.document.search": editor_search_input,
    "editor.patch.propose": editor_propose_input,
    "knowledge.document.read": knowledge_read_input,
    "knowledge.document.cite": cite_passages_input,
    "documents.analyze": analyze_document_input,
    "web.research": web_research_input,
}
"""The checks the kernel still makes before an operation runs; they go when the plugin registers them.

A preparation that reads or writes the run's stores is a coroutine function.
"""

KERNEL_FAILURE_TEXTS = frozenset({
    "knowledge.store_unavailable", "knowledge.embedding_unavailable", "canvas.revision_conflict", "canvas.not_found",
    "canvas.read_arguments", "canvas.no_session", "canvas.archive_unreadable",
    "research.reports_unavailable", "research.report_unreadable", "research.report_unfinished", "research.report_empty",
})
"""The failures whose text the model reads as the kernel wrote it before the tools were generated.

An outage of the store or of the embedding service reads as the kernel's own text, which forbids
retrying the search; a canvas failure reads as the operation words it, without the prefix of a refusal.
"""


KERNEL_FAILURE_ARTIFACTS: Mapping[str, Callable[[Mapping[str, object]], Mapping[str, object]]] = {
    "editor.patch.propose": editor_propose_material,
}
"""The artifact a failed call of an operation still carries; it goes when the plugin declares it."""


class KernelToolHost:
    """The host of the generated tools in the kernel segment bound to the calling context."""

    async def refusal(self, spec: Any) -> str | None:
        return await _require_call_allowed(spec.model_tool.name)

    async def prepare(self, spec: Any, tool_call_id: str, args: Mapping[str, object]) -> Prepared | None:
        preparation = KERNEL_PREPARATIONS.get(spec.operation_id)
        return None if preparation is None else await _settled(preparation(tool_call_id, args))

    def failure_artifact(self, spec: Any, args: Mapping[str, object]) -> Mapping[str, object] | None:
        carried = KERNEL_FAILURE_ARTIFACTS.get(spec.operation_id)
        return None if carried is None else carried(args)

    def failure_text(self, spec: Any, error: Any) -> str | None:
        if error.detail_code not in KERNEL_FAILURE_TEXTS:
            return None
        # No retry loop against a dead store: the model is told once, plainly.
        return KNOWLEDGE_OUTAGE_TEXTS.get(error.detail_code, error.message)

    def invocation_for(self, spec: Any, tool_call_id: str, args: Mapping[str, object]) -> Any:
        deps = kernel_deps()
        invocation = harness.invocation_for(
            deps.plugin_registry, spec.operation_id, args, run_id=deps.execution.run_id, tool_call_id=tool_call_id
        )
        # The markers the segment found name this call's attempt: a call that is not
        # idempotent and may already have taken effect runs no second time.
        seen = deps.tool_attempts.get((invocation.invocation_id, invocation.operation_id, invocation.args_sha256), 0)
        return dataclasses.replace(invocation, attempt=seen + 1) if seen else invocation

    def context(self) -> Any:
        # The child-run port is built at the call from what a child inherits of the segment then.
        deps = kernel_deps()
        return dataclasses.replace(
            deps.execution,
            children=kernel_child_port(deps),
            evidence=KernelEvidencePort(deps),
            interaction=kernel_interaction_port(deps),
            archives=KernelArchivePort(deps),
            reports=KernelReportsPort(deps),
            # A plugin's own model calls, on the tiers of their purposes, and the segment's skills.
            model=KernelModelPort(deps) if deps.model_gateway is not None else None,
            skills=KernelActiveSkills(deps),
            # The rules the guards of the call path read; folded from the segment's own values.
            policy=kernel_policy(deps),
        )

    async def project(self, spec: Any, result: Any, args: Mapping[str, object]) -> Projected | None:
        projection = KERNEL_PROJECTIONS.get(spec.operation_id)
        return None if projection is None else await _settled(projection(result.output, args))

    async def archive_text(self, title: str, text: str) -> str:
        raise NotImplementedError("No generated tool of the kernel cuts its text yet.")

    def archive_pointer(self, ref: str) -> str:
        raise NotImplementedError("No generated tool of the kernel cuts its text yet.")

    async def offload_if_bulky(self, tool_name: str, text: str) -> str:
        return await _offload_bulky_result(text, tool=tool_name, reference_lines="")


async def _settled(answer: Any) -> Any:
    """The answer of a preparation or projection: a coroutine function's awaited, a plain function's as it is."""
    return await answer if inspect.isawaitable(answer) else answer


def build_kernel_tools(model_tools: Mapping[str, Any] | None = None) -> list[Any]:
    """The kernel's tool list.

    ``ask_user``; the read tools over project knowledge, project documents,
    the web, the context, the editor document, the evidence, the canvas and
    research reports; ``write_canvas`` and ``propose_editor_patch``;
    ``load_skill``; and the child-run tools (``delegate_batch``,
    ``run_web_research``). Which of them gate per mode
    is the approval rule of each tool's operation (``interrupt_on``), never the tools' own.

    Raises:
        RuntimeError: LangChain is not installed (missing ``agent``
            extra).
    """
    if _AGENT_EXTRA_ERROR is not None:  # pragma: no cover - env-dependent
        raise RuntimeError(AGENT_EXTRA_HINT) from _AGENT_EXTRA_ERROR

    generated = dict(model_tools or {})

    def _generated(name: str) -> list[Any]:
        # A tool generated from its operation stands where its body stood; without
        # it the list has no such tool.
        return [generated[name]] if name in generated else []

    return [
        *_generated("ask_user"),
        *_generated("search_context"),
        *_generated("read_context"),
        *_generated("search_project_knowledge"),
        *_generated("read_project_document"),
        *_generated("cite_document_passages"),
        *_generated("analyze_document"),
        *_generated("web_instant"),
        *_generated("read_canvas"),
        *_generated("read_research_report"),
        *_generated("read_evidence"),
        *_generated("write_canvas"),
        *_generated("read_editor_document"),
        *_generated("search_editor_document"),
        *_generated("propose_editor_patch"),
        *_generated("run_web_research"),
        *_generated("delegate_batch"),
        *_generated("load_skill"),
    ]
