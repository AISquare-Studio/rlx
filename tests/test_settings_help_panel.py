"""Settings explain themselves in one place (SU2): the page's description panel.

The owner, reviewing the settings: a section's dim line and each row's help line said the same
thing twice, and the page read wordy. Now no row draws its help and no section its line: one
panel, two lines tall, fixed at the bottom of every settings page (over App settings' Reset all
and saved note; at the bottom of the hub and of a project's Settings tab), says what the setting
under the mouse does, else the one the keyboard is on, else its section's line, else how to make
it say something. A keyboard never hovers: a tooltip alone would leave it out.

What is so now stays on the row: a status (Start at login's, *Detected: <app>*, a service that is
not running, a variable that decides) and a refusal. *Search settings* still finds a setting by a
word of its help, and Enter there puts the help in the panel.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from rich.text import Text
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Collapsible, Input, Static, TabbedContent

from aisquare.cli.ui.settings_kit import (
    ELLIPSIS,
    HINT,
    PANEL_LINES,
    HelpPanel,
    Section,
    SettingRow,
    fit,
)
from aisquare.cli.ui.sidebar import AppSettingsSelected, ProjectTitle, SettingsSelected
from aisquare.cli.ui.views import settings_captain, settings_tray, start_at_login
from aisquare.cli.ui.views.app_settings import (
    AGENT_ADVANCED,
    AGENT_TAB,
    AUTO_STOP_ABOUT,
    CROSS_AGENT_TIP,
    DISPLAY_TAB,
    FALLBACK_AGENT_TIP,
    HELP_PANEL,
    PREFERENCES_TAB,
    REMOTE_TAB,
    TIDY_LIMIT,
    UPDATES_CHECK,
    AppSettingsView,
)
from aisquare.cli.ui.views.project import ProjectView
from aisquare.cli.ui.views.settings import FRESH_ABOUT, NICKNAME_ABOUT, PAUSE_ABOUT
from aisquare.cli.ui.views.settings_hub import SettingsHubView, links
from tests.fleet_fakes import tmux_sessions_as
from tests.test_ui_app_settings import AppHost, drive, settle
from tests.test_ui_shell import card_for, fleet_app, seed
from tests.test_ui_shell import drive as drive_app
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.test_ui_shell import settle as settle_app

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

BODIES = {
    AGENT_TAB: "#agent-settings",
    PREFERENCES_TAB: "#user-preferences",
    DISPLAY_TAB: "#display-settings",
    REMOTE_TAB: "#remote-settings",
}
LONG = " ".join(["the words of a setting that says a great deal more than two lines hold"] * 6)


def _panel(host: AppHost) -> HelpPanel:
    return host.query_one(HelpPanel)


async def _open_every_fold(pilot: Pilot[None], host: AppHost) -> None:
    for fold in host.query(Collapsible):
        fold.collapsed = False
    await settle(pilot)


async def _on_tab(pilot: Pilot[None], host: AppHost, tab: str) -> None:
    host.query_one("#app-settings-tabs", TabbedContent).active = tab
    await settle(pilot)


def _drawn(root: Widget) -> list[str]:
    """Every line of text shown under ``root``, but the panel's: each Static's (a Label's
    too) that is laid out."""
    lines: list[str] = []
    for widget in root.query(Static).results(Static):
        if isinstance(widget, HelpPanel) or not widget.region.area:
            continue
        if any(not node.display for node in (widget, *widget.ancestors) if node is not root):
            continue
        lines.append(getattr(widget.visual, "plain", str(widget.render())))
    return lines


# --- fit: two lines, the rest cut with an ellipsis ------------------------------------------


def test_fit_keeps_words_that_fit_and_cuts_the_rest_at_the_second_line() -> None:
    short, cut_short = fit("Off: no PyPI lookup.", 40)
    two, cut_two = fit("one two three four five six seven eight nine ten eleven", 30)
    long, cut_long = fit(LONG, 30)
    assert (short.plain, cut_short) == ("Off: no PyPI lookup.", False)
    assert cut_two is False and len(two.plain.split("\n")) == 2
    lines = long.plain.split("\n")
    assert cut_long is True and len(lines) == PANEL_LINES
    assert lines[-1].endswith(ELLIPSIS), lines
    assert all(len(line) <= 30 for line in lines), lines
    assert fit("unmeasured", 0) == (Text("unmeasured"), False)


# --- no row draws its help; the panel says it -------------------------------------------------


def test_no_row_draws_its_help_and_no_section_its_line_on_any_tab() -> None:
    """Every tab of App settings, every fold open: no row's help and no section's line is
    drawn anywhere on the page, but in the panel. Each row is its line, and only what is so
    under it."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        await settle(pilot)
        seen: dict[str, Any] = {"words": set(), "drawn": [], "extra": []}
        for tab in BODIES:
            await _on_tab(pilot, host, tab)
            await _open_every_fold(pilot, host)
            body = host.query_one(BODIES[tab])
            for row in body.query(SettingRow):
                if row.help:
                    seen["words"].add(row.help)
                extra = [
                    child
                    for child in row.children
                    if child is not row.status
                    and child is not row.control
                    and not child.has_class("setting-line")
                ]
                seen["extra"] += [repr(child) for child in extra]
            seen["words"] |= {s.about for s in body.query(Section) if s.about}
            seen["drawn"] += _drawn(body)
        return seen

    seen = drive(scenario)
    words, drawn = seen["words"], seen["drawn"]
    assert len(words) >= 10, words  # measured, not vacuous
    assert [w for w in words if any(w in line for line in drawn)] == []
    assert seen["extra"] == [], "a row is its line, and its status: nothing else"


