"""What decides a kernel run's review, and what carries it.

Two questions, never answered with one flag. WHETHER a run is
reviewed comes from the published report-quality level of its Stufe, so a
Stufe that promises verification in ``/v1/capabilities`` gets it in both
engines. HOW the review is carried is the shared pass's own decision from
the size of the material, so the Stufe table never has to publish a
transport it says nothing about.

The absence of a review is a statement here, never a silence: a Stufe that
verifies nothing says so, and a review that was owed and did not run says
that instead.
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("langchain")

from inqtrix.agents.phase_models import DeepReviewVerdict

from tests.agents._agent_helpers import review_lines, rows
from tests.agents.test_kernel_deep_mode import StructuredScriptedLLM
from tests.agents.test_kernel_prompt_events import (
    _text_turn,
    make_client,
    wait_status,
)

PASSING_VERDICT = DeepReviewVerdict(
    complete=True,
    grounded=True,
    contradictions_named=True,
    findings=[],
    criteria=[],
)


def _run(client, *, overrides: dict[str, Any]) -> str:
    response = client.post(
        "/v1/runs",
        json={
            "question": "Wie ist die Lage?",
            "mode": "agent_kernel",
            "autonomy": "autonomous",
            "agent_overrides": overrides,
        },
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    summary = wait_status(client, run_id, {"completed", "failed"}, timeout=30)
    assert summary["status"] == "completed", summary
    return run_id


def _events(client, run_id: str) -> list[dict[str, Any]]:
    return client.get(
        f"/v1/runs/{run_id}/events", params={"format": "json"}
    ).json()["data"]


def _review_states(client, run_id: str) -> list[str]:
    """Where the run's review phase stood, change by change."""
    return [
        item["data"]["state"]
        for item in _events(client, run_id)
        if item["type"] == "inqtrix.agent.phase.changed"
        and item["data"].get("phase_id") == "review"
    ]


def _waived_lines(client, run_id: str) -> list[dict[str, Any]]:
    """The run's transcript lines that say a review was left out."""
    return [
        item["data"]
        for item in _events(client, run_id)
        if item["type"] == "inqtrix.agent.narration"
        and str(item["data"].get("template_key") or "").startswith("kernel_review_waived")
    ]


def _activity_rows(client, run_id: str) -> list[dict[str, Any]]:
    """The run's rows of the retired activity type: a run sends none."""
    return [item for item in _events(client, run_id) if item["type"] == "inqtrix.agent.activity"]


def _outcome_records(client, run_id: str) -> list[dict[str, Any]]:
    """Every outcome record the run sent, in order."""
    events = client.get(
        f"/v1/runs/{run_id}/events", params={"format": "json"}
    ).json()["data"]
    return [
        item["data"] for item in events if item["type"] == "inqtrix.agent.outcome"
    ]


def _outcome_reviews(client, run_id: str) -> list[str]:
    """How each outcome record of the run says its review ended."""
    return [record["review"] for record in _outcome_records(client, run_id)]


def _reviews(llm: StructuredScriptedLLM) -> list[dict[str, Any]]:
    return [
        call
        for call in llm.structured_calls
        if call["schema_name"] == "DeepReviewVerdict"
    ]


def test_thorough_runs_get_the_review_the_preset_promises():
    llm = StructuredScriptedLLM(
        [_text_turn("Die Lage ist ruhig.")], [PASSING_VERDICT]
    )
    client = make_client(llm)
    with client:
        run_id = _run(client, overrides={"tier": "gruendlich"})
        assert len(_reviews(llm)) == 1
        assert _outcome_reviews(client, run_id) == ["completed"]
        assert _review_states(client, run_id) == ["active", "done"]
        assert _waived_lines(client, run_id) == []


def test_a_stufe_that_verifies_nothing_says_so_instead_of_staying_silent():
    """schnell waives its review — as a statement, not as an absence.

    Without the statement a waived review and a failed one look identical
    on the wire, and a reader cannot tell "this Stufe does not verify"
    from "verification was supposed to happen". The review phase says it
    was left out, and a line names the Stufe that decided it.
    """
    llm = StructuredScriptedLLM([_text_turn("Kurz und knapp.")], [])
    client = make_client(llm)
    with client:
        run_id = _run(client, overrides={"tier": "schnell"})
        assert _reviews(llm) == []
        assert _review_states(client, run_id) == ["skipped"]
        (waived,) = _waived_lines(client, run_id)
        assert (waived["kind"], waived["template_key"], waived["params"]) == (
            "decision", "kernel_review_waived", {"tier": "schnell"},
        )
        assert _activity_rows(client, run_id) == []
        assert _outcome_reviews(client, run_id) == ["waived"]


