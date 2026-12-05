"""Where in rlx a person acts, as asq names it and as the phone page says it (R13; PL7).

asq's refusals and notes send a person to a place of its own: a role's permission is chosen
in Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ Roles. The phone page (Remote) has
none of asq's pages, and the same sentences reach it: a Restart or a Switch done there meets
the refusals and gets the notes a launch gives, and its Board tab shows rlx's own lines. There
each place is said as rlx's, on the machine, and never as a page path: "choose one in rlx's
role settings on the machine".

Each place is named once, here, beside the phone's words for it (:data:`ON_THE_MACHINE`).
``program.shell_advice`` says the phone's wherever it builds a sentence for the phone
(``program.for_the_phone``), and Remote's board relay does the same for a stored line
(``remote_server.remote_board_text``). asq's words and the CLI's are byte for byte what they
were. Nothing is imported here: ``core.program`` imports this module.
"""

from __future__ import annotations

import re

ROLES_IN_SETTINGS = "Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ Roles"
"""Where the app keeps a role's permission, its agents' own permission settings (Claude Code's
mode; a sandboxed agent's sandbox, approval and approve for me) and its persona: Agent settings'
Advanced, folded by default. A refusal of them says it there, never a key (R13; #86)."""

PRESETS_IN_SETTINGS = "Settings ▸ App settings ▸ Agent settings ▸ Advanced ▸ Presets"
"""Where the app keeps a role's preset: its binary, environment and args (#86)."""

EXPERIMENTAL_IN_SETTINGS = "Settings ▸ App settings ▸ Experimental"
"""Where the app turns an experimental part on: the captain, Remote."""

APP_SETTINGS = "Settings ▸ App settings"
"""App settings itself, where a sentence names no tab of it: a role's preset or persona."""

CONNECT_ON_WELCOME = "Connect, on Welcome's agent step"
"""Where the app connects an agent's hooks with this install: Welcome's agent step. The refusal
of an rlx install a launch's sandbox may write sends a person there (``store_broker._remedy``),
and a Restart or a Switch done on the phone meets that refusal."""

ON_THE_MACHINE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(re.escape(ROLES_IN_SETTINGS)), "rlx's role settings on the machine"),
    (re.compile(re.escape(PRESETS_IN_SETTINGS)), "rlx's presets on the machine"),
    (re.compile(re.escape(EXPERIMENTAL_IN_SETTINGS)), "rlx's experimental settings on the machine"),
    # A tab this table does not name (`App settings ▸ User preferences`) stays as asq says it.
    (re.compile(re.escape(APP_SETTINGS) + r"(?! ▸)"), "rlx's settings on the machine"),
    (re.compile(r"\bon the Accounts page\b"), "in rlx's accounts on the machine"),
    (re.compile(r"\bthe Accounts page\b"), "rlx's accounts on the machine"),
    (re.compile(r"\bthe Spawn dialog\b"), "rlx's Spawn on the machine"),
    (re.compile(re.escape(CONNECT_ON_WELCOME)), "rlx's agent setup on the machine"),
)
"""Each place of asq's a sentence for the phone can name, longest first, and how the phone
says it: where in rlx, on the machine, never a page path the phone does not have. A phone's
words hold none of the places, so saying them twice changes nothing."""


def on_the_machine(text: str) -> str:
    """``text``, a sentence of asq's, as the phone page says it: each place of
    :data:`ON_THE_MACHINE` as rlx's, on the machine."""
    for place, phone in ON_THE_MACHINE:
        text = place.sub(phone, text)
    return text
