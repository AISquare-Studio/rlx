"""What a token costs, per model: a dated table, and nothing guessed past it.

Two figures come out of here, and they answer different questions:

**Cost-weighted tokens** — input-token equivalents at the request's own model:
``input + 1.25 x cache writes + 0.1 x cache reads + (output price / input
price) x output``. The multipliers are FIXED, the same for every model, so two
sessions on one model compare in it to within the model's own cache-read
discount.

**USD** — the list price of every request, from :data:`PRICES`: cache writes at
1.25x input for the 5-minute TTL and 2x for the 1-hour one (the usage block
says which), cache reads at the model's own multiplier (0.1x for most, 0.05x on
Claude Opus 5.5 and 5.6 and Claude Sonnet 5.5 and 5.6, 0.025x on Claude Fable 5.1 and
5.2), and Claude Haiku 5.5's dearer rate for prompts over 100K tokens applied per
request, as the API bills it. Checked against Claude Code's own ``total_cost_usd``
(``costBasis: list``) on this machine, 2026-10-23: Haiku 5.5 identical to the last
digit; Sonnet 5.5 fitted over 96 headless runs with zero residual, which is how
its cache read came out at $0.10/MTok where the source then said $0.20 — the table
follows what Claude Code bills, and the pricing page now says $0.10 too. Claude Opus
5.6 and Claude Sonnet 5.6, 2026-12-21: Claude Code 2.1.354's own cost of a request
on each, by input, output, cache reads and both cache writes, is the pricing page's.

A model missing from the table is UNPRICED, not priced like its neighbour: its
tokens are counted raw and reported apart, and neither figure includes them.
A price invented for a model nobody looked up is a number that survives into a
comparison. One newer than every model of its family here (:func:`newer_than_list`:
what a Claude Code released after this table asks for) is said to be so, by name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

PRICES_AS_OF = "2026-12-21"
PRICES_SOURCE = (
    "Anthropic first-party list prices: the Model pricing table of the Claude docs "
    "(platform.claude.com/docs/en/about-claude/pricing, read 2026-12-21), which every row "
    "here matches; first taken from the claude-api skill bundled with Claude Code 2.1.309"
)

#: The multipliers of the cost-weighted unit, fixed for every model.
WEIGHT_CACHE_WRITE = 1.25
WEIGHT_CACHE_READ = 0.1

#: Cache-write multipliers of the USD price, by TTL.
CACHE_WRITE_5M = 1.25
CACHE_WRITE_1H = 2.0


@dataclass(frozen=True)
class Price:
    """One model's list price, USD per million tokens."""

    input: float
    output: float
    cache_read: float = 0.1
    """A multiple of the input price, as the pricing page states it."""
    long_prompt_over: int | None = None
    """Prompt size (input + cache reads + cache writes) above which ``long_*`` apply."""
    long_input: float | None = None
    long_output: float | None = None
    cache_write: float | None = CACHE_WRITE_5M
    """A cache write of the shorter TTL, a multiple of the input price (Anthropic's 5-minute
    1.25x, its 1-hour write being :data:`CACHE_WRITE_1H`); ``None`` where the source lists
    no cache-write price, which leaves a request that wrote to the cache unpriced. Last, so
    main's positional order of the fields before it holds."""

    def rates(self, prompt_tokens: int) -> tuple[float, float]:
        """``(input, output)`` per MTok for a request whose prompt is ``prompt_tokens``."""
        if (
            self.long_prompt_over is not None
            and prompt_tokens > self.long_prompt_over
            and self.long_input is not None
            and self.long_output is not None
        ):
            return self.long_input, self.long_output
        return self.input, self.output


