"""Reads that the actor of a segment and the run's owner must both pass.

A segment that another editor continues reads only what the editor and the
run's owner may both read. A session canvas document carries no subject of
its own; the run that anchors it does. So a segment reads, revises or lists a
session document only when both subjects may see that run. The run store's
``get`` is the test of seeing: the owner predicate or an accepted share
admits a run, and a refusal looks like absence.

In the owner's own segment, in a run without a recorded owner and in the
anonymous or static modes there is one subject only (:data:`SAME_AS_ACTOR`).
An owner whose visibility could not be resolved fails closed
(:data:`OWNER_UNRESOLVED`), and so does a segment without a run store.
"""

from __future__ import annotations

import logging
from typing import Any

from inqtrix.exceptions import RunNotFound

log = logging.getLogger(__name__)


class _Subject:
    """A named marker for the owner's visibility slot."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __repr__(self) -> str:
        return self._name


SAME_AS_ACTOR: Any = _Subject("SAME_AS_ACTOR")
"""The segment has one subject: the actor is the owner, or there is no owner."""

OWNER_UNRESOLVED: Any = _Subject("OWNER_UNRESOLVED")
"""The owner differs from the actor, but their visibility is unknown."""


def segment_subjects(actor_visible_to: Any, owner_visible_to: Any) -> tuple[Any, ...] | None:
    """Whose sight a read of the segment must pass, or ``None`` where it fails closed.

    Args:
        actor_visible_to: The segment actor's visibility context.
        owner_visible_to: The owner's visibility context,
            :data:`SAME_AS_ACTOR` or :data:`OWNER_UNRESOLVED`.

    Returns:
        The actor's context, followed by the owner's where it differs;
        ``None`` for an owner whose visibility is unknown.
    """
    if owner_visible_to is OWNER_UNRESOLVED:
        return None
    if owner_visible_to is SAME_AS_ACTOR or owner_visible_to is actor_visible_to:
        return (actor_visible_to,)
    return (actor_visible_to, owner_visible_to)


def run_visible_to_both(
    run_store: Any,
    run_id: str,
    *,
    actor_visible_to: Any,
    owner_visible_to: Any,
) -> bool:
    """Whether the actor and the owner may both see ``run_id``.

    Args:
        run_store: The run store's sync surface; ``None`` fails closed.
        run_id: The run that anchors the document.
        actor_visible_to: The segment actor's visibility context.
        owner_visible_to: The owner's visibility context,
            :data:`SAME_AS_ACTOR` or :data:`OWNER_UNRESOLVED`.

    Returns:
        ``True`` only when every subject's read of the run succeeds. A
        refusal, an unknown owner and a failed check all return ``False``.
    """
    subjects = segment_subjects(actor_visible_to, owner_visible_to)
    if run_store is None or subjects is None:
        return False
    for visible_to in subjects:
        try:
            run_store.get(run_id, visible_to=visible_to)
        except RunNotFound:
            return False
        except Exception as exc:  # noqa: BLE001 — a failed check hides, never reveals
            log.warning(
                "Visibility of run %s could not be checked (error_type=%s); "
                "its documents stay hidden in this segment.",
                run_id,
                type(exc).__name__,
            )
            return False
    return True


async def arun_visible_to_both(
    run_store: Any,
    run_id: str,
    *,
    actor_visible_to: Any,
    owner_visible_to: Any,
) -> bool:
    """The awaited form of :func:`run_visible_to_both`, over the store's async read."""
    subjects = segment_subjects(actor_visible_to, owner_visible_to)
    if run_store is None or subjects is None:
        return False
    for visible_to in subjects:
        try:
            await run_store.aget(run_id, visible_to=visible_to)
        except RunNotFound:
            return False
        except Exception as exc:  # noqa: BLE001 — a failed check hides, never reveals
            log.warning(
                "Visibility of run %s could not be checked (error_type=%s); "
                "its documents stay hidden in this segment.",
                run_id,
                type(exc).__name__,
            )
            return False
    return True
