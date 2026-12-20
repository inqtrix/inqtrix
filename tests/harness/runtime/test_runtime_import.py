"""The composition root asks whether the agent runtime is installed before it loads any of it.

Without the ``agent`` extra a server keeps running and leaves the kernel off with a warning
(``kernel_gate_reason="harness_required"``). That holds only while the module it asks imports
nothing of the framework, and the package around it neither.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

WITHOUT_EXTRA = textwrap.dedent(
    """
    import importlib.abc
    import sys


    class WithoutAgentExtra(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in {"langchain", "langchain_core"}:
                raise ImportError(f"No module named {name!r}")
            return None


    sys.meta_path.insert(0, WithoutAgentExtra())
    from inqtrix.harness.runtime.graph_build import runtime_available

    print(runtime_available())
    """
)


def test_the_graph_builder_answers_without_the_agent_extra() -> None:
    result = subprocess.run(
        [sys.executable, "-I", "-c", WITHOUT_EXTRA], capture_output=True, text=True, check=False, timeout=120
    )

    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "False"
