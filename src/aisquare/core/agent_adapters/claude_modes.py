"""Claude Code's permission mode on another model provider's account (task #94, KIMI A3).

Claude Code's ``auto`` mode has each action that no allow rule covers judged by a classifier
on Anthropic's own server. Behind any other provider's base URL that check never answers.
Measured with Claude Code 2.1.335 on a Kimi Code slot (2026-12-03): the first such action
stopped the session on a dialog ("Auto mode can't check actions in this session … Your
requests go through api.kimi.ai") that only a person could answer, so an unattended agent
waited there for good. ``auto`` is every fleet role's mode, and Claude Code's own default
since 2.1.3xx ("Auto mode is now Claude Code's default permission mode"): live, a launch that
named no mode started in it.

:func:`off_server_checks` gives such a launch :data:`STAND_IN_MODE`: the mode that dialog
offers in its place, and ``services.auto_mode``'s remedy where the tracing proxy cuts the same
check. Its file edits run; a command no rule allows asks, as a permission prompt the fleet
shows as needing you. By the flag, not the settings' ``defaultMode``: with that set to
acceptEdits, Claude Code 2.1.335 opens on "Make auto mode your default permission mode?", its
cursor on Yes, which an unattended agent cannot answer either.

Whether a launch is on another provider's account is ``services.account_provider``'s to say.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

SERVER_CHECKED_MODE: Final = "auto"
"""The permission mode whose actions are judged on Anthropic's own server."""
STAND_IN_MODE: Final = "acceptEdits"
"""What runs in its place on another provider's account."""
MODE_OPTION: Final = "--permission-mode"


def off_server_checks(argv: Sequence[str]) -> tuple[list[str], bool]:
    """``argv`` (the binary first) in :data:`STAND_IN_MODE` wherever it would run in
    :data:`SERVER_CHECKED_MODE`, and whether it changed: an ``auto`` it names is replaced, and
    with no mode named at all the stand-in is passed after the binary. A mode it names other
    than ``auto`` is kept. Only the agent's own options are read: nothing after a bare ``--``
    (a prompt)."""
    out = list(argv)
    named = changed = False
    for at, word in enumerate(out):
        if word == "--":
            break
        if word == MODE_OPTION:
            named = True
            if out[at + 1 : at + 2] == [SERVER_CHECKED_MODE]:
                out[at + 1] = STAND_IN_MODE
                changed = True
        elif word.startswith(f"{MODE_OPTION}="):
            named = True
            if word == f"{MODE_OPTION}={SERVER_CHECKED_MODE}":
                out[at] = f"{MODE_OPTION}={STAND_IN_MODE}"
                changed = True
    if not named and out:
        out[1:1] = [MODE_OPTION, STAND_IN_MODE]
        changed = True
    return out, changed
