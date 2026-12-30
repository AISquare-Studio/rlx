"""``[ui] manager_line`` (MM2): the line beside each manager's group in the sidebar, the person's
pick among three in App settings ▸ Display, right under *Icons* and working the same way.

A project with one manager has no such line, so it looks the same under every pick.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from rich.color import Color, ColorType
from textual.pilot import Pilot
from textual.theme import BUILTIN_THEMES
from textual.widget import Widget
from textual.widgets import Select, Static, TabbedContent
from textual.widgets._select import SelectOverlay
from typer.testing import CliRunner

from aisquare.cli.app import app as cli
from aisquare.cli.ui import icons
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.managers import RAIL_CELLS, RAIL_NAMES, RAILS, ManagerSeat, RailPart
from aisquare.cli.ui.sidebar import AgentRow, AppSettingsSelected
from aisquare.cli.ui.theme import RAIL_TONES, rail_ink
from aisquare.cli.ui.views.app_settings import DISPLAY_TAB, LINE_CHOICE, LINE_LABEL
from aisquare.core import config as config_mod
from aisquare.core import paths
from aisquare.core.config import DEFAULT_MANAGER_LINE, MANAGER_LINES, UiSettings, load_config
from aisquare.services import settings as settings_service
from tests import toast_log
from tests.test_ui_managers import SEATS, row_of, run, shop, text_of
from tests.test_ui_shell import composited_text, fleet_app, no_real_tmux, script, settle

__all__ = ["no_real_tmux", "script", "shop"]

OTHERS = [line for line in MANAGER_LINES if line != DEFAULT_MANAGER_LINE]


def _write_config(ui_lines: str) -> Path:
    """A config file whose ``[ui]`` holds ``ui_lines``, and silence on, which says it was read."""
    config = paths.config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        f"config_version = {config_mod.CONFIG_VERSION}\n\n[ui]\nbell = false\n{ui_lines}\n",
        encoding="utf-8",
    )
    return config


def _ui_of(config: Path) -> dict[str, Any]:
    found: dict[str, Any] = tomllib.loads(config.read_text(encoding="utf-8")).get("ui", {})
    return found


# --- the setting --------------------------------------------------------------------------------


def test_the_thin_line_is_the_default_and_every_value_has_its_marks_and_its_name() -> None:
    assert DEFAULT_MANAGER_LINE == "thin" and UiSettings().manager_line == "thin"
    assert load_config().ui.manager_line == "thin", "a home with no file"
    assert tuple(RAILS) == tuple(RAIL_NAMES) == MANAGER_LINES == ("thin", "bracket", "colour")
    for line, marks in RAILS.items():
        assert {len(mark) for mark in marks.values()} == {RAIL_CELLS}, line


@pytest.mark.parametrize("line", MANAGER_LINES)
def test_each_line_the_file_names_is_the_one_read(line: str) -> None:
    _write_config(f'manager_line = "{line}"')
    assert load_config().ui.manager_line == line
    assert settings_service.ui_settings().manager_line == line


@pytest.mark.parametrize(
    "written",
    ['manager_line = "wavy"', 'manager_line = "Bracket"', 'manager_line = ""', "manager_line = 3"],
    ids=["unknown", "capitalised", "empty", "a-number"],
)
def test_a_value_it_does_not_know_is_the_thin_line_with_no_error(written: str) -> None:
    _write_config(written)
    ui = load_config().ui
    assert ui.manager_line == "thin" and ui.bell is False, "the rest of the file is read"


def test_saving_a_line_writes_it_and_keeps_the_rest_and_an_unknown_one_writes_nothing() -> None:
    config = _write_config("")
    for line in MANAGER_LINES:
        assert settings_service.set_manager_line(line).manager_line == line
        assert _ui_of(config) == {"bell": False, "manager_line": line}, "the default's own too"
    before = config.read_bytes()
    with pytest.raises(ValueError, match="wavy"):
        settings_service.set_manager_line("wavy")
    assert config.read_bytes() == before


@pytest.mark.parametrize(("typed", "kept"), [("bracket", "bracket"), ("wavy", "thin")])
def test_config_set_and_unset_take_it_as_they_take_icons(
    typed: str, kept: str, runner: CliRunner
) -> None:
    """A value it does not know is kept as the default, and it answers so, as `ui.icons` does."""
    icon, kept_icon = ("bar", "bar") if typed == kept else (typed, config_mod.DEFAULT_ICON_STYLE)
    for key, value, stored in (("icons", icon, kept_icon), ("manager_line", typed, kept)):
        done = runner.invoke(cli, ["config", "set", f"ui.{key}", value])
        assert (done.exit_code, done.output.strip()) == (0, f"ui.{key} = {stored}")
        assert getattr(load_config().ui, key) == stored
    gone = runner.invoke(cli, ["config", "unset", "ui.manager_line"])
    assert gone.exit_code == 0 and "ui.manager_line = thin" in gone.output
    assert load_config().ui.manager_line == "thin"


# --- in the running app ---------------------------------------------------------------------------


async def _display_tab(pilot: Pilot[None]) -> Select[str]:
    app = fleet_app(pilot)
    app.post_message(AppSettingsSelected())
    await settle(app)
    app.query_one("#app-settings-tabs", TabbedContent).active = DISPLAY_TAB
    await settle(app)
    return app.query_one(f"#{LINE_CHOICE}", Select)


def _drawn(app: FleetApp) -> dict[str, str]:
    """What stands before the icon of each agent's row."""
    rows = {row.status.agent.label: text_of(row) for row in app.sidebar.query(AgentRow)}
    return {label: text.partition(label)[0][:-2] for label, text in rows.items()}