def test_standard_waives_the_review_and_deep_reviews():
    normal = StructuredScriptedLLM([_text_turn("Direkte Antwort.")], [])
    client = make_client(normal)
    with client:
        run_id = _run(client, overrides={})
        assert _reviews(normal) == []
        assert _review_states(client, run_id) == ["skipped"]
        (waived,) = _waived_lines(client, run_id)
        assert (waived["kind"], waived["template_key"], waived["params"]) == (
            "decision", "kernel_review_waived", {"tier": "standard"},
        )
        assert _activity_rows(client, run_id) == []

    deep = StructuredScriptedLLM(
        [_text_turn("Ausfuehrliche Antwort.")], [PASSING_VERDICT]
    )
    client = make_client(deep)
    with client:
        run_id = _run(client, overrides={"tier": "tief"})
        assert len(_reviews(deep)) == 1
        assert _review_states(client, run_id) == ["active", "done"]
        assert _waived_lines(client, run_id) == []


def test_material_that_fits_is_reviewed_in_one_call_without_a_child_run():
    """The Stufe decides WHETHER, the material decides HOW.

    A bounded role that re-reads the released documents for itself is the
    right instrument above the budget and the most expensive one below it:
    its fixed cost is paid per model turn, the single call's once.
    """
    llm = StructuredScriptedLLM(
        [_text_turn("Die Lage ist ruhig.")], [PASSING_VERDICT]
    )
    client = make_client(llm)
    with client:
        run_id = _run(client, overrides={"tier": "tief"})
        children = client.get(f"/v1/runs/{run_id}/children").json()["data"]
        assert [child for child in children if child.get("work_profile")] == []
        assert len(_reviews(llm)) == 1
        assert _outcome_reviews(client, run_id) == ["completed"]


def test_the_review_call_follows_the_selected_model_not_the_deep_effort():
    """The review judges the work; it must not inherit the worker's effort.

    Deep raises the kernel's reasoning effort for its own loop. The review
    node carries its own routing, so the raise stays local instead of
    quietly making every verification a high-effort call.
    """
    llm = StructuredScriptedLLM(
        [_text_turn("Die Lage ist ruhig.")], [PASSING_VERDICT]
    )
    client = make_client(llm)
    with client:
        _run(client, overrides={"tier": "tief"})
        review = _reviews(llm)[0]
        assert review["reasoning_effort"] != "high"


def test_the_single_call_review_is_booked_on_the_run():
    """A review that spends on this run's model appears in its usage.

    Only the role carried its own booking, through the child run's own
    accounting — an unbooked in-prompt review would make verification look
    free to the quota and to every cost reading built on it. Measured
    against the SAME work at a Stufe that waives the review, so the
    difference is the review call and nothing else.
    """

    def usage_at(tier: str) -> dict[str, int]:
        llm = StructuredScriptedLLM(
            [_text_turn("Die Lage ist ruhig.")], [PASSING_VERDICT]
        )
        from tests.contract._app import metered_llm

        client = make_client(metered_llm(llm))
        with client:
            run_id = _run(client, overrides={"tier": tier})
            return client.get(f"/v1/runs/{run_id}/result").json()["usage"]

    waived, reviewed = usage_at("schnell"), usage_at("gruendlich")
    # Every scripted model call costs 7 prompt and 3 completion tokens.
    assert reviewed["prompt_tokens"] - waived["prompt_tokens"] == 7
    assert reviewed["completion_tokens"] - waived["completion_tokens"] == 3


def test_a_review_that_was_owed_and_did_not_run_is_visible(caplog):
    """The opposite of a waived review, and it must not look the same.

    Same absence of a verdict, opposite meaning: here the Stufe promised
    verification and the run could not deliver it.
    """
    llm = StructuredScriptedLLM([_text_turn("Die Lage ist ruhig.")], [])

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no review today")

    llm.complete_structured = refuse  # type: ignore[method-assign]
    client = make_client(llm)
    with client, caplog.at_level("WARNING", logger="inqtrix"):
        run_id = _run(client, overrides={"tier": "gruendlich"})
        # The review phase failed, and the review's line names the reason.
        assert _review_states(client, run_id) == ["active", "failed"]
        assert _review_templates(client, run_id)[-1] == "kernel_review_failed"
        assert _outcome_reviews(client, run_id) == ["unavailable"]
        # The record under the answer names the reason too, not only the
        # line in the work log.
        (record,) = _outcome_records(client, run_id)
        assert record["unavailable_reason"] == "failed"
        assert record["summary"] == "Prüfung gescheitert, Ergebnis ungeprüft"
        assert _waived_lines(client, run_id) == []
        assert _activity_rows(client, run_id) == []
    # The log names the reason, the transport and the length of what the review left instead of a
    # verdict, never that text.
    (warning,) = [record.getMessage() for record in caplog.records if "owes a review pass" in record.getMessage()]
    assert "reason=failed" in warning and "transport=" in warning and "detail_chars=" in warning

