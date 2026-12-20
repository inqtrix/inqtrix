"""Generation-gated frame authorization for long-lived SSE streams.

One shared gate for the run, indexing and bundled event streams, so they
cannot drift apart the way hand-copied ``_authorized_frame`` closures do;
the same goes for the check that the live credential still names the
viewer a stream was admitted for (:func:`live_user_context`).
A decision holds for one short window (:data:`DECISION_WINDOW_SECONDS`):
the frames inside it pass without a read. The first frame past it reads
the user's commit-ordered authorization generation — one indexed SELECT
inside one short tenant transaction (checkout, role/tenant setup, SELECT,
commit) — and re-runs the FULL authoritative chain (credential resolver,
user context, resource visibility: three such transactions plus a
run-store read) only when the generation moved or a bounded time ceiling
elapsed. The generation is a HINT, never a decision: over-invalidation
merely re-runs the chain.

The time ceiling is part of the security contract, not a fallback:
session EXPIRY writes no mutation and therefore bumps nothing, so the
ceiling is the guaranteed upper bound for it (and for any future
under-invalidation). Principals without a generation (api-key mode,
memory identity backend) run the full chain at every decision, once per
window — never a silently weaker check.

A revocation therefore reaches a flowing stream at most one window plus
one frame after it commits. A quiet stream decides at its keepalive,
long after its last window ended.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Awaitable, Callable

from fastapi import HTTPException, Request

from inqtrix.auth.principal import Principal, UserContext, resolve_live_principal

if TYPE_CHECKING:
    from inqtrix.auth.permissions import AuthorizationService

log = logging.getLogger(__name__)

# Guaranteed upper bound between FULL authorization re-checks on a quiet
# generation. Sized for the un-bumped paths (session expiry): well below
# a minute, well above the per-frame cadence the generation replaces.
FULL_CHECK_CEILING_SECONDS = 30.0

DECISION_WINDOW_SECONDS = 0.25
"""How long a stream's gate keeps its last decision: the frames inside the window pass without a read.

A flowing stream costs at most four decisions a second however many frames it sends, and a revocation
reaches it within this window plus one frame, well within the second the streams promise.
"""

_SAME_VIEWER = ("user_id", "kind", "tenant_id", "session_id", "pat_id", "scopes")
"""What a stream's live principal keeps from the one it was admitted for; another value is another viewer."""


async def live_user_context(
    principal_dependency: Callable[..., object],
    request: Request,
    admitted: Principal,
    permissions: "AuthorizationService",
) -> UserContext | None:
    """The user context the request's credential holds now, for the viewer the stream was admitted for.

    Raises:
        fastapi.HTTPException: The credential no longer resolves, or it names another viewer now.
    """
    current = await resolve_live_principal(principal_dependency, request)
    if any(getattr(current, name) != getattr(admitted, name) for name in _SAME_VIEWER):
        raise HTTPException(status_code=401, detail="The stream's credential names another viewer.")
    return await permissions.resolve_user_context(current)


def viewer_frame_gate(
    permissions: "AuthorizationService",
    admitted: Principal,
    full_check: Callable[[], Awaitable[bool]],
) -> "GenerationGatedFrameAuthorization":
    """The frame gate of a stream admitted for *admitted*: its authorization generation as the hint.

    A principal without a user has no generation and runs *full_check* at every decision.
    """
    user_id = admitted.user_id
    return GenerationGatedFrameAuthorization(
        full_check=full_check,
        read_generation=(
            (lambda: permissions.authorization_generation(tenant_id=admitted.tenant_id, user_id=user_id))
            if user_id is not None
            else None
        ),
    )


class GenerationGatedFrameAuthorization:
    """Per-stream gate: a decision per window, cheap generation hint, bounded full re-checks."""

    def __init__(
        self,
        *,
        full_check: Callable[[], Awaitable[bool]],
        read_generation: Callable[[], Awaitable[int | None]] | None,
        ceiling_seconds: float = FULL_CHECK_CEILING_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._full_check = full_check
        self._read_generation = read_generation
        self._ceiling_seconds = float(ceiling_seconds)
        self._clock = clock
        self._last_generation: int | None = None
        self._next_full_check = 0.0
        self._decided_until = 0.0
        self._warned_read_failure = False

    async def allowed(self) -> bool:
        """Authorize one frame; False ends the stream."""
        started = self._clock()
        if started < self._decided_until:
            return True
        if not await self._decide():
            return False
        # The window counts from before the decision, so the decision it keeps is never older than the window.
        self._decided_until = started + DECISION_WINDOW_SECONDS
        return True

    async def _decide(self) -> bool:
        """A new decision: the generation as the hint, the full chain where the hint does not suffice."""
        if self._read_generation is None:
            return await self._full_check()
        try:
            generation = await self._read_generation()
        except Exception:  # noqa: BLE001 — degrade to the FULL check, loudly
            # A failing hint must never fail the stream on its own, and
            # never silently weaken the check either: the authoritative
            # chain decides. Warn once per stream, not per decision.
            if not self._warned_read_failure:
                self._warned_read_failure = True
                log.warning(
                    "Generation read for frame authorization failed; using the full "
                    "authorization path for every decision.",
                    exc_info=True,
                )
            return await self._full_check()
        if generation is None:
            # No generation for this principal (api-key, memory backend):
            # the full chain makes every decision.
            return await self._full_check()
        now = self._clock()
        if (
            generation == self._last_generation
            and now < self._next_full_check
        ):
            return True
        # The generation is read BEFORE the full chain runs: a mutation
        # committing in between bumps the value again and the next decision
        # re-checks — nothing is lost to the ordering.
        if not await self._full_check():
            return False
        self._last_generation = generation
        self._next_full_check = now + self._ceiling_seconds
        return True
