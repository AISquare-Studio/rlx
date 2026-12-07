"""The app draws its own marks (IC1): one cell each, a text glyph, never a colour emoji.

The owner (2026-12-07): the muted hollow ``◦`` of an agent at rest is the model, "the others
are a bit cheap feeling, we want the TUI to feel premium ... rich across all OSs". An emoji took
two cells, or one or two by terminal and font, and painted its own colours over the theme's.
``cli.ui.icons`` holds every mark that was one, one table per kind, and every drawer reads it.

``icons.SETS`` holds the owner's four candidate sets and ``icons.ACTIVE_SET`` names the one
drawn, so a pick is one word. These hold EVERY set to the rules, so any pick is proven already:
each mark is exactly one cell by Rich's count and by Unicode's East Asian Width, with no emoji
presentation; each role table covers every role the app knows; and the sidebar's agent, project
and group rows and its footer, drawn under each set, line up and fit. No drawer under ``cli.ui``
spells one of the old emoji again. Then the drawers' tint: a role's icon in its role's ink, the
bar's colour on the highlight bar; a group's and a project's in the muted ink.
"""

from __future__ import annotations

import ast
import asyncio
import sys
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.style import Style
from rich.text import Text
from textual.app import App, ComposeResult

from aisquare.cli import launch
from aisquare.cli.ui import icons, sidebar
from aisquare.cli.ui.app import HelpScreen
from aisquare.cli.ui.sidebar import (
    LABEL_WIDTH,
    STATE_CHIP,
    SilenceToggle,
    agent_row_text,
    group_header_text,
    project_title_text,
    row_mark,
)
from aisquare.cli.ui.theme import ROLE_TONES
from aisquare.core.config import ExplainabilitySettings
from aisquare.models import FleetAgent, FleetAgentStatus, ProjectGroup, ProjectInfo
from aisquare.services.project_groups import GroupEntry

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"

# Every codepoint the Unicode emoji data (emoji-data.txt, Emoji 15.1) gives
# Emoji_Presentation=Yes below U+1F000: a terminal draws these as colour emoji, two cells,
# with no variation selector asking it to. Above U+1F000 the test refuses every codepoint.
BMP_EMOJI_PRESENTATION: tuple[tuple[int, int], ...] = (
    (0x231A, 0x231B),
    (0x23E9, 0x23EC),
    (0x23F0, 0x23F0),
    (0x23F3, 0x23F3),
    (0x25FD, 0x25FE),
    (0x2614, 0x2615),
    (0x2648, 0x2653),
    (0x267F, 0x267F),
    (0x2693, 0x2693),
    (0x26A1, 0x26A1),
    (0x26AA, 0x26AB),
    (0x26BD, 0x26BE),
    (0x26C4, 0x26C5),
    (0x26CE, 0x26CE),
    (0x26D4, 0x26D4),
    (0x26EA, 0x26EA),
    (0x26F2, 0x26F3),
    (0x26F5, 0x26F5),
    (0x26FA, 0x26FA),
    (0x26FD, 0x26FD),
    (0x2705, 0x2705),
    (0x270A, 0x270B),
    (0x2728, 0x2728),
    (0x274C, 0x274C),
    (0x274E, 0x274E),
    (0x2753, 0x2755),
    (0x2757, 0x2757),
    (0x2795, 0x2797),
    (0x27B0, 0x27B0),
    (0x27BF, 0x27BF),
    (0x2B1B, 0x2B1C),
    (0x2B50, 0x2B50),
    (0x2B55, 0x2B55),
)
EMOJI_VARIATION = 0xFE0F
"""VS16: "draw the one before as an emoji". VS15 (U+FE0E), its text twin, is allowed: a set
may keep the gear as ``⚙︎``."""

