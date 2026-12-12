"""The error contract of an operation: one closed list of codes and the text a failure shows the model.

A failure reaches the model as plain text that starts with one of
:data:`SOURCE_TOOL_FAILURE_PREFIXES`; the checkpoint rehydration, the tool span and
the transcript recognise a failed call by that start alone. :meth:`OperationError.model_text`
is the one place that writes such a text, word for word as the tools wrote it before
the contract existed.
"""

from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    """Why an operation did not succeed; a closed list, widened only with a contract bump."""

    POLICY_DENIED = "policy_denied"
    APPROVAL_REQUIRED = "approval_required"
    INVALID_INPUT = "invalid_input"
    RESOURCE_UNAVAILABLE = "resource_unavailable"
    REVISION_CONFLICT = "revision_conflict"
    CANCELLED = "cancelled"
    PROVIDER_TRANSIENT = "provider_transient"
    PROVIDER_PERMANENT = "provider_permanent"
    BUDGET_EXHAUSTED = "budget_exhausted"
    OUTCOME_UNKNOWN = "outcome_unknown"
    INVALID_RESULT = "invalid_result"
    AUTHORIZATION_REVOKED = "authorization_revoked"


SOURCE_TOOL_FAILURE_PREFIXES: tuple[str, ...] = (
    "Tool unavailable:",
    "Tool error",
    "Tool blocked:",
)
"""How every failure text starts. A result that starts with one of these is a failed
call; a successful result may quote the words anywhere else.

Its readers: the checkpoint rehydration does not count such a result as a source
use (the live counter only counts a successful call), the tool span records the
outcome ``failed`` at WARNING, and the transcript settles the row as failed."""

RESTRICTION_NOTE = "Mention this restriction in the answer."
"""The sentence that ends a refusal, so that the answer names what the run could not do."""


_CONFLICT_NAMES = frozenset({"cursor_changed", "patch_already_decided"})
_INVALID_NAMES = frozenset({"wrong_target", "read_required"})
_POLICY_NAMES = frozenset({"protected_content", "collaboration_document"})


def domain_error_code(detail_code: str) -> ErrorCode:
    """The category of a dotted domain code, such as ``editor.wrong_target``.

    A missing or unavailable resource, and a scan that stalled, is unavailable; a
    changed version, a moved cursor or a decided patch is a conflict; an invalid
    argument, a wrong target or a read the call needs first is invalid input; and
    protected content, or a proposal to a document in collaboration mode, is a
    policy denial. A code no rule names is unavailable. A revoked authority is
    never a domain code: it ends the run.
    """
    name = detail_code.rsplit(".", 1)[-1]
    if name.endswith(("not_found", "_unavailable", "scan_stalled")):
        return ErrorCode.RESOURCE_UNAVAILABLE
    if name.endswith(("version_changed", "revision_conflict")) or name in _CONFLICT_NAMES:
        return ErrorCode.REVISION_CONFLICT
    if "invalid" in name or name in _INVALID_NAMES:
        return ErrorCode.INVALID_INPUT
    if name in _POLICY_NAMES:
        return ErrorCode.POLICY_DENIED
    return ErrorCode.RESOURCE_UNAVAILABLE


def restriction_text(detail_code: str, message: str) -> str:
    """The text of a refusal that carries a dotted domain code, such as ``editor.wrong_target``.

    Args:
        detail_code: The domain code the model reads in parentheses.
        message: The English reason.
    """
    return f"Tool error ({detail_code}): {message} {RESTRICTION_NOTE}"


class OperationError(Exception):
    """An operation's failure, with the code its callers act on.

    Args:
        code: The category from :class:`ErrorCode`.
        message: The English reason, as the model and the logs read it.
        detail_code: The dotted domain code, kept word for word in the model text.
        http_status: The status an HTTP caller answers with.
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        detail_code: str = "",
        http_status: int = 400,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail_code = detail_code
        self.http_status = http_status

    @classmethod
    def domain(cls, detail_code: str, message: str, *, http_status: int = 400) -> OperationError:
        """A failure named by its dotted domain code; :func:`domain_error_code` gives the category."""
        return cls(domain_error_code(detail_code), message, detail_code=detail_code, http_status=http_status)

    @property
    def failure_code(self) -> str:
        """The most precise code of the failure: its domain code, or its category where it has none.

        A failure of the call path itself, such as an invalid input or a stopped run,
        carries no domain code; it keeps its category as its name.
        """
        return self.detail_code or self.code.value

    def model_text(self) -> str:
        """The failure as the model reads it.

        A domain code reads as a refusal with that code. Without one, a policy
        denial is blocked, a missing resource is unavailable, and every other code
        reads as a refusal with the category.
        """
        if self.detail_code:
            return restriction_text(self.detail_code, self.message)
        if self.code is ErrorCode.POLICY_DENIED:
            return f"Tool blocked: {self.message} {RESTRICTION_NOTE}"
        if self.code is ErrorCode.RESOURCE_UNAVAILABLE:
            return f"Tool unavailable: {self.message}"
        return restriction_text(self.code.value, self.message)


class AuthorizationRevoked(RuntimeError):
    """Raised when the current effective actor may no longer continue.

    The stable ``code`` lets native runs, indexing jobs, and operations
    converge on one terminal reason without matching exception text.
    """

    code = ErrorCode.AUTHORIZATION_REVOKED.value
