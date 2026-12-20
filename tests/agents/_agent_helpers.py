"""Helpers several agent test modules share.

The English-prompt check every prompt pin uses, one skill created through
the skill service the way a client creates it, the run-store read the
canvas tools ask before they reach a session document, a read of
retained evidence as the generated tool makes it, and the review's
transcript lines with the words its closing line names.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from inqtrix.exceptions import RunNotFound

# Words that only occur in German instructions; an English prompt that
# carries one of them has a German sentence in it.
GERMAN_INSTRUCTION_TOKENS = (
    "Du ",
    "Werkzeug",
    "Nutzer",
    "Rueckfrage",
    "Belege",
    "Antwort",
    " nicht ",
    " und ",
    "keine ",
    "fuer ",
    "Auftrag:",
)


def _assert_english(text: str) -> None:
    hits = [token for token in GERMAN_INSTRUCTION_TOKENS if token in text]
    assert not hits, f"German instruction tokens in prompt: {hits}"


SKILL_PAYLOAD = {
    "label": "sprechzettel",
    "title": "Sprechzettel",
    "description": "Kompakter Sprechzettel.",
    "when_to_use": "Fuer Termine.",
    "instructions_markdown": (
        "Erstelle einen Sprechzettel fuer {{anlass}} mit Blick auf "
        "{{publikum}}."
    ),
    "clarification_points": [
        {
            "name": "anlass",
            "question": "Fuer welchen Anlass?",
            "options": [
                {"label": "Vorstandssitzung"},
                {"label": "Kundentermin"},
            ],
            "required": True,
            "default_assumption": "Interner Termin",
        },
        {
            "name": "publikum",
            "question": "Wer ist das Publikum?",
            "options": [],
            "required": False,
            "default_assumption": "Fachpublikum",
        },
    ],
    "deliverable": "",
    "requires_plan": "never",
    "invocation": "model_allowed",
}


def _create_skill(client, **overrides) -> str:
    payload = {**SKILL_PAYLOAD, **overrides}
    service = client.container.skill_service
    record = asyncio.run(
        service.create(payload, tenant_id="default", owner_user_id=None)
    )
    return record.id


class VisibleRuns:
    """A run store whose single-run read admits exactly the named runs.

    The canvas tools reach a session document only when the run anchoring it
    may be seen; every other run is refused as absent, like the real store's
    visibility test.
    """

    def __init__(self, *run_ids: str) -> None:
        self._run_ids = set(run_ids)

    def get(self, run_id: str, *, visible_to: Any = None) -> dict[str, Any]:
        if run_id not in self._run_ids:
            raise RunNotFound(run_id)
        return {"run_id": run_id}

    async def aget(self, run_id: str, *, visible_to: Any = None) -> dict[str, Any]:
        """The awaited read, as the artifact port of a segment asks it."""
        return self.get(run_id, visible_to=visible_to)


class AwaitedRunReads:
    """The awaited single-run reads of a test run store, answered by its plain ones.

    The evidence store and the session context read runs on the loop and await them; a test store
    that only has the plain reads takes them in with this mixin, and an
    override of a plain read is what the awaited one answers.
    """

    async def aget(self, run_id: str, *, visible_to: Any = None) -> dict[str, Any]:
        return self.get(run_id, visible_to=visible_to)

    async def alist_session_runs(self, session_id: str, *, visible_to: Any = None) -> list[dict[str, Any]]:
        return self.list_session_runs(session_id, visible_to=visible_to)

    async def aresult(self, run_id: str, *, visible_to: Any = None) -> dict[str, Any]:
        return self.result(run_id, visible_to=visible_to)


async def aread_selection(deps: Any, **selection: str) -> dict[str, Any]:
    """A read of retained evidence as the generated tool makes it, without the tool's text, on the caller's loop.

    The kernel resolves the selection's origins, the evidence store reads what
    they retained, and the kernel hands that over before the selection is read.
    """
    from inqtrix.agents.kernel.evidence_read import (
        KernelEvidencePort,
        read_registered_evidence,
        selection_origins,
    )

    origins = selection_origins(deps, **selection)
    retained = await KernelEvidencePort(deps).read_view(None, run_ids=origins)
    return await read_registered_evidence(
        deps, **selection, ledgers=retained.ledgers, unavailable=retained.unavailable,
    )


def read_selection(deps: Any, **selection: str) -> dict[str, Any]:
    """:func:`aread_selection` for a test without a running loop, on a configured loop of its own."""
    from tests._process_loop import run_on_configured_loop

    return run_on_configured_loop(aread_selection(deps, **selection))


async def awaited(value: Any) -> Any:
    """An awaited step of the kernel that a test answers at once with *value*."""
    return value


def event_recorder(events: list[tuple[str, dict[str, Any]]]) -> Callable[[str, dict[str, Any]], Awaitable[None]]:
    """An awaited event sink that appends ``(kind, payload)`` to *events*, as the segment sends on the process loop."""

    async def aemit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    return aemit


def record_events(deps: Any, events: list[tuple[str, dict[str, Any]]]) -> Any:
    """Let both event sinks of *deps* append ``(kind, payload)`` to *events*, in the order sent; returns *deps*.

    The segment sends on the process loop (``aemit``) and the review pass from the transition lane (``emit``).
    """

    def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    deps.event_sink, deps.aevent_sink = emit, event_recorder(events)
    return deps


def review_lines(events: Sequence[tuple[str, Mapping[str, Any]]]) -> list[Mapping[str, Any]]:
    """The review pass's transcript lines among *events* (``(type, payload)``), in the order sent."""
    return [
        payload for kind, payload in events
        if kind == "inqtrix.agent.narration" and payload.get("narration_id") == "kernel_deep_review"
    ]


def closing_review_words(events: Sequence[tuple[str, Mapping[str, Any]]]) -> str:
    """What the review's last line says to a reader: the summary of the outcome record it names.

    The closing line after a verdict carries no words of its own; it names the run's
    outcome record, and the desk words the line from that record.
    """
    closing = [line for line in review_lines(events) if line["final"]][-1]
    assert (closing["kind"], closing["template_key"]) == ("finding", "kernel_review_finished"), closing
    named = {ref["key"] for ref in closing["related"] if ref["kind"] == "entity"}
    return [
        payload["summary"] for kind, payload in events
        if kind == "inqtrix.agent.outcome" and payload["outcome_id"] in named
    ][-1]


def rows(events: Sequence[Mapping[str, Any]]) -> list[tuple[str, Mapping[str, Any]]]:
    """A run's event rows as the JSON page delivers them, as ``(type, payload)``."""
    return [(event["type"], event.get("data") or {}) for event in events]
