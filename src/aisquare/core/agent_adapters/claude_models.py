"""The models Claude Code can be given as the one choice for every agent (``services.one_model``).

Claude Code resolves four names itself (``opus``, ``sonnet``, ``fable``, ``haiku``), each to the
newest of its family that its own version knows: ``opus`` became Opus 5.6 in 2.1.354. So a
choice of a name follows a new model with Claude Code's own update, and a running session keeps
what the name meant when it started.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from aisquare.core import harness, pricing, transcripts
from aisquare.core.agent_adapters.types import ModelOffer, NativeChoice

#: The names Claude Code resolves itself, as the list offers them.
FAMILIES = ("opus", "sonnet", "fable", "haiku")

#: The exact versions the list offers under them; any other is typed.
EXACT = (
    "claude-opus-5-6",
    "claude-opus-5-5",
    "claude-sonnet-5-6",
    "claude-fable-5-2",
    "claude-haiku-5-5",
)

_VERSION = re.compile(r"-(\d{1,2})(?:-(\d{1,2}))?(?:$|[-@\[])")
#: What it shows for a model that does not exist, or that the account may not use.
_REFUSED = re.compile(r"issue with the selected model", re.IGNORECASE)
_SUFFIX = re.compile(r"\[[^\]]*\]$")


def _name(model: str) -> str:
    """``model`` with its context suffix (``[1m]``) and its case aside."""
    return _SUFFIX.sub("", model.strip().lower())


def _version(model: str) -> tuple[int, int] | None:
    """The version ``model`` names (``claude-opus-5-6``: 5, 6); ``None`` for one it names none
    of. A date (``claude-haiku-4-5-20251001``) is no part of it."""
    family = harness.model_family(model)
    if family is None:
        return None
    found = _VERSION.search(_name(model).partition(family)[2])
    return (int(found.group(1)), int(found.group(2) or 0)) if found is not None else None


class ClaudeModels:
    """Claude Code's ``AgentAdapter.model_list``."""

    start = NativeChoice(model="opus", effort="high")

    def offers(self, homes: Sequence[Path]) -> tuple[ModelOffer, ...]:
        """The four names, then the exact versions; the same for every account."""
        levels = harness.EFFORT_SCALE
        return (
            *(ModelOffer(name, f"{name.title()} (latest)", levels) for name in FAMILIES),
            *(ModelOffer(model, self.shown(model), levels) for model in EXACT),
        )

    def efforts(self, name: str, homes: Sequence[Path]) -> tuple[str, ...]:
        """Every level for any model: it runs the next lower one of a level the model lacks."""
        return harness.EFFORT_SCALE

    def asked(self, name: str, home: Path | None) -> str | None:
        return name

    def can_ask(self, name: str, home: Path) -> bool:
        """Always: it refuses none, and quietly runs another where the plan lacks the model,
        which its session's own reading says (:meth:`meets`)."""
        return True

    def meets(self, name: str, runs: str, home: Path | None) -> bool:
        """``runs`` is of the family a name asks for, or the version an exact id does."""
        asked = _name(name)
        if asked in FAMILIES:
            return harness.model_family(runs) == asked
        if harness.runs_under(asked, runs):
            return True
        return pricing.canonical_model(asked) == pricing.canonical_model(_name(runs))

    def wrote(self, transcript: Path, since: datetime) -> str | None:
        return transcripts.latest_model(transcript, since=since)

    def whole(self, name: str, given: str | None) -> bool:
        window = _SUFFIX.search(name.strip().lower())
        return window is None or (given or "").strip().lower().endswith(window.group())

    def refused(self, error: str | None, message: str | None) -> bool:
        return error == "model_not_found" or _REFUSED.search(message or "") is not None

    def later(self, model: str, than: str) -> bool:
        one, other = _version(model), _version(than)
        same = harness.model_family(model) == harness.model_family(than)
        return same and one is not None and other is not None and one > other

    def shown(self, model: str, homes: Sequence[Path] = ()) -> str:
        """``Opus 5.6`` for ``claude-opus-5-6``, ``Opus`` for ``opus``, else as it is."""
        family = harness.model_family(model)
        if family is None:
            return model
        version = _version(model)
        if version is None:
            return family.title() if _name(model) == family else model
        major, minor = version
        return f"{family.title()} {major}" + (f".{minor}" if minor else "")


MODELS = ClaudeModels()
