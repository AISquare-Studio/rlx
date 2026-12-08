"""Silence mode (OA2): one click on the bottom bar's toggle, and rlx neither rings the terminal
bell nor draws the needs-you mark (OA3's dot) anywhere; another click brings the marks back,
with no ring for what flipped meanwhile.

One persisted state: ``[ui] bell``. Off is silence mode, and App settings ▸ Display's row and
the toggle turn that one switch, so the two cannot disagree. What counts as a need is the
needs model's still (``services.needs``): silence changes what is drawn and heard, nothing
else, and the bell keeps comparing the rows as they are.

The bell sources it silences, each spied on below Textual's own ``App.bell``, under every gate:

- asq's sidebar, for an agent that newly needs the person (``Sidebar._ring_on_attention``);
- ``board -w``'s board, which rings for itself (``BoardPanel.show_agents``, standalone);
- Textual's own bells in either app (a disabled key, an error: ``App.bell``).

Each "on" test fails on rc: asq has no toggle there, ``board -w`` rings whatever ``[ui] bell``
says, and every surface draws its mark. The toggle's names are read off the module where a test
reads them, so on rc each test fails on its own and each "off" one passes.
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
import threading
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from textual.app import App
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Checkbox, OptionList, Static, TabbedContent
from typer.testing import CliRunner

from aisquare.cli import watch
from aisquare.cli.app import app as cli_app
from aisquare.cli.ui import board as board_mod
from aisquare.cli.ui import icons
from aisquare.cli.ui import sidebar as sidebar_mod
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.sidebar import (
    AppSettingsSelected,
    CardChips,
    GroupHeader,
    OthersSection,
    SettingsRow,
    StatusLine,
)
from aisquare.cli.ui.views.app_settings import DISPLAY_TAB
from aisquare.core import paths
from aisquare.models import FleetAgentStatus, ProjectInfo, TeamEvent
from aisquare.services import fleet as fleet_service
from aisquare.services import needs as needs_model
from aisquare.services import settings as settings_service
from aisquare.services import team as team_service
from tests.rendered import plain as _plain
from tests.test_board_needs_you import CODER as BOARD_CODER
from tests.test_board_needs_you import CODER_2 as BOARD_CODER_2
from tests.test_board_needs_you import MANAGER as BOARD_MANAGER
from tests.test_board_needs_you import PROJECT as BOARD_PROJECT
from tests.test_board_needs_you import Standalone, _event, _row, _team, lane_rows
from tests.test_board_needs_you import board as _board
from tests.test_calm_needs_you_mark import needing as _needing
from tests.test_fleet_cli import _agent, _install, _status
from tests.test_fleet_cli import resolved as _resolved
from tests.test_the_bell_says_what_needs_you import CODER, _alphas_board, _lane
from tests.test_the_bell_says_what_needs_you import alpha_needs_you as _alpha_needs_you
from tests.test_the_bell_says_what_needs_you import now as _now
from tests.test_ui_shell import (
    SIZE,
    Script,
    card_for,
    composited_text,
    drive,
    fleet_app,
    refreshed,
    row_for,
    seed,
    session_use,
    settle,
    shown,
    to_the_sidebar,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.ui_workers import settle_page

#: Re-exported so pytest collects them here (the guards are autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script
needing = _needing
alpha_needs_you = _alpha_needs_you
now = _now  # alpha_needs_you's own time, read as each test starts (#766)
board = _board
resolved = _resolved

MARK = needs_model.MARK
TOGGLE = "#silence-toggle"


@pytest.fixture
def rung(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every terminal bell an app sounds, by the app's class: the spy is Textual's own
    ``App.bell``, under asq's and ``board -w``'s gates, where a bell leaves for the terminal."""
    bells: list[str] = []

    def spy(self: App[Any]) -> None:
        bells.append(type(self).__name__)

    monkeypatch.setattr(App, "bell", spy)
    return bells


async def _click_the_toggle(pilot: Pilot[None], app: FleetApp) -> None:
    await to_the_sidebar(app)
    await pilot.click(TOGGLE)
    await settle(app)


SHOWN_OFF = icons.SOUND_ON_ICON
"""The toggle while silence is off: the sound-on icon (``icons.SOUND_ON_ICON``), in the text
colour."""
SHOWN_ON = f"{icons.SOUND_OFF_ICON} (struck) (muted)"
"""The toggle while silence is on: the sound-off icon struck through, in the muted ink (its
``-on`` class). In a set where the two are one glyph (IC1), the stroke says silence is on
without colour (WCAG 1.4.1), and the ink with it."""


def struck_text(widget: Widget) -> str:
    """What ``widget`` draws struck through on its first line, as it renders it."""
    strip = widget.render_line(0)
    return "".join(s.text for s in strip if s.style is not None and s.style.strike).strip()


def _toggle_seen(app: FleetApp) -> tuple[str, str, bool]:
    toggle = app.query_one(sidebar_mod.SilenceToggle)
    drawn = shown(toggle)
    struck = " (struck)" if drawn and struck_text(toggle) == drawn.strip() else ""
    muted = " (muted)" if toggle.has_class("-on") else ""
    return f"{drawn}{struck}{muted}", str(toggle.tooltip), app.silenced


# --- the toggle: one click, one switch, kept -----------------------------------------------


