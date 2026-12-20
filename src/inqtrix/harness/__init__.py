"""The library-grade kernel of the agent harness.

Nothing here knows the product: the kernel imports no other part of ``inqtrix``, and
the rest of the package reaches it through this facade and ``harness.contracts`` only.
"""

from inqtrix.harness.answer_stream import AnswerStreamWriter
from inqtrix.harness.approval import (
    AUTONOMY_MODES,
    always_gated_tools,
    document_tools,
    gate_mode,
    gate_stamp,
    gate_stamp_entry,
    interrupt_config,
    interrupt_config_hash,
    operation_of,
    permission_mode_entry,
    read_only_tools,
    requires_gate,
    rule_signature,
    tool_guidance,
    tool_manifest,
    tool_names_by_operation,
    tool_of,
    tool_presentations,
    tool_rules,
    tools_by_trusted_artifact,
)
from inqtrix.harness.budget import AccountGuard, BUDGET_TRANSITIONS, InMemoryBudgetLedger, PriceInput
from inqtrix.harness.builtins import batch_assignment_mode, batch_reaches_knowledge, builtins_manifest
from inqtrix.harness.capacity import InMemoryCapacityGate, install_capacity, process_capacity
from inqtrix.harness.children import await_outcomes, submit_child_once
from inqtrix.harness.core_guards import role_refusal, skill_allows, skill_refusal, source_refusal, tier_refusal
from inqtrix.harness.dispatch import KeyedLocks, check_guards, dispatch, invalid_input, invocation_for
from inqtrix.harness.events import EventCatalog, EventEmitter
from inqtrix.harness.phases import EventPhaseReporter, phase_rows
from inqtrix.harness.preview import PROSE_PREVIEW_LIMIT, intent_preview
from inqtrix.harness.progress import ProgressPublisher, call_progress, phase_progress
from inqtrix.harness.registry import PluginRegistry, RegistryFrozen, UnknownOperation, presentation_entry
from inqtrix.harness.tiers import resolve_preset

__all__ = [
    "AUTONOMY_MODES",
    "BUDGET_TRANSITIONS",
    "PROSE_PREVIEW_LIMIT",
    "AccountGuard",
    "AnswerStreamWriter",
    "EventCatalog",
    "EventEmitter",
    "EventPhaseReporter",
    "InMemoryBudgetLedger",
    "InMemoryCapacityGate",
    "KeyedLocks",
    "PluginRegistry",
    "PriceInput",
    "ProgressPublisher",
    "RegistryFrozen",
    "UnknownOperation",
    "always_gated_tools",
    "await_outcomes",
    "batch_assignment_mode",
    "batch_reaches_knowledge",
    "call_progress",
    "check_guards",
    "builtins_manifest",
    "dispatch",
    "document_tools",
    "gate_mode",
    "gate_stamp",
    "gate_stamp_entry",
    "interrupt_config",
    "interrupt_config_hash",
    "install_capacity",
    "process_capacity",
    "intent_preview",
    "invalid_input",
    "invocation_for",
    "operation_of",
    "permission_mode_entry",
    "phase_progress",
    "phase_rows",
    "read_only_tools",
    "presentation_entry",
    "requires_gate",
    "resolve_preset",
    "role_refusal",
    "rule_signature",
    "skill_allows",
    "skill_refusal",
    "source_refusal",
    "submit_child_once",
    "tier_refusal",
    "tool_guidance",
    "tool_manifest",
    "tool_names_by_operation",
    "tool_of",
    "tool_presentations",
    "tool_rules",
    "tools_by_trusted_artifact",
]
