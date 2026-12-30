"""The app's own marks (IC1): one cell each, a text glyph the theme tints, never a colour emoji.

Every mark the app drew as an emoji is here, one table per kind, and every drawer reads it from
here: a role's icon (its row in the sidebar, the agent view's header, the project view's team
line, the Board's team block and Stream), a group's and a project's, the four state marks that
were emoji (an agent at its usage limit, one that exited, one paused, one that could not be
moved) and done's (an agent that finished and was stopped, AS1), Settings', silence's and power
saver's quick toggle's (QT1). The
owner's model is waiting's ``◦``: one cell, a text glyph, in the theme's ink, the same on
macOS, Linux and Windows. An emoji took two cells, or one or two by terminal and font, and
painted its own colours over the theme's.

How each is tinted is the drawer's: a role's icon in its role's ink (``theme.role_ink``, the
colour the Board gives that role, BF13), the bar's own text colour on the highlight bar; a group
and a project in the muted ink; a state mark in its state's tone (``sidebar.STATE_TONE``).

The owner's four sets are here whole (:data:`SETS`), and the person picks the one drawn: ``[ui]
icons`` (App settings ▸ Display ▸ *Icons*: Outline, Solid, Symbols, the default, or a colour
bar; :data:`STYLES`). The shell applies it at its start and again as it is chosen
(:func:`draw_style`), and every export below is then that set's. So a drawer reads a mark
here as it draws it (``icons.GROUP_ICON``, :func:`role_icon`), never a copy taken at its
import, and a switch repaints as a theme change does. The default is
``core.config.DEFAULT_ICON_STYLE``, one word. A set may draw no group or project icon
(``""``, set D): the drawers leave the bare name then (:func:`with_icon`).
``tests/test_icons.py`` holds every set's marks to one cell with no emoji presentation and its
role table to every role the app knows, and draws the sidebar's rows under each.

Strings, and the config's names for the styles: ``cli.watch`` reads it (lazily, as nothing
under ``cli.ui`` may load at ``cli.app``'s import), and so does the text board.
"""

from __future__ import annotations

from typing import NamedTuple

from aisquare.core.config import DEFAULT_ICON_STYLE, icon_style_of


class IconSet(NamedTuple):
    """One set of the app's marks, a field per kind."""

    name: str
    """What the owner calls it: *Solid*, *Outline*, *Symbols*, *Bar*."""
    roles: dict[str, str]
    """Each role's icon. Two roles share one where they share a job (a manager and a planner, a
    tester and a runner), as they share an ink (``theme.ROLE_TONES``). In the sidebar's
    order."""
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
    suspended: str
    """An agent suspended (CZ1): its process, or one it runs, stopped, which asq's Resume
    continues (``services.suspended``). Its row's mark and its pane's bar."""
    not_moved: str
    """A hand-over that failed: an agent at its limit that could not be moved to another
    account (RA11), on its row, in the needs-you lane and in its view."""
    done: str
    """An agent that had finished and that auto-stop stopped (AS1): its row is dim, ``done ·
    wakes when told``, and anything addressed to it brings it back with its session."""
    settings: str
    """*Settings*' row in the sidebar's footer, the hub's title, and the words that name it."""
    sound_on: str
    """Silence mode's toggle (OA2) while silence is off: the bell and the needs-you dots on."""
    sound_off: str
    """The toggle while silence is on, struck through in the muted ink (``sidebar.SilenceToggle``):
    where it is :attr:`sound_on`'s glyph, the stroke says silence is on."""
    power_saver: str
    """Power saver's quick toggle (QT1, ``sidebar.PowerSaverToggle``), beside silence's: muted
    while power saver is off, lit in the theme's accent while it is on."""
    pinned: str
    """A pinned group's or project's mark (PN1): after its name on its sidebar row, in the muted
    ink, and on the Pin / Unpin entries of its menu. It took the place of a "Pinned" heading
    line, whose colour emoji no theme followed."""