def test_the_mouse_on_a_row_puts_its_help_in_the_panel() -> None:
    async def scenario(pilot: Pilot[None], host: AppHost) -> list[str]:
        await settle(pilot)
        await _on_tab(pilot, host, PREFERENCES_TAB)
        said = [_panel(host).said]
        await pilot.hover(f"#{UPDATES_CHECK}")
        await settle(pilot)
        said.append(_panel(host).said)
        await pilot.hover(f"#{settings_tray.SHOW_ROW}")
        await settle(pilot)
        said.append(_panel(host).said)
        return said

    assert drive(scenario) == [HINT, AppSettingsView.UPDATES_CHECK_ABOUT, settings_tray.ABOUT]


def test_the_keyboard_on_a_row_does_the_same_and_the_mouse_on_a_row_wins() -> None:
    """With the mouse on no setting, the panel follows the keyboard. The mouse on a row wins
    while it is there, whatever the keyboard does; off every row, the keyboard's row again.
    The mouse on the panel itself leaves what it says, to be read."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, str]:
        await settle(pilot)
        await _on_tab(pilot, host, PREFERENCES_TAB)
        panel = _panel(host)
        seen: dict[str, str] = {}
        host.query_one(f"#{UPDATES_CHECK}").focus()
        await settle(pilot)
        seen["keyboard"] = panel.said
        await pilot.hover(f"#{settings_tray.SHOW_ROW}")
        await settle(pilot)
        seen["mouse"] = panel.said
        host.query_one(f"#{TIDY_LIMIT}").focus()
        await settle(pilot)
        seen["keyboard moved, mouse stays"] = panel.said
        await pilot.hover(panel)
        await settle(pilot)
        seen["on the panel"] = panel.said
        await pilot.hover("#settings-title")
        await settle(pilot)
        seen["mouse off the rows"] = panel.said
        return seen

    disk = AppSettingsView.disk_words()[1]
    assert drive(scenario) == {
        "keyboard": AppSettingsView.UPDATES_CHECK_ABOUT,
        "mouse": settings_tray.ABOUT,
        "keyboard moved, mouse stays": settings_tray.ABOUT,
        "on the panel": settings_tray.ABOUT,
        "mouse off the rows": disk,
    }


def test_the_keyboard_moving_while_the_mouse_rests_on_the_panel_is_said() -> None:
    """The mouse coming onto the panel (the two lines over Reset all) keeps what it says, to be
    read; the keyboard moving while the mouse rests there is said, each time, as with the mouse
    on no row. A keyboard user whose pointer was last left there is not left without words."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> list[str]:
        await settle(pilot)
        await _on_tab(pilot, host, PREFERENCES_TAB)
        panel = _panel(host)
        await pilot.hover(f"#{settings_tray.SHOW_ROW}")
        await settle(pilot)
        await pilot.hover(panel)
        await settle(pilot)
        said = [panel.said]
        for control in (UPDATES_CHECK, TIDY_LIMIT):
            host.query_one(f"#{control}").focus()
            await settle(pilot)
            said.append(panel.said)
        return said

    disk = AppSettingsView.disk_words()[1]
    assert drive(scenario) == [settings_tray.ABOUT, AppSettingsView.UPDATES_CHECK_ABOUT, disk]