OLD_EMOJI = frozenset("📁🗂⏳💤⏸🚫🔈🔇🤖🧭🔨🧪🌐🛡📡")
"""What the app drew before IC1 in the places ``icons`` now fills. Not ``👀``: the Board's Work
list still marks a task in review with it (out of scope, a 0.10.4 item), as the feed's verbs
keep theirs; the reviewer's own icon is the table's."""

DELIBERATE_FALLBACK = frozenset({"debugger"})
"""Roles ``theme.ROLE_TONES`` inks that no set names a mark for: drawn with
:data:`icons.CUSTOM_ROLE_ICON`, in their own ink. No fleet role spawns one."""


def _emoji_presentation(codepoint: int) -> bool:
    return any(low <= codepoint <= high for low, high in BMP_EMOJI_PRESENTATION)


EVERY_MARK = [
    pytest.param(icon_set, what, mark, id=f"{icon_set}-{what}")
    for icon_set in icons.SETS
    for what, mark in sorted(icons.marks(icons.SETS[icon_set]).items())
]


@pytest.mark.parametrize(("icon_set", "what", "mark"), EVERY_MARK)
def test_every_mark_of_every_set_is_one_cell_with_no_emoji_presentation(
    icon_set: str, what: str, mark: str
) -> None:
    if mark == "" and what in icons.MAY_BE_EMPTY:
        return  # a set that draws no group or project icon: the bare name
    assert cell_len(mark) == 1, f"{what}: {mark!r} is {cell_len(mark)} cells by Rich's count"
    for char in mark:
        codepoint = ord(char)
        assert unicodedata.east_asian_width(char) not in ("W", "F"), f"{what}: {char!r} is wide"
        assert codepoint < 0x1F000, f"{what}: U+{codepoint:04X} is in the emoji planes"
        assert not _emoji_presentation(codepoint), f"{what}: U+{codepoint:04X} draws as emoji"
        assert codepoint != EMOJI_VARIATION, f"{what}: asks for emoji presentation (VS16)"


def test_the_active_set_is_one_of_the_sets_and_every_export_reads_it() -> None:
    """A pick is one word: every mark the drawers import is the active set's."""
    active = icons.SETS[icons.ACTIVE_SET]
    assert icons.ACTIVE is active
    assert icons.ROLE_ICON is active.roles
    assert (
        active.custom,
        active.group,
        active.project,
    ) == (icons.CUSTOM_ROLE_ICON, icons.GROUP_ICON, icons.PROJECT_ICON)
    assert (
        active.exited,
        active.limited,
        active.paused,
        active.not_moved,
    ) == (icons.EXITED_ICON, icons.LIMITED_ICON, icons.PAUSED_ICON, icons.NOT_MOVED_ICON)
    assert (
        active.settings,
        active.sound_on,
        active.sound_off,
    ) == (icons.SETTINGS_ICON, icons.SOUND_ON_ICON, icons.SOUND_OFF_ICON)
    assert f"{active.settings} Settings" == icons.SETTINGS_NAME


def test_the_checks_refuse_the_old_emoji() -> None:
    """The checks above can fail: every old mark but the pause bar breaks one of them, and the
    gear in its emoji form (VS16) too. The pause bar (U+23F8) is Emoji=Yes with text
    presentation by default: one cell by Rich's count, drawn as an emoji or not by terminal and
    font, which is why the tables no longer hold it."""
    pause_bar = chr(0x23F8)
    for old in [*(OLD_EMOJI - {pause_bar}), chr(0x2699) + chr(EMOJI_VARIATION)]:
        codepoints = [ord(char) for char in old]
        refused = (
            cell_len(old) != 1
            or any(unicodedata.east_asian_width(char) in ("W", "F") for char in old)
            or any(cp >= 0x1F000 or _emoji_presentation(cp) for cp in codepoints)
            or EMOJI_VARIATION in codepoints
        )
        assert refused, f"{old!r} passed the one-cell check"