def _roles(
    manager: str,
    coder: str,
    tester: str,
    reviewer: str,
    ui_tester: str,
    validator: str,
    remote: str,
    bossman: str,
) -> dict[str, str]:
    """A set's role table, in the contract's order; a planner a manager's, a runner a tester's."""
    return {
        "bossman": bossman,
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


_STATES = {
    "exited": "◌",
    "limited": "◔",
    "paused": "‖",
    "suspended": "☾",
    "not_moved": "⊘",
    "done": "✓",
}
"""The state marks, the same in every set."""
_GEAR = "\u2699\ufe0e"
"""⚙ in its text presentation (VS15): a monotone gear, never the coloured emoji."""
_SOUND = {"sound_on": "♪", "sound_off": "♪"}
"""Silence's toggle in every set: one glyph, muted while silence is on."""
_POWER = {"power_saver": "\u21af"}
"""↯ (U+21AF, a downward zigzag arrow), power saver's quick toggle in every set (QT1), until the
owner picks one: one cell, a text glyph in the theme's ink. Never ⚡, an emoji: two cells, and
a colour of its own."""
_PIN = {"pinned": "\u2605"}
"""★, the pinned mark in every set (the owner's pick, PN1): read as "kept at the top". Its
East-Asian width is ambiguous, as the sets' ◇, □ and ♪ are."""

SETS: dict[str, IconSet] = {
    "A": IconSet(
        name="Solid",
        roles=_roles("◆", "■", "▲", "◉", "◧", "◈", "◎", "❖"),
        custom="◇",
        group="▣",
        project="□",
        settings="≡",
        **_STATES,
        **_SOUND,
        **_POWER,
        **_PIN,
    ),
    "B": IconSet(
        name="Outline",
        roles=_roles("◇", "□", "△", "◎", "◫", "◈", "⊙", "❖"),
        custom="⋄",
        group="▤",
        project="▢",
        settings=_GEAR,
        **_STATES,
        **_SOUND,
        **_POWER,
        **_PIN,
    ),
    "C": IconSet(
        name="Symbols",
        roles=_roles("✦", "λ", "✓", "◉", "⊡", "◈", "⊕", "❖"),
        custom="◇",
        group="▤",
        project="▢",
        settings=_GEAR,
        **_STATES,
        **_SOUND,
        **_POWER,
        **_PIN,
    ),
    "D": IconSet(
        name="Bar",
        roles=_roles("▎", "▎", "▎", "▎", "▎", "▎", "▎", "▎"),
        custom="▎",
        group="",
        project="",
        settings="≡",
        **_STATES,
        **_SOUND,
        **_POWER,
        **_PIN,
    ),
}
"""The owner's four candidate sets (IC1), as the contract gives them."""

STYLES: dict[str, str] = {"outline": "B", "solid": "A", "symbols": "C", "bar": "D"}
"""Each ``[ui] icons`` value (:data:`ICON_STYLES`, in its order) and the set it draws."""
STYLE_NAMES: dict[str, str] = {
    "outline": "Outline",
    "solid": "Solid",
    "symbols": "Symbols",
    "bar": "Colour bar",
}
"""Each style's name, as App settings ▸ Display offers it."""

SPAWN_ICON = "\u271a"
"""✚, *Spawn agent*'s in the sidebar's actions block: one cell, so its label starts where the
captain's own row puts its name (after its one-cell role icon), and heavier than the header's
``+``, which adds a project. It was the fullwidth plus, two cells, as the captain's emoji was.
The same in every set."""

MAY_BE_EMPTY: frozenset[str] = frozenset({"group", "project"})
"""The fields a set may leave empty: a group's and a project's name stand alone then."""

# The set drawn now and its marks, each rebound by :func:`draw_style`: read them here as you draw.
ACTIVE: IconSet = SETS[STYLES[DEFAULT_ICON_STYLE]]
ROLE_ICON: dict[str, str] = ACTIVE.roles
CUSTOM_ROLE_ICON = ACTIVE.custom
GROUP_ICON = ACTIVE.group
PROJECT_ICON = ACTIVE.project
EXITED_ICON = ACTIVE.exited
LIMITED_ICON = ACTIVE.limited
PAUSED_ICON = ACTIVE.paused
SUSPENDED_ICON = ACTIVE.suspended
NOT_MOVED_ICON = ACTIVE.not_moved
DONE_ICON = ACTIVE.done
SETTINGS_ICON = ACTIVE.settings
SOUND_ON_ICON = ACTIVE.sound_on
SOUND_OFF_ICON = ACTIVE.sound_off
POWER_SAVER_ICON = ACTIVE.power_saver
PINNED_ICON = ACTIVE.pinned
SETTINGS_NAME = f"{SETTINGS_ICON} Settings"
"""*Settings* as the sidebar draws it, for the words that name it ("Restart all… under
Settings"): one mark, the drawn one."""
_applied = False
"""Whether a shell or a command applied the person's style yet (:func:`draw_style`)."""


def draw_style(style: object) -> bool:
    """Draw ``style``'s set (``[ui] icons``; unknown is the default) from now on: every mark
    this module exports is that set's. Whether that changed the set drawn: the shell then
    repaints, as for a theme change."""
    global ACTIVE, ROLE_ICON, CUSTOM_ROLE_ICON, GROUP_ICON, PROJECT_ICON, EXITED_ICON
    global LIMITED_ICON, PAUSED_ICON, SUSPENDED_ICON, NOT_MOVED_ICON, DONE_ICON, SETTINGS_ICON
    global SOUND_ON_ICON, SOUND_OFF_ICON, POWER_SAVER_ICON, PINNED_ICON, SETTINGS_NAME, _applied
    _applied = True
    chosen = SETS[STYLES[icon_style_of(style)]]
    if chosen is ACTIVE:
        return False
    ACTIVE = chosen
    ROLE_ICON = chosen.roles
    CUSTOM_ROLE_ICON = chosen.custom
    GROUP_ICON = chosen.group
    PROJECT_ICON = chosen.project
    EXITED_ICON = chosen.exited
    LIMITED_ICON = chosen.limited
    PAUSED_ICON = chosen.paused
    SUSPENDED_ICON = chosen.suspended
    NOT_MOVED_ICON = chosen.not_moved
    DONE_ICON = chosen.done
    SETTINGS_ICON = chosen.settings
    SOUND_ON_ICON = chosen.sound_on
    SOUND_OFF_ICON = chosen.sound_off
    POWER_SAVER_ICON = chosen.power_saver
    PINNED_ICON = chosen.pinned
    SETTINGS_NAME = f"{chosen.settings} Settings"
    return True


def active_style() -> str:
    """The style drawn now (one of ``ICON_STYLES``)."""
    return next(style for style, key in STYLES.items() if SETS[key] is ACTIVE)


def use_configured() -> None:
    """Draw the person's ``[ui] icons`` if nothing in this process applied a style yet: a
    command that prints marks (``board -w``: ``cli.watch.run_watch``) applies the setting asq
    draws, once, as it starts. Never at an import: a mark read at a module's import (a test's
    table of chips) read the config then, before a test's home is its own. A config it cannot
    read draws the default."""
    if _applied:
        return
    from aisquare.services import settings as settings_service

    draw_style(settings_service.ui_settings().icons)


def drawn() -> str:
    """The name of the set drawn now, for a paint's cache key: a switch paints again."""
    return ACTIVE.name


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