def test_a_row_with_no_help_says_its_section_s_line_and_a_title_says_its_own() -> None:
    """*launches pick* has no help: the Accounts section's line. A role's field, in Advanced:
    the Roles section's. The captain's agent, under Experimental: Experimental's line. A
    section's title says its line too. A row with only a tooltip says the tooltip's words,
    which a keyboard never sees as a tooltip."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, str]:
        await settle(pilot)
        host.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
        await settle(pilot)
        panel = _panel(host)
        seen: dict[str, str] = {}
        for wid in ("#accounts-pick", "#role-intent-coder", "#captain-agent", "#default-agent"):
            host.query_one(wid).scroll_visible(animate=False, immediate=True)
            host.query_one(wid).focus()
            await settle(pilot)
            seen[wid] = panel.said
        title = host.query_one("#experimental-title", Section)
        title.scroll_visible(animate=False, immediate=True)
        await settle(pilot)
        await pilot.hover(title)
        await settle(pilot)
        seen["title"] = panel.said
        return seen

    seen = drive(scenario)
    assert seen == {
        "#accounts-pick": AppSettingsView.ACCOUNTS_SECTION[1],
        "#role-intent-coder": AppSettingsView.ROLE_SECTION[1],
        "#captain-agent": settings_captain.TITLE[1],
        "#default-agent": FALLBACK_AGENT_TIP,
        "title": settings_captain.TITLE[1],
    }


def test_advanced_and_experimental_say_their_rows_in_the_same_panel() -> None:
    """The one panel under the tabs: a row in Agent settings' *Advanced* (the escape key, in
    Fleet) and Experimental's two boxes, past it, each say theirs there."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> list[tuple[int, str]]:
        await settle(pilot)
        host.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
        await settle(pilot)
        said: list[tuple[int, str]] = []
        for wid in ("#escape-key", "#captain-toggle", "#remote-toggle"):
            host.query_one(wid).scroll_visible(animate=False, immediate=True)
            await settle(pilot)
            await pilot.hover(wid)
            await settle(pilot)
            said.append((len(host.query(HelpPanel)), _panel(host).said))
        return said

    assert drive(scenario) == [
        (1, AppSettingsView.FLEET_SECTION[1]),
        (1, settings_captain.ABOUT),
        (1, settings_captain.REMOTE_ABOUT),
    ]


@pytest.mark.parametrize("size", [(120, 40), (80, 24)], ids=lambda s: f"{s[0]}x{s[1]}")
def test_the_panel_never_moves_the_page(size: tuple[int, int]) -> None:
    """Two lines whatever it says: the hint, one line, or words that would take six, cut at
    the second with an ellipsis, all of them its tooltip. The tabs above it keep their place."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle_app(app)
        panel = app.query_one(f"#{HELP_PANEL}", HelpPanel)
        tabs = app.query_one("#app-settings-tabs", TabbedContent)
        seen: dict[str, Any] = {}
        for name, words in (("hint", ""), ("short", "One line."), ("long", LONG)):
            panel.explain(words)
            await settle_app(app)
            lines = [strip.text.rstrip() for strip in panel.render_lines(panel.region.reset_offset)]
            seen[name] = (
                panel.region.height,
                tabs.region,
                panel.tooltip,
                [line.strip() for line in lines],
            )
        return seen

    seen = drive_app(go, size=size)
    heights = {name: height for name, (height, _r, _t, _l) in seen.items()}
    assert heights == {"hint": 2, "short": 2, "long": 2}, heights
    assert len({region for _h, region, _t, _l in seen.values()}) == 1, "the tabs never move"
    _h, _r, tip, lines = seen["long"]
    assert tip == LONG and lines[-1].endswith(ELLIPSIS), lines
    assert seen["short"][2] is None and seen["short"][3][0] == "One line."
    assert " ".join(line for line in seen["hint"][3] if line) == HINT


# --- what is so stays on the row ------------------------------------------------------------


def test_live_status_and_a_refusal_still_show_on_their_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A status is not explanation: Start at login's line, *Detected: <app>* and a service that
    is not running are drawn under their rows, and a refused value's line under its field. Native
    Windows has no service of its own, so no service row there (``settings_tray``): its line
    stays hidden."""
    monkeypatch.setattr(settings_tray, "detected_terminal", lambda: "Detected: Ghostty")
    monkeypatch.setattr(settings_tray, "service_runs", lambda: False)

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        await settle(pilot)
        await _on_tab(pilot, host, PREFERENCES_TAB)
        seen: dict[str, Any] = {}
        for name, wid in (
            ("login", f"#{start_at_login.ABOUT}"),
            ("detected", f"#{settings_tray.DETECTED_LINE}"),
            ("service", f"#{settings_tray.SERVICE_LINE}"),
        ):
            line = host.query_one(wid, Static)
            line.scroll_visible(animate=False, immediate=True)
            await settle(pilot)
            row = next(a for a in line.ancestors if isinstance(a, SettingRow))
            seen[name] = (
                bool(line.region.area) and row.region.contains_region(line.region),
                getattr(line.visual, "plain", ""),
            )
        await _on_tab(pilot, host, AGENT_TAB)
        host.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
        await settle(pilot)
        field = host.query_one("#max-agents", Input)
        field.scroll_visible(animate=False, immediate=True)
        field.focus()
        field.value = "0"
        await pilot.press("enter")
        await settle(pilot)
        problem = host.query_one("#max-agents-problem", Static)
        problem.scroll_visible(animate=False, immediate=True)
        await settle(pilot)
        row = next(a for a in field.ancestors if isinstance(a, SettingRow))
        seen["refused"] = (
            bool(problem.region.area) and row.region.contains_region(problem.region),
            getattr(problem.visual, "plain", ""),
        )
        return seen

    seen = drive(scenario)
    assert seen["login"][0] is True and seen["login"][1], seen
    assert seen["detected"] == (True, "Detected: Ghostty"), seen
    assert seen["service"] == (sys.platform != "win32", settings_tray.NOT_RUNNING), seen
    assert seen["refused"][0] is True and seen["refused"][1].startswith("not saved: "), seen


