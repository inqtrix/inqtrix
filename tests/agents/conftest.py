"""Fixtures for every test of the agents: no test leaves a kernel segment bound for the next one."""

from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _kernel_binding_released() -> Iterator[None]:
    """Release the kernel binding after each test, whoever bound it.

    A helper that binds a segment may serve tests in other files, so the release sits here,
    where every one of them passes, and not beside the helper.
    """
    yield
    from inqtrix.agents.kernel.deps import set_kernel_deps

    set_kernel_deps(None)