def test_one_click_on_the_bottom_bars_toggle_turns_silence_on_and_another_off(
    tmp_path: Path, script: Script
) -> None:
    """Acceptance 4: one click toggles it, and the file says so at once; the icon and its words
    say which. The words name it, and no command (R13)."""
    seed(tmp_path, ("prj_alpha", "alpha", None))

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await settle(app)
        seen: dict[str, Any] = {"before": (*_toggle_seen(app), settings_service.ui_settings())}
        await _click_the_toggle(pilot, app)
        seen["on"] = (*_toggle_seen(app), settings_service.ui_settings())
        await _click_the_toggle(pilot, app)
        seen["off"] = (*_toggle_seen(app), settings_service.ui_settings())
        seen["said"] = [n.message for n in app._notifications]
        return seen

    seen = drive(go)
    icon, tip, quiet, ui = seen["before"]
    assert (icon, tip, quiet, ui.bell) == (
        SHOWN_OFF,
        sidebar_mod.SILENCE_OFF_TIP,
        False,
        True,
    )
    icon, tip, quiet, ui = seen["on"]
    assert (icon, tip, quiet, ui.bell) == (
        SHOWN_ON,
        sidebar_mod.SILENCE_ON_TIP,
        True,
        False,
    )
    icon, tip, quiet, ui = seen["off"]
    assert (icon, tip, quiet, ui.bell) == (
        SHOWN_OFF,
        sidebar_mod.SILENCE_OFF_TIP,
        False,
        True,
    )
    for words in (sidebar_mod.SILENCE_OFF_TIP, sidebar_mod.SILENCE_ON_TIP, *seen["said"]):
        assert words.startswith("Silence"), words
        assert not re.search(r"\b(rlx|aisquare|asq)\s+[a-z]", words), words  # no command
        assert "`" not in words and "--" not in words, words
    assert len(seen["said"]) == 2, seen["said"]


def test_the_toggle_and_the_display_row_are_one_switch(tmp_path: Path, script: Script) -> None:
    """Acceptance 1: one persisted state, ``[ui] bell``. The toggle unticks App settings ▸
    Display's row as it saves, and a tick there turns the toggle off again: they cannot
    disagree."""
    seed(tmp_path, ("prj_alpha", "alpha", None))

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle(app)
        app.query_one("#app-settings-tabs", TabbedContent).active = DISPLAY_TAB
        await settle(app)
        box = app.query_one("#ui-bell", Checkbox)
        seen: dict[str, Any] = {"row": box.value, "label": str(box.label)}
        await pilot.click(TOGGLE)
        await settle(app)
        seen["row after the toggle"] = box.value
        seen["file after the toggle"] = settings_service.ui_settings().bell
        await pilot.click("#ui-bell")
        await settle(app)
        seen["toggle after the row"] = _toggle_seen(app)
        seen["file after the row"] = settings_service.ui_settings().bell
        return seen

    seen = drive(go)
    assert seen["row"] is True and "needs-you dots" in seen["label"], seen
    assert seen["row after the toggle"] is False and seen["file after the toggle"] is False
    assert seen["toggle after the row"] == (
        SHOWN_OFF,
        sidebar_mod.SILENCE_OFF_TIP,
        False,
    ), seen
    assert seen["file after the row"] is True


def test_silence_is_still_on_when_the_app_starts_again(tmp_path: Path, script: Script) -> None:
    """Acceptance 3: toggled on, the app closed and started again in the same (scratch) home:
    still on, as the toggle shows and the file holds."""
    seed(tmp_path, ("prj_alpha", "alpha", None))
    config = paths.config_path()

    async def toggle(pilot: Pilot[None]) -> bool:
        app = fleet_app(pilot)
        await settle(app)
        await _click_the_toggle(pilot, app)
        return app.silenced

    async def again(pilot: Pilot[None]) -> tuple[str, str, bool]:
        app = fleet_app(pilot)
        await settle(app)
        return _toggle_seen(app)

    assert drive(toggle) is True
    assert tomllib.loads(config.read_text(encoding="utf-8"))["ui"]["bell"] is False
    assert drive(again) == (SHOWN_ON, sidebar_mod.SILENCE_ON_TIP, True)


@pytest.mark.parametrize("size", [(60, 24), (100, 30)], ids=["60x24", "100x30"])
@pytest.mark.parametrize("silence", [False, True], ids=["off", "on"])
def test_the_bottom_bar_fits_the_toggle_at_the_end_of_the_settings_row(
    tmp_path: Path, script: Script, size: tuple[int, int], silence: bool
) -> None:
    """Acceptance 5: at 60x24 and at 100 columns the toggle ends the *⚙ Settings* row, inside
    the sidebar, its icon whole; the row's words and the doctor's ✗/⚠ beside them are whole,
    and the status line under it keeps the sidebar's whole width, its figures with it."""
    seed(tmp_path, ("prj_alpha", "alpha", None))
    if silence:
        settings_service.set_display_choice("bell", False)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await to_the_sidebar(app)
        app.query_one(SettingsRow).show_findings(1, 2)  # the doctor's widest badge
        await settle(app)
        row, toggle = app.query_one(SettingsRow), app.query_one(sidebar_mod.SilenceToggle)
        line = app.query_one(StatusLine)
        others = app.query_one(OthersSection)
        return {
            "row": row.region,
            "toggle": toggle.region,
            "line": line.region,
            "others": others.content_region,
            "drawn": composited_text(app, toggle),
            "words": composited_text(app, row).rstrip(),
            "said": composited_text(app, line).rstrip(),
        }

    seen = drive(go, size=size, headroom=session_use((1, 42.0)))
    row, toggle, line, others = seen["row"], seen["toggle"], seen["line"], seen["others"]
    assert row.height == toggle.height == 1 and row.y == toggle.y, seen
    assert others.contains_region(row) and others.contains_region(toggle), seen
    assert row.right <= toggle.x and toggle.right == others.right, seen
    icon = icons.SOUND_OFF_ICON if silence else icons.SOUND_ON_ICON
    assert seen["drawn"].strip() == icon, seen["drawn"]
    assert seen["words"].endswith("Settings  ✗ 1  ⚠ 2"), seen["words"]
    assert line.y > row.y and (line.x, line.right) == (others.x, others.right), seen
    assert "% " in seen["said"] or "% left" in seen["said"], seen["said"]  # its figure stays


