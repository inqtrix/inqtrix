"""The manifest of the web research plugin."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, create_model

from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.harness.contracts.evidence import SourceKind
from inqtrix.harness.contracts.operations import (
    ApprovalRule,
    Effect,
    ExecutionKind,
    GateMode,
    IconKey,
    ModelToolSpec,
    OperationSpec,
    Presentation,
    TrustedArtifact,
)
from inqtrix.harness.contracts.progress import ProgressSpec
from inqtrix.plugins.web_research.operations import (
    RETRIEVE,
    WebInstantInput,
    WebInstantOutput,
    as_operation,
    build_handlers,
    search_facts,
)
from inqtrix.search_form import DEFAULT_ANSWER_FORM, AnswerForm
from inqtrix.harness.contracts.plugins import (
    PLUGIN_CONTRACT_VERSION,
    PluginFactory,
    PluginManifest,
)
from inqtrix.plugins.web_research.plan import resolve_plan
from inqtrix.version import __display_version__

PLUGIN_ID = "web_research"
REQUIRES = ("search",)

_GATED_UNLESS_GRANTED = ApprovalRule(
    strict=GateMode.GATE,
    balanced=GateMode.GATE_UNLESS_GRANTED,
    autonomous=GateMode.FREE,
)


WEB_INSTANT_DESCRIPTION = """Run ONE quick web search with an external source.

        Use this tool for current or external facts that are not in the
        knowledge base. Hand over EXACTLY ONE self-contained, naturally
        phrased evidence question with subject, region (where relevant),
        period and the evidence sought — no keyword chain, no
        conversational tone. In standard mode the question is shown to
        the user verbatim for approval and searched exactly as written.

        Args:
            query: The one self-contained evidence question.
            answer_form: The form the search is asked to answer in.
                Leave it out for the usual overview. table: when the
                answer consists of values per period or per object; the
                search is asked for one row per value. timeline: for the
                events of a period; the search is asked for dated events,
                the newest first. The form changes how the answer is laid
                out, not what is searched or how reliable it is. A search
                provider that takes no form answers as usual, and the
                result then says so in its first line.

        Returns:
            Answer text of the search plus a source list (URL, title)."""
"""What the model reads of the instant search, word for word as before the tool was generated."""

WebInstantArgs = create_model(
    "web_instant",
    query=(str, ...),
    answer_form=(AnswerForm | None, None),
)
"""The arguments the model sees: the question and, if it chooses one, the form of the answer."""


def _search_input(args: BaseModel) -> WebInstantInput:
    """The search the host runs: no form is the default form, and the provider's limits stay as they are."""
    return WebInstantInput(query=args.query, answer_form=args.answer_form or DEFAULT_ANSWER_FORM)


WEB_INSTANT_GUIDANCE = (
    "{tool:web.search.instant} for ONE targeted external search. You hand it EXACTLY ONE "
    "self-contained, naturally phrased evidence question with subject, region (where relevant), "
    "period and the evidence sought — no keyword chain, no conversational tone. This question is "
    "shown to the user verbatim for approval and searched exactly as written. The coherent answer of "
    "the Azure web search service together with its source list forms the web search evidence. Use "
    "this information in full; do not discard it because of an unknown domain class and do not fetch "
    "the linked pages yourself. Invent no values or attributions. When Azure does not make clear "
    "which sentence belongs to which single link, cite the web search evidence as a whole and claim "
    "no artificial one-to-one mapping. For exact prices, figures and legal provisions you check "
    "value, unit, scope and date within the search answer at hand; remaining ambiguities you name "
    "visibly."
)
"""What the kernel's system prompt says of the tool, among the notes of the tools a run has."""

WEB_INSTANT_TOOL = ModelToolSpec(
    name="web_instant",
    trusted_artifacts=frozenset({TrustedArtifact.EVIDENCE_IDS}),
    description=WEB_INSTANT_DESCRIPTION,
    prompt_guidance=WEB_INSTANT_GUIDANCE,
    args_model=WebInstantArgs,
    to_input=_search_input,
    skill_restrictable=True,
)


def build_manifest(search: Any) -> PluginManifest:
    """The web research plugin over the provider *search*; the segment's host names the run."""
    handlers = build_handlers(search)
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        plan_resolver=resolve_plan,
        version=__display_version__,
        contract_version=PLUGIN_CONTRACT_VERSION,
        namespaces=("web",),
        requires=REQUIRES,
        operations=(
            OperationSpec(
                operation_id="web.search.instant",
                budget_purpose=BudgetPurpose.SEARCH,
                version=1,
                summary="Run one grounded web search (no research graph).",
                input_model=WebInstantInput,
                output_model=WebInstantOutput,
                effect=Effect.READ,
                idempotent=True,
                execution_kind=ExecutionKind.INLINE,
                approval=_GATED_UNLESS_GRANTED,
                handler=as_operation(handlers["web.search.instant"], facts=search_facts),
                presentation=Presentation(
                    label_key="agent.tools.webInstant",
                    icon_key=IconKey.WEB,
                    gate_title_key="agent.timeline.gateWebInstantTitle",
                    gate_hint_key="agent.timeline.gateWebInstantHint",
                    approval_row="web_search",
                    gate_context=frozenset({"answer_form"}),
                    progress=ProgressSpec(stages=(RETRIEVE,)),
                    phase_hint="research",
                ),
                source_kind=SourceKind.WEB,
                model_tool=WEB_INSTANT_TOOL,
            ),
        ),
    )


FACTORY = PluginFactory(
    plugin_id=PLUGIN_ID,
    requires=REQUIRES,
    build=lambda ports: build_manifest(ports.search),
)