# --- Search settings is unchanged -----------------------------------------------------------


def test_search_finds_a_setting_by_a_help_word_and_enter_puts_its_help_in_the_panel() -> None:
    async def scenario(pilot: Pilot[None], host: AppHost) -> tuple[str, str | None, str]:
        await settle(pilot)
        field = host.query_one("#settings-search", Input)
        field.focus()
        await settle(pilot)
        await pilot.press(*"pypi")
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        focused = host.focused
        tab = host.query_one("#app-settings-tabs", TabbedContent).active
        return tab, focused.id if focused is not None else None, _panel(host).said

    assert drive(scenario) == (
        PREFERENCES_TAB,
        UPDATES_CHECK,
        AppSettingsView.UPDATES_CHECK_ABOUT,
    )


# --- the hub and a project's Settings tab -----------------------------------------------------


def _at_the_bottom(panel: Widget, page: Widget) -> bool:
    return panel.region.bottom == page.content_region.bottom and panel.region.height == 2


def test_the_hub_says_what_a_link_opens_in_its_panel_at_the_bottom() -> None:
    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        app.post_message(SettingsSelected())
        await settle_app(app)
        hub = app.query_one(SettingsHubView)
        panel = hub.query_one(HelpPanel)
        # The hub opens with the keyboard on its first link: the panel says what it opens.
        seen: dict[str, Any] = {"opened": panel.said, "bottom": _at_the_bottom(panel, hub)}
        await pilot.hover("#hub-accounts")
        await settle_app(app)
        seen["hovered"] = panel.said
        hub.query_one("#hub-doctor").focus()
        await pilot.hover("#settings-title")
        await settle_app(app)
        seen["keyboard"] = panel.said
        seen["drawn"] = _drawn(hub)
        return seen

    seen = drive_app(go, size=(80, 24))
    about = dict((stem, words) for stem, _label, words in links())
    assert seen["opened"] == links()[0][2] and seen["bottom"] is True, seen
    assert seen["hovered"] == about["accounts"]
    assert seen["keyboard"] == about["doctor"]
    assert [line for line in seen["drawn"] if line in about.values()] == []


def test_a_project_s_settings_tab_says_its_rows_in_its_panel_at_the_bottom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmux_sessions_as(monkeypatch)
    seed(tmp_path, ("prj_a", "alpha", None))

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await settle_app(app)
        await pilot.click(card_for(app, "prj_a").query_one(ProjectTitle))
        await settle_app(app)
        view = app.current_view()
        assert isinstance(view, ProjectView)
        view.active = "tab-settings"
        await settle_app(app)
        page = view.query_one("#settings-help", HelpPanel).parent
        assert isinstance(page, Widget)
        panel = page.query_one(HelpPanel)
        seen: dict[str, Any] = {"bottom": _at_the_bottom(panel, page)}
        page.query_one("#nickname").focus()
        await settle_app(app)
        seen["nickname"] = panel.said
        await pilot.hover("#fresh-row")
        await settle_app(app)
        seen["fresh"] = panel.said
        seen["drawn"] = _drawn(page)
        return seen

    seen = drive_app(go, size=(120, 40))
    assert seen["bottom"] is True, seen
    assert (seen["nickname"], seen["fresh"]) == (NICKNAME_ABOUT, FRESH_ABOUT)
    words = (NICKNAME_ABOUT, FRESH_ABOUT)
    assert [line for line in seen["drawn"] if line in words] == []
    assert any(line.startswith("fleet id: ") for line in seen["drawn"]), "the codename, drawn"


