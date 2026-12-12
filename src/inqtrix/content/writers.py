"""Who saved a library record's current version: a kind relative to its owner, never a person.

Skills and library rules both record the writer of their current version in
``updated_by_user_id``: the owner on create, the signed-in user on update. A
recipient with an edit grant may rewrite the text, so a record whose owner did
not save its current version carries text the owner may never have seen.
"""

from __future__ import annotations

import uuid
from typing import Literal

LastEditor = Literal["owner", "other_user", "unknown"]
"""Who saved a record's current version, as a kind relative to its owner."""


def last_editor_kind(
    owner_user_id: uuid.UUID | None, updated_by_user_id: uuid.UUID | None
) -> LastEditor | None:
    """Who saved the current version of a record with these two ids, as a kind.

    The stored writer is compared with the owner each time, so the owner's
    version stays the owner's only for that owner. ``None`` for an ownerless
    record; ``"unknown"`` when the record names no writer: it was saved before
    writers were recorded, or the writer's account was erased. That says
    nothing about whether the owner agreed to the version.
    """
    if owner_user_id is None:
        return None
    if updated_by_user_id is None:
        return "unknown"
    return "owner" if updated_by_user_id == owner_user_id else "other_user"