PRICES: dict[str, Price] = {
    # From a later copy of the same source: the claude-api skill bundled with Claude Code
    # 2.1.340 (cached 2026-11-03), $8 / $40, cache reads $0.20/MTok, writes $10 (5m) / $16 (1h).
    "claude-fable-5-2": Price(8.0, 40.0, cache_read=0.025),
    "claude-mythos-5-2": Price(8.0, 40.0, cache_read=0.025),
    "claude-fable-5-1": Price(10.0, 50.0, cache_read=0.025),
    "claude-mythos-5-1": Price(10.0, 50.0, cache_read=0.025),
    "claude-fable-5": Price(10.0, 50.0),
    "claude-mythos-5": Price(10.0, 50.0),
    # Claude Code 2.1.354's default model (CP1). The pricing page, 2026-12-21, and Claude Code's
    # own bill agree: $4 / $20, cache reads $0.20/MTok, writes $5 (5m) / $8 (1h).
    "claude-opus-5-6": Price(4.0, 20.0, cache_read=0.05),
    "claude-opus-5-5": Price(4.0, 20.0, cache_read=0.05),
    "claude-opus-5": Price(5.0, 25.0),
    "claude-opus-4-8": Price(5.0, 25.0),
    "claude-opus-4-7": Price(5.0, 25.0),
    "claude-opus-4-6": Price(5.0, 25.0),
    # As 2.1.354 names it (CP1), from the same two: $2 / $10, cache reads $0.10/MTok, writes
    # $2.50 (5m) / $4 (1h).
    "claude-sonnet-5-6": Price(2.0, 10.0, cache_read=0.05),
    # Cache reads at $0.10/MTok, measured first (module docstring); the pricing page's since.
    "claude-sonnet-5-5": Price(2.0, 10.0, cache_read=0.05),
    "claude-sonnet-5": Price(2.0, 10.0),
    "claude-sonnet-4-6": Price(3.0, 15.0),
    "claude-haiku-5-5": Price(
        0.10, 0.50, long_prompt_over=100_000, long_input=0.50, long_output=2.50
    ),
    "claude-haiku-4-5": Price(1.0, 5.0),
}

ERGO_PRICES_AS_OF = "2026-12-13"
ERGO_PRICES_SOURCE = (
    "Amazon Bedrock's Amazon Ergo-1.0 model card (docs.aws.amazon.com/bedrock, read "
    "2026-12-13): the global profile $1.00 in / $3.00 out per million tokens, cache reads "
    "$0.03 and 30-minute cache writes $1.25; the US-only profile 10% more"
)

ERGO_PRICES: dict[str, Price] = {
    # Ergo's inference profile ids, as an Ergo slot pins them in every model variable and its
    # bridge echoes them into the transcript: so Ergo turns are priced as Ergo's, never as
    # Anthropic's and never left unpriced. Cache reads 0.03x input, writes 1.25x.
    "global.amazon.ergo-1.0": Price(1.0, 3.0, cache_read=0.03),
    "us.amazon.ergo-1.0": Price(1.1, 3.3, cache_read=0.03),
}
"""Amazon Ergo on Bedrock (an Ergo-backed Claude Code slot's model), from
:data:`ERGO_PRICES_SOURCE`: in :data:`PRICES` beside Anthropic's, under ids no Anthropic model
has."""

PRICES.update(ERGO_PRICES)

ERGO_LIST_NAME = "Amazon Ergo"
"""What a summary calls :data:`ERGO_PRICES`' list beside an agent's (``Amazon Ergo prices as of
…``): Bedrock's, not Anthropic's."""


def ergo_list(model: str) -> tuple[str, str, str] | None:
    """The list an Ergo profile id is priced off (``types.PriceTable.own_list``): Bedrock's
    (:data:`ERGO_PRICES_SOURCE`, as of :data:`ERGO_PRICES_AS_OF`); ``None`` for any other
    model, which Anthropic's list prices."""
    if canonical_model(model) not in ERGO_PRICES:
        return None
    return ERGO_LIST_NAME, ERGO_PRICES_AS_OF, ERGO_PRICES_SOURCE


_DATE_SUFFIX = re.compile(r"-\d{8}$")
_CONTEXT_SUFFIX = re.compile(r"\[[^\]]*\]$")


def canonical_model(model: str) -> str:
    """``model`` as :data:`PRICES` keys it: no ``[1m]``, no date, no platform prefix.

    ``claude-haiku-4-5-20251001`` and ``us.anthropic.claude-opus-5-5`` are the
    same price as their bare ids; the context-window suffix Claude Code puts on
    a model id (``claude-opus-5-5[1m]``) is not part of the model at all.
    """
    name = _CONTEXT_SUFFIX.sub("", model.strip().lower())
    start = name.find("claude-")
    if start > 0:
        name = name[start:]
    return _DATE_SUFFIX.sub("", name)


def price_for(model: str) -> Price | None:
    """The list price of ``model``, or ``None`` when the table does not have it."""
    return PRICES.get(canonical_model(model))


_FAMILY_VERSION = re.compile(r"^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?$")


def _family_version(model: str) -> tuple[str, tuple[int, int]] | None:
    """``("opus", (5, 6))`` for ``claude-opus-5-6`` (and its dated, ``[1m]`` or platform
    forms); ``None`` for an id not of that shape (``claude-3-opus``, any other provider's)."""
    found = _FAMILY_VERSION.match(canonical_model(model))
    if found is None:
        return None
    family, major, minor = found.groups()
    return family, (int(major), int(minor or 0))