def _review_templates(client, run_id: str) -> list[str]:
    """The templates of the review's transcript lines, in the order sent."""
    events = client.get(
        f"/v1/runs/{run_id}/events", params={"format": "json"}
    ).json()["data"]
    return [line["template_key"] for line in review_lines(rows(events))]


def test_a_failed_review_names_no_role_that_never_ran():
    """A failure line must describe what actually happened.

    The review has two transports; naming the role in every failure
    reports a child run to a reader who never had one, so the line names
    the reason by a template the desk words transport-neutrally. Every
    reason also needs a template of its own: a line without one is not sent.
    """
    from inqtrix.agents.work_profiles import (
        WORK_RESULT_BUDGET_EXHAUSTED,
        WORK_RESULT_MISSING,
        WORK_RESULT_SCHEMA_INVALID,
    )
    from inqtrix.harness.contracts.narration import NARRATION_TEMPLATES

    llm = StructuredScriptedLLM([_text_turn("Die Lage ist ruhig.")], [])

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no review today")

    llm.complete_structured = refuse  # type: ignore[method-assign]
    client = make_client(llm)
    with client:
        run_id = _run(client, overrides={"tier": "gruendlich"})
        assert _review_templates(client, run_id)[-1] == "kernel_review_failed"

    # Every reason the pass can end on has a template of its own.
    reasons = {
        "failed",
        "context",
        WORK_RESULT_MISSING,
        WORK_RESULT_SCHEMA_INVALID,
        WORK_RESULT_BUDGET_EXHAUSTED,
    }
    for reason in reasons:
        assert f"kernel_review_{reason}" in NARRATION_TEMPLATES, reason


def test_each_attached_rule_is_judged_on_its_own_and_reads_by_its_title():
    """A rule the user attached is a criterion of the review, one per rule.

    The review reads it by its marker; the run's record names it by the
    title its pill showed, in the reader's language, and the line under
    the question says the review judges rule by rule.
    """
    import asyncio

    verdict = DeepReviewVerdict.model_validate({
        "complete": True, "grounded": True, "contradictions_named": True,
        "findings": [], "not_checked": [],
        "criteria": [{"index": 1, "met": False, "kind": "output_requirement",
                      "gap": "Abschnitt 12 fehlt."}],
    })
    llm = StructuredScriptedLLM([_text_turn("Die Lage ist ruhig.")], [verdict])
    client = make_client(llm)
    with client:
        rule = asyncio.run(client.container.prompt_template_service.create(
            {"title": "Executive Briefing", "label": "briefing", "category": "instruction",
             "content_markdown": "Gliedere in zwölf Abschnitte.", "visibility": {"agent": True}},
            tenant_id="default", owner_user_id=None,
        ))
        response = client.post("/v1/runs", json={
            "question": "Wie ist die Lage?", "mode": "agent_kernel", "autonomy": "autonomous",
            "agent_overrides": {"tier": "gruendlich"}, "report_rule_ids": [rule.id],
        })
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        summary = wait_status(client, run_id, {"completed", "failed"}, timeout=30)
        assert summary["status"] == "completed", summary
        [review] = _reviews(llm)
        assert "Attached rule 1 of 1, [Rule: briefing] at revision 1" in review["prompt"]
        events = client.get(f"/v1/runs/{run_id}/events", params={"format": "json"}).json()["data"]
        [attached] = [item["data"] for item in events if item["type"] == "inqtrix.agent.requirement.attached"]
        assert attached["review"] == "per_rule"
        lines = [
            line["text"]
            for item in events if item["type"] == "inqtrix.agent.outcome"
            for line in item["data"]["lines"]
        ]
        assert "Kriterium offen: Regel „Executive Briefing“ (Rev. 1) — Abschnitt 12 fehlt." in lines
