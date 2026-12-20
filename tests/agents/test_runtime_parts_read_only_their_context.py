"""The runtime's parts read their segment only through the segment's context.

The runtime knows nothing of the product: each part reads the route, the counters, the catalog's
words and the product's services through the segment's context, and the product only through the
protocol the contracts declare for it. A read of the product's state behind that protocol, or of
the context variable the kernel once bound, would tie the runtime to the product again.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

pytest.importorskip("langchain")

from inqtrix.harness.contracts.segments import SegmentProduct  # noqa: E402

RUNTIME = Path(__file__).resolve().parents[2] / "src" / "inqtrix" / "harness" / "runtime"
PARTS = tuple(sorted(path.relative_to(RUNTIME).as_posix() for path in RUNTIME.rglob("*.py")))
"""Every module of the runtime, found on disk: a new module is read from its first day."""

PRODUCT_READERS = frozenset({
    "compaction.py",
    "middleware/approval.py",
    "middleware/child_batch.py",
    "middleware/sufficiency.py",
    "middleware/tool_budget.py",
    "recovery.py",
    "segment.py",
    "stream.py",
})
"""The parts known to call the product: the scan must find each, so it cannot pass by reading nothing."""


def _protocol_members() -> set[str]:
    members = {name for name, _ in inspect.getmembers(SegmentProduct) if not name.startswith("_")}
    return members | {name for name in SegmentProduct.__annotations__ if not name.startswith("_")}


def _product_reads(tree: ast.AST) -> set[str]:
    """What a module reads of the product: on ``….product`` and on a name bound to it."""
    bound = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "product"
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    return {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and (
            (isinstance(node.value, ast.Attribute) and node.value.attr == "product")
            or (isinstance(node.value, ast.Name) and node.value.id in bound)
        )
    }


@pytest.mark.parametrize("part", PARTS)
def test_the_part_reads_no_context_variable(part):
    tree = ast.parse((RUNTIME / part).read_text(encoding="utf-8"))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names}

    # The product's helpers over its deps (the names of its catalog) are reads of the product behind its protocol.
    assert not names & {"kernel_deps", "bound_kernel_deps", "KernelDeps", "named_tools"}


@pytest.mark.parametrize("part", PARTS)
def test_the_part_reads_the_product_only_through_its_protocol(part):
    read = _product_reads(ast.parse((RUNTIME / part).read_text(encoding="utf-8")))

    assert read <= _protocol_members(), sorted(read - _protocol_members())


def test_the_scan_finds_every_part_that_calls_the_product():
    found = {part for part in PARTS if _product_reads(ast.parse((RUNTIME / part).read_text(encoding="utf-8")))}

    assert len(PARTS) >= 18
    assert PRODUCT_READERS == found, sorted(PRODUCT_READERS ^ found)
