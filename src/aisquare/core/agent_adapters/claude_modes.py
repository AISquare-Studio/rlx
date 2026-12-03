"""Claude Code's permission mode on another model provider's account (task #94, KIMI A3).

Claude Code's ``auto`` mode has each action that no allow rule covers judged by a classifier
on Anthropic's own server. Behind any other provider's base URL that check never answers.
Measured with Claude Code 2.1.335 on a Kimi Code slot (2026-12-03): the first such action
stopped the session on a dialog ("Auto mode can't check actions in this session … Your
requests go through api.kimi.ai") that only a person could answer, so an unattended agent
waited there for good. ``auto`` is every fleet role's mode, and Claude Code 2.1.335's own
default: live, a launch that named no mode started in it.

:func:`off_server_checks` gives such a launch :data:`STAND_IN_MODE`: the mode that dialog
offers in its place, and ``services.auto_mode``'s remedy where the tracing proxy cuts the same
check. Its file edits run; a command no rule allows asks, as a permission prompt the fleet
shows as needing you. By the flag, not the settings' ``defaultMode``: with that set to
acceptEdits, Claude Code 2.1.335 opens on "Make auto mode your default permission mode?", its
cursor on Yes, which an unattended agent cannot answer either.

The acceptEdits session's approval dialog still offers "Yes, and switch to auto mode" (H1's live
check, board #31297): a person who picks it, or Shift+Tab, would put the agent where it stalls.
:data:`GUARD` takes auto mode away for the session (``permissions.disableAutoMode``): measured on
2.1.335 from ``--settings``, the dialog then offers Yes, always allow, and No, with no auto-mode
tip. Claude Code reads one ``--settings``: a second replaces the first, measured the same day
(the later one won), and rlx's launch already passes one; so :func:`with_settings` merges into
the one there is.

Whether a launch is on another provider's account is ``services.account_provider``'s to say.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from aisquare.core.agent_adapters.types import option_occurrences

SERVER_CHECKED_MODE: Final = "auto"
"""The permission mode whose actions are judged on Anthropic's own server."""
STAND_IN_MODE: Final = "acceptEdits"
"""What runs in its place on another provider's account."""
MODE_OPTION: Final = "--permission-mode"
SETTINGS_OPTION: Final = "--settings"
DENY_OPTIONS: Final = ("--disallowedTools", "--disallowed-tools")
EDITING_TOOLS: Final = frozenset({"Edit", "Write"})
"""The tools a read-only seat is denied (``core.config.REVIEWER_ARGS``), however its launch
spells the denial: the tool policy folds it into one ``--disallowedTools`` with its own."""

ASKED_FIRST: tuple[str, ...] = (
    "Bash(git push *--force*)",
    "Bash(git push -f:*)",
    "Bash(git push * -f *)",
    "Bash(git push * -f)",
    "Bash(git push *--delete*)",
    "Bash(git push -d:*)",
    "Bash(git push * -d *)",
    "Bash(git push * -d)",
    "Bash(git push *--mirror*)",
    "Bash(git push *--prune*)",
    "Bash(git push * +*)",
    "Bash(gh pr merge:*)",
    "Bash(gh repo delete:*)",
    "Bash(gh release delete:*)",
    "Bash(gh api *DELETE*)",
    "Bash(gh api *delete*)",
)
"""What on an Anthropic account auto mode's reviewer would weigh, and on another provider's
nothing does: a push that overwrites or deletes the remote's branches (a force, ``-f``, a ``+``
refspec, ``--delete``, ``-d``, ``--mirror``, ``--prune``), a merge, a repository's or release's
deletion, and a DELETE through ``gh api``. An ask rule wins over an allow rule, the owner's
merged in among them, and holds inside Claude Code's sandbox too. Each form measured on Claude
Code 2.1.336 (2026-12-03), its dialog naming the rule: a flag at the start (``-f:*``), between
(``* -f *``) and at the end (``* -f``). A delete written as ``:branch`` is not caught: Claude Code
reads a rule's trailing ``:*`` as its prefix form, and ``Bash(git push * :*)`` let ``git push
nowhere :x`` run; a sandboxed command reaches no network, so it asks there unless a rule of the
owner's allows ``git push`` (``agent_adapters.claude_sandbox``)."""

