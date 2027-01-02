"""What an opencode session cost: opencode's own figure for each request, never a list of rlx's.

opencode runs any provider's models, works out what each request cost (its catalog's price, or
what the provider says it charged) and tells it with the request's tokens; the journal keeps both
(``opencode_plugin/journal.js``: ``cost``, and ``rates``, the prices it was worked out at)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from aisquare.core import pricing
from aisquare.core.agent_adapters.types import PriceTable
from aisquare.core.pricing import Price, RequestTokens

_USUAL = Price(input=1.0, output=5.0)
"""How output weighs against input where the rates are not known (a provider that only says what it
charged): as most lists have it. It decides no cost."""


def _names(model: str) -> bool:
    provider, _, name = model.partition("/")
    return bool(provider and name)


PRICES = PriceTable(
    as_of="2026-12-30",
    source="opencode's own figure for each request, by its model catalog or its provider's word",
    prices=MappingProxyType({}),
    canonical=str.strip,
    reports=_names,
)


@dataclass(frozen=True)
class RequestPrice(PriceTable):
    """:data:`PRICES` for one request, at the cost its record says. A cost of 0 is no price: a
    free model's, a plan's, or one opencode's catalog has none for."""

    cost: float = 0.0
    rates: Price = _USUAL

    def cost_usd(
        self, model: str, tokens: RequestTokens, *, prompt: int | None = None
    ) -> float | None:
        return self.cost if self.cost > 0 or not tokens.total else None

    def weighted_tokens(
        self, model: str, tokens: RequestTokens, *, prompt: int | None = None
    ) -> float | None:
        priced = self.cost_usd(model, tokens) is not None
        return pricing.weighted_at(self.rates, tokens) if priced else None


def price_of(record: Mapping[str, Any]) -> RequestPrice:
    """The price of the request a journal record tells of."""

    def dollars(value: object) -> float:
        return float(value) if isinstance(value, int | float) and value > 0 else 0.0

    rates = record.get("rates")
    known = rates if isinstance(rates, dict) else {}
    into, out = dollars(known.get("input")), dollars(known.get("output"))
    return RequestPrice(
        PRICES.as_of,
        PRICES.source,
        PRICES.prices,
        PRICES.canonical,
        reports=PRICES.reports,
        cost=dollars(record.get("cost")),
        rates=Price(input=into, output=out) if into and out else _USUAL,
    )