@pytest.mark.parametrize("icon_set", icons.SETS)
def test_every_sets_role_table_covers_every_role_the_app_knows(icon_set: str) -> None:
    roles = icons.SETS[icon_set].roles
    known = (
        set(launch.ROLES)
        | set(ExplainabilitySettings().roles)
        | set(ROLE_TONES)
        | {"remote"}  # the Remote's own session, drawn on the Board's team block
    )
    missing = known - set(roles) - DELIBERATE_FALLBACK
    assert not missing, f"roles with no icon of their own: {sorted(missing)}"
    assert not DELIBERATE_FALLBACK & set(roles), "a fallback named in a table is no fallback"
    for role in DELIBERATE_FALLBACK:
        assert icons.role_icon(role) == icons.CUSTOM_ROLE_ICON
    assert icons.role_icon("translator") == icons.CUSTOM_ROLE_ICON, "a role no table knows"
    assert icons.role_icon(None) == icons.CUSTOM_ROLE_ICON


def test_the_state_marks_that_were_emoji_are_the_tables() -> None:
    assert STATE_CHIP["limited"][0] == icons.LIMITED_ICON
    assert STATE_CHIP["exited"][0] == icons.EXITED_ICON
    assert STATE_CHIP["paused"][0] == icons.PAUSED_ICON
    # And the ones the owner keeps, as they were.
    assert STATE_CHIP["waiting"][0] == "◦"
    assert STATE_CHIP["working"][0] == "▶"
    assert STATE_CHIP["lost"][0] == "✗"
    assert STATE_CHIP["unknown"][0] == "·"
    handed = _agent("coder-1", "coder", state="limited").model_copy(
        update={"handover_failed": True}
    )
    assert row_mark(handed) == (icons.NOT_MOVED_ICON, "attention")


def _string_constants(path: Path) -> list[tuple[int, str]]:
    """Every string a module spells, but its docstrings: what it can draw."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            docs.add(id(node.value))  # a docstring, or a bare string under a constant
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
    ]


def test_no_drawer_under_cli_ui_spells_an_old_emoji() -> None:
    """Every drawer reads its mark from ``icons``: none spells one of the old emoji again, or
    the gear in its emoji form, in anything it can draw."""
    found = [
        f"{path.relative_to(SRC)}:{line}: {value[:60]!r}"
        for path in sorted((SRC / "cli" / "ui").rglob("*.py"))
        if path.name != "icons.py"  # the tables: a set may keep the gear, in its text form
        for line, value in _string_constants(path)
        if OLD_EMOJI & set(value) or "⚙" in value
    ]
    assert not found, "\n".join(found)


def test_the_scan_sees_a_drawn_emoji(tmp_path: Path) -> None:
    """The scan above can fail: a module that draws one is found, its docstring is not."""
    module = tmp_path / "drawer.py"
    module.write_text('"""A 💤 docstring."""\nLINE = "💤 exited"\n', encoding="utf-8")
    drawn = [value for _line, value in _string_constants(module) if OLD_EMOJI & set(value)]
    assert drawn == ["💤 exited"]


# --- the drawers: one cell, and the tint ------------------------------------------------------


def _agent(label: str, role: str, *, state: str = "working") -> FleetAgentStatus:
    return FleetAgentStatus(
        agent=FleetAgent(
            id=f"agt_{label}",
            project_id="prj_1",
            label=label,
            role=role,
            pane_id="%4",
            cwd=Path("proj"),
            created_at=NOW,
            account_slot=1,
        ),
        state=state,
    )


CONSOLE = Console(width=200, color_system="truecolor", force_terminal=True)


def _style_at(text: Text, offset: int) -> Style:
    return text.get_style_at_offset(CONSOLE, offset)


def _ink_at(text: Text, offset: int) -> str | None:
    """The colour the cell at ``offset`` is drawn in, by name: ``None``, the text's own."""
    color = _style_at(text, offset).color
    return None if color is None else color.name


