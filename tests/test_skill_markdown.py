"""SKILL.md serialization roundtrip.

Secures: export -> import -> re-validate reproduces every writable
field byte-for-byte, foreign files without the x-inqtrix block import
with defaults, and malformed files fail loudly.
"""

from __future__ import annotations

import time
import uuid

import pytest

from inqtrix.content.skill_markdown import (
    SkillMarkdownError,
    skill_from_markdown,
    skill_to_markdown,
)
from inqtrix.content.skills import SkillRecord, new_skill_id
from inqtrix.services.skill_service import _validated_fields


def _record() -> SkillRecord:
    now = time.time()
    return SkillRecord(
        id=new_skill_id(),
        tenant_id="default",
        owner_user_id=uuid.uuid4(),
        label="sprechzettel",
        title="Sprechzettel",
        description="Kompakter Sprechzettel fuer Termine.",
        when_to_use="Wenn Stichpunkte fuer einen Termin gebraucht werden.",
        instructions_markdown=(
            "Erstelle einen Sprechzettel fuer {{anlass}}.\n\n"
            "- Kernbotschaften zuerst\n- Maximal eine Seite"
        ),
        clarification_points=(
            {
                "id": "p1",
                "name": "anlass",
                "question": "Fuer welchen Anlass?",
                "options": [
                    {"id": "p1_o1", "label": "Vorstand", "description": ""}
                ],
                "required": True,
                "default_assumption": "Interner Termin",
            },
        ),
        deliverable="talking_points",
        allowed_tools=("search_project_knowledge",),
        requires_plan="always",
        invocation="model_allowed",
        argument_hint="Anlass und Kernbotschaft",
        model_tier="mid",
        effort="low",
        include_in_autocomplete=True,
        created_at=now,
        updated_at=now,
    )


def test_roundtrip_preserves_every_writable_field():
    record = _record()
    payload = skill_from_markdown(skill_to_markdown(record)).payload
    # The service validator is the single gate — an imported payload
    # must pass it and reproduce the record's writable fields.
    fields = _validated_fields(payload)
    assert fields["label"] == record.label
    assert fields["title"] == record.title
    assert fields["description"] == record.description
    assert fields["when_to_use"] == record.when_to_use
    assert fields["instructions_markdown"] == record.instructions_markdown
    assert fields["clarification_points"] == record.clarification_points
    assert fields["deliverable"] == record.deliverable
    assert fields["allowed_tools"] == record.allowed_tools
    assert fields["requires_plan"] == record.requires_plan
    assert fields["invocation"] == record.invocation
    assert fields["argument_hint"] == record.argument_hint
    assert fields["model_tier"] == record.model_tier
    assert fields["effort"] == record.effort
    assert fields["include_in_autocomplete"] is True


def test_foreign_skill_imports_with_defaults():
    payload = skill_from_markdown(
        "---\n"
        "name: code-review\n"
        "description: Reviews code changes.\n"
        "---\n\n"
        "Review the given diff carefully.\n"
    ).payload
    assert payload["label"] == "code-review"
    assert payload["title"] == "code-review"
    assert payload["instructions_markdown"] == (
        "Review the given diff carefully."
    )
    fields = _validated_fields(payload)
    assert fields["requires_plan"] == "auto"
    assert fields["invocation"] == "user_only"
    assert fields["clarification_points"] == ()


def test_malformed_files_fail_loudly():
    with pytest.raises(SkillMarkdownError):
        skill_from_markdown("kein frontmatter")
    with pytest.raises(SkillMarkdownError):
        skill_from_markdown("---\nname: x\nkein abschluss")
    with pytest.raises(SkillMarkdownError):
        skill_from_markdown("---\n- liste\n- statt\n---\nobjekt")
    with pytest.raises(SkillMarkdownError):
        skill_from_markdown("---\ndescription: ohne name\n---\nbody")


def test_the_import_names_a_pre_approval_and_every_field_it_leaves_out():
    """The standard's allowed-tools pre-approves tools; Inqtrix takes no pre-approval over, and says so."""
    imported = skill_from_markdown(
        "---\n"
        "name: release-notes\n"
        "description: Writes release notes.\n"
        "allowed-tools: Bash(git:*) Read\n"
        "license: Apache-2.0\n"
        "x-inqtrix:\n"
        "  title: Release notes\n"
        "  colour: blue\n"
        "---\n\n"
        "Write the notes.\n"
    )

    assert [(item.field, item.reason, item.value) for item in imported.not_taken] == [
        ("allowed-tools", "pre_approval", "Bash(git:*) Read"),
        ("license", "not_supported", ""),
        ("x-inqtrix.colour", "not_supported", ""),
    ]
    # The skill itself imports without restriction.
    assert "allowed_tools" not in imported.payload
    assert _validated_fields(imported.payload)["allowed_tools"] == ()
    assert skill_from_markdown(skill_to_markdown(_record())).not_taken == ()


def test_a_stored_never_exports_as_auto():
    """The approval field has two values; a stored never never changed anything in the kernel."""
    import dataclasses

    exported = skill_from_markdown(skill_to_markdown(dataclasses.replace(_record(), requires_plan="never")))
    assert exported.payload["requires_plan"] == "auto"


def test_the_import_names_files_the_instructions_refer_to_and_unknown_keys_of_a_point():
    """A SKILL.md carries no files: instructions that run a script or read a reference would point at
    nothing. A key of a clarification point or of its option that Inqtrix does not know is left out,
    named by its path."""
    imported = skill_from_markdown(
        "---\n"
        "name: extractor\n"
        "description: Extracts tables.\n"
        "x-inqtrix:\n"
        "  clarification_points:\n"
        "    - name: format\n"
        "      question: Which format?\n"
        "      colour: red\n"
        "      options:\n"
        "        - label: CSV\n"
        "          shortcut: c\n"
        "---\n\n"
        "Run scripts/extract.py first, then see references/REFERENCE.md.\n"
        "Fill ./assets/template.xlsx and run scripts/extract.py again; the scripts are optional.\n"
    )

    assert [(item.field, item.reason, item.value) for item in imported.not_taken] == [
        ("x-inqtrix.clarification_points[0].colour", "not_supported", ""),
        ("x-inqtrix.clarification_points[0].options[0].shortcut", "not_supported", ""),
        ("instructions", "file_reference", "scripts/extract.py"),
        ("instructions", "file_reference", "references/REFERENCE.md"),
        ("instructions", "file_reference", "assets/template.xlsx"),
    ]


def test_the_point_keys_the_import_knows_are_the_keys_the_service_writes():
    """One list of known keys: a key the service adds later must not be reported as unknown on import."""
    from inqtrix.content.skills import CLARIFICATION_OPTION_FIELDS, CLARIFICATION_POINT_FIELDS

    validated = _validated_fields(skill_from_markdown(skill_to_markdown(_record())).payload)
    (point,) = validated["clarification_points"]

    assert tuple(point) == CLARIFICATION_POINT_FIELDS
    assert tuple(point["options"][0]) == CLARIFICATION_OPTION_FIELDS
