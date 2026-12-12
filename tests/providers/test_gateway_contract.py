"""The model contract of a run: one route per purpose, and a reply that keeps what the provider said."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

import inqtrix
from inqtrix.agents.work_profiles import resolve_work_profile
from inqtrix.harness.contracts.model import (
    STRUCTURED_MARKER_FALLBACK,
    STRUCTURED_MARKER_NATIVE,
    STRUCTURED_MARKER_PARSED,
    ModelRoute,
)
from inqtrix.providers.base import ChatTurn, LLMResponse, StructuredLLMResponse, ToolCallRequest
from inqtrix.providers.gateway import ModelGateway, reply_from_turn, turn_from_reply
from inqtrix.settings import AgentPlatformSettings


def _route(purpose: str):
    return ModelGateway(None, models=None, platform=AgentPlatformSettings(), timeout_seconds=1).route(purpose)


def test_an_unknown_purpose_is_refused_rather_than_routed_on_a_default_tier():
    with pytest.raises(ValueError, match="no_such_purpose"):
        _route("no_such_purpose")


def test_every_purpose_a_run_routes_has_its_tier():
    """The kernel, the review and its role, and the memory reflection each have an entry of their own."""
    review = resolve_work_profile("review")
    assert review is not None
    tiers = {purpose: _route(purpose).tier for purpose in ("agent_kernel", review.routing_node, "agent_memory_reflection")}
    assert tiers == {"agent_kernel": "high", review.routing_node: "high", "agent_memory_reflection": "mid"}


def test_only_the_gateway_reckons_the_compaction_trigger_and_the_input_budget():
    """A kernel, role or review call reads trigger and budget from its route; no module reckons them again."""
    root = Path(inqtrix.__file__).parent
    reckoning = re.compile(r"_context_trigger_tokens\b|kernel_context_trigger_fraction|card_input_budget\(")
    readers = sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if reckoning.search(path.read_text(encoding="utf-8"))
    )
    # The card defines the budget, the settings define the pin and the fraction.
    assert readers == ["model_cards.py", "providers/gateway.py", "settings.py"]


def test_a_provider_turn_crosses_the_reply_unchanged():
    """Call ids pair each result with its call; the opaque state goes back with the model that wrote it."""
    turn = ChatTurn(
        text="Searching first.",
        tool_calls=(ToolCallRequest(id="call_7", name="web_search", arguments={"query": "tariffs"}),),
        finish_reason="tool_calls",
        model="gpt-6.1-terra",
        prompt_tokens=11,
        completion_tokens=7,
        cache_read_tokens=3,
        cache_creation_tokens=2,
        reasoning_tokens=5,
        provider_state={"provider": "openai_responses", "model": "gpt-6.1-terra", "content": [{"id": "rs_1"}]},
    )

    reply = reply_from_turn(turn)

    assert [(call.call_id, call.name) for call in reply.tool_calls] == [("call_7", "web_search")]
    assert turn_from_reply(reply) == turn


class _Verdict(BaseModel):
    ok: bool


class _StructuredSpi:
    """A provider that answers each call with what the test gave it and keeps what it was sent."""

    def __init__(self, *, native: bool, parsed: dict[str, Any] | None = None, content: str = "") -> None:
        self.native = native
        self.parsed = parsed or {}
        self.content = content
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def supports_structured_output(self, *, model: str | None = None) -> bool:
        return self.native

    async def acomplete_structured(self, prompt: str, **kwargs: Any) -> StructuredLLMResponse:
        self.calls.append(("complete_structured", kwargs))
        return StructuredLLMResponse(
            parsed=self.parsed, content=json.dumps(self.parsed), prompt_tokens=40, completion_tokens=6, cache_read_tokens=30
        )

    async def acomplete_with_metadata(self, prompt: str, **kwargs: Any) -> LLMResponse:
        self.calls.append(("complete_with_metadata", kwargs))
        return LLMResponse(content=self.content, prompt_tokens=40, completion_tokens=6, cache_read_tokens=30)


_ROUTE = ModelRoute(purpose="agent_file_analysis", model="m-1", effort="low", timeout_seconds=30)


def _structured(spi: _StructuredSpi):
    gateway = ModelGateway(spi, models=None, platform=AgentPlatformSettings(), timeout_seconds=30)
    return asyncio.run(gateway.complete_structured(_ROUTE, "Judge it.", schema=_Verdict, system="Be brief."))


def test_a_structured_answer_takes_the_providers_own_output_where_the_model_has_it():
    """The schema goes to the provider by name; the route sends model and effort; the input counts what was read anew."""
    spi = _StructuredSpi(native=True, parsed={"ok": True})

    outcome = _structured(spi)

    assert (outcome.value, outcome.marker, outcome.usage) == (
        _Verdict(ok=True), STRUCTURED_MARKER_NATIVE, {"prompt_tokens": 10, "completion_tokens": 6}
    )
    [(operation, sent)] = spi.calls
    assert (operation, sent["schema"], sent["schema_name"], sent["model"], sent["reasoning_effort"], sent["system"]) == (
        "complete_structured", _Verdict.model_json_schema(), "_Verdict", "m-1", "low", "Be brief."
    )


def test_a_model_without_structured_output_answers_in_a_plain_reply_that_is_parsed_and_says_so():
    spi = _StructuredSpi(native=False, content='Here it is: {"ok": false} as asked.')

    outcome = _structured(spi)

    assert (outcome.value, outcome.marker) == (_Verdict(ok=False), STRUCTURED_MARKER_PARSED)
    assert [operation for operation, _sent in spi.calls] == ["complete_with_metadata"]


@pytest.mark.parametrize(
    "spi",
    [
        pytest.param(_StructuredSpi(native=True, parsed={"ok": "perhaps"}), id="native-off-schema"),
        pytest.param(_StructuredSpi(native=False, content="No JSON at all."), id="plain-without-json"),
    ],
)
def test_a_reply_that_never_validates_is_the_visible_fallback_and_is_not_asked_again(spi, caplog):
    """No silent empty object: the value is missing, the marker and a warning say so, and the cost stays booked."""
    with caplog.at_level(logging.WARNING, logger="inqtrix.providers.gateway"):
        outcome = _structured(spi)

    assert (outcome.value, outcome.marker, outcome.usage) == (
        None, STRUCTURED_MARKER_FALLBACK, {"prompt_tokens": 10, "completion_tokens": 6}
    )
    assert len(spi.calls) == 1
    assert any(STRUCTURED_MARKER_FALLBACK in record.getMessage() for record in caplog.records)
