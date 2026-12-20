"""What the kernel still does around ``evidence.read``: the selection a call names, and the text of what it reads."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from inqtrix.agents.kernel.deps import KernelDeps, named_tools
from inqtrix.agents.kernel.projections.common import _fail_call, _coverage_artifact, _window_coverage
from inqtrix.harness.contracts.untrusted_content import untrusted_fence as _untrusted_fence


def evidence_input(deps: KernelDeps, tool_call_id: str, args: Mapping[str, Any]) -> Mapping[str, object] | str:
    """The selection a read names and the other runs its evidence comes from; or why it is not readable.

    The kernel resolves the selection against its own ledger; the evidence
    store then reads only what those runs retained.
    """
    from inqtrix.agents.kernel.evidence_read import selection_origins

    reference_id = str(args.get("reference_id") or "").strip()
    query_id = str(args.get("query_id") or "").strip()
    try:
        origins = selection_origins(deps, reference_id=reference_id, query_id=query_id)
    except ValueError as exc:
        return f"Evidence selection not readable: {exc}"
    return {
        "reference_id": reference_id,
        "query_id": query_id,
        "offset": args.get("offset", 0),
        "content_hash": str(args.get("content_hash") or ""),
        "origin_run_ids": origins,
    }


async def evidence_read_text(deps: KernelDeps, output: Any) -> tuple[str, Mapping[str, object]]:
    """What the model reads of one window of the run's evidence, and the coverage it records.

    What the store read is handed to the run first, so that every label the
    text shows exists; the window is then rendered from what the run holds.

    Raises:
        ToolCallFailed: The selection or the window is not readable; the call fails in its words.
    """
    from inqtrix.agents.kernel.evidence_read import (
        evidence_read_window,
        read_registered_evidence,
    )

    reference_id, query_id = output.reference_id, output.query_id
    try:
        result = await read_registered_evidence(
            deps, reference_id=reference_id, query_id=query_id,
            ledgers=output.ledgers, unavailable=output.unavailable,
        )
        page = evidence_read_window(result, offset=output.offset, content_hash=output.content_hash)
    except ValueError as exc:
        # The same words as a selection the preparation refuses, and the same end: a failed call.
        _fail_call(f"Evidence selection not readable: {exc}")
    unavailable = result.get("unavailable_origins", [])
    status = (
        f"{len(unavailable)} origin(s) no longer available; "
        "no complete provenance check."
        if unavailable else "Existing evidence selection; no new web search."
    )
    notes = [status, (
        f"Reading range: [{page['offset']}, {page['end']}) of "
        f"{page['total_chars']} characters in the evidence document "
        "(Unicode code points; start inclusive, end exclusive)."
    )]
    if page["offset"] == 0 and page["next_offset"] is None:
        notes.append("The whole selection is contained in this answer.")
    else:
        notes.append("Partial excerpt of the selection; do not treat it as read completely.")
    if page["next_offset"] is not None:
        selection = (
            {"reference_id": reference_id} if reference_id
            else {"query_id": query_id} if query_id else {}
        )
        continuation = {**selection, "offset": page["next_offset"], "content_hash": page["content_hash"]}
        notes.append(
            named_tools("Read further parts when needed with {tool:evidence.read} and exactly these arguments: ", deps)
            + json.dumps(continuation, ensure_ascii=False)
        )
    elif page["offset"]:
        notes.append("End of the selection; the previous parts still belong to it.")
    # Explicit drill-in reads must reach the next model call, just like an
    # archive section read. The bounded window replaces recursive offload.
    selection_id = reference_id or query_id
    coverage = (
        _coverage_artifact(_window_coverage(
            "retained_evidence", selection_id, str(page["content_hash"]),
            page["offset"], page["end"], page["total_chars"],
        ))
        if selection_id else {}
    )
    return "\n\n".join(notes) + "\n\n" + _untrusted_fence(page["content"], "retained-evidence"), coverage
