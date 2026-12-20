"""Test tools of the kernel that ship with the library: no test framework is imported here."""

from inqtrix.harness.contracts.events import MODEL_RECOVERY_EVENT

PROBE_EVENT = MODEL_RECOVERY_EVENT
"""The type a check sends where any durable event of a run will do: one the harness keeps sending, whose
payload is open, and that no reader of a run reads for itself, so a probe changes nothing a run shows."""
