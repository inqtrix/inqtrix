"""What a transcript line is about: references the run knows, and a loud drop of any other.

A line names a call, a phase or an entity by the key its run already gives it. The emitter holds each
reference against what the run knows in memory (``KernelDeps.knows``): the calls it started, the
phases its workflow declares, its outcome record and the archive parts its compaction kept. A
reference it does not know is dropped with a WARNING and counted; the line still reaches the reader.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest

from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.harness.contracts.events import NARRATION_EVENT
from inqtrix.harness.contracts.narration import RelatedKey
from inqtrix.observability import metrics_defs
from tests._process_loop import run_on_configured_loop


def _deps(sent: list[dict[str, Any]]) -> KernelDeps:
    async def aemit(event_type: str, payload: dict[str, Any]) -> None:
        if event_type == NARRATION_EVENT:
            sent.append(payload)

    deps = KernelDeps(
        run_id="run_refs", control=None, platform=None, llm=None, model=None, reasoning_effort=None,  # type: ignore[arg-type]
        timeout=1, aevent_sink=aemit, phase_ids=frozenset({"write", "review"}),
    )
    deps.answer_language = SimpleNamespace(code="de")
    deps.guard_reader_text = lambda text: text  # type: ignore[method-assign]
    deps.counters.emitted_tool_start_ids["call_delegate"] = "delegate_batch"
    deps.kept_history.add("art_run_refs_ctx_1")
    return deps


def test_the_run_knows_its_calls_its_phases_its_record_and_its_archive() -> None:
    deps = _deps([])

    assert [deps.knows(ref) for ref in (
        RelatedKey(kind="invocation", key="call_delegate"),
        RelatedKey(kind="phase", key="review"),
        RelatedKey(kind="entity", key="run_refs:outcome"),
        RelatedKey(kind="entity", key="art_run_refs_ctx_1"),
    )] == [True, True, True, True]
    assert [deps.knows(ref) for ref in (
        RelatedKey(kind="invocation", key="call_invented"),
        RelatedKey(kind="phase", key="reviewing"),
        RelatedKey(kind="entity", key="run_other:outcome"),
        RelatedKey(kind="entity", key="call_delegate"),
    )] == [False, False, False, False]


def test_an_invented_reference_is_dropped_loudly_and_the_line_still_goes_out(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[dict[str, Any]] = []
    counted: list[str] = []
    monkeypatch.setattr(metrics_defs, "_active", SimpleNamespace(count_dropped_narration_reference=counted.append))
    deps = _deps(sent)

    with caplog.at_level(logging.WARNING, logger="inqtrix.agents.narration"):
        run_on_configured_loop(deps.narrate(
            narration_id="batchguard_1",
            kind="decision",
            template_key="kernel_batchguard_bundled",
            related=(
                RelatedKey(kind="invocation", key="call_delegate"),
                RelatedKey(kind="invocation", key="call_invented"),
                RelatedKey(kind="phase", key="reviewing"),
            ),
        ))

    assert [line["related"] for line in sent] == [[{"kind": "invocation", "key": "call_delegate"}]]
    assert counted == ["invocation", "phase"]
    [warning] = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert "batchguard_1" in warning and "invocation=call_invented" in warning and "phase=reviewing" in warning
