"""The markers a tool result or a note of the server carries for the kernel to read back when it replays a
transcript.

An operation or a turn hook writes them; the kernel finds them again on resume, in compaction and in the
review. One definition here, so writer and readers cannot drift apart.
"""

from __future__ import annotations

SKILL_LOADED_MARKER = "[skill_loaded:{skill_id}@{revision}]"
"""Machine-readable first line of a successful ``load_skill`` result.

The kernel reads it back on resume to apply the skill's tool list again, at the revision it was loaded in.
"""

SKILL_LOADED_PREFIX = SKILL_LOADED_MARKER.split("{", 1)[0]
"""The marker's fixed start, which a reader matches."""

SKILL_INPUTS_RESOLVED_MARKER = "[skill_inputs_resolved]"
"""The line before a skill block whose inputs are resolved; human-readable, never a trust anchor."""

SKILL_INPUTS_RESOLVED_FLAG = "inqtrix_skill_inputs_resolved"
"""The flag of the note that carries the block of the skills a run was started with: the trust anchor.

Only the server sets a message flag; a user's words reach the transcript as content alone. So the marker
text in a user's message can neither stop the inputs from being asked nor pass a block to the review as
the server's.
"""
