"""Usage-ledger row shape and read-time cost derivation."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from math import ceil
from typing import TYPE_CHECKING

from inqtrix.search_result import SEARCH_TOOL_MICROS
from inqtrix.harness.contracts.budget import BudgetPurpose

if TYPE_CHECKING:
    from inqtrix.harness import PriceInput


@dataclass(frozen=True)
class UsageRow:
    """One provider attempt. Historical rows can lack measurement details."""

    tenant_id: str
    user_id: uuid.UUID
    workspace_id: str | None
    run_id: str | None
    feature: str
    operation: str
    model: str
    input_tokens: int
    output_tokens: int
    request_count: int
    duration_ms: int
    outcome: str
    created_at: float
    usage_status: str | None = None
    search_tool: str | None = None
    search_tool_calls: int | None = None


def usage_cost_usd(
    operation: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> float | None:
    """USD list cost for one aggregate, derived at READ time.

    Prices change; the ledger stores tokens, never money. The price source
    follows the operation, because the catalogues are genuinely different
    shapes rather than one shape with gaps:

    - ``chat`` / ``text_completion`` price input and output separately from
      the model cards.
    - ``embeddings`` price input only — an embedding call has no output
      tokens, which is why the embedding card carries a single price.
    - A web agent identifier alone is not a model or tariff. The cost
      summary combines reported model usage and tool quantities separately.

    ``None`` means *not priceable*, never *free*. A self-hosted embedding
    model with no list price returns ``None`` for exactly that reason; so
    does an uncatalogued model and an unknown operation. Substituting a
    default price would hide the gap.
    """
    micros = _list_price_micros(operation, model, input_tokens, output_tokens)
    return float(micros / 1_000_000) if micros is not None else None


def attempt_price_micros(usage: PriceInput) -> int | None:
    """Reserve and charge whole microdollars, rounding up once per attempt.

    Price the full prompt, including cache reads. Search tool fees are
    accounted for separately from the reported model's token price.
    """
    if usage.purpose is BudgetPurpose.RERANK:
        return None
    operation = "embeddings" if usage.purpose is BudgetPurpose.EMBEDDING else "chat"
    micros = _list_price_micros(operation, usage.model or "", usage.prompt_tokens, usage.output_tokens)
    return ceil(micros) if micros is not None else None


def _list_price_micros(operation: str, model: str, input_tokens: int, output_tokens: int) -> Decimal | None:
    # USD per million tokens equals microdollars per token. Use the catalogue
    # decimals so a floating point remainder cannot cost an extra microdollar.
    if operation in {"chat", "text_completion"}:
        from inqtrix.model_cards import resolve_model_card

        card = resolve_model_card(model)
        if card is None:
            return None
        return (
            int(input_tokens) * Decimal(str(card.pricing.input_per_mtok))
            + int(output_tokens) * Decimal(str(card.pricing.output_per_mtok))
        )
    if operation == "embeddings":
        from inqtrix.embedding_cards import resolve_embedding_card

        embedding_card = resolve_embedding_card(model)
        if embedding_card is None:
            return None
        price = embedding_card.pricing_input_per_mtok
        if price is None:
            return None
        return int(input_tokens) * Decimal(str(price))
    return None


@dataclass(frozen=True)
class UsageCostSummary:
    """A cost figure that carries what it could NOT price.

    The unpriced part is a field of the same return value, so a caller
    cannot publish the sum while dropping the caveat. Without this, a
    correct-looking total silently understates spend by whatever share of
    the consumption has no list price.
    """

    cost_usd: float
    priced_input_tokens: int
    priced_output_tokens: int
    unpriced_input_tokens: int
    unpriced_output_tokens: int
    unpriced_models: tuple[str, ...]

    @property
    def is_complete(self) -> bool:
        """Whether every measurement and tariff needed for the total is available."""
        return not self.unpriced_models


def _price_usage(row: Mapping[str, object]) -> tuple[float, bool, bool]:
    """Return known USD, whether token counts are priced, and whether the whole cost is known."""
    status = row.get("usage_status")
    if status == "released":
        return 0.0, True, True
    operation = str(row.get("operation") or "")
    if operation == "embeddings" and status == "unknown":
        # Vector-only clients can provide an estimate but no measured quantity.
        return 0.0, False, False
    search = operation == "web_search"
    # Historical search rows may hold the agent name in the model field.
    tokens = usage_cost_usd(
        "text_completion" if search and status else operation,
        str(row.get("model") or ""),
        int(row.get("input_tokens") or 0),
        int(row.get("output_tokens") or 0),
    )
    cost = tokens or 0.0
    complete = tokens is not None and status != "unknown"
    if search:
        rate = SEARCH_TOOL_MICROS.get(str(row.get("search_tool") or ""))
        calls = row.get("search_tool_calls")
        if calls is None or rate is None:
            complete = False
        else:
            cost += int(calls) * rate / 1_000_000
    return cost, tokens is not None, complete


def summarize_usage_cost(
    rows: Sequence[Mapping[str, object]], *,
    on_priced: Callable[[Mapping[str, object], float, bool], None] | None = None,
) -> UsageCostSummary:
    """Price a set of aggregate rows and report the unpriced remainder.

    Each row needs ``operation``, ``model``, ``input_tokens`` and
    ``output_tokens`` — the shape the ledger aggregation already returns.
    This is the ONLY supported way to turn ledger rows into money: summing
    :func:`usage_cost_usd` by hand loses the unpriced remainder, which is
    the number that makes the total trustworthy. A display can fold
    each priced row with ``on_priced(row, amount, complete)`` in the same pass.
    """
    total = 0.0
    priced_in = priced_out = 0
    unpriced_in = unpriced_out = 0
    unpriced: dict[str, None] = {}
    for row in rows:
        model = str(row.get("model") or "")
        input_tokens = int(row.get("input_tokens") or 0)
        output_tokens = int(row.get("output_tokens") or 0)
        cost, tokens_priced, complete = _price_usage(row)
        if on_priced is not None:
            on_priced(row, cost, complete)
        total += cost
        if not complete:
            unpriced.setdefault(model or "(unbekannt)", None)
        if tokens_priced:
            priced_in += input_tokens
            priced_out += output_tokens
        else:
            unpriced_in += input_tokens
            unpriced_out += output_tokens
    return UsageCostSummary(
        cost_usd=total,
        priced_input_tokens=priced_in,
        priced_output_tokens=priced_out,
        unpriced_input_tokens=unpriced_in,
        unpriced_output_tokens=unpriced_out,
        unpriced_models=tuple(sorted(unpriced)),
    )