# --- the sidebar: card, group header, agent row, and the bell ---------------------------------


def _sidebar_marks(app: FleetApp) -> dict[str, bool]:
    """Whether each sidebar surface draws the mark, or says it in its tooltip."""
    widgets: dict[str, Widget] = {
        "alpha card": card_for(app, "prj_alpha").query_one(CardChips),
        "beta card": card_for(app, "prj_beta").query_one(CardChips),
        "tools header": next(h for h in app.sidebar.query(GroupHeader) if h.group.name == "tools"),
        "alpha row": row_for(app, "agt_alpha_coder-1"),
        "beta row": row_for(app, "agt_beta_coder-1"),
    }
    return {
        name: MARK in composited_text(app, widget) or MARK in str(widget.tooltip or "")
        for name, widget in widgets.items()
    }


@pytest.mark.usefixtures("needing")
def test_silence_on_draws_no_mark_in_the_sidebar_and_rings_nothing_and_off_rings_nothing_old(
    script: Script, rung: list[str]
) -> None:
    """With silence on, the card, the group header and the agent row draw no mark and say none,
    and an agent that newly needs the person rings nothing. Turned off, every mark is back and
    nothing rings for that flip; the next one rings once, as on rc."""
    coder = script["prj_alpha"][1]
    script["prj_alpha"][1] = coder.model_copy(update={"state": "working"})

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await settle(app)
        seen: dict[str, Any] = {"start": _sidebar_marks(app)}
        await _click_the_toggle(pilot, app)
        seen["silenced"] = _sidebar_marks(app)
        script["prj_alpha"][1] = coder  # coder-1 now needs the person
        await refreshed(app)
        seen["flipped while silent"] = _sidebar_marks(app)
        seen["rung while silent"] = list(rung)
        await _click_the_toggle(pilot, app)
        seen["back"] = _sidebar_marks(app)
        seen["rung on the way back"] = list(rung)
        await refreshed(app)
        seen["rung on the next frame"] = list(rung)
        coder_2 = script["prj_alpha"][2]
        script["prj_alpha"][2] = coder_2.model_copy(update={"state": "attention"})
        await refreshed(app)
        seen["rung for a new flip"] = list(rung)
        return seen

    seen = drive(go, headroom=session_use((1, 42.0)))
    assert seen["start"] == {
        "alpha card": False,
        "beta card": True,
        "tools header": True,
        "alpha row": False,
        "beta row": True,
    }, seen["start"]
    assert not any(seen["silenced"].values()), seen["silenced"]
    assert not any(seen["flipped while silent"].values()), seen["flipped while silent"]
    assert seen["rung while silent"] == [], "silence: a new need rings nothing"
    assert all(seen["back"].values()), seen["back"]
    assert seen["rung on the way back"] == [] and seen["rung on the next frame"] == []
    assert seen["rung for a new flip"] == ["FleetApp"], "silence off: one bell per flip"


