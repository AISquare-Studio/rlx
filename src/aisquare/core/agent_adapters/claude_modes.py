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

Whether a launch is on another provider's account is ``services.account_provider``'s to say.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from aisquare.core import transcripts
from aisquare.core.agent_adapters import claude_screen
from aisquare.core.agent_adapters.types import (
    ModeNow,
    RunningSession,
    option_occurrences,
    option_values,
)

SERVER_CHECKED_MODE: Final = "auto"
"""The permission mode whose actions are judged on Anthropic's own server."""
STAND_IN_MODE: Final = "acceptEdits"
"""What runs in its place on another provider's account."""
MODE_OPTION: Final = "--permission-mode"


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


_SHOWN = re.compile(
    r"[\u23f5\u23f8]\ufe0e?\s+(auto mode|plan mode|manual mode|accept edits|bypass permissions"
    r"|don.?t ask)\b[^\u00b7]*?\bon\b",
    re.IGNORECASE,
)
"""The mode Claude Code names in the row under its input box (``⏵⏵ auto mode on``,
``⏸ plan mode on``)."""
_NAMED: Final = {
    "auto mode": "auto",
    "plan mode": "plan",
    "manual mode": "manual",
    "accept edits": "acceptEdits",
    "bypass permissions": "bypassPermissions",
}
_PLAN: Final = "plan"


def mode_showing(rows: Sequence[str]) -> str | None:
    """The mode the footer under Claude Code's input box names, as :data:`MODE_OPTION` spells
    it; ``None`` with no box drawn, or a footer that names none."""
    for row in claude_screen.under_the_box(rows):
        found = _SHOWN.search(row)
        if found is not None:
            return _NAMED.get(found.group(1).lower(), "dontAsk")
    return None


def _spelled(mode: str) -> str:
    """``mode`` in one spelling: ``default`` is the older name of ``manual``."""
    return "manual" if mode == "default" else mode


def mode_now(rows: Sequence[str], session: RunningSession) -> ModeNow:
    """Claude Code's ``AgentScreen.mode_now``. What the screen shows counts first: a change with
    shift+tab reaches the transcript with the next prompt. What its window began in is what its
    first prompt says, not the option it was started with: one asked for ``auto`` shows
    ``manual mode on`` where the account has no ``auto`` (measured, 2.1.358)."""
    file = session.transcript
    shown = mode_showing(rows) or (transcripts.latest_mode(file) if file is not None else None)
    if shown is None:
        return ModeNow()
    if shown == _PLAN:
        return ModeNow(lost="it is in plan mode")
    named = option_values(session.launched, MODE_OPTION)
    asked = session.permission_mode or (named[-1] if named else None)
    began = transcripts.first_mode(file, session.since) if file is not None else None
    began = began or asked
    if began and _spelled(began) != _spelled(shown):
        return ModeNow(lost="its permission mode was changed in its window")
    if asked and _spelled(asked) != _spelled(shown):
        return ModeNow(passes=_spelled(shown))
    return ModeNow()
