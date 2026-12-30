"""The models Codex can be given as the one choice for every agent (``services.one_model``).

Codex keeps the list its picker shows in the account's folder, ``models_cache.json``, and
refreshes it while it runs (``codex-rs/models-manager``, read at 0.180.0): each model's name,
its place, whether the picker shows it, and the efforts it takes. The first one shown is
Codex's own default. An account Codex never ran on has none yet.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from aisquare.core import regular_files
from aisquare.core.agent_adapters.transcripts import record_time
from aisquare.core.agent_adapters.types import ModelOffer, NativeChoice
from aisquare.core.codex_accounts import _records_from_end

LIST = "models_cache.json"
#: The choice that is the first of the account's own list, whichever that is.
RECOMMENDED = "recommended"
RECOMMENDED_LABEL = "Recommended by Codex"
#: Far past any list's size (0.180.0's own is under 1 MB): what is longer is not read.
_LONGEST = 8 * 1024 * 1024

#: The version in a model's name: ``gpt-6.3-astra`` is GPT 6.3, ``o4-mini`` is o4.
_VERSION = re.compile(r"([a-z]+)-?(\d+)(?:\.(\d+))?(?:-|$)")

#: What OpenAI answers for a model the plan lacks, or that does not exist.
_REFUSED = re.compile(r"\bmodel\b.{0,120}\b(?:is not supported|does not exist)\b", re.I | re.S)


@dataclass(frozen=True)
class _Listed:
    slug: str
    label: str
    efforts: tuple[str, ...]
    shown: bool


def _entry(found: Any, levels: Sequence[str]) -> tuple[int, _Listed] | None:
    """One entry of the list with its place, or ``None`` for one that is no model."""
    if not isinstance(found, dict) or not isinstance(found.get("slug"), str) or not found["slug"]:
        return None
    label, place = found.get("display_name"), found.get("priority")
    efforts = found.get("supported_reasoning_levels")
    takes = [
        one["effort"]
        for one in (efforts if isinstance(efforts, list) else ())
        if isinstance(one, dict) and isinstance(one.get("effort"), str)
    ]
    return (
        place if isinstance(place, int) else 10**6,
        _Listed(
            found["slug"],
            label if isinstance(label, str) and label else found["slug"],
            tuple(level for level in levels if level in takes),
            found.get("visibility") == "list",
        ),
    )


def _answers(record: Mapping[str, Any]) -> bool:
    """Whether a rollout's ``record`` is a model's: its tokens, or an item of its reply. A turn
    the service refused leaves none."""
    if record.get("type") == "token_usage_record":
        return True
    item = record.get("payload")
    if record.get("type") != "response_item" or not isinstance(item, dict):
        return False
    if str(item.get("type")).endswith("_output"):
        return False  # what a tool gave back
    return item.get("role") in (None, "assistant")


def _number(found: re.Match[str]) -> tuple[int, int]:
    return int(found.group(2)), int(found.group(3) or 0)


class CodexModels:
    """Codex's ``AgentAdapter.model_list``. ``levels`` are the efforts rlx knows it by, lowest
    first; ``canonical`` its model names as its price table spells them."""

    start = NativeChoice(model=RECOMMENDED, effort="medium")

    def __init__(self, levels: Sequence[str], canonical: Callable[[str], str]) -> None:
        self._levels, self._canonical = tuple(levels), canonical

    def _list(self, home: Path | None) -> tuple[_Listed, ...]:
        """``home``'s list in Codex's own order; ``()`` where it keeps none that can be read."""
        if home is None:
            return ()
        try:
            with regular_files.open_regular(home / LIST) as handle:
                text = handle.read(_LONGEST + 1)
            data = json.loads(text) if len(text) <= _LONGEST else None
        except (OSError, ValueError):
            return ()
        models = data.get("models") if isinstance(data, dict) else None
        entries = [_entry(one, self._levels) for one in models] if isinstance(models, list) else []
        return tuple(one for _, one in sorted((e for e in entries if e), key=lambda e: e[0]))

    def _all(self, homes: Sequence[Path]) -> dict[str, _Listed]:
        """Every account's list as one, the first that names a model kept."""
        every: dict[str, _Listed] = {}
        for home in homes:
            for one in self._list(home):
                every.setdefault(one.slug, one)
        return every

    def offers(self, homes: Sequence[Path]) -> tuple[ModelOffer, ...]:
        """*Recommended by Codex*, then what the accounts' own pickers show."""
        shown = [one for one in self._all(homes).values() if one.shown]
        return (
            ModelOffer(RECOMMENDED, RECOMMENDED_LABEL, self.efforts(RECOMMENDED, homes)),
            *(ModelOffer(one.slug, one.label, one.efforts or self._levels) for one in shown),
        )

    def efforts(self, name: str, homes: Sequence[Path]) -> tuple[str, ...]:
        """What the model takes; for the recommended one, what every account's first takes.
        Every level rlx knows for a model no account lists."""
        if name == RECOMMENDED:
            firsts = [first for home in homes if (first := self._first(home)) is not None]
            common = [e for e in self._levels if all(e in one.efforts for one in firsts)]
            return tuple(common) if firsts and common else self._levels
        listed = self._all(homes).get(name)
        return (listed.efforts if listed is not None else ()) or self._levels

    def _first(self, home: Path | None) -> _Listed | None:
        """The model ``home``'s Codex starts on by itself: the first its picker shows."""
        return next((one for one in self._list(home) if one.shown), None)

    def asked(self, name: str, home: Path | None) -> str | None:
        """``name``; for the recommended one, the first of ``home``'s own list, and nothing
        where it keeps none yet: Codex then starts on it by itself."""
        if name != RECOMMENDED:
            return name
        first = self._first(home)
        return first.slug if first is not None else None

    def can_ask(self, name: str, home: Path) -> bool:
        """Whether ``home``'s own list has it, its picker showing it or not; one with no list
        yet cannot say it has not."""
        listed = self._list(home)
        return name == RECOMMENDED or not listed or any(one.slug == name for one in listed)

    def meets(self, name: str, runs: str, home: Path | None) -> bool:
        asked = self.asked(name, home)
        return asked is None or self._canonical(asked) == self._canonical(runs)

    def wrote(self, transcript: Path, since: datetime) -> str | None:
        """The model of the newest turn that was answered: a rollout names it where the turn
        opens (``turn_context``), before a word of it is written."""
        answered = False
        for record in _records_from_end(transcript):  # the newest first
            at = record_time(record)
            if at is not None and at < since:
                return None
            context = record.get("payload")
            if answered and record.get("type") == "turn_context" and isinstance(context, dict):
                model = context.get("model")
                return model if isinstance(model, str) and model else None
            answered = answered or _answers(record)
        return None

    def whole(self, name: str, given: str | None) -> bool:
        return True

    def refused(self, error: str | None, message: str | None) -> bool:
        return _REFUSED.search(message or "") is not None

    def later(self, model: str, than: str) -> bool:
        """By the version in its name: what the recommended one has come to mean, never when the
        list goes back to an older model, or on to another of the same version."""
        one, other = (_VERSION.match(self._canonical(each)) for each in (model, than))
        if one is None or other is None or one.group(1) != other.group(1):
            return False
        return _number(one) > _number(other)

    def shown(self, model: str, homes: Sequence[Path] = ()) -> str:
        """Its name in Codex's own list, else as it is."""
        if model == RECOMMENDED:
            return RECOMMENDED_LABEL
        wanted = self._canonical(model)
        every = self._all(homes).values()
        return next((one.label for one in every if self._canonical(one.slug) == wanted), model)