def _marks(line: str) -> dict[str, str]:
    """:func:`_drawn` of the made-up shop, where docs has two agents, api one and nobody one."""
    marks = RAILS[line]
    return {
        "docs": marks["top"],
        "coder-pages": marks["middle"],
        "tester-links": marks["end"],
        "api": marks["top"],
        "coder-routes": marks["end"],
        "stray": "",
    }


def _rows_of(app: FleetApp, widget: Widget) -> list[str]:
    """What the screen shows where ``widget`` is, row by row."""
    region, strips = widget.region, app.screen._compositor.render_full_update(simplify=True).strips
    rows = ["".join(s.text for s in strips[y]) for y in range(region.y, region.bottom)]
    return [row[region.x : region.right].rstrip() for row in rows]


@pytest.mark.usefixtures("shop")
def test_with_no_setting_the_groups_have_the_thin_line() -> None:
    seen: list[dict[str, str]] = []

    async def go(pilot: Pilot[None]) -> None:
        seen.append(_drawn(fleet_app(pilot)))

    run(go)
    assert seen == [_marks("thin")]
    assert seen[0]["docs"] == "╷ " and seen[0]["tester-links"] == "╵ "
    assert not paths.config_path().exists(), "drawing the default writes nothing"


@pytest.mark.usefixtures("shop")
def test_choosing_each_line_saves_it_draws_it_at_once_and_ctrl_z_puts_the_one_before_back() -> None:
    seen: dict[str, Any] = {}
    order = [*OTHERS, DEFAULT_MANAGER_LINE]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        told = toast_log.record(app)
        select = await _display_tab(pilot)
        seen["first"] = select.value
        for line in order:
            select.focus()
            select.value = line
            await settle(app)
            label = select.query_one("SelectCurrent #label", Static)
            closed = composited_text(app, label).strip()
            seen[line] = (load_config().ui.manager_line, _drawn(app), closed, label.region.height)
        seen["told"] = [text for text in told if text.startswith("Saved")]
        select.focus()
        await pilot.press("ctrl+z")
        await settle(app)
        seen["undone"] = (load_config().ui.manager_line, _drawn(app), select.value)

    run(go)
    assert seen["first"] == DEFAULT_MANAGER_LINE
    for line in order:
        file, drawn, closed, height = seen[line]
        assert file == line and drawn == _marks(line), line
        name = RAIL_NAMES[line] + (" (default)" if line == DEFAULT_MANAGER_LINE else "")
        assert closed.startswith(f"{name}  {RAILS[line]['top']}") and height == 1, closed
    assert seen["told"] == [
        f"Saved {LINE_LABEL}: {RAIL_NAMES[line]} · Undo: ctrl+z" for line in order
    ]
    assert seen["undone"] == (OTHERS[-1], _marks(OTHERS[-1]), OTHERS[-1])


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("line", OTHERS)
def test_a_new_app_starts_with_the_line_the_file_names(line: str) -> None:
    seen: list[object] = []

    async def go(pilot: Pilot[None]) -> None:
        seen.append(_drawn(fleet_app(pilot)))
        seen.append((await _display_tab(pilot)).value)

    settings_service.set_manager_line(line)
    run(go)
    assert seen == [_marks(line), line]


