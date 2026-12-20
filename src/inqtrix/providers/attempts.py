"""Retries of a provider call reach the caller who made it, on a thread that may report them.

A caller binds a retry log for one kind of provider (``model``, ``search``,
``embedding`` or ``rerank``) in its context. The innermost binding of a kind takes the retries of
that kind; the other kinds pass it by.
A context travels where a thread does not: into the fan-out threads that copy the
caller's context, and into the coroutine that :func:`inqtrix.aio.call_from_thread`
runs on the loop. A retry reported on the loop therefore still lands in the log of
the caller who waits for it.

The log's callback writes a visible event, and that write may bridge to the loop.
It runs on the thread that reports the retry when that thread may wait for the
loop, and never on the loop thread or the ``run_blocking`` lane: there the log keeps
the retry until the waiting caller takes it, which :func:`call_on_loop` does while
it waits.

An attempt observer (:func:`bind_attempt_observer`) sees every physical attempt
made in its context, before the request with an :class:`AttemptInfo` and after
it with an :class:`AttemptOutcome`; it travels like a retry log. The liveness
observer stands in every context without a binding: it counts each attempt for
the running scope that bound a liveness count (``providers.liveness``).

The async transport of the built-in adapters lives here as well:
:func:`provider_attempt` is one request, :func:`stream_with_retries` the one
retry loop of a logical call that answers in parts, :func:`call_with_retries`
the same loop for a call that answers as a whole, and
:class:`AsyncNativeLLMProvider` gives such an adapter its sync methods as faces
over :func:`call_on_loop`.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import threading
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterator, Mapping
from contextlib import aclosing, asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Literal, Protocol, TypeVar

from abc import abstractmethod

from inqtrix import aio
from inqtrix.constants import REASONING_TIMEOUT
from inqtrix.exceptions import AgentProviderTimeout, AgentRateLimited, AgentTimeout
from inqtrix.harness.contracts.budget import (
    BudgetMeter, BudgetPurpose, current_budget_guard, current_budget_purpose, generation_is_limited,
)
from inqtrix.harness.contracts.capacity import CapacityClass, CapacityGate, CapacityGrant, CapacityKey, CapacityTimeout
from inqtrix.harness.contracts.errors import BudgetExhausted, StreamInterrupted
from inqtrix.observability.capacity import capacity_monitor
from inqtrix.provider_failure_contract import permanent_quota_error
from inqtrix.providers import base as provider_base
from inqtrix.observability.context import current_purpose
from inqtrix.search_result import GroundedSearchResult, SEARCH_TOOL_MICROS
from inqtrix.text import estimate_tokens
from inqtrix.providers.base import (
    _CANCEL_PROBE_POLL_SECONDS,
    ChatTurn,
    LLMProvider,
    LLMResponse,
    ProviderAttemptBudget,
    SearchProvider,
    StructuredLLMResponse,
    _check_deadline,
    _check_provider_cancel,
    _check_provider_operation_deadline,
    _is_sdk_rate_limit,
    sdk_retry_after,
    _is_transient,
    _plan_retry,
    _sdk_error_code,
    _set_verbosity,
    optional_usage_count,
    checked_cache_counts,
    cache_usage_details,
    extract_usage_tokens,
    openai_usage_details,
    responses_usage_details,
    current_provider_attempt_budget,
)
from inqtrix.providers.liveness import LivenessObserver

log = logging.getLogger(__name__)

T = TypeVar("T")

RetryKind = Literal["model", "search", "rerank", "embedding"]
"""The kind of provider a retry log listens to."""

RetryCallback = Callable[[dict[str, Any]], None]
"""Receives one retry notice; ``progress_emitted`` is set in what it gets."""


class RetryLog:
    """The retries of one binding, and the callback that reports them.

    A notice counts as reported (``progress_emitted``) only once the callback took
    it without an error, so a caller's own summary still covers the rest.
    """

    def __init__(self, callback: RetryCallback | None) -> None:
        self._callback = callback
        self._lock = threading.Lock()
        self._notices: list[dict[str, Any]] = []
        self._undelivered: list[dict[str, Any]] = []

    def record(self, notice: Mapping[str, Any]) -> None:
        """Keep one retry and report it here, unless this thread may not wait for the loop."""
        item = dict(notice)
        with self._lock:
            self._notices.append(item)
            if self._callback is None:
                return
            if not aio.may_wait_for_loop():
                self._undelivered.append(item)
                return
        self._deliver(item)

    def deliver_pending(self) -> None:
        """Report the retries kept back on the loop; call it where the caller waits."""
        with self._lock:
            pending, self._undelivered = self._undelivered, []
        for item in pending:
            self._deliver(item)

    def notices(self) -> list[dict[str, Any]]:
        """Every retry this binding took, in the order it took them."""
        with self._lock:
            return [dict(item) for item in self._notices]

    def _deliver(self, item: dict[str, Any]) -> None:
        assert self._callback is not None
        try:
            self._callback({**item, "progress_emitted": True})
        except Exception:
            log.exception("Provider retry observer failed")
            return
        item["progress_emitted"] = True


_RETRY_LOGS: contextvars.ContextVar[Mapping[str, RetryLog]] = contextvars.ContextVar(
    "inqtrix_retry_logs", default=MappingProxyType({})
)


@contextmanager
def observe_retries(kind: RetryKind, callback: RetryCallback | None = None) -> Iterator[RetryLog]:
    """Bind a retry log for *kind* to this context; inside it, it takes that kind's retries."""
    retry_log = RetryLog(callback)
    token = _RETRY_LOGS.set(MappingProxyType({**_RETRY_LOGS.get(), kind: retry_log}))
    try:
        yield retry_log
    finally:
        _RETRY_LOGS.reset(token)


