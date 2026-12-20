"""A Claude call sends no temperature beside extended thinking: the API refuses both together."""

from __future__ import annotations

import pytest
import json
import logging

import httpx

from inqtrix.providers._claude import sampling_temperature
from inqtrix.providers.anthropic import AnthropicLLM


def test_the_temperature_stays_where_the_call_does_not_think():
    assert sampling_temperature(0.3, thinking=False, model="m-plain", label="anthropic") == 0.3
    assert sampling_temperature(None, thinking=True, model="m-plain", label="anthropic") is None


def test_a_thinking_call_drops_the_temperature_and_says_so_once(caplog):
    with caplog.at_level(logging.WARNING):
        first = sampling_temperature(0.3, thinking=True, model="m-thinking-once", label="anthropic")
        second = sampling_temperature(0.3, thinking=True, model="m-thinking-once", label="anthropic")

    assert (first, second) == (None, None)
    assert [record.getMessage() for record in caplog.records].count(
        "CONFIG: anthropic sends no temperature with extended thinking for m-thinking-once; "
        "the API refuses both together."
    ) == 1


@pytest.mark.usefixtures("standalone_provider_calls")
def test_an_anthropic_call_that_thinks_carries_no_temperature():
    sent: list[dict] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200, json={"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 1, "output_tokens": 1}}
        )

    llm = AnthropicLLM(api_key="key", temperature=0.3, default_model="claude-sonnet-4-5")
    llm._client_kwargs["transport"] = httpx.MockTransport(gateway)

    llm.complete("Frage", reasoning_effort="high")
    llm.complete("Frage")

    thinking, plain = sent
    assert "thinking" in thinking and "temperature" not in thinking
    assert "thinking" not in plain and plain["temperature"] == 0.3