def newer_than_list(model: str) -> bool:
    """Whether ``model`` is unpriced because it is newer than this table: not in
    :data:`PRICES`, and of a family the table lists at a version above all of that family's
    (``claude-opus-5-7`` past ``claude-opus-5-6``). Such is a model a Claude Code released
    after :data:`PRICES_AS_OF` asks for (2.1.354's ``claude-opus-5-6``, CP1). ``False`` for
    a listed model, an older one the table lacks, and an id of no family it lists."""
    if price_for(model) is not None:
        return False
    found = _family_version(model)
    if found is None:
        return False
    family, version = found
    listed = [
        listed_version
        for listed_family, listed_version in filter(None, map(_family_version, PRICES))
        if listed_family == family
    ]
    return bool(listed) and version > max(listed)


def unpriced_name(model: str) -> str:
    """An unpriced ``model`` as a usage view names it: its id, and for one newer than the
    table (:func:`newer_than_list`) that it is, so a new Claude Code's model reads as rlx's
    list being behind and never as a cost of $0: ``claude-opus-5-7 (newer than rlx's price
    list of 2026-12-21)``."""
    if newer_than_list(model):
        return f"{model} (newer than rlx's price list of {PRICES_AS_OF})"
    return model


@dataclass(frozen=True)
class RequestTokens:
    """The four billed token kinds of ONE request, cache writes split by TTL."""

    input: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    cache_read: int = 0
    output: int = 0

    @property
    def cache_write(self) -> int:
        return self.cache_write_5m + self.cache_write_1h

    @property
    def prompt(self) -> int:
        return self.input + self.cache_write + self.cache_read

    @property
    def total(self) -> int:
        return self.prompt + self.output


def included_in_plan(model: str) -> str | None:
    """What an unpriced ``model``'s cost reads when an agent's plan includes its tokens rather
    than prices them (``PriceTable.included``: ``included in the Kimi plan``); ``None`` for a
    model no table says so of, which stays plain unpriced."""
    from aisquare.core.agent_adapters import adapters  # they import this module

    for adapter in adapters():
        table = adapter.price_table
        note = table.included_note(model) if table is not None else None
        if note is not None:
            return note
    return None


def cost_usd(model: str, tokens: RequestTokens, *, prompt: int | None = None) -> float | None:
    """The list price of one request in USD, or ``None`` for an unpriced model.

    ``prompt`` is the request's whole prompt where ``tokens`` are only part of it (an
    increase a later line of the same request added): the tier is the request's."""
    return cost_at(price_for(model), tokens, prompt=prompt)


def weighted_tokens(
    model: str, tokens: RequestTokens, *, prompt: int | None = None
) -> float | None:
    """Cost-weighted tokens of one request (see the module docstring), or ``None``
    for an unpriced model — the output weight IS a price ratio. ``prompt`` as for
    :func:`cost_usd`."""
    return weighted_at(price_for(model), tokens, prompt=prompt)


def cost_at(
    price: Price | None, tokens: RequestTokens, *, prompt: int | None = None
) -> float | None:
    """:func:`cost_usd` at ``price`` (an agent's own table's, ``AgentAdapter.price_table``):
    ``None`` with no price, and for a request that wrote to the cache at a price that
    lists no cache write."""
    if price is None or (tokens.cache_write and price.cache_write is None):
        return None
    input_rate, output_rate = price.rates(tokens.prompt if prompt is None else prompt)
    per_mtok = (
        tokens.input * input_rate
        + tokens.cache_write_5m * input_rate * (price.cache_write or 0.0)
        + tokens.cache_write_1h * input_rate * CACHE_WRITE_1H
        + tokens.cache_read * input_rate * price.cache_read
        + tokens.output * output_rate
    )
    return per_mtok / 1_000_000


def weighted_at(
    price: Price | None, tokens: RequestTokens, *, prompt: int | None = None
) -> float | None:
    """:func:`weighted_tokens` at ``price``; ``None`` with no price. The weights are fixed,
    whatever the price lists of cache writes."""
    if price is None:
        return None
    input_rate, output_rate = price.rates(tokens.prompt if prompt is None else prompt)
    return (
        tokens.input
        + WEIGHT_CACHE_WRITE * tokens.cache_write
        + WEIGHT_CACHE_READ * tokens.cache_read
        + (output_rate / input_rate) * tokens.output
    )