EXPORTS: dict[str, str] = {
    "ROLE_ICON": "roles",
    "CUSTOM_ROLE_ICON": "custom",
    "GROUP_ICON": "group",
    "PROJECT_ICON": "project",
    "EXITED_ICON": "exited",
    "LIMITED_ICON": "limited",
    "PAUSED_ICON": "paused",
    "NOT_MOVED_ICON": "not_moved",
    "SETTINGS_ICON": "settings",
    "SOUND_ON_ICON": "sound_on",
    "SOUND_OFF_ICON": "sound_off",
}
"""Each mark ``icons`` exports, by its :class:`icons.IconSet` field."""


def _draw_with(monkeypatch: pytest.MonkeyPatch, icon_set: str) -> icons.IconSet:
    """Draw with ``icon_set`` as if it were :data:`icons.ACTIVE_SET`: every module that imported
    a mark from ``icons`` (by its name, the very object) takes that set's, and ``icons`` too."""
    chosen = icons.SETS[icon_set]
    values = {name: getattr(chosen, field) for name, field in EXPORTS.items()}
    values["SETTINGS_NAME"] = f"{chosen.settings} Settings"
    for module in list(sys.modules.values()):
        if module is icons or not getattr(module, "__name__", "").startswith("aisquare."):
            continue
        for name, value in values.items():
            if getattr(module, name, None) is getattr(icons, name):
                monkeypatch.setattr(module, name, value)
    for name, value in values.items():
        monkeypatch.setattr(icons, name, value)
    monkeypatch.setattr(icons, "ACTIVE", chosen)
    for state in ("exited", "limited", "paused"):
        monkeypatch.setitem(STATE_CHIP, state, (getattr(chosen, state), STATE_CHIP[state][1]))
    return chosen


