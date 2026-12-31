"""App settings in an 80x24 terminal, beside the sidebar: the tabs keep the room main had.

Tester's report on PR #302: at 80x24 the tab body shrank to two to four rows, because Save,
Reload, Reset all (three lines) and an eleven-line note were pinned under the tabs. The
User preferences switch was off screen behind a two-row viewport, where main's single
scroll had shown four whole role rows. The buttons are one compact line and the note one
line now, and the tab body takes the rest.

Folded (#41), the Agent settings tab opens on how launches pick an account and what a usage
limit does, whole, with no scrolling; its *Advanced*, opened and scrolled to the roles,
still shows as many whole role rows as main's single scroll did. The Captain box, which
topped it, is its last section (Q18), whole once scrolled to, as the hub's *Captain* does.

And every row ends inside its tab (#44, m4): a label of 24 columns and a field of 26 ran
to column 82 of a tab that ends at 79, so each select's arrow was cut off, and a role's
four fields on one line ran to 146. The label column gives way now, and a role takes one
line per field.

And with no help under any row or section (SU2: one two-line panel over Reset all says it), more
settings show whole as each tab opens: Agent settings 4 (3 before), User preferences 3 (2
before), Display all 10, as before.
"""

from __future__ import annotations

import functools

import pytest
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Region
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Button, Collapsible, Static, TabbedContent

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.settings_kit import SettingRow
from aisquare.cli.ui.sidebar import AppSettingsSelected
from aisquare.cli.ui.views import settings_tray
from aisquare.cli.ui.views.app_settings import (
    AGENT_ADVANCED,
    AGENT_TAB,
    DISPLAY_CHOICES,
    DISPLAY_TAB,
    EXPERIMENTAL,
    HELP_PANEL,
    PREFERENCES_ADVANCED,
    PREFERENCES_TAB,
    REMOTE_TAB,
    AppSettingsView,
)
from aisquare.cli.ui.views.settings_captain import ExperimentalSection
from aisquare.core import experimental
from aisquare.core.config import load_config
from aisquare.services import power_saver
from tests.test_ui_shell import drive, fleet_app, settle
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.ui_workers import settle_until, watch_until

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

MAIN_WHOLE_ROWS = 4
"""Field rows main (09f48563) showed whole at 80x24 in the same app: manager, coder,
tester, reviewer — measured as below, against its single scroll."""
LOOKS = 3
"""*Display*'s picks above its switches: Icons, Managers' line (MM2) and Names (NT1)."""
ABOVE_THE_FOLD = {
    AGENT_TAB: 4,
    PREFERENCES_TAB: 4,
    DISPLAY_TAB: LOOKS + len(DISPLAY_CHOICES),
}
"""Settings whole as each tab opens at 80x24 (SU2), each a row's control: rc/0.10.4 (b59d03f8),
with each row's help and each section's line drawn, showed 3, 2 and 10 (the help panel's two
lines are paid for). User preferences' fourth is what's new after an update (WN1), packed under
the release check."""


def _whole(widget: Widget, port: Region) -> bool:
    """Whether all of ``widget`` is inside ``port``: on screen, no scrolling."""
    return widget.region.area > 0 and port.contains_region(widget.region)


