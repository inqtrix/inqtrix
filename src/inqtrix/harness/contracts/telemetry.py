"""The names one operation call writes on its span: standard library only."""

INQTRIX_TOOL_CAPABILITY = "inqtrix.tool.capability"
"""The operation the call ran."""

INQTRIX_OPERATION_PURPOSE = "inqtrix.operation.purpose"
"""Why the host made a call on its own, such as the collection listing of an approval card."""

INQTRIX_TOOL_FAILURE_CODE = "inqtrix.tool.failure_code"
"""Why the call failed: its dotted domain code, or else its category."""

INQTRIX_TOOL_SPEC_VERSION = "inqtrix.tool.spec_version"
"""The version of the operation's declaration the call ran against."""

INQTRIX_TOOL_GUARD = "inqtrix.tool.guard"
"""The guard that refused the call before it started."""

INQTRIX_PROGRESS_PREFIX = "inqtrix.progress."
"""What a call or a phase without an event path reports of its progress, on its span: its ``stage``, ``done``,
``total`` and ``unit``, each fact as ``facts.<fact>``, and its warning codes as ``warnings``."""
