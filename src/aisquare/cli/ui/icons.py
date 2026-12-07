"""The app's own marks (IC1): one cell each, a text glyph the theme tints, never a colour emoji.

Every mark the app drew as an emoji is here, one table per kind, and every drawer reads it from
here: a role's icon (its row in the sidebar, the agent view's header, the project view's team
line, the Board's team block and Stream), a group's and a project's, the four state marks that
were emoji (an agent at its usage limit, one that exited, one paused, one that could not be
moved), Settings' and silence's. The owner's model is waiting's ``◦``: one cell, a text glyph,
in the theme's ink, the same on macOS, Linux and Windows. An emoji took two cells, or one or
two by terminal and font, and painted its own colours over the theme's.

How each is tinted is the drawer's: a role's icon in its role's ink (``theme.role_ink``, the
colour the Board gives that role, BF13), the bar's own text colour on the highlight bar; a group
and a project in the muted ink; a state mark in its state's tone (``sidebar.STATE_TONE``).

The owner's four candidate sets are here whole (:data:`SETS`), and :data:`ACTIVE_SET` names the
one drawn: a pick, or a mix added as a set of its own, is that one word. A set may draw no
group or project icon (``""``, set D): the drawers leave the bare name then. ``tests/
test_icons.py`` holds every set's marks to one cell with no emoji presentation and its role
table to every role the app knows, and draws the sidebar's rows under each.

Pure strings, no import: ``cli.watch`` reads it (lazily, as nothing under ``cli.ui`` may load at
``cli.app``'s import), and so does the text board.
"""

from __future__ import annotations

from typing import NamedTuple


class IconSet(NamedTuple):
    """One set of the app's marks, a field per kind."""

    name: str
    """What the owner calls it: *Solid*, *Outline*, *Symbols*, *Bar*."""
    roles: dict[str, str]
    """Each role's icon. Two roles share one where they share a job (a manager and a planner, a
    tester and a runner), as they share an ink (``theme.ROLE_TONES``). In the sidebar's order:
    the project view's team line lists roles by it."""
    custom: str
    """The icon of a role :attr:`roles` does not know (a ``team bind`` role, a debugger)."""
    group: str
    """A project group's: its sidebar header, the groups picker, its menu's title. ``""``:
    none, the bare name."""
    project: str
    """A project's: its card's title in the sidebar. ``""``: none, the bare name."""
    exited: str
    """An agent that exited: its window is kept for its last screen until Stop or Restart."""
    limited: str
    """An agent at its usage limit: alive and parked until its reset or a move."""
    paused: str
    """An agent paused: Resume brings it back on the same task. The Pause button and menu
    entries draw it too: one mark, one meaning (Q4)."""
    not_moved: str
    """A hand-over that failed: an agent at its limit that could not be moved to another
    account (RA11), on its row, in the needs-you lane and in its view."""
    settings: str
    """*Settings*' row in the sidebar's footer, the hub's title, and the words that name it."""
    sound_on: str
    """Silence mode's toggle (OA2) while silence is off: the bell and the needs-you dots on."""
    sound_off: str
    """The toggle while silence is on, drawn in the muted ink (``sidebar.SilenceToggle``): where
    it is :attr:`sound_on`'s glyph, the ink alone says silence is on."""


def _roles(
    manager: str,
    coder: str,
    tester: str,
    reviewer: str,
    ui_tester: str,
    validator: str,
    remote: str,
) -> dict[str, str]:
    """A set's role table, in the contract's order; a planner a manager's, a runner a tester's."""
    return {
        "manager": manager,
        "planner": manager,
        "coder": coder,
        "tester": tester,
        "runner": tester,
        "reviewer": reviewer,
        "ui-tester": ui_tester,
        "validator": validator,
        "remote": remote,
    }


_STATES = {"exited": "◌", "limited": "◔", "paused": "‖", "not_moved": "⊘"}
"""The state marks, the same in every set."""
_GEAR = "\u2699\ufe0e"
"""⚙ in its text presentation (VS15): a monotone gear, never the coloured emoji."""
_SOUND = {"sound_on": "♪", "sound_off": "♪"}
"""Silence's toggle in every set: one glyph, muted while silence is on."""

SETS: dict[str, IconSet] = {
    "A": IconSet(
        name="Solid",
        roles=_roles("◆", "■", "▲", "◉", "◧", "◈", "◎"),
        custom="◇",
        group="▣",
        project="□",
        settings="≡",
        **_STATES,
        **_SOUND,
    ),
    "B": IconSet(
        name="Outline",
        roles=_roles("◇", "□", "△", "◎", "◫", "◈", "⊙"),
        custom="⋄",
        group="▤",
        project="▢",
        settings=_GEAR,
        **_STATES,
        **_SOUND,
    ),
    "C": IconSet(
        name="Symbols",
        roles=_roles("✦", "λ", "✓", "◉", "⊡", "◈", "⇄"),
        custom="◇",
        group="▤",
        project="▢",
        settings=_GEAR,
        **_STATES,
        **_SOUND,
    ),
    "D": IconSet(
        name="Bar",
        roles=_roles("▎", "▎", "▎", "▎", "▎", "▎", "▎"),
        custom="▎",
        group="",
        project="",
        settings="≡",
        **_STATES,
        **_SOUND,
    ),
}
"""The owner's four candidate sets (IC1), as the contract gives them."""

ACTIVE_SET = "B"
"""The set the app draws: the owner's pick (2026-12-07: B, while the team votes)."""

ACTIVE: IconSet = SETS[ACTIVE_SET]

ROLE_ICON: dict[str, str] = ACTIVE.roles
CUSTOM_ROLE_ICON = ACTIVE.custom
GROUP_ICON = ACTIVE.group
PROJECT_ICON = ACTIVE.project
EXITED_ICON = ACTIVE.exited
LIMITED_ICON = ACTIVE.limited
PAUSED_ICON = ACTIVE.paused
NOT_MOVED_ICON = ACTIVE.not_moved
SETTINGS_ICON = ACTIVE.settings
SOUND_ON_ICON = ACTIVE.sound_on
SOUND_OFF_ICON = ACTIVE.sound_off

SPAWN_ICON = "\u271a"
"""✚, *Spawn agent*'s in the sidebar's actions block: one cell, so its label starts where the
captain's own row puts its name (after its one-cell role icon), and heavier than the header's
``+``, which adds a project. It was the fullwidth plus, two cells, as the captain's emoji was.
The same in every set."""

SETTINGS_NAME = f"{SETTINGS_ICON} Settings"
"""*Settings* as the sidebar draws it, for the words that name it ("Restart all… under
Settings"): one mark, the drawn one."""

MAY_BE_EMPTY: frozenset[str] = frozenset({"group", "project"})
"""The fields a set may leave empty: a group's and a project's name stand alone then."""


def role_icon(role: str | None) -> str:
    """``role``'s icon: its own (:data:`ROLE_ICON`), else :data:`CUSTOM_ROLE_ICON`."""
    return ROLE_ICON.get(role or "", CUSTOM_ROLE_ICON)


def with_icon(icon: str, name: str) -> str:
    """``icon name``, or ``name`` alone where the set draws no icon (``icon`` empty)."""
    return f"{icon} {name}" if icon else name


def marks(icon_set: IconSet) -> dict[str, str]:
    """Every mark of ``icon_set``, by what it marks: what ``tests/test_icons.py`` holds to one
    cell."""
    return {
        **{f"role:{role}": icon for role, icon in icon_set.roles.items()},
        "role:custom": icon_set.custom,
        **{field: getattr(icon_set, field) for field in IconSet._fields[3:]},
    }