@pytest.mark.usefixtures("shop")
def test_a_file_that_cannot_be_written_puts_the_choice_back_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def refuses(*_a: object, **_kw: object) -> UiSettings:
        raise OSError("the disk is full")

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        told = toast_log.record(app)
        select = await _display_tab(pilot)
        monkeypatch.setattr(settings_service, "set_manager_line", refuses)
        select.value = "bracket"
        await settle(app)
        seen["after"] = (select.value, _drawn(app))
        seen["told"] = [text for text in told if "the disk is full" in text]

    run(go)
    assert seen["after"] == ("thin", _marks("thin")) and len(seen["told"]) == 1


def _group(marks: Mapping[RailPart, str]) -> list[str]:
    """The small group a choice is shown on, with ``marks``."""
    rows: list[tuple[RailPart, str, str]] = [
        ("top", "manager", "docs"),
        ("middle", "coder", "coder"),
        ("end", "tester", "tester"),
    ]
    return [f"{marks[part]}{icons.role_icon(role)} {name}" for part, role, name in rows]


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("size", [(140, 40), (80, 24)], ids=["wide", "80x24"])
@pytest.mark.parametrize("by", ["keyboard", "mouse"])
def test_the_open_list_shows_each_line_on_a_small_group_and_takes_a_pick(
    by: str, size: tuple[int, int]
) -> None:
    """Each choice is as it will look, whole at 80x24 too; the mouse may take any of its rows."""
    seen: dict[str, Any] = {}

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        select = await _display_tab(pilot)
        select.focus()
        await pilot.press("enter")
        await settle(app)
        overlay = select.query_one(SelectOverlay)
        seen["list"] = _rows_of(app, overlay)
        if by == "keyboard":
            await pilot.press("down", "enter")
        else:
            await pilot.click(overlay, offset=(20, 5))  # the last row of the second
        await settle(app)
        seen["picked"] = (load_config().ui.manager_line, _drawn(app)["docs"], select.expanded)

    run(go, size=size)
    rows = seen["list"]
    assert len(rows) == 3 * len(MANAGER_LINES), rows
    for index, line in enumerate(MANAGER_LINES):
        marks, own = RAILS[line], rows[3 * index : 3 * index + 3]
        assert own[0].strip().startswith(RAIL_NAMES[line]), own
        assert [row[-len(ends) :] for row, ends in zip(own, _group(marks), strict=True)] == [
            *_group(marks)
        ], own
    assert seen["picked"] == ("bracket", "╭╴", False)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("seats", [(), SEATS[:1]], ids=["never a second", "one"])
def test_a_project_with_one_manager_looks_the_same_with_every_line(
    seats: Sequence[ManagerSeat],
) -> None:
    drawn: list[list[object]] = []

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        drawn.append([list(row.render_line(0)) for row in app.sidebar.query(AgentRow)])

    for line in MANAGER_LINES:
        settings_service.set_manager_line(line)
        run(go, seats=seats)
    assert len(drawn[0]) == 6 and drawn[0] == drawn[1] == drawn[2]


