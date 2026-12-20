"""The payload of ``inqtrix.agent.narration``: one line of a run's transcript, as data.

A line the runtime writes names a template of the surface and carries its parameters: ``template_key``
names it, ``params`` hold only numbers, codes and short strings. The surface words the line in the
line's ``language``, so no server prose stands in the row and a later design words a stored run anew.
A line the model writes (``intent``, ``waiting``) carries its own prose in ``text``.
:class:`NarrationPayload` holds each kind to its one form.

:data:`NARRATION_TEMPLATES` names every template a line may name, with the parameters it takes, and
:data:`NARRATION_CODES` every code a parameter may carry; the surface holds words for each in every
language it speaks (``tests/fixtures/narration_templates.json`` keeps the two sides equal).

``related`` names what a line is about by the stable key its run already gives it: a call by its
invocation id, a phase by its id, an entity by its key; never by a sequence number.

Standard library and pydantic only.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator

NARRATION_TEXT_MAX = 400
"""The longest prose a line carries."""

NARRATION_PARAM_MAX = 120
"""The longest string a parameter carries."""

NarrationKind = Literal["intent", "waiting", "finding", "change", "decision"]
"""What a line says: what the model intends or waits for, in its own prose; or, from a template of the
runtime, a fact the run found, a change it made, or a decision it took or asks for."""

PROSE_KINDS: frozenset[str] = frozenset({"intent", "waiting"})
"""The kinds that carry the model's prose; every other kind names a template."""

NARRATION_TEMPLATES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "agent_limit_tokens_narration": frozenset(),
        "agent_limit_wall_seconds_extendable": frozenset(),
        "agent_limit_tokens_extendable": frozenset(),
        "agent_limit_cost_micros_extendable": frozenset(),
        "agent_limit_tokens_fixed": frozenset(),
        "agent_limit_cost_micros_fixed": frozenset(),
        "agent_limit_model_calls_extendable": frozenset({"current", "proposed", "ceiling"}),
        "agent_limit_model_calls_fixed": frozenset({"current"}),
        "agent_limit_tool_calls_extendable": frozenset({"used", "current", "proposed", "ceiling"}),
        "agent_limit_tool_calls_fixed": frozenset({"used", "current"}),
        "agent_memory_detail_unavailable": frozenset(),
        "agent_memory_candidates_failed": frozenset(),
        "kernel_review_running": frozenset(),
        "kernel_review_waived": frozenset({"tier"}),
        "kernel_review_unavailable": frozenset(),
        "kernel_review_failed": frozenset(),
        "kernel_review_result_missing": frozenset(),
        "kernel_review_schema_invalid": frozenset(),
        "kernel_review_budget_exhausted": frozenset(),
        "kernel_review_context": frozenset(),
        "kernel_review_findings_revising": frozenset({"count"}),
        "kernel_review_finished": frozenset(),
        "kernel_review_stopped": frozenset(),
        "kernel_child_finished": frozenset({"title", "coverage"}),
        "kernel_context_compacted": frozenset({"count"}),
        "kernel_batchguard_ask_first": frozenset(),
        "kernel_batchguard_bundled": frozenset(),
        "kernel_recovery_context_window": frozenset(),
        "kernel_recovery_tool_arguments": frozenset(),
        "kernel_recovery_required_tool": frozenset(),
        "kernel_recovery_context_budget": frozenset(),
        "kernel_recovery_stream_interrupted": frozenset(),
    }
)
"""Every template a line may name, with the parameters it takes. ``kernel_review_finished`` takes none:
it names the run's outcome record in ``related``, and the surface words it from that record."""

NARRATION_CODES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "coverage": frozenset({"complete", "partial"}),
    }
)
"""The parameters that carry a code, with every code each may carry: whether a child read all the
evidence it found (``complete``) or stopped at its budget (``partial``)."""

ParamValue = StrictInt | Annotated[StrictStr, Field(max_length=NARRATION_PARAM_MAX)]
"""One parameter of a line: a number, a code or a short string."""


class RelatedKey(BaseModel):
    """What a line is about, by the key its run already gives it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["invocation", "phase", "entity"]
    key: str = Field(min_length=1)


class NarrationPayload(BaseModel):
    """What one ``inqtrix.agent.narration`` event carries.

    Attributes:
        narration_id: The line's slot, stable per emission site: a line sent again replaces itself.
        kind: What the line says.
        text: The model's prose of an ``intent`` or a ``waiting`` line.
        template_key: The template of every other line (:data:`NARRATION_TEMPLATES`).
        params: The template's parameters: every one it takes, no other.
        language: The language of the line: of its prose, or the one the surface words it in.
        phase_id: The phase the line belongs to, where its site knows it.
        related: What the line is about.
        final: ``False`` while the line is still being written; the next one of its slot replaces it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    narration_id: str = Field(min_length=1)
    kind: NarrationKind
    text: str | None = Field(default=None, max_length=NARRATION_TEXT_MAX)
    template_key: str | None = None
    params: dict[str, ParamValue] = Field(default_factory=dict)
    language: Literal["de", "en"]
    phase_id: str | None = None
    related: tuple[RelatedKey, ...] = ()
    final: bool = True

    @model_validator(mode="after")
    def _one_form(self) -> NarrationPayload:
        """A prose kind carries its text and no template; every other kind a template with its parameters."""
        if self.kind in PROSE_KINDS:
            if not (self.text or "").strip() or self.template_key is not None or self.params:
                raise ValueError(f"A {self.kind} line carries the model's text and no template.")
            return self
        if self.text is not None or self.template_key not in NARRATION_TEMPLATES:
            raise ValueError(f"A {self.kind} line names a template of the catalog and carries no text.")
        expected = NARRATION_TEMPLATES[self.template_key]
        if set(self.params) != expected:
            raise ValueError(f"The template {self.template_key!r} takes the parameters {sorted(expected)}.")
        for name, codes in NARRATION_CODES.items():
            if name in self.params and self.params[name] not in codes:
                raise ValueError(f"The parameter {name!r} carries one of the codes {sorted(codes)}.")
        return self
