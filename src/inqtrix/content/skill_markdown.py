"""SKILL.md serialization with agentskills.io compatibility.

One skill file = YAML frontmatter + the instruction body. The standard
fields (``name``, ``description``) stay at the top level so foreign
tools read the file as a plain agent skill; every Inqtrix-enforced
policy field rides under the ``x-inqtrix`` extension key and round-trips
losslessly. Import returns the WRITABLE payload shape — the service's
validator stays the single gate (an imported file gets no side door
around the placeholder/point rules).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal, Mapping

import yaml

from inqtrix.content.skills import CLARIFICATION_OPTION_FIELDS, CLARIFICATION_POINT_FIELDS, SkillRecord

_FRONTMATTER_DELIMITER = "---"

_X_INQTRIX_FIELDS = (
    "title",
    "when_to_use",
    "clarification_points",
    "deliverable",
    "allowed_tools",
    "requires_plan",
    "invocation",
    "argument_hint",
    "model_tier",
    "effort",
    "include_in_autocomplete",
)
"""Policy fields serialized under ``x-inqtrix`` — exactly the writable
record fields minus the two standard ones (label -> ``name``,
description) and the body (``instructions_markdown``)."""


class SkillMarkdownError(ValueError):
    """Raised when a SKILL.md file cannot be parsed (maps to HTTP 400)."""


_STANDARD_KEYS = ("name", "description", "x-inqtrix")
"""Frontmatter keys the import maps: the two standard fields and the Inqtrix extension."""

PRE_APPROVAL_KEY = "allowed-tools"
"""The standard field that pre-approves tools: they would run without asking. Inqtrix never takes it over."""


@dataclass(frozen=True)
class NotTaken:
    """One part of an imported SKILL.md the skill does not carry.

    Attributes:
        field: The frontmatter key, ``x-inqtrix.<key>`` for a key of the extension, its path for a
            key of a clarification point or option, ``instructions`` for a file the instructions name.
        reason: ``pre_approval`` for ``allowed-tools`` (a pre-approval, never taken over),
            ``not_supported`` for a field Inqtrix does not know, ``file_reference`` for a file the
            instructions refer to: a SKILL.md carries no files, so the reference points at nothing.
        value: The pre-approval as the file wrote it, or the referenced file; empty for any other field.
    """

    field: str
    reason: Literal["pre_approval", "not_supported", "file_reference"]
    value: str = ""


_FILE_REFERENCE = re.compile(r"(?<![\w/.-])(?:\./)?((?:scripts|references|assets)/[\w./-]*[\w-])")
"""A path into one of the folders a standard skill bundles beside its SKILL.md."""


def _unknown_point_keys(points: Any) -> list[NotTaken]:
    """The keys of the clarification points and their options under ``x-inqtrix`` that Inqtrix does not know."""
    found: list[NotTaken] = []
    for index, point in enumerate(points if isinstance(points, list) else []):
        if not isinstance(point, Mapping):
            continue
        where = f"x-inqtrix.clarification_points[{index}]"
        found += [
            NotTaken(field=f"{where}.{key}", reason="not_supported")
            for key in point
            if key not in CLARIFICATION_POINT_FIELDS
        ]
        options = point.get("options")
        for opt_index, option in enumerate(options if isinstance(options, list) else []):
            if isinstance(option, Mapping):
                found += [
                    NotTaken(field=f"{where}.options[{opt_index}].{key}", reason="not_supported")
                    for key in option
                    if key not in CLARIFICATION_OPTION_FIELDS
                ]
    return found


@dataclass(frozen=True)
class SkillImport:
    """One SKILL.md read as a skill: the writable payload, and what the import did not take over."""

    payload: dict[str, Any]
    not_taken: tuple[NotTaken, ...]


class _NoAliasSafeLoader(yaml.SafeLoader):
    """SafeLoader that refuses YAML aliases.

    ``safe_load`` still EXPANDS anchors/aliases, so a small imported
    frontmatter can blow up exponentially (billion-laughs) before any
    validation runs. Skill frontmatter has no legitimate use for
    aliases — refusing them keeps parse cost linear in input size.
    """

    def compose_node(self, parent, index):  # type: ignore[no-untyped-def]
        if self.check_event(yaml.events.AliasEvent):
            raise yaml.YAMLError(
                "YAML aliases and anchors are not allowed in frontmatter."
            )
        return super().compose_node(parent, index)


def skill_to_markdown(record: SkillRecord) -> str:
    """Serialize one skill as a SKILL.md document."""
    frontmatter: dict[str, Any] = {
        "name": record.label,
        "description": record.description,
        "x-inqtrix": {
            "title": record.title,
            "when_to_use": record.when_to_use,
            "clarification_points": [
                dict(point) for point in record.clarification_points
            ],
            "deliverable": record.deliverable,
            "allowed_tools": list(record.allowed_tools),
            "requires_plan": record.requires_plan,
            "invocation": record.invocation,
            "argument_hint": record.argument_hint,
            "model_tier": record.model_tier,
            "effort": record.effort,
            "include_in_autocomplete": record.include_in_autocomplete,
        },
    }
    header = yaml.safe_dump(
        frontmatter,
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
    ).strip()
    return (
        f"{_FRONTMATTER_DELIMITER}\n{header}\n{_FRONTMATTER_DELIMITER}\n\n"
        f"{record.instructions_markdown.strip()}\n"
    )


def skill_from_markdown(text: str) -> SkillImport:
    """Parse one SKILL.md document into the writable payload shape, and name what it leaves out.

    Foreign skills (no ``x-inqtrix`` block) import with Inqtrix defaults.
    A foreign ``allowed-tools`` is a pre-approval in the standard, never
    taken over: the skill imports without restriction, and the import names
    it. Any other key Inqtrix does not know, at the top or under
    ``x-inqtrix``, is left out and named as well.

    Raises:
        SkillMarkdownError: Missing/invalid frontmatter or a non-string
            ``name`` — the caller maps this to HTTP 400. Everything
            beyond the file shape is the service validator's job.
    """
    stripped = text.lstrip("﻿").strip()
    if not stripped.startswith(_FRONTMATTER_DELIMITER):
        raise SkillMarkdownError(
            "SKILL.md requires a YAML frontmatter block (---)."
        )
    remainder = stripped[len(_FRONTMATTER_DELIMITER):]
    if f"\n{_FRONTMATTER_DELIMITER}" not in remainder:
        raise SkillMarkdownError(
            "The frontmatter block is not closed (---)."
        )
    header, body = remainder.split(f"\n{_FRONTMATTER_DELIMITER}", 1)
    try:
        frontmatter = yaml.load(header, Loader=_NoAliasSafeLoader) or {}
    except yaml.YAMLError as exc:
        raise SkillMarkdownError(
            f'Frontmatter is not valid YAML: {exc}'
        ) from exc
    if not isinstance(frontmatter, Mapping):
        raise SkillMarkdownError("Frontmatter must be a YAML object.")
    name = frontmatter.get("name")
    if not isinstance(name, str) or not name.strip():
        raise SkillMarkdownError("Frontmatter requires a 'name' field.")
    extension = frontmatter.get("x-inqtrix") or {}
    if not isinstance(extension, Mapping):
        raise SkillMarkdownError("'x-inqtrix' must be a YAML object.")
    payload: dict[str, Any] = {
        "label": name.strip(),
        "description": str(frontmatter.get("description", "") or ""),
        "instructions_markdown": body.strip(),
    }
    for field in _X_INQTRIX_FIELDS:
        if field in extension:
            payload[field] = extension[field]
    # A foreign skill carries no display title — the label doubles as
    # one so the import never fails on a missing cosmetic field.
    payload.setdefault("title", name.strip())
    not_taken: list[NotTaken] = []
    for key, value in frontmatter.items():
        if key == PRE_APPROVAL_KEY:
            written = " ".join(str(item) for item in value) if isinstance(value, list) else str(value)
            not_taken.append(NotTaken(field=PRE_APPROVAL_KEY, reason="pre_approval", value=written))
        elif key not in _STANDARD_KEYS:
            not_taken.append(NotTaken(field=str(key), reason="not_supported"))
    not_taken.extend(
        NotTaken(field=f"x-inqtrix.{key}", reason="not_supported") for key in extension if key not in _X_INQTRIX_FIELDS
    )
    not_taken.extend(_unknown_point_keys(extension.get("clarification_points")))
    referenced = dict.fromkeys(match.group(1) for match in _FILE_REFERENCE.finditer(payload["instructions_markdown"]))
    not_taken.extend(NotTaken(field="instructions", reason="file_reference", value=path) for path in referenced)
    return SkillImport(payload=payload, not_taken=tuple(not_taken))
