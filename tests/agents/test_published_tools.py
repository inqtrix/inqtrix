"""The desk reads every tool's presentation from ``/v1/capabilities``, and whether this server built it.

Its descriptors (``fe:features/agent/presentation/operationDescriptors.ts``) replace every switch
on a tool's or an operation's name, so a stored run's rows keep their wording even where the
server did not build the tool's plugin.
"""

from __future__ import annotations

import json

from tests.agents.test_kernel_walking_skeleton import ScriptedToolLLM, _answer_turn, make_kernel_client
from tests.architecture.registry_snapshot import SNAPSHOT


def _key(entry: dict) -> tuple[str, str]:
    return entry["id"] or "", entry["tool"] or ""


def test_the_desk_reads_every_tool_with_its_presentation_and_whether_this_server_built_it():
    client = make_kernel_client(ScriptedToolLLM([_answer_turn()]))
    with client:
        published = client.get("/v1/capabilities").json()["agent"]["tools"]

    snapshot = {_key(entry): entry for entry in json.loads(SNAPSHOT.read_text(encoding="utf-8"))["tools"]}
    assert {_key(entry): {k: v for k, v in entry.items() if k != "available"} for entry in published} == snapshot
    available = {entry["tool"] or entry["id"]: entry["available"] for entry in published}
    # This server builds neither the search nor the knowledge plugin, nor the documents plugin that reads
    # through it: their tools show, as not built.
    assert available["web_instant"] is False
    assert available["search_project_knowledge"] is False
    assert available["knowledge.collections.list"] is False
    assert available["analyze_document"] is False
    assert available["write_canvas"] is True
    # Every server builds the skills plugin.
    assert available["load_skill"] is True