TERMINALS = ("ansi-dark", "ansi-light")
"""The themes of the terminal's own colours, which no one can mix a softer one from."""


@pytest.mark.parametrize("name", TERMINALS)
def test_under_the_terminals_own_colours_each_manager_has_one_of_them(name: str) -> None:
    """They were all the faint line's grey there. The other two lines are that grey still."""
    theme = BUILTIN_THEMES[name]
    assert theme.ansi and theme.dark is (name == "ansi-dark")
    own = [Color.parse(rail_ink(theme, index)) for index in range(len(RAIL_TONES))]
    assert len({ink.number for ink in own}) == len(own) == 5, own
    grey = Color.parse(rail_ink(theme))
    assert {ink.type for ink in own} == {ColorType.STANDARD}, "the terminal paints each"
    grounds = {Color.parse(ground).number for ground in ("black", "white", "bright_white")}
    assert not {ink.number for ink in own} & {grey.number, *grounds}, "none is lost on a ground"
    assert rail_ink(theme, 5) == rail_ink(theme, 0), "a sixth manager begins them again"
    assert rail_ink(theme) == rail_ink(theme, lit=True) == "bright_black"


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("name", TERMINALS)
def test_the_sidebar_draws_them_so(name: str) -> None:
    """In the cells of each group's rows, whether its manager is selected or not."""
    seen: dict[str, list[set[object]]] = {}

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.theme = name
        for line in ("thin", "colour"):
            app.sidebar.show_display(usage=True, marks=True, live_count=True, manager_line=line)
            for selected in ("stray", "docs"):
                app.sidebar.select(row_of(app, selected).selection_key)
                await settle(app)
                await pilot.pause()
                mark = RAILS[line]["end"].strip()
                inks = [
                    {
                        segment.style.color
                        for segment in row_of(app, label).render_line(0)
                        if mark in segment.text and segment.style is not None
                    }
                    for label in ("tester-links", "coder-routes")
                ]
                seen[f"{line}, {selected} selected"] = [set(ink) for ink in inks]

    run(go)
    assert all(len(ink) == 1 for inks in seen.values() for ink in inks), seen
    for selected in ("stray", "docs"):
        docs, api = seen[f"colour, {selected} selected"]
        assert docs != api, (selected, docs)
        thin, other = seen[f"thin, {selected} selected"]
        assert thin == other and thin not in (docs, api), (selected, thin)


@pytest.mark.usefixtures("shop")
def test_each_manager_has_its_own_colour_in_that_line_alone() -> None:
    """The other two are in the one faint ink, and take the accent while their manager is
    selected; the coloured one keeps its colour then."""
    seen: dict[str, dict[str, set[str]]] = {}

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        theme = app.current_theme
        said = {
            "faint": rail_ink(theme),
            "lit": rail_ink(theme, lit=True),
            "first": rail_ink(theme, 0),
            "second": rail_ink(theme, 1),
        }
        for line in MANAGER_LINES:
            app.sidebar.show_display(usage=True, marks=True, live_count=True, manager_line=line)
            for selected in ("coder-pages", "docs"):
                app.sidebar.select(row_of(app, selected).selection_key)
                await settle(app)
                inks = {
                    label: str(row_of(app, label)._rail(False).style)
                    for label in ("tester-links", "coder-routes")
                }
                named = {ink: name for name, ink in said.items()}
                seen.setdefault(line, {})[selected] = {named[ink] for ink in inks.values()}

    run(go)
    for line in ("thin", "bracket"):
        assert seen[line] == {"coder-pages": {"faint"}, "docs": {"lit", "faint"}}, line
    assert seen["colour"] == {"coder-pages": {"first", "second"}, "docs": {"first", "second"}}
