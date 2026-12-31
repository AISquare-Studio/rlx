"""The models an opencode account may use, as opencode lists them.

opencode says them only while it runs: its command prints names alone, and starts a whole opencode
to do so. So rlx's plugin keeps the list in the account's folder (:data:`FILE`,
``opencode_plugin/models.js``) each time an agent runs there, and rlx reads that. An account no
agent has run on yet has none, and nothing here asks for one.

The list is what a launch saw. It says nothing of an account whose sign-ins changed since, nor of
one whose only launches had a project's own settings in them: :func:`lacks` is sure or says no.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aisquare.core import regular_files
from aisquare.core.agent_adapters import opencode_home
from aisquare.core.claude_accounts import LoginUnreadable

FILE = "available-models.json"
VERSION = 1


@dataclass(frozen=True)
class Listed:
    """One model: ``id`` as a launch is given it (``provider/model``), its ``name`` as a person
    reads it, the ``efforts`` it takes and the ``effort`` it starts at, where it says one."""

    id: str
    name: str
    efforts: tuple[str, ...] = ()
    effort: str | None = None


def signed(home: Path) -> list[str] | None:
    """The sign-ins of the account at ``home``, by digest; ``None`` where they cannot be read."""
    try:
        return sorted(login.fingerprint for login in opencode_home.read_logins(home))
    except LoginUnreadable:
        return None


def options(home: Path, *, project: bool) -> dict[str, Any]:
    """What the plugin needs to keep the list of a launch on the account at ``home``;
    ``project``, whether the launch has its project's own settings."""
    return {"file": str(home / FILE), "signed": signed(home), "project": project}


def _held(home: Path) -> dict[str, Any]:
    try:
        held = json.loads(regular_files.read_regular_text(home / FILE))
    except (OSError, UnicodeError, ValueError, RecursionError):
        return {}
    return held if isinstance(held, dict) and held.get("v") == VERSION else {}


def _plain(name: object) -> str:
    """A model's name on one line: it comes from its provider."""
    if not isinstance(name, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in name).split())


def _models(found: object) -> Iterable[Listed]:
    for each in found if isinstance(found, list) else ():
        if not isinstance(each, dict) or not isinstance(each.get("id"), str):
            continue
        efforts, start = each.get("efforts"), each.get("effort")
        takes = tuple(e for e in efforts if isinstance(e, str)) if isinstance(efforts, list) else ()
        name = each.get("name")
        yield Listed(
            each["id"],
            _plain(name) or each["id"],
            takes,
            start if start in takes else None,
        )


def listed(home: Path) -> tuple[Listed, ...]:
    """The account's list, in opencode's order, the newest model first; empty for none yet."""
    return tuple(_models(_held(home).get("models")))


def lacks(home: Path, model: str) -> bool:
    """Whether the account is known not to have ``model`` (``provider/model``, an effort after a
    ``#`` left out): it has a list of its own, by the sign-ins it still has, without it."""
    held = _held(home)
    if held.get("project") is not False or held.get("signed") is None:
        return False
    known = {each.id for each in _models(held.get("models"))}
    return bool(known) and model.partition("#")[0] not in known and held["signed"] == signed(home)
