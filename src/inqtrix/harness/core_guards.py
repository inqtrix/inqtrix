"""The rules of the call path, each one pure function, and the kernel's own guards that ask them.

The kernel's guards ask the rules of role, tier and source access, the guard of the plugin
``skills`` asks the rule of the activated skills; all of them read the segment's
:class:`~inqtrix.harness.contracts.context.PolicySnapshot`. A host that still checks a call
itself asks the same functions, so each rule has one wording. A call without a model tool, or
in a context without a snapshot, meets none of these rules.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from inqtrix.harness.contracts.context import ExecutionContext, PolicySnapshot
from inqtrix.harness.contracts.operations import Invocation, OperationSpec

log = logging.getLogger(__name__)

TIER_HINT_DEFAULT = "answer in the chat"
"""What the model is told to do instead of a tool its tier takes away, when the tool names nothing."""


def role_refusal(policy: PolicySnapshot, tool_name: str) -> str | None:
    """Why a role run may not call *tool_name*, or ``None``."""
    if policy.role_tools is None or tool_name in policy.role_tools:
        return None
    log.warning("Tool %s blocked: outside the '%s' work profile.", tool_name, policy.role)
    return f"Tool {tool_name} is not part of the '{policy.role}' role."


def tier_refusal(policy: PolicySnapshot, tool_name: str, hint: str) -> str | None:
    """Why the run's tier takes *tool_name* away, with what to do instead, or ``None``.

    The ladder of tiers is a deterministic budget, never a prompt: a tier takes questions,
    child runs and the document analysis away; a run without a tier keeps every tool.
    """
    if not policy.tier or tool_name not in policy.tier_blocked_tools:
        return None
    log.warning("Tool %s blocked by tier %s.", tool_name, policy.tier)
    return f"Tool {tool_name} is not available in the tier '{policy.tier}' — {hint or TIER_HINT_DEFAULT}."


def source_refusal(policy: PolicySnapshot, tool_name: str, source_kind: str | None) -> str | None:
    """Why the run may not reach the source of *tool_name*, or ``None`` for a tool that reaches none."""
    if source_kind is None or policy.source_access.get(source_kind) == "available":
        return None
    reason = f"source_policy.{source_kind}=disabled"
    log.warning("Agent tool %s blocked by the effective source policy (%s).", tool_name, reason)
    return f"Tool {tool_name} is denied by the source policy ({reason})."


def skill_allows(
    policy: PolicySnapshot, tool_name: str, *, check_as: str | None = None, exempt: bool = False
) -> bool:
    """Whether the activated skills allow *tool_name*; asked without a side effect.

    A skill's tool list allows a tool under the name it is checked as (*check_as*), else under
    its own name; with *check_as* set, its own name does not count.
    A tool its manifest frees stays free: the question to the user, because a skill must not
    remove the human gate, and the reads of the session's own documents and archives and of
    the run's own evidence.
    """
    union = policy.skill_tools
    return union is None or exempt or (check_as or tool_name) in union


def skill_refusal(
    policy: PolicySnapshot, tool_name: str, *, check_as: str | None = None, exempt: bool = False
) -> str | None:
    """Why the activated skills do not allow *tool_name* (:func:`skill_allows`), or ``None``; a refusal is logged."""
    if skill_allows(policy, tool_name, check_as=check_as, exempt=exempt):
        return None
    allowed = ", ".join(sorted(policy.skill_tools or ()))
    log.warning("Tool %s blocked by skill allowed_tools (allowed: %s).", tool_name, allowed)
    return f"Tool {tool_name} is not allowed by the activated skills (allowed: {allowed})."


@dataclass(frozen=True)
class _CoreGuard:
    guard_id: str
    rule: Callable[[PolicySnapshot, OperationSpec], str | None]

    def deny(self, spec: OperationSpec, invocation: Invocation, ctx: ExecutionContext) -> str | None:
        if ctx.policy is None or spec.model_tool is None:
            return None
        return self.rule(ctx.policy, spec)


CORE_GUARDS = (
    _CoreGuard("core.role", lambda policy, spec: role_refusal(policy, spec.model_tool.name)),
    _CoreGuard(
        "core.tier", lambda policy, spec: tier_refusal(policy, spec.model_tool.name, spec.model_tool.blocked_hint)
    ),
    _CoreGuard(
        "core.source_access",
        lambda policy, spec: source_refusal(
            policy, spec.model_tool.name, spec.source_kind.value if spec.source_kind is not None else None
        ),
    ),
)
"""The kernel's guards in the order the host always checked their rules: role, tier, source access."""