def test_at_80x24_the_tabs_keep_mains_rows_and_every_preference_is_on_screen() -> None:
    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle(app)
        view = app.query_one(AppSettingsView)
        agent = app.query_one("#agent-settings")
        seen: dict[str, object] = {
            # Rows, as main's measure is; how far right each reaches is the test below.
            "in view": [
                _whole(app.query_one(wid).parent, agent.region)  # type: ignore[arg-type]
                for wid in ("#accounts-pick", "#accounts-on-limit")
            ],
            "advanced": _whole(
                app.query_one(f"#{AGENT_ADVANCED}", Collapsible).query_one("CollapsibleTitle"),
                agent.region,
            ),
            "buttons": [
                _whole(app.query_one(wid, Button), view.region) for wid in ("#reset-settings",)
            ],
            "note lines": app.query_one("#settings-note", Static).region.height,
        }
        app.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
        await settle(app)
        app.query_one("#role-perm-manager").scroll_visible(animate=False, top=True)
        await settle(app)
        seen["agent rows"] = sum(_whole(row, agent.region) for row in agent.query(".row"))
        tabs = app.query_one("#app-settings-tabs", TabbedContent)
        # The Captain box, the tab's last section (Q18): whole once the hub's link has scrolled
        # to it, from another tab, as the link's message lands (``AppSettingsSelected``).
        tabs.active = REMOTE_TAB
        await settle(app)
        app.post_message(AppSettingsSelected(EXPERIMENTAL))
        await settle(app)
        seen["captain tab"] = tabs.active
        seen["captain"] = [
            _whole(app.query_one(wid), agent.region)
            for wid in ("#captain-toggle", "#captain-agent")
        ]
        # Display (R17): every switch one line, all of them whole as the tab opens, and its
        # project-directory switch saved by the click that ticks it.
        tabs.active = DISPLAY_TAB
        await settle(app)
        display = app.query_one("#display-settings")
        seen["display"] = [
            _whole(app.query_one(f"#{wid}"), display.region) for wid in DISPLAY_CHOICES
        ]
        seen["panel"] = _whole(app.query_one(f"#{HELP_PANEL}", Static), view.region)
        await pilot.click("#ui-always-show-path")  # a click lands only on what is on screen
        await settle(app)
        # As a person goes there, by the tab's own label: the focus leaves the ticked switch,
        # which held its tab up under a ``tabs.active`` set beneath it.
        await pilot.click(f"#--content-tab-{PREFERENCES_TAB}")
        await settle(app)
        prefs = app.query_one("#user-preferences")
        # The release check's switch, shown as the tab opens (the owner's choice of three,
        # for PR #301).
        seen["updates"] = [_whole(app.query_one("#updates-check"), prefs.region)]
        # And the tab's Advanced below it still on screen, as on main: its line of three
        # rows pushed it one scroll down (validator's gate on 19724a72, M2).
        fold = app.query_one(f"#{PREFERENCES_ADVANCED}", Collapsible)
        seen["advanced"] = _whole(fold.query_one("CollapsibleTitle"), prefs.region)
        seen["scrolled"] = prefs.scroll_y
        await pilot.click("#updates-check")  # kept as it is clicked: there is no Save (M5)
        await settle(app)
        seen["saved"] = [n.message for n in app._notifications if n.message.startswith("Saved ")]
        return seen

    seen = drive(go, size=(80, 24))
    assert seen["in view"] == [True, True], "launches pick and on a usage limit, whole"
    assert seen["advanced"] is True, "Agent settings' Advanced, on screen as the tab opens"
    assert seen["captain tab"] == AGENT_TAB
    assert seen["captain"] == [True, True], "the Captain box and its agent, whole once shown"
    assert isinstance(seen["agent rows"], int)
    assert seen["agent rows"] >= MAIN_WHOLE_ROWS, seen
    assert seen["buttons"] == [True], "Reset all, whole (no Save, no Reload: M5)"
    assert seen["note lines"] == 1
    assert seen["display"] == [True] * len(DISPLAY_CHOICES), seen
    assert seen["panel"] is True, "the panel that says what a setting does, whole (SU2)"
    assert seen["updates"] == [True], "the release check's switch, whole"
    assert seen["advanced"] is True, "User preferences' Advanced, on screen as the tab opens"
    assert seen["scrolled"] == 0
    assert load_config().ui.always_show_project_path is True, "the tick was reached and saved"
    assert load_config().updates.check is False, "the release check's switch saved off"
    saved = seen["saved"]
    assert isinstance(saved, list) and "Saved the daily release check: off · Undo: ctrl+z" in saved


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_at_80x24_more_settings_show_whole_as_each_tab_opens(
    platform: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SU2: no help line under a row or a section, so as each tab opens at 80x24, beside the
    sidebar and over the two-line panel, more settings are whole than when each said its help:
    a setting counts when its control is whole in the tab's body. :data:`ABOVE_THE_FOLD` is the
    suite's captain-on run, where the captain's variable decides and its line, what is so, is
    drawn under the box (``settings_captain.FORCED_LINE``). With no variable, as the captain
    ships and the captain-off run has it, that line's room shows one more setting (Remote).
    No terminal app is found, as on a machine that names none: User preferences asks no OS
    (``tests/conftest.py::no_real_tray``), and no *Detected:* line moves its rows by runner.
    Power saver's line on Linux takes a row of that tab, so both are drawn on every runner."""
    monkeypatch.setattr(settings_tray, "detected_terminal", lambda: None)
    said = functools.partial(power_saver.before_on_said, platform)
    monkeypatch.setattr(power_saver, "before_on_said", said)
    expected = dict(ABOVE_THE_FOLD)
    if experimental.captain_forced() is None:
        expected[AGENT_TAB] += 1

    async def go(pilot: Pilot[None]) -> dict[str, list[str]]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle(app)
        tabs = app.query_one("#app-settings-tabs", TabbedContent)
        seen: dict[str, list[str]] = {}
        for tab in ABOVE_THE_FOLD:
            tabs.active = tab
            await settle(app)
            body = app.query_one(TABS[tab])
            port = body.scrollable_content_region
            seen[tab] = [
                row.label_text
                for row in body.query(SettingRow)
                if row.is_setting and _whole(row.control, port)
            ]
        return seen

    seen = drive(go, size=(80, 24))
    assert {tab: len(rows) for tab, rows in seen.items()} == expected, seen


LINK_ROUNDS = 10
"""Rounds of the app's queues a held batch is kept for after the *Captain* link's message:
each handles what is pending, the screen's after-refresh callbacks among it (two rounds take
the link's handler and the scroll it queued; the rest are room). Rounds, never a time."""


@pytest.mark.parametrize("opened", ["from-another-tab", "from-another-page"])
def test_the_captain_link_lands_on_its_section_laid_out_after_the_screen_looked(
    opened: str,
) -> None:
    """The hub's *Captain* link opens *Agent settings* at its last section, the Captain box. It
    was scrolled to after the next refresh, and whenever the screen ran that before the layout
    that lays the tab out (a batch update open, or a slow runner's order), the section had no
    region: no scroll, and the box stayed far below the fold at 80x24 with *Advanced* open. A
    batch held from the link's message through :data:`LINK_ROUNDS` rounds lays nothing out
    while the screen runs what was queued (the premise: the section has no region yet); the
    section comes into view in the layout that follows. From another tab of App settings, and
    from another page, App settings hidden behind it."""

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle(app)
        app.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False  # the box far down
        await settle(app)
        if opened == "from-another-tab":
            app.query_one("#app-settings-tabs", TabbedContent).active = REMOTE_TAB
        else:
            await app.action_welcome()
        await settle(app)
        seen: dict[str, object] = {}
        with app.batch_update():
            app.post_message(AppSettingsSelected(EXPERIMENTAL))
            for _ in range(LINK_ROUNDS):
                await pilot.pause()
            seen["unlaid"] = app.query_one(ExperimentalSection).region.area
        agent = app.query_one("#agent-settings")
        await settle_until(app, lambda: _whole(app.query_one("#captain-toggle"), agent.region))
        seen["tab"] = app.query_one("#app-settings-tabs", TabbedContent).active
        seen["scrolled"] = agent.scroll_y
        seen["captain"] = [
            _whole(app.query_one(wid), agent.region)
            for wid in ("#captain-toggle", "#captain-agent")
        ]
        return seen

    seen = drive(go, size=(80, 24))
    assert seen["unlaid"] == 0, "the premise: the screen looked before the layout"
    assert seen["tab"] == AGENT_TAB
    assert seen["captain"] == [True, True], "the Captain box and its agent, whole in view"
    assert isinstance(seen["scrolled"], (int, float)) and seen["scrolled"] > 100, "scrolled to it"


def test_a_tab_chosen_before_the_layout_takes_back_the_captain_links_scroll() -> None:
    """The *Captain* link's scroll, owed until its section is laid out, is let go when another
    tab comes to the front first: opened later, *Agent settings* starts at its top, not at a
    scroll the person no longer asked for."""

    async def go(pilot: Pilot[None]) -> tuple[float, float]:
        app = fleet_app(pilot)
        await settle(app)
        with app.batch_update():
            app.post_message(AppSettingsSelected(EXPERIMENTAL))
            for _ in range(LINK_ROUNDS):
                await pilot.pause()
            tabs = app.query_one("#app-settings-tabs", TabbedContent)
            tabs.active = DISPLAY_TAB
            for _ in range(LINK_ROUNDS):
                await pilot.pause()
        await settle(app)
        tabs.active = AGENT_TAB
        agent = app.query_one("#agent-settings")
        await settle_until(app, lambda: agent.region.area > 0)
        return agent.scroll_y, agent.max_scroll_y

    scroll, most = drive(go, size=(80, 24))
    assert most > 0, "the tab is longer than its view"
    assert scroll == 0, "at its top"


async def _far_down(app: FleetApp) -> None:
    """App settings open on *Agent settings*, *Advanced* unfolded and the tab at its top (the
    fold scrolls itself into view as it opens): the Captain box far below the fold at 80x24,
    so a scroll to it, or one missed, shows."""
    app.post_message(AppSettingsSelected())
    await settle(app)
    app.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
    await settle(app)
    app.query_one("#agent-settings", VerticalScroll).scroll_home(animate=False)
    await settle(app)


def _captain_in_view(app: FleetApp) -> list[bool]:
    agent = app.query_one("#agent-settings")
    return [
        _whole(app.query_one(wid), agent.region) for wid in ("#captain-toggle", "#captain-agent")
    ]


def test_a_tab_picked_just_before_the_captain_link_keeps_the_links_scroll() -> None:
    """MINOR 1 of review 13282: a tab picked, then the *Captain* link handled before that tab's
    ``TabActivated`` reached the page. The late message let go of the scroll the link owed, as
    it named a tab other than *Agent settings*, and the page landed at its top. What lets the
    scroll go is the tab at the front as the message is handled: *Agent settings*, the link's."""

    async def go(pilot: Pilot[None]) -> tuple[int, str, list[bool]]:
        app = fleet_app(pilot)
        await _far_down(app)
        tabs = app.query_one("#app-settings-tabs", TabbedContent)
        tabs.active = DISPLAY_TAB
        await settle(app)
        with app.batch_update():
            tabs.active = REMOTE_TAB  # picked: its message still on its way to the page
            await app.on_app_settings_selected(AppSettingsSelected(EXPERIMENTAL))  # handled first
            for _ in range(LINK_ROUNDS):
                await pilot.pause()
            unlaid = app.query_one(ExperimentalSection).region.area
        await settle_until(app, lambda: all(_captain_in_view(app)))
        return unlaid, tabs.active, _captain_in_view(app)

    unlaid, tab, captain = drive(go, size=(80, 24))
    assert unlaid == 0, "the premise: the screen looked before the layout"
    assert tab == AGENT_TAB
    assert captain == [True, True], "the Captain box and its agent, whole in view"


@pytest.mark.parametrize("opened", ["from-another-tab", "first-open"])
def test_app_settings_opened_after_the_link_was_left_unlaid_does_not_jump(opened: str) -> None:
    """MINOR 2 of review 13282: the *Captain* link, then another page before App settings was
    laid out. The scroll the link owed stayed owed, and the next plain opening of App settings
    jumped to the Captain box. An opening that names no section lets it go (a page never laid
    out takes no Hide to drop it on): *Agent settings* opens at its top. From another tab of
    App settings, and as its first opening."""

    async def go(pilot: Pilot[None]) -> tuple[int, float, float]:
        app = fleet_app(pilot)
        if opened == "from-another-tab":
            await _far_down(app)
            app.query_one("#app-settings-tabs", TabbedContent).active = REMOTE_TAB
        await settle(app)
        with app.batch_update():
            app.post_message(AppSettingsSelected(EXPERIMENTAL))
            for _ in range(LINK_ROUNDS):
                await pilot.pause()
            app.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
            unlaid = app.query_one(ExperimentalSection).region.area
            await app.action_welcome()  # another page, before the layout
            for _ in range(LINK_ROUNDS):
                await pilot.pause()
        await settle(app)
        app.post_message(AppSettingsSelected())  # App settings again, no section named
        agent = app.query_one("#agent-settings")
        await settle_until(app, lambda: agent.region.area > 0)
        await settle(app)
        return unlaid, agent.scroll_y, agent.max_scroll_y

    unlaid, scroll, most = drive(go, size=(80, 24))
    assert unlaid == 0, "the premise: the link's scroll was owed when the page was left"
    assert most > 100, "the tab is far longer than its view"
    assert scroll == 0, "at its top, not at the Captain box"


def test_the_captain_links_scroll_is_spent_once() -> None:
    """Mutant (a) of review 13282: the link's scroll, once the layout gave it, is owed no more.
    The person scrolls back up; the tab's body laid out afresh in place (hidden and shown: the
    section is shown again) leaves the view where they put it."""

    async def go(pilot: Pilot[None]) -> tuple[float, float]:
        app = fleet_app(pilot)
        await _far_down(app)
        app.query_one("#app-settings-tabs", TabbedContent).active = REMOTE_TAB
        await settle(app)
        with app.batch_update():
            app.post_message(AppSettingsSelected(EXPERIMENTAL))
            for _ in range(LINK_ROUNDS):
                await pilot.pause()
        agent = app.query_one("#agent-settings")
        await settle_until(app, lambda: all(_captain_in_view(app)))
        landed = agent.scroll_y
        agent.scroll_home(animate=False)
        await settle(app)
        agent.display = False
        await settle(app)
        agent.display = True
        await settle(app)
        return landed, agent.scroll_y

    landed, scroll = drive(go, size=(80, 24))
    assert landed > 100, "the link landed on the Captain box"
    assert scroll == 0, "where the person scrolled it, after the section showed again"


def test_the_captain_link_from_agent_settings_itself_scrolls_to_its_section() -> None:
    """Mutant (b) of review 13282: the link with *Agent settings* already at the front and laid
    out. No layout is to come that lays the section out, so its scroll is not owed to one: it
    comes after the next refresh, from the tab's top down to the Captain box."""

    async def go(pilot: Pilot[None]) -> tuple[float, list[bool], list[bool]]:
        app = fleet_app(pilot)
        await _far_down(app)
        agent = app.query_one("#agent-settings")
        top, before = agent.scroll_y, _captain_in_view(app)
        app.post_message(AppSettingsSelected(EXPERIMENTAL))
        await settle_until(app, lambda: all(_captain_in_view(app)))
        return top, before, _captain_in_view(app)

    top, before, after = drive(go, size=(80, 24))
    assert top == 0 and before == [False, False], "the premise: at its top, the box out of view"
    assert after == [True, True], "the Captain box and its agent, whole in view"


def _shown(widget: Widget, body: Widget) -> bool:
    """Whether ``widget`` is laid out in ``body``: neither it nor anything between them is
    hidden, as a closed fold's contents are."""
    node: Widget | None = widget
    while node is not None and node is not body:
        if not node.display:
            return False
        node = node.parent if isinstance(node.parent, Widget) else None
    return node is body


TABS = {
    AGENT_TAB: "#agent-settings",
    PREFERENCES_TAB: "#user-preferences",
    DISPLAY_TAB: "#display-settings",
    REMOTE_TAB: "#remote-settings",
}


def test_at_80x24_every_row_of_every_tab_ends_inside_the_tab_folded_and_unfolded() -> None:
    """Each part of each tab, with its folds closed as it opens and then all opened, is
    inside the tab's body, left to right: every child of a row (a ``Horizontal`` or a
    ``Vertical``) and every ``Static`` (``Label`` included). No select arrow, field, switch
    or line of text is cut off at the edge (#44, m4). Rows were ``Horizontal``s alone, and
    Remote's write hint, a ``Static`` in a ``Vertical`` row, ran to column 151 (final delta
    review, m3).

    Every part is read at one settle per tab and fold: a part's ``region`` is where layout
    put it, on screen or scrolled out of view (Textual 8.2.8's ``Compositor.find_widget``
    falls back to the full map), and how far left and right it reaches is the same scrolled
    or not. That premise is asserted below, on Remote's box at the end of the
    unfolded Agent tab, so a Textual whose off-screen widgets have no region fails here, not
    vacuously. The test scrolled to each of its 540 parts and settled after each: 550
    settles of a screen of up to 742 nodes, each asking every node twice, 830,000 callbacks,
    48 s on a fast Mac and 135 s on CI's runners, past the 5:00 per-test timeout on the
    py3.12 leg's coverage run, which took the worker down with it (#78)."""

    async def go(
        pilot: Pilot[None],
    ) -> tuple[dict[str, int], list[str], dict[str, tuple[int, int]], dict[str, object]]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle(app)
        rows: dict[str, int] = {}
        cut: list[str] = []
        read: dict[str, tuple[int, int]] = {}
        premise: dict[str, object] = {}
        for tab, body_id in TABS.items():
            app.query_one("#app-settings-tabs", TabbedContent).active = tab
            await settle(app)
            body = app.query_one(body_id)
            for folded in (True, False):
                if not folded:
                    for fold in body.query(Collapsible):
                        fold.collapsed = False
                    await settle(app)
                state = f"{tab} {'folded' if folded else 'unfolded'}"
                shown = [row for row in body.query(Horizontal) if _shown(row, body)] + [
                    row for row in body.query(Vertical) if _shown(row, body)
                ]
                rows[state] = len(shown)
                parts: dict[int, Widget] = {}
                for row in shown:
                    parts.update({id(part): part for part in row.children})
                parts.update({id(text): text for text in body.query(Static) if _shown(text, body)})
                # Every part layout gave a size (``outer_size``, which is not read off the
                # region), and every one has a region to read.
                sized = [p for p in parts.values() if _shown(p, body) and p.outer_size.area]
                regioned = [p for p in sized if p.region.area]
                read[state] = (len(regioned), len(sized))
                port = body.scrollable_content_region
                for part in regioned:
                    if part.region.x < port.x or part.region.right > port.right:
                        name = part.id or f"{type(part).__name__} in {part.parent}"
                        cut.append(
                            f"{tab}: {name} spans {part.region.x}..{part.region.right},"
                            f" the tab {port.x}..{port.right}"
                        )
                if tab == AGENT_TAB and not folded:
                    premise.update(await _off_screen_then_scrolled_to(app, body))
        return rows, cut, read, premise

    rows, cut, read, premise = drive(go, size=(80, 24))
    assert cut == []
    # Every part with a size was read, in every tab and fold, and there were some.
    assert all(regioned == sized > 0 for regioned, sized in read.values()), read
    assert premise["off screen"] is True, premise
    assert premise["scrolled to"] is True, premise
    assert premise["columns off screen"] == premise["columns on screen"], premise
    # Measured, not vacuous: the folds hide most rows, and opened they are all there.
    assert rows[f"{AGENT_TAB} unfolded"] > rows[f"{AGENT_TAB} folded"] >= 3, rows
    assert rows[f"{PREFERENCES_TAB} folded"] >= 1 and rows[f"{REMOTE_TAB} unfolded"] >= 1, rows


async def _off_screen_then_scrolled_to(app: FleetApp, body: Widget) -> dict[str, object]:
    """The premise of the test above, on Remote's box, the last part of the unfolded Agent
    tab: at the top of the tab it is below the screen and still has its
    region, and scrolled to, it is on screen at the same columns."""
    line = app.query_one("#remote-toggle")
    body.scroll_to(x=0, y=0, animate=False)
    await settle(app)
    port = body.scrollable_content_region
    off = line.region
    seen: dict[str, object] = {
        "off screen": off.area > 0 and off.y >= port.bottom,
        "columns off screen": (off.x, off.right),
    }
    line.scroll_visible(animate=False, top=True)
    await settle(app)
    on = line.region
    seen["scrolled to"] = port.contains_region(on)
    seen["columns on screen"] = (on.x, on.right)
    return seen


def test_at_80x24_reset_all_and_a_binding_s_clear_armed_stay_whole_in_the_view() -> None:
    """Armed in place (``ui.confirm_button``), *Reset all* and a binding's *Clear* show their
    longer question in the place they had: on screen beside the sidebar, not cut.

    Each click waits for its button's click guard to come down: scrolled into view, *Clear*
    has moved, and a click before the frame showing it was ignored on a loaded runner (full
    matrix 41695523169, py3.12 shard 1/4, 26 s for this test). And an armed button disarms
    after ``ARMED_FOR``, 3 s, which a settle on such a runner can outlast before the read:
    either left ``{'clear': (False, True), 'clear note': (False, True)}``. The question's
    layout is what is tested here, not its time, so it stays armed until read (the suite holds
    ``ARMED_FOR`` long: ``tests/conftest.py``)."""
    from aisquare.cli.ui.confirm_button import ConfirmButton
    from aisquare.services import settings as settings_service

    settings_service.bind_role("reviewer", agent_bin="claude2", args=["-v"])

    async def go(pilot: Pilot[None]) -> dict[str, tuple[bool, bool]]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle(app)
        view = app.query_one(AppSettingsView)
        seen: dict[str, tuple[bool, bool]] = {}
        reset = app.query_one("#reset-settings", ConfirmButton)
        await watch_until(lambda: not reset.guarding)
        await pilot.click(reset)
        await settle(app)
        seen["reset"] = (reset.armed, _whole(reset, view.region))
        reset.disarm()
        app.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
        await settle(app)
        clear = app.query_one("#binding-clear-reviewer", ConfirmButton)
        clear.scroll_visible(animate=False)
        await settle(app)
        await watch_until(lambda: not clear.guarding)  # scrolled: it moved, and is guarded
        await pilot.click(clear)
        await settle(app)
        seen["clear"] = (clear.armed, _whole(clear, view.region))
        # Review of #486, m3: in a line under its row, Clear's note could be scrolled out of
        # sight; in the note line under the buttons it is always in it.
        note = app.query_one("#settings-note", Static)
        seen["clear note"] = (
            str(note.content).startswith("The whole preset of reviewer goes"),
            _whole(note, view.region),
        )
        return seen

    assert drive(go, size=(80, 24)) == {
        "reset": (True, True),
        "clear": (True, True),
        "clear note": (True, True),
    }
