"""Cancellation and source authority are checked before reaching provider admission."""

from __future__ import annotations

import threading

import pytest

from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.harness.contracts.errors import AgentCancelled, AuthorizationRevoked
from tests._process_loop import run_on_configured_loop


def _boundary(*, stopped: bool, revoked: bool) -> KernelDeps:
    deps = KernelDeps(
        run_id="run_order", control=None, platform=None, llm=None, model=None, reasoning_effort=None, timeout=1,
    )
    deps.cancel_token = threading.Event()
    if stopped:
        deps.cancel_token.set()

    async def authority() -> None:
        if revoked:
            raise AuthorizationRevoked("A source the run read is no longer authorized.")

    deps.acheck_source_authority = authority  # type: ignore[method-assign]
    return deps


@pytest.mark.parametrize(
    ("stopped", "revoked", "expected"),
    [(True, True, AgentCancelled), (False, True, AuthorizationRevoked)],
)
def test_the_boundary_stops_before_checking_a_revoked_source(stopped, revoked, expected):
    with pytest.raises(Exception) as caught:
        run_on_configured_loop(_boundary(stopped=stopped, revoked=revoked).acheck_abort())

    assert type(caught.value) is expected
