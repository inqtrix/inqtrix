"""A test that binds a kernel segment leaves no binding for the test after it.

The two tests run in their order in this file: the first binds a segment and does not release it,
the second starts unbound.
"""

from __future__ import annotations

from types import SimpleNamespace

from inqtrix.agents.kernel.deps import bound_kernel_deps, set_kernel_deps


def test_a_test_binds_a_segment_and_leaves_it_bound():
    set_kernel_deps(SimpleNamespace(run_id="run_bound_by_an_earlier_test"))  # type: ignore[arg-type]

    assert bound_kernel_deps() is not None


def test_the_next_test_starts_without_a_binding():
    assert bound_kernel_deps() is None
