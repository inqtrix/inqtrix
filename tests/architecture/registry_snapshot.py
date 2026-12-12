"""The published manifest of every first-party operation, as a snapshot the interface reads too.

The snapshot is what ``/v1/capabilities`` publishes as ``agent.tools``
(``inqtrix.harness.tool_manifest``) over the declarations of every first-party
plugin, without the ``available`` flag of one server, so it does not depend on which
services a server has. Beside it stands what the server keeps to itself: each
operation's approval rule, source, skill fields, interrupts and the shape of its
arguments, so a change of a rule shows in review as a change of a file. Regenerate
both with::

    uv run python -m tests.architecture.registry_snapshot

which rewrites ``tests/fixtures/registry_manifest.json`` and
``tests/fixtures/registry_declarations.json``.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

SNAPSHOT = Path(__file__).resolve().parents[1] / "fixtures" / "registry_manifest.json"
DECLARATIONS = Path(__file__).resolve().parents[1] / "fixtures" / "registry_declarations.json"


def _declared() -> Any:
    from tests._catalog import declared_catalog

    return declared_catalog()


def current_manifest() -> list[dict[str, Any]]:
    """The manifest of every first-party operation, in the catalog's order."""
    from inqtrix.harness import tool_manifest

    return tool_manifest(_declared())


def _named(function: Any) -> str | None:
    return None if function is None else f"{function.__module__}.{function.__qualname__}"


def _rule(rule: Any) -> dict[str, Any]:
    """An approval rule as it reads: the mode of each autonomy, and the conditions by their names."""
    return {
        "strict": rule.strict.value,
        "balanced": rule.balanced.value,
        "autonomous": rule.autonomous.value,
        "always": rule.always,
        "when": _named(rule.when),
        "consented": _named(rule.consented),
        "user_conditional": rule.user_conditional,
    }


def _schema_digest(model: Any) -> str:
    """The digest of an argument model's JSON schema without its prose: a new or retyped argument changes it."""
    from tests.architecture.workflow_pins import _structural

    text = json.dumps(_structural(model.model_json_schema()), sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def current_declarations() -> list[dict[str, Any]]:
    """What the server keeps of every first-party operation, in the catalog's order."""
    entries: list[dict[str, Any]] = []
    for spec in _declared().operations():
        tool = spec.model_tool
        entries.append({
            "id": spec.operation_id,
            "version": spec.version,
            "effect": spec.effect.value,
            "idempotent": spec.idempotent,
            "source_kind": spec.source_kind.value if spec.source_kind is not None else None,
            "counts_source_use": spec.counts_source_use,
            "approval": _rule(spec.approval),
            "tool": None if tool is None else {
                "name": tool.name,
                "skill_restrictable": tool.skill_restrictable,
                "skill_exempt": tool.skill_exempt,
                "skill_check_as": tool.skill_check_as,
                "interrupts": tool.interrupts.value,
                "arguments": _schema_digest(tool.args_model or spec.input_model),
            },
        })
    return entries


def render(manifest: list[dict[str, Any]]) -> str:
    return json.dumps(manifest, indent=1, ensure_ascii=False) + "\n"


def main() -> int:
    SNAPSHOT.write_text(render(current_manifest()), encoding="utf-8")
    DECLARATIONS.write_text(render(current_declarations()), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
