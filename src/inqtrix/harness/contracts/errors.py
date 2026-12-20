"""The error contract of an operation: one closed list of codes and the text a failure shows the model.

A failure reaches the model as plain text that starts with one of
:data:`SOURCE_TOOL_FAILURE_PREFIXES`; the checkpoint rehydration, the tool span and
the transcript recognise a failed call by that start alone. :meth:`OperationError.model_text`
is the one place that writes such a text, word for word as the tools wrote it before
the contract existed.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from inqtrix.harness.contracts.budget import BudgetMeter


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


_NAMED_FAILURE = re.compile(r"Tool error \(([^)\s]+)\)")


def failure_code(text: str) -> ErrorCode:
    """The category of a failure that carries no code of its own, read from its text by the one contract.

    ``Tool blocked:`` is a policy denial, ``Tool unavailable:`` an unavailable resource, and
    ``Tool error (<code>)`` names a category or a dotted domain code (:func:`domain_error_code`). Any
    other text answers a call the run could not take as it was made: arguments its tool refuses, a
    name no tool has, an id nothing in the run carries.
    """
    if text.startswith("Tool blocked:"):
        return ErrorCode.POLICY_DENIED
    if text.startswith("Tool unavailable:"):
        return ErrorCode.RESOURCE_UNAVAILABLE
    named = _NAMED_FAILURE.match(text)
    if named is None:
        return ErrorCode.INVALID_INPUT
    try:
        return ErrorCode(named.group(1))
    except ValueError:
        return domain_error_code(named.group(1))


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


class BudgetExhausted(OperationError):
    """A refusal before dispatch. A soft limit still permits finalization."""

    def __init__(
        self, meter: BudgetMeter, limit: int | float | None, used: int | float, *,
        soft: bool = False, detail_code: str = "",
    ) -> None:
        message = (
            f"The next request cannot be priced against the configured limit ({meter})."
            if detail_code == "price_unknown" else f"Budget exhausted: {meter}."
        )
        super().__init__(ErrorCode.BUDGET_EXHAUSTED, message, detail_code=detail_code)
        self.meter = meter
        self.limit = limit
        self.used = used
        self.soft = soft

    def public_error(self) -> dict[str, str]:
        """The refusal exposed by both chat response formats."""
        return {
            "message": self.message, "type": self.code.value, "meter": self.meter.value,
            **({"code": self.detail_code} if self.detail_code else {}),
        }


class AuthorizationRevoked(RuntimeError):
    """Raised when the current effective actor may no longer continue.

    The stable ``code`` lets native runs, indexing jobs, and operations
    converge on one terminal reason without matching exception text.
    """

    code = ErrorCode.AUTHORIZATION_REVOKED.value


class ModelCapacityReason(str, Enum):
    """Why a provider rejected the requested token capacity."""

    CONTEXT_WINDOW = "context_window"
    OUTPUT_LIMIT = "output_limit"
    UNKNOWN = "unknown"

class AgentModelCapacityError(Exception):
    """Raised when a model cannot satisfy the requested token capacity.

    This exception is intentionally separate from generic provider API
    errors. Context-window and max-output rejections are algorithmically
    relevant for Inqtrix because a normal report would otherwise be built
    from a silently under-powered model configuration.

    Attributes:
        model: Model or deployment identifier that rejected the request.
        phase: Agent phase where the capacity problem appeared.
        original: Original provider exception, when available.
        reason: Proven context/output classification; UNKNOWN is not recoverable as context pressure.
    """

    def __init__(
        self,
        model: str,
        phase: str,
        message: str,
        *,
        original: Exception | None = None,
        reason: ModelCapacityReason = ModelCapacityReason.UNKNOWN,
    ) -> None:
        """Construct a capacity error with model and phase metadata.

        Args:
            model: Provider-specific model or deployment identifier.
            phase: Agent phase such as ``"answer"`` or
                ``"claim_extraction"``.
            message: Human-readable capacity failure detail.
            original: Optional upstream provider exception.
            reason: Specific capacity reason, or UNKNOWN when not established.
        """
        self.model = model
        self.phase = phase
        self.original = original
        self.reason = ModelCapacityReason(reason)
        super().__init__(f"Model capacity failure ({phase}, {model}): {message}")

class AgentStructuredOutputError(Exception):
    """Raised when a structured-output response cannot be consumed.

    Native structured-output APIs validate the model's response against
    a JSON schema before returning it, but provider adapters still have
    to parse the visible response body into Python objects. This error
    keeps those parse/shape failures distinct from generic transport
    failures so callers can surface an algorithmically meaningful
    ``ALGO-FAIL`` without pretending that the provider itself was down.

    Attributes:
        model: Model or deployment identifier that produced the response.
        schema_name: Stable schema name sent to the backend.
        original: Original parse or validation exception, when available.
    """

    def __init__(
        self,
        model: str,
        schema_name: str,
        message: str,
        *,
        original: Exception | None = None,
    ) -> None:
        """Construct a structured-output parse/shape error.

        Args:
            model: Provider-specific model or deployment identifier.
            schema_name: JSON schema name used for the structured call.
            message: Human-readable failure detail.
            original: Optional underlying exception that caused the
                structured response to be rejected locally.
        """
        self.model = model
        self.schema_name = schema_name
        self.original = original
        super().__init__(
            f"Structured output failure ({schema_name}, {model}): {message}"
        )

class AgentToolArgumentsError(AgentStructuredOutputError):
    """A rejected tool batch with its original response and billed usage.

    No call in this batch may execute. The kernel can present the exact calls
    and validation failures back to the same model for a bounded correction.
    Other consumers retain the strict structured-output exception contract.
    """

    def __init__(
        self,
        model: str,
        *,
        turn: Any,
        raw_tool_calls: tuple[dict[str, Any], ...],
        validation_errors: tuple[str, ...],
        original: Exception | None = None,
    ) -> None:
        self.turn = turn
        self.raw_tool_calls = raw_tool_calls
        self.validation_errors = validation_errors
        super().__init__(
            model,
            "tool_calls",
            "Provider returned invalid tool-call arguments.",
            original=original,
        )

class AgentRequiredToolCallMissing(AgentStructuredOutputError):
    """A turn that had to end with a tool call answered in text instead.

    A model that rejects a forced tool choice gets ``auto`` and an instruction; when
    it still answers in text, the kernel shows it the obligation again, within the
    same attempt budget, instead of taking the text as the step's result.
    """

    def __init__(self, model: str, *, turn: Any, tool_names: tuple[str, ...]) -> None:
        self.turn = turn
        self.tool_names = tool_names
        super().__init__(model, "tool_calls", "The turn had to call a tool and answered in text.")

class StreamInterrupted(Exception):
    """A model turn's stream broke after a part of it had reached the caller.

    The one retry loop of a provider call sends a stream again only until its first part reaches
    the caller (``providers.attempts``); a transient failure after that ends the stream with this
    error instead, since the part may already stand before the user. The turn can run again as a
    new attempt of its message. The receipt of the broken attempt is ``unknown``.

    Attributes:
        original: The failure that broke the stream; it is also the ``__cause__``.
    """

    def __init__(self, message: str, *, original: BaseException | None = None) -> None:
        super().__init__(message)
        self.original = original

class AgentContextArchiveError(RuntimeError):
    """Context cannot be reduced because its original was not archived."""

class AgentCancelled(Exception):
    """Raised when a run observes its per-run cancel event has been set.

    Used by the implicit-cancel-on-disconnect pathway in the HTTP
    server and by explicit run cancellation: the layer that owns the
    run flips a :class:`threading.Event` carried inside the agent
    state, and the next cancellation checkpoint raises this exception.
    :func:`inqtrix.graph.run` catches it and returns a result marked
    ``cancelled=True`` instead of propagating.

    Checkpoints are: node entry (:func:`inqtrix.state.check_cancel_event`),
    every provider retry attempt and backoff sleep, and the wait of a
    provider call made through a sync face, which ends the waiting request
    at once (:func:`inqtrix.providers.base.provider_cancel_scope`); the
    search and claim-extraction fan-out coordinators; and the per-section
    loop of answer composition. A Bedrock request thread runs on to its
    read timeout. A request cut off this way reports no usage, so its
    tokens are not known and not booked.
    """

    partial_state: Mapping[str, Any] | None = None
    """Current graph-node state retained when cancellation unwinds a node.

    The graph runner's input is not its evolving node state. Carrying the
    interrupted state preserves recorded provider usage and progress even
    when invocation ends without returning a final state. It belongs to this
    exception instance, never to the cached graph or another run.
    """


class ToolCallFailed(Exception):
    """A tool call fails in *text*, which the model reads as the tool's answer.

    The product's projections raise it; the runtime's binding turns it into the call's failed
    message, like a failure of the operation.
    """


class CheckpointInputUnsafe(RuntimeError):
    """The graph cannot prove what became of its claimed messages."""

    def __init__(self) -> None:
        super().__init__("The saved conversation could not confirm delivery. Its previous state was preserved.")


class CheckpointOrderUnsafe(RuntimeError):
    """The next graph step cannot safely follow the stored one."""

    code = "checkpoint_order_unsafe"

    def __init__(self) -> None:
        super().__init__(
            "The order of the saved conversation steps could not be verified. "
            "The task stopped and the previous state was preserved."
        )


class CheckpointTypeBlocked(RuntimeError):
    """A run's checkpoint held types outside the allowed list.

    They loaded as raw data, so the run would continue on altered state; it
    stops instead, before any node runs. The serializer's listener has
    already named each type in a WARNING.
    """

    def __init__(self) -> None:
        super().__init__(
            "The run's stored state holds data the server does not load; the run "
            "stops instead of resuming on altered data."
        )