def test_the_mouse_jumping_onto_and_off_a_greyed_control_from_outside_the_page_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Textual sends a greyed control (Pause with no agent) neither ``Enter`` nor ``Leave``, and
    the sidebar's crossings never reach the page: the app passes them on. One jump from the
    sidebar straight onto Pause says Pause's words; one jump straight back says the keyboard's
    row again. And from inside the page (its title), as a slower mouse comes, the same."""
    tmux_sessions_as(monkeypatch)
    seed(tmp_path, ("prj_a", "alpha", None))

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await settle_app(app)
        await pilot.click(card_for(app, "prj_a").query_one(ProjectTitle))
        await settle_app(app)
        view = app.current_view()
        assert isinstance(view, ProjectView)
        view.active = "tab-settings"
        await settle_app(app)
        panel = view.query_one("#settings-help", HelpPanel)
        page = panel.parent
        assert isinstance(page, Widget)
        pause = page.query_one("#pause-agents")
        page.query_one("#nickname").focus()
        await settle_app(app)
        seen: dict[str, Any] = {"greyed": pause.disabled}
        said: list[tuple[str, bool, str]] = []
        for start in ("#sidebar", "#settings-title"):
            await pilot.hover(start)
            await settle_app(app)
            await pilot.hover("#pause-agents")
            await settle_app(app)
            said.append((start, app.mouse_over is pause, panel.said))
            await pilot.hover("#sidebar")
            await settle_app(app)
            said.append(("#sidebar", app.mouse_over is pause, panel.said))
        seen["said"] = said
        return seen

    seen = drive_app(go, size=(120, 40))
    assert seen["greyed"] is True, "the premise: no agent, so Pause is greyed"
    assert seen["said"] == [
        ("#sidebar", True, PAUSE_ABOUT),
        ("#sidebar", False, NICKNAME_ABOUT),
        ("#settings-title", True, PAUSE_ABOUT),
        ("#sidebar", False, NICKNAME_ABOUT),
    ], seen


def test_every_setting_s_words_fit_the_panel_at_80x24(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At 80x24, beside the sidebar, each page's panel is at its narrowest: what every setting
    and section says fits its two lines there, so the keyboard reads all of it (a tooltip is
    the mouse's alone). Two are cut, whole in their tooltips: *hand off across agents*, whose
    words on what leaves for another agent's vendor are pinned whole
    (tests/test_ui_app_settings.py), and auto-stop's switch (QT1), which names the agents it
    stops and the two it never does (tests/test_quick_toggles.py::
    test_the_panel_says_which_agents_stop_and_what_a_stop_keeps pins them whole at 120x40). The
    disk row's words on native Windows fit too."""
    tmux_sessions_as(monkeypatch)
    seed(tmp_path, ("prj_a", "alpha", None))

    def said(page: Widget) -> set[str]:
        rows = {row.explained for row in page.query(SettingRow) if row.explained}
        return rows | {section.about for section in page.query(Section) if section.about}

    async def go(pilot: Pilot[None]) -> dict[str, tuple[int, set[str]]]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle_app(app)
        page = app.query_one(AppSettingsView)
        for fold in page.query(Collapsible):
            fold.collapsed = False
        await settle_app(app)
        seen = {"App settings": (page.query_one(HelpPanel).content_size.width, said(page))}
        app.post_message(SettingsSelected())
        await settle_app(app)
        hub = app.query_one(SettingsHubView)
        seen["hub"] = (hub.query_one(HelpPanel).content_size.width, said(hub))
        await pilot.click(card_for(app, "prj_a").query_one(ProjectTitle))
        await settle_app(app)
        view = app.current_view()
        assert isinstance(view, ProjectView)
        view.active = "tab-settings"
        await settle_app(app)
        panel = view.query_one("#settings-help", HelpPanel)
        assert isinstance(panel.parent, Widget)
        seen["project"] = (panel.content_size.width, said(panel.parent))
        return seen

    seen = drive_app(go, size=(80, 24))
    width, words = seen["App settings"]
    assert len(words) >= 20 and min(w for w, _ in seen.values()) >= 30, seen
    cut = {
        page: sorted(w for w in said if fit(w, width)[1]) for page, (width, said) in seen.items()
    }
    assert cut == {
        "App settings": sorted([CROSS_AGENT_TIP, AUTO_STOP_ABOUT]),
        "hub": [],
        "project": [],
    }, cut
    assert fit(AppSettingsView.LIMIT_ABOUT_REPORTS, width)[1] is False
