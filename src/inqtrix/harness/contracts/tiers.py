"""Execution presets are independent of provider identity and tool permissions."""

from collections.abc import Callable, Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PlainSerializer

from inqtrix.harness.contracts.budget import BudgetLimits, Count


class TierId(StrEnum):
    DIREKT = "direkt"
    SCHNELL = "schnell"
    STANDARD = "standard"
    GRUENDLICH = "gruendlich"
    TIEF = "tief"
    ULTRA = "ultra"


VerifyLevel = Literal["labels", "standard", "escalating"]


class QualityTarget(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    verify: VerifyLevel
    role_review: bool
    sufficiency_min_tool_calls: Count | None


class InteractionRules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    clarification_rounds: Count


class TierPreset(BaseModel):
    """The root account and the policy read on each segment of one assignment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tier: TierId
    execution: Literal["direct", "kernel"]
    limits: BudgetLimits
    spend_share: float = Field(gt=0, le=1)
    max_concurrency: int = Field(ge=1)
    quality: QualityTarget
    interaction: InteractionRules
    default_effort: Literal["low", "medium", "high"] | None
    response_form: Literal["chat", "auto", "canvas"]


class WorkPlan(BaseModel):
    """The profile and per-operation limits a plugin declares for a tier."""

    model_config = ConfigDict(frozen=True, extra="forbid", validate_default=True)

    profile: str | None
    operation_caps: Annotated[
        Mapping[str, Count], AfterValidator(MappingProxyType), PlainSerializer(dict, return_type=dict),
    ] = Field(default_factory=dict)


PlanResolver = Callable[[TierId], WorkPlan]
