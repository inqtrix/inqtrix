"""The library-grade kernel of the agent harness.

Nothing here knows the product: the kernel imports no other part of ``inqtrix``, and
the rest of the package reaches it through this facade and ``harness.contracts`` only.
"""

from inqtrix.harness.approval import (
    AUTONOMY_MODES,
    always_gated_tools,
    gate_mode,
    gate_stamp,
    gate_stamp_entry,
    interrupt_config,
    interrupt_config_hash,
    operation_of,
    permission_mode_entry,
    requires_gate,
    rule_signature,
    tool_guidance,
    tool_manifest,
    tool_names_by_operation,
    tool_of,
    tool_presentations,
    tool_rules,
)
from inqtrix.harness.builtins import batch_assignment_mode, batch_reaches_knowledge, builtins_manifest
from inqtrix.harness.children import MAX_BATCH_ASSIGNMENTS, await_outcomes, submit_child_once
from inqtrix.harness.core_guards import role_refusal, skill_allows, skill_refusal, source_refusal, tier_refusal
from inqtrix.harness.dispatch import KeyedLocks, check_guards, dispatch, invalid_input, invocation_for
from inqtrix.harness.preview import PROSE_PREVIEW_LIMIT, clip, intent_preview
from inqtrix.harness.registry import PluginRegistry, RegistryFrozen, UnknownOperation, presentation_entry

__all__ = [
    "AUTONOMY_MODES",
    "MAX_BATCH_ASSIGNMENTS",
    "PROSE_PREVIEW_LIMIT",
    "KeyedLocks",
    "PluginRegistry",
    "RegistryFrozen",
    "UnknownOperation",
    "always_gated_tools",
    "await_outcomes",
    "batch_assignment_mode",
    "batch_reaches_knowledge",
    "check_guards",
    "builtins_manifest",
    "clip",
    "dispatch",
    "gate_mode",
    "gate_stamp",
    "gate_stamp_entry",
    "interrupt_config",
    "interrupt_config_hash",
    "intent_preview",
    "invalid_input",
    "invocation_for",
    "operation_of",
    "permission_mode_entry",
    "presentation_entry",
    "requires_gate",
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
]
