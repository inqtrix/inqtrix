"""The operation and context contracts hold what they promise.

The model never names its own tenant, actor, run or any other field of the
segment's context; a declaration states its approval rule and the kind of
source it reaches; and the context of a segment stays frozen and is never
serialized.
"""

from __future__ import annotations

import copy
import dataclasses

import pytest
from pydantic import BaseModel

from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.harness.contracts.context import ExecutionContext, ScopePins
from inqtrix.harness.contracts.evidence import SourceKind
from inqtrix.harness.contracts.operations import (
    ApprovalRule,
    Effect,
    ExecutionKind,
    GateMode,
    OperationSpec,
    Presentation,
)

def test_no_input_model_names_a_field_of_the_segment_context():
    from tests._catalog import declared_catalog

    context_fields = {item.name for item in dataclasses.fields(ExecutionContext)}
    models = [spec.input_model for spec in declared_catalog().operations()]
    # Anchor: every operation the server declares, built or not, names its input.
    assert len(models) == 19, [model.__name__ for model in models]
    overlap = {
        model.__name__: sorted(context_fields & set(model.model_fields)) for model in models
    }
    assert all(not fields for fields in overlap.values()), overlap


async def _handler(payload, context):  # pragma: no cover - never awaited here
    raise AssertionError("not called")


def _fields(**overrides):
    fields = {
        "operation_id": "probe.read",
        "version": 1,
        "summary": "A probe.",
        "input_model": BaseModel,
        "output_model": BaseModel,
        "effect": Effect.READ,
        "idempotent": True,
        "execution_kind": ExecutionKind.INLINE,
        "budget_purpose": BudgetPurpose.EXTRACTION,
        "approval": ApprovalRule(strict=GateMode.FREE, balanced=GateMode.FREE, autonomous=GateMode.FREE),
        "handler": _handler,
        "presentation": Presentation(label_key="agent.tools.probe"),
        "source_kind": None,
    }
    fields.update(overrides)
    return fields


def _declaration(**overrides):
    return OperationSpec(**_fields(**overrides))


@pytest.mark.parametrize("missing", ["approval", "source_kind", "budget_purpose"])
def test_a_declaration_states_its_approval_source_kind_and_budget_purpose(missing):
    fields = _fields()
    fields.pop(missing)
    with pytest.raises(TypeError):
        OperationSpec(**fields)
    assert _declaration(source_kind=SourceKind.WEB).source_kind is SourceKind.WEB


def test_the_pins_and_the_context_stay_frozen():
    revisions = {"skill_a": 3}
    pins = ScopePins(knowledge_collection_ids=frozenset({"col_a"}), skill_revisions=revisions)
    revisions["skill_a"] = 4
    assert pins.skill_revisions["skill_a"] == 3
    with pytest.raises(TypeError):
        pins.skill_revisions["skill_b"] = 1  # type: ignore[index]

    context = ExecutionContext(
        tenant_id="default", actor_user_id="user_a", owner_user_id="user_a",
        actor_scopes=frozenset(), run_id="run_a", session_id=None, segment_id="seg_a",
        attempt=1, stack_name="default", pins=pins, cancellation=object(),  # type: ignore[arg-type]
        authority_check=_handler, artifacts=object(), events=object(), locks=object(),  # type: ignore[arg-type]
    )
    # Copying goes through the same reduction as serializing; the context refuses both.
    with pytest.raises(TypeError, match="never serialized"):
        copy.copy(context)