@pytest.mark.parametrize("icon_set", icons.SETS)
def test_the_sidebars_rows_line_up_and_fit_under_every_set(
    icon_set: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each set drawn as the sidebar draws it: an agent row for every role (and one no table
    knows), a project's title, a group's header and the footer. One cell an icon: each agent
    row's chip is at one column, its label keeps its whole :data:`LABEL_WIDTH`, and a 24-cell
    row at its limit keeps its whole ``#1·100%``; a project's and a group's name follow their
    icon, or stand alone where the set draws none (D), the group's count after it; the footer's
    *Settings* is its mark and the word."""
    chosen = _draw_with(monkeypatch, icon_set)
    roles = [*chosen.roles, "translator"]
    rows = [agent_row_text(_agent(f"{role[:5]}-1", role), 42.0) for role in roles]
    assert {row.plain.index("▶") for row in rows} == {2 + LABEL_WIDTH + 1}, [r.plain for r in rows]
    for role, row in zip(roles, rows, strict=True):
        assert row.plain.startswith(f"{chosen.roles.get(role, chosen.custom)} "), row.plain

    narrow = agent_row_text(_agent("a-very-long-label", "coder", state="limited"), 100.0, width=24)
    assert narrow.cell_len <= 24
    assert narrow.plain.endswith(f"{chosen.limited} #1·100%"), narrow.plain
    assert narrow.plain.startswith(f"{chosen.roles['coder']} a-very"), narrow.plain

    project = ProjectInfo(id="prj_1", root=Path("api"), nickname="Auth rewrite")
    title = project_title_text(project)
    assert title.plain == icons.with_icon(chosen.project, "Auth rewrite")
    assert title.cell_len == (2 if chosen.project else 0) + len("Auth rewrite")

    group = ProjectGroup(id="grp_1", name="frontend", created_at=NOW)
    members = [project]
    header = group_header_text(
        GroupEntry(group, members), {project.id: [_agent("coder-1", "coder")]}
    )
    named = f"▾ {icons.with_icon(chosen.group, 'frontend')}"
    assert header.plain == f"{named}  1", header.plain
    assert header.cell_len == 2 + (2 if chosen.group else 0) + len("frontend") + 3

    drawn = vars(sidebar)  # the names the sidebar draws its footer with, as imported there
    assert f"{chosen.settings} Settings" == drawn["SETTINGS_NAME"]
    assert cell_len(drawn["SETTINGS_NAME"]) == 2 + len("Settings")
    assert cell_len(drawn["SOUND_ON_ICON"]) == cell_len(drawn["SOUND_OFF_ICON"]) == 1


def test_a_rows_icon_is_in_its_roles_ink_and_the_bars_colour_on_the_bar() -> None:
    status = _agent("coder-1", "coder")
    off = agent_row_text(status, 42.0, width=28, styles={}, role_style="#14b8a6")
    assert _ink_at(off, 0) == "#14b8a6"
    on = agent_row_text(status, 42.0, width=28, styles={}, selected=True, role_style="#14b8a6")
    assert _style_at(on, 0).color is None, "on the highlight bar: the bar's own text colour"
    assert off.plain == on.plain


@pytest.mark.parametrize("icon_set", [key for key, chosen in icons.SETS.items() if chosen.group])
def test_a_projects_and_a_groups_icon_are_muted(
    icon_set: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The icon in the ink it is handed (the muted one, ``theme.icon_ink``), the name not."""
    chosen = _draw_with(monkeypatch, icon_set)
    project = ProjectInfo(id="prj_1", root=Path("api"), nickname="Auth rewrite")
    title = project_title_text(project, "#8c8e94")
    assert title.plain == f"{chosen.project} Auth rewrite"
    assert _ink_at(title, 0) == "#8c8e94"
    assert _style_at(title, title.plain.index("Auth")).color is None, "the name: the text's"
    group = ProjectGroup(id="grp_1", name="frontend", created_at=NOW)
    header = group_header_text(GroupEntry(group, []), {}, icon_style="#8c8e94")
    assert header.plain == f"▾ {chosen.group} frontend"
    assert _ink_at(header, 2) == "#8c8e94"
    assert _style_at(header, header.plain.index("frontend")).bold


def test_with_icon_leaves_the_bare_name_for_a_set_with_none() -> None:
    assert icons.with_icon("", "frontend") == "frontend"
    assert icons.with_icon("▣", "frontend") == "▣ frontend"


class _Toggle(App[None]):
    """The bottom bar's silence toggle, alone."""

    def compose(self) -> ComposeResult:
        yield SilenceToggle()


@pytest.mark.parametrize("icon_set", icons.SETS)
def test_silence_on_is_its_mark_struck_through_not_its_colour_alone(
    icon_set: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every set draws silence on and off as one glyph, so the ink alone told them apart, and on
    a monochrome terminal or one of the terminal's ANSI colours the muted ink may barely differ
    (WCAG 1.4.1). On, the toggle draws its mark struck through; off again, whole (addendum 2).
    The ``?`` legend draws it as the toggle does, and says so."""
    chosen = _draw_with(monkeypatch, icon_set)

    async def go() -> list[tuple[str, str]]:
        seen: list[tuple[str, str]] = []
        app = _Toggle()
        async with app.run_test(size=(8, 1)) as pilot:
            toggle = app.query_one(SilenceToggle)
            for on in (False, True, False):
                toggle.show(on)
                await pilot.pause()
                strip = toggle.render_line(0)
                struck = "".join(s.text for s in strip if s.style is not None and s.style.strike)
                seen.append((strip.text.strip(), struck.strip()))
        return seen

    off, on, off_again = asyncio.run(go())
    assert off == off_again == (chosen.sound_on, ""), (off, off_again)
    assert on == (chosen.sound_off, chosen.sound_off), on

    legend = HelpScreen("f12").keys_text()
    said = "a click turns it on, "
    at = legend.plain.index(said) + len(said)
    assert legend.plain[at:].startswith(f"{chosen.sound_off} struck\n"), legend.plain[at : at + 20]
    assert any(
        span.start <= at < span.end and "strike" in str(span.style) for span in legend.spans
    ), legend.spans