@pytest.mark.usefixtures("needing")
def test_a_second_asq_on_the_same_home_follows_the_toggle_at_its_next_frame(
    script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two asqs on one home (the instances chip's case), one switch: silence clicked on in one
    is followed by the other at its next frame, before that frame's rows can ring, so a need
    that starts then neither rings nor draws a mark there; its open App settings ▸ Display row
    unticks too. Clicked off in the first, the other's marks come back at its next frame with
    no ring for that need, and a need after it rings once. Before, the other asq read ``[ui]
    bell`` only at its start and its own saves: it rang, and drew every mark."""
    coder = script["prj_alpha"][1]
    script["prj_alpha"][1] = coder.model_copy(update={"state": "working"})
    apps: dict[str, App[Any]] = {}
    bells: list[str] = []

    def spy(self: App[Any]) -> None:
        bells.append(next((name for name, app in apps.items() if app is self), "?"))

    monkeypatch.setattr(App, "bell", spy)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        other = apps["other"] = fleet_app(pilot)  # the asq that only follows
        other.post_message(AppSettingsSelected())
        await settle(other)
        other.query_one("#app-settings-tabs", TabbedContent).active = DISPLAY_TAB
        await settle(other)
        row = other.query_one("#ui-bell", Checkbox)
        clicked = apps["clicked"] = FleetApp(refresh_seconds=3600, doctor=lambda: [])
        seen: dict[str, Any] = {}
        async with clicked.run_test(size=SIZE) as here:
            await here.pause()
            await settle(clicked)
            await _click_the_toggle(here, clicked)
            seen["clicked"] = _toggle_seen(clicked)
            seen["other before its frame"] = _toggle_seen(other)
            script["prj_alpha"][1] = coder  # coder-1 now needs the person
            await refreshed(other)
            seen["other at its frame"] = (*_toggle_seen(other), row.value)
            seen["other's marks"] = _sidebar_marks(other)
            seen["rung while silent"] = list(bells)
            await _click_the_toggle(here, clicked)
            await refreshed(other)
            seen["other back"] = (*_toggle_seen(other), row.value)
            seen["other's marks back"] = _sidebar_marks(other)
            seen["rung on the way back"] = list(bells)
            coder_2 = script["prj_alpha"][2]
            script["prj_alpha"][2] = coder_2.model_copy(update={"state": "attention"})
            await refreshed(other)
            seen["rung for a new need"] = list(bells)
        return seen

    seen = drive(go, headroom=session_use((1, 42.0)))
    on = (SHOWN_ON, sidebar_mod.SILENCE_ON_TIP, True)
    off = (SHOWN_OFF, sidebar_mod.SILENCE_OFF_TIP, False)
    assert seen["clicked"] == on and seen["other before its frame"] == off, seen
    assert seen["other at its frame"] == (*on, False), seen["other at its frame"]
    assert not any(seen["other's marks"].values()), seen["other's marks"]
    assert seen["rung while silent"] == [], "the other asq: silence, so no bell"
    assert seen["other back"] == (*off, True), seen["other back"]
    assert all(seen["other's marks back"].values()), seen["other's marks back"]
    assert seen["rung on the way back"] == [], "no ring for a need it saw while silent"
    assert seen["rung for a new need"] == ["other"], seen["rung for a new need"]


@pytest.mark.usefixtures("needing")
@pytest.mark.parametrize("silence", [False, True], ids=["clicked-on", "clicked-off"])
def test_a_click_while_a_frame_is_read_is_not_undone_by_that_frame(
    script: Script, rung: list[str], monkeypatch: pytest.MonkeyPatch, silence: bool
) -> None:
    """Tester #7687: the toggle clicked after a frame's read found the file, before the frame is
    painted. The read is held right there, in its read of ``[ui] bell``, while the click lands,
    and coder-1's new need is in that frame. The frame keeps the click: clicked on, the need
    rings nothing; clicked off, it rings once. Two frames on, the click stands and nothing more
    rang. ``silence``: as it was before the click."""
    coder = script["prj_alpha"][1]
    script["prj_alpha"][1] = coder.model_copy(update={"state": "working"})
    real_read = settings_service.bell_setting
    armed, began, release = threading.Event(), threading.Event(), threading.Event()

    def held_read() -> bool | None:
        found = real_read()  # the file as the frame's read finds it, before the click
        if armed.is_set() and threading.current_thread() is not threading.main_thread():
            armed.clear()
            began.set()
            release.wait(60)
        return found

    monkeypatch.setattr(settings_service, "bell_setting", held_read)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await settle(app)
        if silence:
            await _click_the_toggle(pilot, app)
        await to_the_sidebar(app)
        armed.set()
        script["prj_alpha"][1] = coder  # coder-1 now needs the person, in the held frame
        app.refresh_data()
        assert await asyncio.to_thread(began.wait, 30), "the frame's read never began"
        await pilot.click(TOGGLE)
        await settle_page(app, group="not-the-fleet-read")  # the click lands; the read holds
        seen: dict[str, Any] = {"clicked": app.silenced}
        release.set()
        await settle(app)
        seen["painted"], seen["rung"] = app.silenced, list(rung)
        await refreshed(app)
        await refreshed(app)
        seen["later"], seen["rung later"] = app.silenced, list(rung)
        return seen

    seen = drive(go, headroom=session_use((1, 42.0)))
    clicked = not silence
    assert seen["clicked"] is clicked, seen
    assert seen["painted"] is clicked, "the frame read before the click undid it"
    assert seen["rung"] == ([] if clicked else ["FleetApp"]), seen
    assert (seen["later"], seen["rung later"]) == (clicked, seen["rung"]), seen


@pytest.mark.usefixtures("needing")
def test_a_config_file_that_cannot_be_read_keeps_silence_as_shown(
    script: Script, rung: list[str]
) -> None:
    """asq reads ``[ui] bell`` with each frame now; a file it cannot read then (one being edited
    by hand) keeps what is shown, rather than fall back to the default and ring: no bell and
    no mark for a need that starts while it is broken. Mended, the next frame reads it again."""
    settings_service.set_display_choice("bell", False)
    config = paths.config_path()
    saved = config.read_text(encoding="utf-8")
    coder = script["prj_alpha"][1]
    script["prj_alpha"][1] = coder.model_copy(update={"state": "working"})

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await settle(app)
        seen: dict[str, Any] = {"start": app.silenced}
        config.write_text("[ui\nbell = tru", encoding="utf-8")  # half-way through an edit
        with pytest.raises(tomllib.TOMLDecodeError):  # the premise: no reader can read it
            tomllib.loads(config.read_text(encoding="utf-8"))
        script["prj_alpha"][1] = coder  # coder-1 now needs the person
        await refreshed(app)
        seen["broken"] = (app.silenced, _sidebar_marks(app), list(rung))
        config.write_text(saved.replace("bell = false", "bell = true"), encoding="utf-8")
        await refreshed(app)
        seen["mended"] = (app.silenced, list(rung))
        return seen

    seen = drive(go, headroom=session_use((1, 42.0)))
    assert seen["start"] is True, seen
    quiet, marks, bells = seen["broken"]
    assert quiet is True and not any(marks.values()) and bells == [], seen["broken"]
    assert seen["mended"] == (False, []), "read again once mended, with no ring for old needs"


# --- the board, the Manager tab and the agent's view, in asq -----------------------------


@pytest.mark.usefixtures("alpha_needs_you")
@pytest.mark.parametrize("silence", [True, False], ids=["on", "off"])
def test_the_board_the_manager_tab_and_the_agent_view_draw_no_mark_in_silence(
    script: Script, monkeypatch: pytest.MonkeyPatch, rung: list[str], silence: bool
) -> None:
    """With silence on (turned on while the board is open, so each surface is drawn again): the
    lane lists no agent waiting in its pane (the manager's ❓ stays: no mark), the team block
    and the Stream say their words with no mark, select mode's frozen feed too, the Manager
    tab's strip counts coder-1 as waiting, its view's info line draws none, and Textual's own
    bell rings nothing. Off, each is as on rc with OA3."""
    waiting = script["prj_alpha"][1]
    script["prj_alpha"][1] = waiting.model_copy(
        update={"agent": waiting.agent.model_copy(update={"session_id": "ses_coder"})}
    )
    read = team_service.board_read
    asked = TeamEvent(
        seq=2, id="evt_alpha2", project_id="prj_alpha", session_id="ses_coder", kind="attention",
        text="Claude needs your permission", created_at=datetime.now(UTC),
    )  # fmt: skip

    def with_a_need(**kwargs: Any) -> team_service.BoardRead:
        held = read(**kwargs)
        return held._replace(events=[*held.events, asked])

    monkeypatch.setattr(team_service, "board_read", with_a_need)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        if silence:
            await _click_the_toggle(pilot, app)
        panel.query_one("#tasks").focus()
        await settle(app)
        feed = panel.query_one("#feed", OptionList)
        seen: dict[str, Any] = {
            "lane": _lane(panel),
            "team": shown(panel.query_one("#sessions", Static)),
            "stream": [
                feed.get_option_at_index(i).prompt.plain  # type: ignore[union-attr]
                for i in range(feed.option_count)
            ],
        }
        if not panel._wide():
            await pilot.press("b")  # the Stream in sight
        await pilot.press("v")
        await settle(app)
        seen["select"] = shown(panel.query_one("#feedstatic", Static))
        await pilot.press("v")
        await settle(app)
        app.query_one("#project-prj_alpha", TabbedContent).active = "tab-manager"
        await settle(app)
        seen["strip"] = shown(app.query_one("#project-prj_alpha").query_one("#team-strip", Static))
        await pilot.click(row_for(app, CODER))
        await settle(app)
        seen["info"] = shown(app.query_one(f"#agent-{CODER} #agent-header", Static))
        await app.action_bell()  # Textual's own bell, as a disabled key or an error sounds it
        await settle(app)
        seen["rung"] = list(rung)
        return seen

    seen = drive(go)
    needs = "needs you: Claude needs your permission"
    if silence:
        assert not any("waits for you in its pane" in row for row in seen["lane"]), seen["lane"]
        assert any("staging or prod first?" in line for line in seen["stream"]), seen["stream"]
        for where in ("lane", "stream"):
            assert not any(MARK in row for row in seen[where]), (where, seen[where])
        for where in ("team", "select", "strip", "info"):
            assert MARK not in seen[where], (where, seen[where])
        assert "NEEDS YOU" not in seen["team"], seen["team"]
        chip = " needs you  Claude needs your permission"  # the Stream's kind chip, its words
        assert any(chip in line for line in seen["stream"]) and needs in seen["select"]
        assert seen["rung"] == [], "silence: Textual's own bell rings nothing"
    else:
        assert any(f"{MARK} coder-1 waits for you in its pane" in r for r in seen["lane"])
        assert f"{MARK} NEEDS YOU" in seen["team"], seen["team"]
        chip = f"{MARK} needs you  Claude needs your permission"
        assert any(chip in line for line in seen["stream"]), seen["stream"]
        assert f"{MARK} {needs}" in seen["select"], seen["select"]
        assert f"1{MARK}" in seen["strip"] and MARK in seen["info"], seen
        assert seen["rung"] == ["FleetApp"], seen["rung"]


def _without_questions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The board's read with no question in it: the lane can then list only agents waiting in
    their panes, the one need silence hides."""
    read = team_service.board_read

    def no_question(**kwargs: Any) -> team_service.BoardRead:
        held = read(**kwargs)
        return held._replace(events=[e for e in held.events if e.kind != "question"])

    monkeypatch.setattr(team_service, "board_read", no_question)


@pytest.mark.usefixtures("alpha_needs_you")
@pytest.mark.parametrize("silence", [True, False], ids=["on", "off"])
def test_the_lane_in_silence_says_silence_hides_the_waiting_never_that_nothing_needs_you(
    script: Script, monkeypatch: pytest.MonkeyPatch, silence: bool
) -> None:
    """Alpha's coder-1 waits in its pane, and no question is asked. With silence on the lane
    lists nothing, and says that silence leaves the waiting agents out and where to turn it off:
    "nothing needs you — the manager is working" would be untrue. Off, as on rc with OA3."""
    _without_questions(monkeypatch)

    async def go(pilot: Pilot[None]) -> list[str]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        if silence:
            await _click_the_toggle(pilot, app)
        panel.query_one("#tasks").focus()
        await settle(app)
        return lane_rows(panel)

    lane = drive(go)
    if silence:
        assert not any("nothing needs you" in row for row in lane), lane
        assert lane[0].startswith("silence hides agents waiting"), lane
        assert lane == [board_mod.silenced_lane_words()], lane
    else:
        lead, *rows = lane
        assert lead.startswith("needs you") and len(rows) == 1, lane
        assert f"{MARK} coder-1 waits for you in its pane" in rows[0], lane


@pytest.mark.usefixtures("alpha_needs_you")
def test_in_silence_a_failed_turn_keeps_its_lane_row_draws_no_dot_and_rings_nothing(
    script: Script, monkeypatch: pytest.MonkeyPatch, rung: list[str]
) -> None:
    """#766's failed turn (RA3) with silence on: its ❗ row stays on the lane, as the 🚫 and ❓
    rows do, being no dot; alpha's card draws no dot, and the failure rings nothing. Turned
    off, the card's dot is back and nothing rings for the flip silence saw."""
    _without_questions(monkeypatch)
    coder = script["prj_alpha"][1]
    script["prj_alpha"][1] = coder.model_copy(update={"state": "working"})

    def card_dot(app: FleetApp) -> bool:
        chips = card_for(app, "prj_alpha").query_one(CardChips)
        return MARK in composited_text(app, chips) or MARK in str(chips.tooltip or "")

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        await _click_the_toggle(pilot, app)
        failed = {"state": "waiting", "turn_failed": "server_error: Overloaded"}
        script["prj_alpha"][1] = coder.model_copy(update=failed)
        await refreshed(app)
        panel.query_one("#tasks").focus()
        await settle(app)
        seen: dict[str, Any] = {"lane": lane_rows(panel), "dot": card_dot(app), "rung": list(rung)}
        await _click_the_toggle(pilot, app)
        await refreshed(app)
        seen["dot back"], seen["rung back"] = card_dot(app), list(rung)
        return seen

    seen = drive(go)
    lead, *rows = seen["lane"]
    assert lead.startswith("needs you") and len(rows) == 1, seen["lane"]
    assert "❗ coder-1's turn failed: open it to retry" in rows[0], rows
    assert seen["dot"] is False and seen["rung"] == [], seen
    assert seen["dot back"] is True and seen["rung back"] == [], seen


FLEET_FAILURES = {
    "lost": "✗ coder-1 is lost: open it to restart it",
    "tmux silent": "✗ tmux isn't answering: open it to see what to do",
}
"""#769's needs (RA4, RA5) as the lane says them: an agent's, and the project's own."""


@pytest.mark.usefixtures("alpha_needs_you")
@pytest.mark.parametrize("case", list(FLEET_FAILURES))
def test_in_silence_a_fleet_failure_keeps_its_lane_row_draws_no_dot_and_rings_nothing(
    script: Script, monkeypatch: pytest.MonkeyPatch, rung: list[str], case: str
) -> None:
    """#769's needs with silence on, as the failed turn's above: ``coder-1`` lost, or tmux
    answering for none of alpha's rows (the project's need, no agent's). Its ✗ row stays on the
    lane, being no dot; alpha's card draws no dot, and the failure rings nothing. Turned off,
    the card's dot is back, the project's need's too (``sidebar.bells_of``), and nothing rings
    for the flip silence saw."""
    _without_questions(monkeypatch)
    rows = [row.model_copy(update={"state": "working"}) for row in script["prj_alpha"]]
    script["prj_alpha"] = rows

    def card_dot(app: FleetApp) -> bool:
        chips = card_for(app, "prj_alpha").query_one(CardChips)
        return MARK in composited_text(app, chips) or MARK in str(chips.tooltip or "")

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        await _click_the_toggle(pilot, app)
        if case == "lost":
            lost = rows[1].model_copy(update={"state": "lost", "detail": "pane gone"})
            script["prj_alpha"] = [rows[0], lost]
        else:
            unheard = {"unheard": True, "state": "unknown"}
            script["prj_alpha"] = [row.model_copy(update=unheard) for row in rows]
        await refreshed(app)
        panel.query_one("#tasks").focus()
        await settle(app)
        seen: dict[str, Any] = {"lane": lane_rows(panel), "dot": card_dot(app), "rung": list(rung)}
        await _click_the_toggle(pilot, app)
        await refreshed(app)
        seen["dot back"], seen["rung back"] = card_dot(app), list(rung)
        return seen

    seen = drive(go)
    lead, *lane = seen["lane"]
    assert lead.startswith("needs you") and len(lane) == 1, seen["lane"]
    assert FLEET_FAILURES[case] in lane[0], lane
    assert seen["dot"] is False and seen["rung"] == [], seen
    assert seen["dot back"] is True and seen["rung back"] == [], seen


@pytest.mark.usefixtures("alpha_needs_you")
def test_the_silenced_lane_line_is_whole_in_asq_at_80_columns(
    script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tester #7687 (NIT): at 80x24 the line was cut ("…in their panes are not"). As drawn
    there, with silence on and nothing else to list, it is the whole line. The toggle's mark
    in it is struck through, as the toggle draws it in silence (IC1, addendum 2)."""
    _without_questions(monkeypatch)

    async def go(pilot: Pilot[None]) -> tuple[str, str]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        await _click_the_toggle(pilot, app)
        panel.query_one("#tasks").focus()
        await settle(app)
        lead = panel.query_one("#lane-lead")
        return composited_text(app, lead), struck_text(lead)

    drawn, struck = drive(go, size=(80, 24))
    assert drawn.strip() == board_mod.silenced_lane_words(), drawn
    assert struck == icons.SOUND_OFF_ICON, (struck, drawn)


# --- board -w: its own bell, its own read of the switch, and its plain frame -------------


@pytest.mark.parametrize("silence", [True, False], ids=["on", "off"])
def test_board_w_lane_in_silence_says_silence_hides_the_waiting_whether_or_not_one_waits(
    board: dict[str, Any], rung: list[str], silence: bool
) -> None:
    """``board -w`` with no question and no failed hand-over: with silence on its lane says that
    silence leaves the waiting agents out, the same words before and after coder-1 starts to
    wait (so the line itself is no mark), and nothing rings. Off, as on rc with OA3."""
    if silence:
        settings_service.set_display_choice("bell", False)
    board["agents"] = [_row(BOARD_MANAGER, "working"), _row(BOARD_CODER, "working")]

    async def run() -> dict[str, Any]:
        app = Standalone()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            seen: dict[str, Any] = {"idle": lane_rows(panel)}
            board["agents"] = [_row(BOARD_MANAGER, "working"), _row(BOARD_CODER, "attention")]
            panel.refresh_data()
            await settle_page(app)
            seen["waiting"] = lane_rows(panel)
            seen["rung"] = list(rung)
            return seen

    seen = asyncio.run(run())
    if silence:
        assert not any("nothing needs you" in row for row in seen["idle"]), seen["idle"]
        assert seen["idle"] == seen["waiting"], "the same line, whether or not one waits"
        assert seen["idle"] == [board_mod.silenced_lane_alone()], seen
        assert seen["rung"] == [], seen["rung"]
    else:
        assert seen["idle"] == [board_mod.NOTHING_NEEDS_YOU_ALONE], seen["idle"]
        lead, *rows = seen["waiting"]
        assert lead.startswith("needs you") and len(rows) == 1 and MARK in rows[0], seen
        assert seen["rung"] == ["Standalone"], seen["rung"]


def _stream(panel: BoardPanel) -> list[str]:
    feed = panel.query_one("#feed", OptionList)
    return [
        feed.get_option_at_index(i).prompt.plain  # type: ignore[union-attr]
        for i in range(feed.option_count)
    ]


@pytest.mark.parametrize("silence", [True, False], ids=["on", "off"])
def test_board_w_rings_nothing_and_draws_no_mark_in_silence(
    board: dict[str, Any], rung: list[str], silence: bool
) -> None:
    """``board -w`` reads the one switch (``[ui] bell``) as asq does: with silence on, a new need
    rings nothing, nor does Textual's own bell, and the lane, the team block and the Stream draw
    no mark. Off, the flip rings once, as on rc."""
    if silence:
        settings_service.set_display_choice("bell", False)
    board["agents"] = [_row(BOARD_MANAGER, "working"), _row(BOARD_CODER, "working")]
    board["events"] = [_event(1, "ses_coder", "attention", "Claude needs your permission")]

    async def run() -> dict[str, Any]:
        app = Standalone()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            board["agents"] = [_row(BOARD_MANAGER, "working"), _row(BOARD_CODER, "attention")]
            panel.refresh_data()
            await settle_page(app)
            await app.action_bell()
            await settle_page(app)
            return {
                "lane": lane_rows(panel),
                "team": _team(panel),
                "stream": _stream(panel),
                "rung": list(rung),
            }

    seen = asyncio.run(run())
    if silence:
        assert seen["rung"] == [], "silence: board -w rings nothing"
        for where in ("lane", "stream"):
            assert not any(MARK in row for row in seen[where]), (where, seen[where])
        assert MARK not in seen["team"] and "NEEDS YOU" not in seen["team"], seen["team"]
    else:
        assert seen["rung"] == ["Standalone", "Standalone"], seen["rung"]
        assert any(MARK in row for row in seen["lane"]), seen["lane"]
        assert f"{MARK} NEEDS YOU" in seen["team"], seen["team"]
        assert any(MARK in row for row in seen["stream"]), seen["stream"]


def test_board_w_follows_silence_turned_on_and_off_in_asq_at_its_next_read(
    board: dict[str, Any], rung: list[str]
) -> None:
    """The toggle is clicked in asq while ``board -w`` runs: its next fleet read reads the
    switch too, takes every mark away and rings nothing for a need that starts then (coder-2's
    prompt). Clicked off again: the next read brings every mark back and rings nothing for
    coder-2's need, which it saw while silent; a need after that rings once."""
    board["events"] = [_event(1, "ses_coder", "attention", "Claude needs your permission")]

    async def run() -> dict[str, Any]:
        app = Standalone()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            seen: dict[str, Any] = {"before": (lane_rows(panel), _team(panel), _stream(panel))}
            settings_service.set_display_choice("bell", False)  # as asq's toggle saves it
            board["sessions"] = [*board["sessions"], BOARD_CODER_2]
            board["agents"] = [*board["agents"], _row(BOARD_CODER_2, "attention")]
            panel.refresh_data()
            await settle_page(app)
            seen["after"] = (lane_rows(panel), _team(panel), _stream(panel))
            seen["silenced"] = app.silenced
            seen["rung"] = list(rung)
            settings_service.set_display_choice("bell", True)  # clicked off again
            panel.refresh_data()
            await settle_page(app)
            seen["back"] = (lane_rows(panel), _team(panel), _stream(panel))
            seen["rung back"] = (app.silenced, list(rung))
            board["agents"] = [_row(BOARD_MANAGER, "attention"), *board["agents"][1:]]
            panel.refresh_data()
            await settle_page(app)
            seen["rung for a new need"] = list(rung)
            return seen

    seen = asyncio.run(run())
    lane, team, stream = seen["before"]
    assert any(MARK in row for row in lane) and MARK in team and any(MARK in s for s in stream)
    lane, team, stream = seen["after"]
    assert seen["silenced"] is True and seen["rung"] == [], seen
    assert not any(MARK in row for row in [*lane, *stream]) and MARK not in team, seen["after"]
    lane, team, stream = seen["back"]
    waiting = [row for row in lane if MARK in row]
    assert len(waiting) == 2 and MARK in team and any(MARK in s for s in stream), seen["back"]
    assert seen["rung back"] == (False, []), "no ring for a need it saw while silent"
    assert seen["rung for a new need"] == ["Standalone"], seen["rung for a new need"]


def test_board_w_keeps_silence_while_the_file_cannot_be_read(
    board: dict[str, Any], rung: list[str]
) -> None:
    """``board -w`` reads ``[ui] bell`` with each fleet read; one it cannot make (a file being
    edited) keeps its silence, rather than fall back to the default and ring for a new need."""
    settings_service.set_display_choice("bell", False)
    board["agents"] = [_row(BOARD_MANAGER, "working"), _row(BOARD_CODER, "working")]

    async def run() -> tuple[bool, list[str], list[str]]:
        app = Standalone()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            paths.config_path().write_text("[ui\nbell = tru", encoding="utf-8")
            board["agents"] = [_row(BOARD_MANAGER, "working"), _row(BOARD_CODER, "attention")]
            panel.refresh_data()
            await settle_page(app)
            return app.silenced, lane_rows(panel), list(rung)

    quiet, lane, bells = asyncio.run(run())
    assert quiet is True and bells == [], (quiet, bells)
    assert not any(MARK in row for row in lane), lane


@pytest.mark.parametrize("silence", [True, False], ids=["on", "off"])
def test_board_w_plain_frame_draws_no_mark_in_silence(
    board: dict[str, Any], monkeypatch: pytest.MonkeyPatch, silence: bool
) -> None:
    """``board -w`` without Textual (``watch.board_frame``): the team block's and the feed's
    marks go with silence on, their words stay; a fleet it cannot read is said with no mark."""
    if silence:
        settings_service.set_display_choice("bell", False)
    board["events"] = [_event(1, "ses_coder", "attention", "Claude needs your permission")]

    frame = watch.board_frame(40, 160, BOARD_PROJECT).plain

    def unreadable(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(fleet_service, "list_agents", unreadable)
    unread = watch.board_frame(40, 160, BOARD_PROJECT).plain

    assert "needs you: Claude needs your permission" in frame, frame
    if silence:
        assert MARK not in frame and "NEEDS YOU" not in frame, frame
        assert MARK not in unread and f"  {watch.FLEET_UNREAD_QUIET}\n" in unread, unread
    else:
        assert frame.count(MARK) == 2 and f"{MARK} NEEDS YOU" in frame, frame
        assert f"  {watch.FLEET_UNREAD_PLAIN}\n" in unread, unread


# --- fleet ls ---------------------------------------------------------------------------------


@pytest.mark.usefixtures("resolved")
@pytest.mark.parametrize("silence", [True, False], ids=["on", "off"])
def test_fleet_ls_says_needs_you_without_the_dot_in_silence_and_its_json_keeps_the_state(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, silence: bool
) -> None:
    """``fleet ls`` (and ``fleet status``): with silence on, an agent on a permission prompt
    still says NEEDS YOU, in words with no dot, as the Stream and the text board say it (a
    manager reads ``fleet ls`` for who is blocked); ``--json`` is the data, its derived state
    as it is."""
    monkeypatch.setenv("NO_COLOR", "1")
    if silence:
        settings_service.set_display_choice("bell", False)
    asking = _status(_agent("tester-py311", "tester", pane="%9"), "attention", detail="permission")
    _install(monkeypatch, "list_agents", [asking])

    listed = runner.invoke(cli_app, ["fleet", "ls"])
    at_a_glance = runner.invoke(cli_app, ["fleet", "status"])
    data = runner.invoke(cli_app, ["--json", "fleet", "ls"])

    assert listed.exit_code == at_a_glance.exit_code == data.exit_code == 0, listed.output
    for out in (_plain(listed.stdout), _plain(at_a_glance.stdout)):
        if silence:
            assert MARK not in out and "waiting" not in out, out
            assert "tester-py311 tester NEEDS YOU permission %9" in out, out
        else:
            assert f"tester-py311 tester {MARK} NEEDS YOU permission %9" in out, out
    assert '"state": "attention"' in data.stdout, data.stdout
