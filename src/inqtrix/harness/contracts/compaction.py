"""The model result folded into the run's conversation summary."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


_Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class DecisionNote(BaseModel):
    """A decision and the reason it still applies."""

    model_config = ConfigDict(extra="forbid")
    text: _Line
    reason: _Line


class CompactionSummary(BaseModel):
    """Condense earlier work from its results. Use empty lists for absent categories."""

    model_config = ConfigDict(extra="forbid")
    state: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1500)]
    decisions: list[DecisionNote] = Field(max_length=20)
    failures: list[_Line] = Field(max_length=10)
    open_points: list[_Line] = Field(max_length=20)
    unverified_assumptions: list[_Line] = Field(max_length=10)
    done: list[_Line] = Field(max_length=20)