def report_retry(kind: RetryKind, notice: Mapping[str, Any]) -> None:
    """Hand one retry to the log bound for *kind* where the call was made; without one nobody listens."""
    retry_log = _RETRY_LOGS.get().get(kind)
    if retry_log is not None:
        retry_log.record(notice)


AttemptStatus = Literal["ok", "failed", "unknown"]
"""How one attempt ended; ``unknown`` when the request may have reached the provider unanswered."""


@dataclass(frozen=True, slots=True)
class AttemptInfo:
    """One physical attempt of a provider call, as its observers see it before the request."""

    purpose: str
    provider: str
    model: str
    operation: str
    attempt: int
    estimated_input_tokens: int
    max_output_tokens: int | None
    """The output budget actually sent, after raising and clamping; ``None`` when none is sent."""
    reasoning_effort: str | None = None
    """The reasoning effort the request carries, after the adapter's rules; ``None`` when none is sent
    or the adapter does not say."""
    verbosity: str | None = None
    """The ``verbosity`` the request carries; ``None`` when none is sent or the adapter does not say."""
    search_tool: str | None = None
    """The tariff key for a hosted search tool, independent of the model name."""


@dataclass(frozen=True, slots=True)
class AttemptUsage:
    """The last cumulative measurement of one request. Missing quantities remain unknown."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None
    search_tool_calls: int | None = None
    output_final: bool = True
    reasoning_tokens: int | None = None

    @classmethod
    def from_native(cls, usage: Any, *, converse: bool, output_final: bool = True) -> AttemptUsage:
        cache = cache_usage_details(
            usage, read_key="cacheReadInputTokens" if converse else "cache_read_input_tokens",
            creation_key="cacheWriteInputTokens" if converse else "cache_creation_input_tokens",
        )
        counts = extract_usage_tokens(
            usage, input_key="inputTokens" if converse else "input_tokens",
            output_key="outputTokens" if converse else "output_tokens", **cache,
        )
        return cls(*counts, **cache, output_final=output_final)

    @classmethod
    def from_openai(cls, usage: Any, *, search_tool_calls: int | None = None) -> AttemptUsage:
        """Read inclusive totals from Chat Completions or Responses."""
        prompt = optional_usage_count(usage, "prompt_tokens")
        completion = optional_usage_count(usage, "completion_tokens")
        if prompt is None and completion is None:
            prompt = optional_usage_count(usage, "input_tokens")
            completion = optional_usage_count(usage, "output_tokens")
            details = responses_usage_details(usage)
        else:
            details = openai_usage_details(usage)
        return cls(prompt, completion, search_tool_calls=search_tool_calls, **details)


@dataclass(frozen=True, slots=True)
class AttemptOutcome:
    """How one attempt ended, and the retry its failure announced."""

    status: AttemptStatus
    retry: Mapping[str, Any] | None = None
    sent: bool = True
    """False for a proven pre-acceptance rejection without usage, even when it counts as a retry."""
    usage: AttemptUsage = AttemptUsage()
    error_outcome: str | None = None
    response_model: str = ""
    finish_reason: str = ""


class AttemptObserver(Protocol):
    """Sees the attempts made where it is bound: synchronous, O(1), never I/O, because it runs on the loop."""

    def before_attempt(self, info: AttemptInfo) -> object:
        """Called before the request; the return value comes back to :meth:`after_attempt`."""

    def after_attempt(self, ticket: object, outcome: AttemptOutcome) -> None:
        """Called once the attempt ended, unless :meth:`before_attempt` failed."""


_OBSERVERS: contextvars.ContextVar[tuple[AttemptObserver, ...]] = contextvars.ContextVar(
    "inqtrix_attempt_observers", default=(LivenessObserver(),)
)
"""The observers of the attempts made in a context: the liveness observer always, then each one bound there."""


@contextmanager
def bind_attempt_observer(observer: AttemptObserver) -> Iterator[None]:
    """Let *observer* see every attempt made in this context, also on the loop the call moves to."""
    token = _OBSERVERS.set((*_OBSERVERS.get(), observer))
    try:
        yield
    finally:
        _OBSERVERS.reset(token)


def estimate_request_tokens(*parts: object) -> int:
    """Rough input tokens of a request: :func:`~inqtrix.text.estimate_tokens` over its JSON text.

    Encoded images count as their text, so the estimate errs high for them.
    """
    return estimate_tokens(json.dumps(parts, ensure_ascii=False, default=str))


class AttemptCount:
    """The physical requests of one logical provider call, counted as an attempt observer.

    It also keeps the output budget (``max_output_tokens``), the reasoning
    effort (``reasoning_effort``) and the verbosity (``verbosity``) the last
    request sent. A trace reports the budget and the effort next to what the
    caller asked for, and the verbosity on its own.
    """

    __slots__ = (
        "value", "max_output_tokens", "reasoning_effort", "verbosity", "totals",
        "capacity_class", "capacity_waits", "capacity_seconds",
    )

    def __init__(self) -> None:
        self.value = 0
        self.capacity_class: str | None = None
        self.capacity_waits = 0
        self.capacity_seconds = 0.0
        self.totals: Counter[str] = Counter()
        self.max_output_tokens: int | None = None
        self.reasoning_effort: str | None = None
        self.verbosity: str | None = None

    def text_usage(self) -> dict[str, int | None]:
        """Response fields for a text result with a measured transport."""
        if "input_tokens" not in self.totals or "output_tokens" not in self.totals:
            return {}
        return {
            "prompt_tokens": self.totals["input_tokens"],
            "completion_tokens": self.totals["output_tokens"],
            "cache_read_tokens": self.totals.get("cache_read_tokens"),
            "cache_creation_tokens": self.totals.get("cache_creation_tokens"),
            "reasoning_tokens": self.totals.get("reasoning_tokens"),
        }

    def before_attempt(self, info: AttemptInfo) -> object:
        self.value += 1
        self.max_output_tokens = info.max_output_tokens
        self.reasoning_effort = info.reasoning_effort
        self.verbosity = info.verbosity
        return None

    def after_attempt(self, ticket: object, outcome: AttemptOutcome) -> None:
        # Only the last cumulative report of an attempt reaches the observer.
        for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens",
                    "reasoning_tokens", "search_tool_calls"):
            value = getattr(outcome.usage, key)
            if value is not None:
                self.totals[key] += value


@contextmanager
def count_attempts() -> Iterator[AttemptCount]:
    """Count the requests of the logical call made inside this context.

    The count is an attempt observer, so it also counts a call nested inside;
    a traced call has none.
    """
    count = AttemptCount()
    with bind_attempt_observer(count):
        yield count


class IncompleteStreamError(Exception):
    """A provider's stream ended without the event that closes a response.

    The adapter raises it when the stream stops (its last line, or the connection) before its
    closing event, such as ``response.completed``. The one retry loop treats it as transient:
    sent again before the first part reached the caller, a :class:`StreamInterrupted` after it.
    Either way the attempt's receipt is ``unknown``: the provider may have billed what it sent.
    """


class AttemptSettlement:
    """What the retry loop tells the attempt it runs in, and the waits of the attempt's request.

    Attributes:
        retry: The retry the attempt's caught failure announces.
        unknown: Whether the request may have reached the provider without its whole answer coming
            back (a deadline, a broken stream); the attempt then ends ``unknown`` whatever else.
    """

    __slots__ = (
        "retry", "unknown", "accepted", "usage", "sent", "error_outcome", "response_model", "finish_reason",
        "_label", "deadline", "_outer_deadline", "_threads", "wait_deadline", "soft_limit",
    )

    def __init__(self, *, label: str, deadline: float, outer_deadline: float | None) -> None:
        self.retry: Mapping[str, Any] | None = None
        self.unknown = False
        self.accepted = False
        self.sent = True
        self.error_outcome: str | None = None
        self.response_model = self.finish_reason = ""
        self.usage = AttemptUsage()
        self._label = label
        self.deadline = deadline
        self._threads: list[Any] = []
        self.wait_deadline: float | None = None
        self.soft_limit: float | None = None
        self._outer_deadline = outer_deadline

    async def release(self, gate: CapacityGate, grant: CapacityGrant) -> None:
        """Cancellation frees the waiter immediately, but the thread still occupies its slot."""
        pending = [asyncio.wrap_future(thread) for thread in self._threads if not thread.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await gate.release(grant)

    def failed(self, exc: BaseException) -> None:
        """A rate error after acceptance is not a refusal, even before the first visible part."""
        from inqtrix.observability.metrics_defs import outcome_from_exception
        from inqtrix.provider_failure_contract import exception_chain

        self.error_outcome = outcome_from_exception(exc)
        # A refused connection failed before a reply was possible. A broken
        # response can hide usage, including when an SDK wrapped the cause.
        if any(
            isinstance(cause, ConnectionResetError)
            or type(cause).__name__ in {"ReadError", "ReadTimeout", "ReadTimeoutError", "ConnectionClosedError", "RemoteProtocolError"}
            for cause in exception_chain(exc)
        ):
            self.unknown = True
        if self.accepted:
            return
        response = getattr(exc, "response", None)
        if isinstance(response, dict):
            if (response.get("Error") or {}).get("Code") != "ThrottlingException" or exc.__cause__ is not None:
                return
            body = response
        elif getattr(response, "status_code", None) == 429 and getattr(response, "is_stream_consumed", False):
            try:
                body = response.json() if response.content else {}
            except ValueError:
                return
        else:
            return
        if not isinstance(body, dict):
            return
        error = body.get("error")
        usage = body.get("usage")
        if usage is None and isinstance(error, dict):
            usage = error.get("usage")
        if usage is None:
            self.sent = False
        elif isinstance(usage, dict):
            if isinstance(response, dict):
                self.usage = AttemptUsage.from_native(usage, converse=True)
            elif "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage:
                self.usage = AttemptUsage.from_native(usage, converse=False)
            else:
                self.usage = AttemptUsage.from_openai(usage)

    def will_retry(self, notice: Mapping[str, Any]) -> None:
        """Mark the attempt failed; the loop caught its error and sends again."""
        self.retry = MappingProxyType(dict(notice))

    async def wait(self, step: Awaitable[T]) -> T:
        """Await one step of the request, its whole answer or its next part, until the operation's deadline.

        An expired deadline ends the step as its typed timeout, even if the transport hangs, and
        leaves the attempt ``unknown``.
        """
        try:
            async with asyncio.timeout(max(0.0, self.deadline - time.monotonic())) as timer:
                with aio.track_provider_threads(self._threads):
                    return await step
        except TimeoutError as exc:
            self.unknown = True
            if not timer.expired():
                raise
            # The timer may fire a hair before the clock passes the deadline, so
            # the type follows the binding deadline, not another clock reading.
            if self._outer_deadline is not None and self._outer_deadline <= self.deadline:
                raise AgentTimeout("Agent time limit exceeded.") from exc
            raise AgentProviderTimeout(f"{self._label} reached the operation time limit.") from exc


def _before_attempt(info: AttemptInfo) -> list[tuple[AttemptObserver, object]]:
    tickets = []
    for observer in _OBSERVERS.get():
        try:
            tickets.append((observer, observer.before_attempt(info)))
        except Exception:
            log.exception("Provider attempt observer failed before the request")
    return tickets


def _after_attempt(tickets: list[tuple[AttemptObserver, object]], outcome: AttemptOutcome) -> None:
    for observer, ticket in tickets:
        try:
            observer.after_attempt(ticket, outcome)
        except Exception:
            log.exception("Provider attempt observer failed after the request")


def call_on_loop(coro: Coroutine[Any, Any, T]) -> T:
    """Await *coro* on the process loop from sync code, reporting its retries on this thread.

    The sync face of an async provider call: what the call reports on the loop
    reaches the callbacks bound here while this thread waits, and the rest when the
    call ends. A run cancelled while this thread waits (the probe of
    :func:`~inqtrix.providers.base.provider_cancel_scope`) ends the call at once with
    :class:`~inqtrix.harness.contracts.errors.AgentCancelled`; a Bedrock thread runs on to its read
    timeout, as after a deadline.
    """
    logs = tuple(_RETRY_LOGS.get().values())

    def deliver() -> None:
        for retry_log in logs:
            retry_log.deliver_pending()

    def while_waiting() -> None:
        deliver()
        # A cancelled run ends the request it waits for: the bridge cancels
        # the call when this raises, and the attempt ends as unknown.
        _check_provider_cancel()

    try:
        return aio.call_from_thread(coro, while_waiting=while_waiting)
    finally:
        deliver()


_OUTPUT_LIMITS = {
    "agent_deep_review": 12893,
    "answer": 10500,
    "agent_kernel": 7020,
    "claim_extract": 2499,
    "evaluate": 289,
    "knowledge_answer": 4064,
    "plan": 290,
    "direct_chat": 2493,
    "classify": 370,
    "knowledge_gate": 102,
    "agent_sufficiency": 210,
    "knowledge_decompose": 43,
}
"""Output ceilings including a quarter of headroom. Uncalibrated purposes keep the adapter ceiling."""


def output_limit(purpose: str | None = None) -> int | None:
    """Only token or money limits require bounded generation requests."""
    if not generation_is_limited():
        return None
    if not purpose:
        bound = current_purpose()
        purpose = bound.purpose if bound else ""
    return _OUTPUT_LIMITS.get(purpose)


_OPERATION_PURPOSE = {
    "web_search": BudgetPurpose.SEARCH,
    "embeddings": BudgetPurpose.EMBEDDING,
    "rerank": BudgetPurpose.RERANK,
}
_MODEL_PURPOSE = {
    "agent_kernel": BudgetPurpose.AGENT_TURN,
    "classify": BudgetPurpose.PLANNING,
    "plan": BudgetPurpose.PLANNING,
    "knowledge_decompose": BudgetPurpose.PLANNING,
    "agent_file_analysis": BudgetPurpose.EXTRACTION,
    "agent_skill_point_check": BudgetPurpose.EXTRACTION,
    "claim_extract": BudgetPurpose.EXTRACTION,
    "knowledge_contextualize": BudgetPurpose.EXTRACTION,
    "knowledge_rerank": BudgetPurpose.EXTRACTION,
    "agent_deep_review": BudgetPurpose.REVIEW,
    "agent_citation_repair": BudgetPurpose.ANSWER,
    "agent_sufficiency": BudgetPurpose.JUDGE,
    "knowledge_gate": BudgetPurpose.JUDGE,
    "evaluate": BudgetPurpose.JUDGE,
    "answer": BudgetPurpose.ANSWER,
    "editor_assist": BudgetPurpose.ANSWER,
    "direct_chat": BudgetPurpose.ANSWER,
    "knowledge_answer": BudgetPurpose.ANSWER,
    "parity_analysis": BudgetPurpose.ANSWER,
    "session_title": BudgetPurpose.ANSWER,
    "agent_memory_reflection": BudgetPurpose.MEMORY,
    "agent_context_compaction": BudgetPurpose.COMPACTION,
}


def _purpose(info: AttemptInfo) -> BudgetPurpose:
    """The actual operation identifies support services even inside a model turn."""
    if info.operation in _OPERATION_PURPOSE:
        return _OPERATION_PURPOSE[info.operation]
    purpose = _MODEL_PURPOSE.get(info.purpose)
    explicit = current_budget_purpose()
    # Only the main turn and review route also write the final answer.
    # Nested helpers keep their own purpose and cannot take its reserve.
    if purpose in (BudgetPurpose.AGENT_TURN, BudgetPurpose.REVIEW) and explicit in (
        BudgetPurpose.ANSWER, BudgetPurpose.REVIEW,
    ):
        return explicit
    if purpose is not None:
        return purpose
    # Only physical support operations spend search, embedding or rerank capacity.
    return BudgetPurpose.UNATTRIBUTED if explicit in _OPERATION_PURPOSE.values() else explicit


def _capacity_class(purpose: BudgetPurpose, *, indexing: bool) -> CapacityClass:
    if indexing:
        return CapacityClass.INDEXING
    if purpose is BudgetPurpose.COMPACTION:
        purpose = current_budget_purpose()
    if purpose is BudgetPurpose.ANSWER:
        return CapacityClass.ANSWER
    if purpose in (BudgetPurpose.REVIEW, BudgetPurpose.JUDGE):
        return CapacityClass.REVIEW
    return CapacityClass.EXPLORATION


@contextmanager
def _admission(key: CapacityKey, cls: CapacityClass):
    """Observe waiting independently of the attempt, even if no request is sent."""
    from inqtrix.harness.contracts.progress import current_liveness
    from inqtrix.observability.metrics_defs import active_metrics

    scope = current_liveness()
    ticket = object()
    started = None
    with capacity_monitor().provider_wait(key) as report:
        def waiting(reason, limit):
            nonlocal started
            if started is None:
                started = time.monotonic()
                if scope is not None:
                    scope.waiting(ticket, time.time())
            report(reason, limit)

        try:
            yield waiting
        finally:
            elapsed = time.monotonic() - started if started is not None else 0
            name = cls.name.lower()
            if started is not None:
                if scope is not None:
                    scope.waiting(ticket, None)
                if (metrics := active_metrics()) is not None:
                    metrics.observe_capacity_wait(name, elapsed)
            for observer in _OBSERVERS.get():
                if isinstance(observer, AttemptCount):
                    observer.capacity_class = name
                    observer.capacity_waits += int(started is not None)
                    observer.capacity_seconds += elapsed


@asynccontextmanager
async def provider_attempt(
    info: AttemptInfo,
    *,
    label: str,
    deadline: float,
    outer_deadline: float | None = None,
    budget: ProviderAttemptBudget | None = None,
    capacity_key: CapacityKey | None = None,
) -> AsyncIterator[AttemptSettlement]:
    """Exactly one physical attempt of a provider call, one request.

    First require a bound run or standalone account. Before the request,
    check the cooperative cancel probe of a caller on the
    transition lane and the operation deadline. Reserve budget, acquire
    deployment capacity, claim the physical attempt, then call :meth:`AttemptObserver.before_attempt` of every bound
    observer. The request awaits each of its steps through the yielded
    settlement (:meth:`AttemptSettlement.wait`), under the deadline, so an
    expired operation ends as its typed timeout even if the transport hangs;
    no timer spans the parts a streamed request hands on. The observers learn
    the outcome: ``ok``, ``failed`` (also when the retry loop caught the
    error and marked a retry on the settlement) or ``unknown`` (deadline,
    cancellation, a closed or broken stream).
    A cancelled attempt ends with ``CancelledError``; the retry loop never
    repeats it.
    """
    guard = current_budget_guard()
    _check_provider_cancel(label=label)
    _check_provider_operation_deadline(deadline, outer_deadline, label=label)
    budget = budget or ProviderAttemptBudget()
    budget.admissions += 1
    budget.check()
    if budget.deadline is not None:
        deadline = min(deadline, budget.deadline)
    purpose = _purpose(info)
    reservation = await guard.reserve_call(
        purpose=purpose, provider=info.provider, model=info.model,
        est_input_tokens=info.estimated_input_tokens, max_output_tokens=info.max_output_tokens or 0,
        search_fee_micros=SEARCH_TOOL_MICROS.get(info.search_tool or ""),
    )
    grant = None
    gate = guard.capacity
    cls = _capacity_class(purpose, indexing=guard.indexing)
    key = capacity_key or CapacityKey(info.provider, info.model)
    with guard.capacity_wait(reservation) as check_dispatch:
        try:
            now = time.monotonic()
            remaining = guard.remaining_seconds()
            if remaining is not None:
                wall = now + remaining
                outer_deadline = min(wall, outer_deadline) if outer_deadline is not None else wall
            _check_provider_cancel(label=label)
            _check_provider_operation_deadline(deadline, outer_deadline, label=label)
            if outer_deadline is None:
                if budget.wait_remaining is None:
                    budget.wait_remaining = deadline - now
                allowance = budget.wait_remaining
            else:
                allowance = outer_deadline - now
            soft = guard.remaining_seconds(exploring=True) if cls == CapacityClass.EXPLORATION else None
            try:
                with _admission(key, cls) as waiting:
                    grant = await gate.acquire(
                        key, cls, wait_seconds=min(soft, allowance) if soft is not None else allowance, on_wait=waiting,
                    )
            except CapacityTimeout as exc:
                if soft is not None and soft < allowance:
                    raise BudgetExhausted(BudgetMeter.WALL_SECONDS, soft, soft, soft=True, detail_code="capacity") from exc
                raise AgentRateLimited(info.model, exc) from exc
            # Only admission time is returned to the operation, never a transport or error backoff.
            deadline += grant.waited_seconds
            if outer_deadline is not None:
                deadline = min(deadline, outer_deadline)
            elif budget.wait_remaining is not None:
                budget.wait_remaining -= grant.waited_seconds
            budget.deadline = deadline
            _check_provider_operation_deadline(deadline, outer_deadline, label=label)
            check_dispatch()
            budget.claim()
        except BaseException:
            guard.settle_call(reservation, input_tokens=None, output_tokens=None, sent=False)
            if grant is not None:
                await asyncio.shield(gate.release(grant, sent=False))
            raise
    tickets = _before_attempt(info)
    settlement = AttemptSettlement(label=label, deadline=deadline, outer_deadline=outer_deadline)
    settlement.wait_deadline = outer_deadline
    if soft is not None and soft < allowance:
        settlement.wait_deadline = now + soft
        settlement.soft_limit = soft
    status: AttemptStatus = "unknown"
    try:
        yield settlement
        status = "ok" if settlement.retry is None else "failed"
    except (asyncio.CancelledError, GeneratorExit):
        if settlement.error_outcome is None:
            settlement.error_outcome = "cancelled"
        else:
            status = "failed"
        raise
    except Exception as exc:
        if settlement.error_outcome is None:
            settlement.failed(exc)
        status = "failed"
        raise
    finally:
        # A cancelled caller must not wait for a synchronous SDK's read timeout.
        release = asyncio.create_task(settlement.release(gate, grant))
        usage = settlement.usage
        read, written = checked_cache_counts(
            usage.input_tokens or 0, usage.cache_read_tokens, usage.cache_creation_tokens,
        )
        if (read, written) != (usage.cache_read_tokens, usage.cache_creation_tokens):
            usage = replace(usage, cache_read_tokens=read, cache_creation_tokens=written)
        guard.settle_call(
            reservation, sent=settlement.sent, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
            cache_read_tokens=read or 0, cache_creation_tokens=written,
            output_final=usage.output_final, search_tool_calls=usage.search_tool_calls,
            response_model=settlement.response_model,
        )
        _after_attempt(tickets, AttemptOutcome(
            "unknown" if settlement.unknown else status, settlement.retry, settlement.sent, usage,
            settlement.error_outcome, settlement.response_model, settlement.finish_reason,
        ))
        if not any(not thread.done() for thread in settlement._threads):
            await asyncio.shield(release)


async def _sleep_before_retry(delay: float, deadline: float) -> None:
    """Wait *delay* seconds, clamped to the deadline, probing for a cancelled run."""
    if delay <= 0:
        return
    _check_provider_cancel()
    _check_deadline(deadline)
    wake_at = time.monotonic() + min(delay, max(0.0, deadline - time.monotonic()))
    while (remaining := wake_at - time.monotonic()) > 0:
        await asyncio.sleep(min(_CANCEL_PROBE_POLL_SECONDS, remaining))
        _check_provider_cancel()


async def stream_with_retries(
    send: Callable[[AttemptSettlement], AsyncIterator[T]],
    *,
    provider_label: str,
    model: str,
    operation: str,
    deadline: float,
    outer_deadline: float | None,
    timeout_label: str,
    configured_timeout_seconds: float | None = None,
    error_code_for: Callable[[BaseException], str] | None = None,
    request_id_for: Callable[[BaseException], str] | None = None,
    transient_for: Callable[[BaseException], bool] | None = None,
    kind: RetryKind = "model",
    search_tool: str | None = None,
    attempt_limit: int | None = None,
    capacity_key: CapacityKey | None = None,
    estimated_input_tokens: int = 0,
    max_output_tokens: int | None = None,
    reasoning_effort: str | None = None,
    verbosity: str | None = None,
) -> AsyncIterator[T]:
    """The one async retry loop of a logical provider call, for a request that answers in parts.

    *send* receives its settlement and opens one request as an async generator. Each request is one
    :func:`provider_attempt`; the decision per failure is
    :func:`inqtrix.providers.base._plan_retry`, and every retry reaches the caller's retry log of
    *kind*. A request is sent again only while none of its parts has reached the caller. After
    that, a transient failure ends the stream with :class:`StreamInterrupted` (the attempt
    ``unknown``) and any other failure as itself: the part may already stand before the user.
    :class:`IncompleteStreamError` is transient, and its attempt ``unknown``.

    The deadline bounds every wait for a part, so it reaches over the whole stream, and no timer
    or context binding spans the parts handed on. Closing the stream closes the request.

    An adapter whose client raises its own transient errors names them with *transient_for*.
    *max_output_tokens* is the output budget the request sends, *reasoning_effort* the effort and
    *verbosity* the verbosity it carries, *estimated_input_tokens* its rough size
    (:func:`estimate_request_tokens`); all reach the attempt observers.
    """
    effective_timeout_seconds = max(0.0, deadline - time.monotonic())
    budget = current_provider_attempt_budget() or ProviderAttemptBudget(deadline=deadline)
    bound_purpose = current_purpose()
    info = AttemptInfo(
        purpose=(bound_purpose.purpose or "") if bound_purpose is not None else "",
        provider=provider_label,
        model=model,
        operation=operation,
        attempt=1,
        estimated_input_tokens=estimated_input_tokens,
        search_tool=search_tool,
        max_output_tokens=max_output_tokens,
        reasoning_effort=reasoning_effort,
        verbosity=verbosity,
    )

    def transient(exc: BaseException) -> bool:
        return isinstance(exc, IncompleteStreamError) or (transient_for is not None and transient_for(exc))

    key = capacity_key or CapacityKey(provider_label, model)
    monitor = capacity_monitor()
    throttles = 0
    attempt = 1
    while True:
        delivered = False
        async with provider_attempt(
            replace(info, attempt=attempt),
            label=timeout_label,
            deadline=deadline,
            outer_deadline=outer_deadline,
            budget=budget, capacity_key=key,
        ) as settlement:
            admitted_at = time.monotonic()
            deadline = settlement.deadline
            try:
                async with aclosing(send(settlement)) as parts:
                    while True:
                        try:
                            part = await settlement.wait(anext(parts))
                        except StopAsyncIteration:
                            break
                        delivered = True
                        settlement.accepted = True
                        yield part
                monitor.success(key, admitted_at=admitted_at)
                return
            except Exception as exc:
                if isinstance(exc, IncompleteStreamError):
                    settlement.unknown = True
                ordinary_attempt = attempt - throttles
                throttle_delay = None
                retry_deadline = deadline
                if _is_sdk_rate_limit(exc):
                    # Record the response before publishing its cooldown can suspend us.
                    settlement.failed(exc)
                    permanent = permanent_quota_error(exc)
                    monitor.refused(key, permanent=permanent)
                    if permanent:
                        raise
                    budget.used -= 1
                    throttle_delay = provider_base._retry_delay_seconds(throttles, sdk_retry_after(exc))
                    throttles += 1
                    await current_budget_guard().capacity.cooldown(key, seconds=throttle_delay)
                    retry_deadline = settlement.wait_deadline
                    if retry_deadline is None and budget.wait_remaining is not None:
                        retry_deadline = time.monotonic() + budget.wait_remaining
                if delivered:
                    if not _is_transient(exc, transient):
                        raise
                    settlement.unknown = True
                    log.warning(
                        "%s stream broke after its first part (model=%s, code=%s); it is not sent again.",
                        provider_label,
                        model,
                        error_code_for(exc) if error_code_for is not None else _sdk_error_code(exc),
                    )
                    raise StreamInterrupted(
                        f"{timeout_label} broke after its answer began.", original=exc
                    ) from exc
                plan = _plan_retry(
                    exc,
                    attempt=ordinary_attempt,
                    throttle_delay=throttle_delay,
                    attempt_limit=attempt_limit,
                    budget=budget,
                    provider_label=provider_label,
                    model=model,
                    operation=operation,
                    configured_timeout_seconds=configured_timeout_seconds,
                    effective_timeout_seconds=effective_timeout_seconds,
                    error_code_for=error_code_for,
                    request_id_for=request_id_for,
                    transient_for=transient,
                    deadline=retry_deadline,
                )
                if plan is None:
                    if throttle_delay is not None and settlement.soft_limit is not None:
                        raise BudgetExhausted(
                            BudgetMeter.WALL_SECONDS, settlement.soft_limit, settlement.soft_limit,
                            soft=True, detail_code="capacity",
                        ) from exc
                    raise
                if throttle_delay is None:
                    settlement.failed(exc)
                settlement.will_retry(plan[1])
        delay, notice = plan
        # A model-based reranker is charged as a model call, but its caller
        # observes the same retrieval step as for a dedicated reranker.
        report_retry("rerank" if info.purpose == "knowledge_rerank" else kind, notice)
        try:
            if throttle_delay is None:
                await _sleep_before_retry(delay, deadline)
        except AgentTimeout:
            _check_provider_operation_deadline(deadline, outer_deadline, label=timeout_label)
            raise
        attempt += 1


async def call_with_retries(send: Callable[[AttemptSettlement], Awaitable[T]], **options: Any) -> T:
    """The one async retry loop of a logical provider call, for a request that answers as a whole.

    The answer is the one part of :func:`stream_with_retries`, which takes the same *options*.
    """

    async def whole(settlement: AttemptSettlement) -> AsyncIterator[T]:
        yield await send(settlement)

    async with aclosing(stream_with_retries(whole, **options)) as parts:
        return [part async for part in parts][0]


class AsyncNativeLLMProvider(LLMProvider):
    """A built-in adapter whose calls are async; its sync methods are faces of them.

    Each sync method waits on its thread while the async call runs on the
    process loop (:func:`call_on_loop`), reports the call's retries there, and
    refuses on the loop's own thread. The async methods are abstract: an
    adapter that left one to the base class would serve it through its own
    sync face, which would wait for the async method again.
    """

    manages_provider_attempts = True

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
        verbosity: str | None = None,
    ) -> str:
        """Sync face of :meth:`acomplete`."""
        return call_on_loop(
            self.acomplete(
                prompt, system=system, model=model,
                max_output_tokens=max_output_tokens, timeout=timeout,
                deadline=deadline, reasoning_effort=reasoning_effort,
                **_set_verbosity(verbosity),
            )
        )

    def complete_with_metadata(
        self,
        prompt: str,
        *,
        system: str | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
        verbosity: str | None = None,
    ) -> LLMResponse:
        """Sync face of :meth:`acomplete_with_metadata`."""
        return call_on_loop(
            self.acomplete_with_metadata(
                prompt, system=system, model=model,
                max_output_tokens=max_output_tokens, timeout=timeout,
                deadline=deadline, reasoning_effort=reasoning_effort,
                **_set_verbosity(verbosity),
            )
        )

    def complete_structured(
        self,
        prompt: str,
        *,
        schema: dict[str, Any],
        schema_name: str,
        schema_description: str = "",
        system: str | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
    ) -> StructuredLLMResponse:
        """Sync face of :meth:`acomplete_structured`."""
        return call_on_loop(
            self.acomplete_structured(
                prompt, schema=schema, schema_name=schema_name,
                schema_description=schema_description, system=system, model=model,
                max_output_tokens=max_output_tokens, timeout=timeout,
                deadline=deadline, reasoning_effort=reasoning_effort,
            )
        )

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        reasoning_effort: str | None = None,
        tool_choice: str | None = None,
        verbosity: str | None = None,
    ) -> ChatTurn:
        """Sync face of :meth:`achat`."""
        return call_on_loop(
            self.achat(
                messages, tools=tools, model=model,
                max_output_tokens=max_output_tokens, timeout=timeout,
                deadline=deadline, reasoning_effort=reasoning_effort,
                tool_choice=tool_choice, **_set_verbosity(verbosity),
            )
        )

    @abstractmethod
    async def acomplete(self, prompt: str, **kwargs: Any) -> str:
        """Generate text; see :meth:`LLMProvider.complete`."""

    @abstractmethod
    async def acomplete_with_metadata(self, prompt: str, **kwargs: Any) -> LLMResponse:
        """Generate text with token metadata; see :meth:`LLMProvider.complete_with_metadata`."""

    @abstractmethod
    async def acomplete_structured(self, prompt: str, **kwargs: Any) -> StructuredLLMResponse:
        """Generate a schema-bound response; see :meth:`LLMProvider.complete_structured`."""

    @abstractmethod
    async def achat(self, messages: list[dict[str, Any]], **kwargs: Any) -> ChatTurn:
        """Run one tool-calling chat turn; see :meth:`LLMProvider.chat`."""


class AsyncNativeSearchProvider(SearchProvider):
    """A built-in search adapter whose search is async; :meth:`search` is its face.

    The same contract as :class:`AsyncNativeLLMProvider`: the sync method
    waits on its thread while :meth:`asearch` runs on the process loop, and
    :meth:`asearch` is abstract.
    """

    manages_provider_attempts = True

    def search(
        self,
        query: str,
        *,
        search_context_size: str = "high",
        recency_filter: str | None = None,
        language_filter: list[str] | None = None,
        domain_filter: list[str] | None = None,
        search_mode: str | None = None,
        return_related: bool = False,
        deadline: float | None = None,
        answer_form: str | None = None,
    ) -> GroundedSearchResult:
        """Sync face of :meth:`asearch`; an answer form goes on only when given."""
        return call_on_loop(
            self.asearch(
                query, search_context_size=search_context_size,
                recency_filter=recency_filter, language_filter=language_filter,
                domain_filter=domain_filter, search_mode=search_mode,
                return_related=return_related, deadline=deadline,
                **({"answer_form": answer_form} if answer_form else {}),
            )
        )

    @abstractmethod
    async def asearch(self, query: str, **kwargs: Any) -> GroundedSearchResult:
        """Run one search; see :meth:`SearchProvider.search`."""

