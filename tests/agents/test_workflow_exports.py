"""The export a client receives for ``direct_llm`` and ``agent_kernel``, frozen before the modes become workflows.

The cassettes hold research and knowledge (``tests/replay/engine``); these two modes run
against scripted models through the API, as the walking skeleton does, and the run's
``/result`` is the export the run service published.
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("langchain")

from inqtrix.providers.base import ChatTurn
from tests.agents.test_kernel_walking_skeleton import ScriptedToolLLM, make_kernel_client, wait_status
from tests.replay.engine.exports import assert_matches_golden

_QUESTION = "Wie arbeitet das Modellgerät?"


class _DirectLLM(ScriptedToolLLM):
    """The direct mode asks ``complete`` once and never chats."""

    def complete(self, prompt: str, **kwargs: Any) -> str:
        return "Das Modellgerät arbeitet in zwei Stufen."


def _llm(mode: str) -> ScriptedToolLLM:
    if mode == "direct_llm":
        return _DirectLLM([])
    return ScriptedToolLLM([
        ChatTurn(
            text="Das Modellgerät arbeitet in zwei Stufen.",
            tool_calls=(),
            finish_reason="stop",
            model="high-model",
            prompt_tokens=60,
            completion_tokens=25,
            raw=None,
        )
    ])


@pytest.mark.parametrize("mode", ["agent_kernel", "direct_llm"])
def test_the_export_a_client_receives_matches_its_golden(mode: str) -> None:
    """The export of the mode stays byte for byte while the mode becomes a declared workflow."""
    from tests.contract._app import metered_llm

    client = make_kernel_client(metered_llm(_llm(mode)))
    with client:
        run_id = client.post("/v1/runs", json={"question": _QUESTION, "mode": mode}).json()["run_id"]
        wait_status(client, run_id, {"completed"})
        export = client.get(f"/v1/runs/{run_id}/result").json()

    assert_matches_golden(mode, export)