GUARD: Final[Mapping[str, Any]] = {
    "permissions": {"disableAutoMode": "disable", "ask": list(ASKED_FIRST)}
}
"""Settings every launch on another provider's account carries. Its session kept out of
:data:`SERVER_CHECKED_MODE` whatever a person picks (Claude Code: "Disable auto mode"): measured
on 2.1.335, a permission dialog no longer offers "Yes, and switch to auto mode"
(``tests/test_claude_native_kimi_sandbox.py`` proves it on every Claude leg of CI). And the
remote's destructive commands asked first (:data:`ASKED_FIRST`)."""


def off_server_checks(argv: Sequence[str]) -> tuple[list[str], bool]:
    """``argv`` (the binary first) in :data:`STAND_IN_MODE` wherever it would run in
    :data:`SERVER_CHECKED_MODE`, and whether it changed: an ``auto`` it names is replaced, and
    with no mode named at all the stand-in is passed after the binary. A mode it names other
    than ``auto`` is kept. Only the agent's own options are read, as every adapter reads them
    (``types.option_occurrences``): nothing after a bare ``--`` (a prompt)."""
    out = list(argv)
    named = list(option_occurrences(out, MODE_OPTION))
    if not named:
        if out:
            out[1:1] = [MODE_OPTION, STAND_IN_MODE]
        return out, bool(out)
    changed = False
    for found in named:
        if found.value == SERVER_CHECKED_MODE:
            out[found.value_index] = found.prefix + STAND_IN_MODE
            changed = True
    return out, changed


def with_settings(argv: Sequence[str], layer: Mapping[str, Any]) -> list[str] | None:
    """``argv`` (the binary first) with ``layer`` merged into the settings its last
    ``--settings`` names (:func:`merged`), the one Claude Code reads: inline JSON is merged in
    place, a file is read and its merge passed inline. With none, ``layer`` is passed after the
    binary. ``None`` where the last one names a file that holds no JSON object, or cannot be
    read: nothing could be merged into it, and a second ``--settings`` would replace it."""
    out = list(argv)
    named = list(option_occurrences(out, SETTINGS_OPTION))
    if not named:
        if out:
            out[1:1] = [SETTINGS_OPTION, json.dumps(merged({}, layer))]
        return out
    last = named[-1]
    current = _settings_in(last.value)
    if current is None:
        return None
    out[last.value_index] = last.prefix + json.dumps(merged(current, layer))
    return out


def merged(base: Mapping[str, Any], layer: Mapping[str, Any]) -> dict[str, Any]:
    """``layer`` over ``base``: objects merged key by key, a list given what ``layer`` adds to
    it (in order, none twice), any other value replaced by ``layer``'s."""
    out = dict(base)
    for key, value in layer.items():
        held = out.get(key)
        if isinstance(held, Mapping) and isinstance(value, Mapping):
            out[key] = merged(held, value)
        elif isinstance(held, list) and isinstance(value, list):
            out[key] = [*held, *(item for item in value if item not in held)]
        elif isinstance(value, Mapping):
            out[key] = merged({}, value)
        elif isinstance(value, list):
            out[key] = list(value)
        else:
            out[key] = value
    return out


def _settings_in(value: str) -> dict[str, Any] | None:
    """The JSON object ``--settings value`` names: the value itself where it is one (as
    Claude Code reads a value that starts with ``{``), else the file at that path."""
    text = value.strip()
    try:
        if not text.startswith("{"):
            text = Path(text).expanduser().read_text(encoding="utf-8")
        found = json.loads(text)
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def read_only(argv: Sequence[str]) -> bool:
    """Whether ``argv`` denies the agent its editing tools (:data:`EDITING_TOOLS`): the
    reviewer's seat, in one ``--disallowedTools`` or several, space- or comma-separated."""
    denied = {
        tool
        for found in option_occurrences(argv, *DENY_OPTIONS)
        for tool in found.value.replace(",", " ").split()
    }
    return denied >= EDITING_TOOLS
