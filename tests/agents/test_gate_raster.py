"""The kernel's gates decide as the frozen raster holds: every tool, every mode, a fixed matrix.

Each cell pins whether a call may ask for approval. A document analysis asks in strict mode
when it can run. A turn that would start several child calls or ask a question holds the
analysis before approval, so no approval card promises work the turn cannot start.
"""

from __future__ import annotations

import json
from pathlib import Path

from inqtrix.harness.runtime.middleware.approval import decided_as_shown
from tests._catalog import gate_table
from tests.agents import gate_raster

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "gate_decisions.json"


def test_every_gate_decides_as_the_frozen_raster_holds():
    frozen = json.loads(FIXTURE.read_text(encoding="utf-8"))
    tools = gate_raster.kernel_tool_names()

    # Asked as the graph asks: behind the rule of the approval card, which leaves a call alone
    # while no turn is being resumed.
    current = gate_raster.decisions(lambda mode: decided_as_shown(gate_table(mode)), tools)

    assert current["cells_per_tool"] == frozen["cells_per_tool"] == 256
    assert set(current["decisions"]) == set(frozen["decisions"]) == set(gate_raster.MODES)
    for mode in gate_raster.MODES:
        assert set(current["decisions"][mode]) == set(frozen["decisions"][mode]), mode
        for tool in tools:
            now, then = current["decisions"][mode][tool], frozen["decisions"][mode][tool]
            changed = [
                label
                for (label, *_rest), new, old in zip(gate_raster.cells(tool), now, then, strict=True)
                if new != old
            ]
            assert not changed, (mode, tool, changed[:5], len(changed))
