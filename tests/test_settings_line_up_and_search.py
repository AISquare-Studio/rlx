"""Settings line up, and a setting can be searched for (SU1).

Every settings row is a ``settings_kit.SettingRow``: one label column for the page, every
control starting at one x and one line tall, every Select and Input one width but a ``wide``
row's, one blank line after each row, and only what is so under it (a status), the row's width:
its help is the page's panel's (SU2, tests/test_settings_help_panel.py).

And *Search settings*, on App settings' title line: a setting is found by its label or a word of
its help, any case, listed as ``Tab / Section / Setting`` (a single right-pointing angle
quotation mark between each); Enter (or a click) goes there, opening
the *Advanced* it is folded in, and puts the keyboard on its control; Esc clears. The index is
the rows themselves, so a row mounted later is found with no other change.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.containers import Horizontal
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import (
    Collapsible,
    Input,
    Label,
    OptionList,
    Select,
    Static,
    Switch,
    TabbedContent,
)

from aisquare.cli.ui.sidebar import AppSettingsSelected, ProjectTitle
from aisquare.cli.ui.views import start_at_login
from aisquare.cli.ui.views.app_settings import (
    AGENT_ADVANCED,
    AGENT_TAB,
    DISPLAY_TAB,
    PREFERENCES_TAB,
)
from aisquare.cli.ui.views.project import ProjectView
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

SIZES = [(120, 40), (80, 24)]
TABS = {
    AGENT_TAB: "#agent-settings",
    PREFERENCES_TAB: "#user-preferences",
    DISPLAY_TAB: "#display-settings",
}


def _shown(widget: Widget, body: Widget) -> bool:
    """Whether ``widget`` is laid out in ``body``: nothing between them is hidden."""
    node: Widget | None = widget
    while node is not None and node is not body:
        if not node.display:
            return False
        node = node.parent if isinstance(node.parent, Widget) else None
    return node is body


def _control_xs(body: Widget) -> dict[str, int]:
    """Where each labelled row's control starts, by the control's id: every control of a
    ``.row`` shown in ``body`` that sits beside a Label (in one ``Horizontal`` with it). Read
    the same way on a tree before the kit, whose rows were ``Horizontal(Label, control)``s."""
    xs: dict[str, int] = {}
    for row in body.query(".row"):
        if not _shown(row, body):
            continue
        for control in row.query("Select, Input, Switch").results():
            line = control.parent
            beside = isinstance(line, Horizontal) and any(
                isinstance(child, Label) for child in line.children
            )
            if beside and control.region.area:
                xs[control.id or repr(control)] = control.region.x
    return xs


@pytest.mark.parametrize("size", SIZES, ids=lambda size: f"{size[0]}x{size[1]}")
def test_every_settings_control_starts_at_one_x_across_app_settings(
    size: tuple[int, int],
) -> None:
    """Every tab of App settings, its folds open, in the real app beside the sidebar: one x for
    every row's control. Before the kit, a switch sat nine cells right of a select (the
    preference rows' 32-cell label against the 24 of the rest)."""

    async def go(pilot: Pilot[None]) -> dict[str, dict[str, int]]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle_app(app)
        tabs = app.query_one("#app-settings-tabs", TabbedContent)
        seen: dict[str, dict[str, int]] = {}
        for tab, body_id in TABS.items():
            tabs.active = tab
            await settle_app(app)
            body = app.query_one(body_id)
            for fold in body.query(Collapsible):
                fold.collapsed = False
            await settle_app(app)
            seen[tab] = _control_xs(body)
        return seen

    seen = drive_app(go, size=size)
    every = {wid: x for xs in seen.values() for wid, x in xs.items()}
    assert len(seen[AGENT_TAB]) > 20 and seen[PREFERENCES_TAB], seen  # measured, not vacuous
    assert {"updates-check", "tray-icon", "accounts-pick", "ui-icons"} <= every.keys(), every
    assert len(set(every.values())) == 1, every


@pytest.mark.parametrize("size", SIZES, ids=lambda size: f"{size[0]}x{size[1]}")
def test_the_project_settings_tab_puts_each_action_s_words_in_its_panel(
    size: tuple[int, int], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project's Settings tab: its nickname field in the control column, and each action as
    the Settings hub's links are: its buttons where labels start, and what they do in the page's
    panel with the mouse on them (SU2), not under them; the codename's line, what is so, is
    under the nickname, the row's width."""
    from aisquare.cli.ui.settings_kit import HelpPanel, SettingRow
    from aisquare.cli.ui.views.settings import FRESH_ABOUT, PAUSE_ABOUT

    tmux_sessions_as(monkeypatch)
    seed(tmp_path, ("prj_a", "alpha", None))

    async def go(
        pilot: Pilot[None],
    ) -> tuple[bool, tuple[int, int, bool], dict[str, tuple[int, int, str]]]:
        app = fleet_app(pilot)
        await settle_app(app)
        await pilot.click(card_for(app, "prj_a").query_one(ProjectTitle))
        await settle_app(app)
        view = app.current_view()
        assert isinstance(view, ProjectView)
        view.active = "tab-settings"
        await settle_app(app)
        nickname = view.query_one("#nickname").parent
        assert isinstance(nickname, Widget) and isinstance(nickname.parent, SettingRow)
        label = nickname.parent.query_one(Label)
        in_column = view.query_one("#nickname").region.x >= label.region.right
        fleet_id = view.query_one("#fleet-id")
        status = (
            fleet_id.region.x - label.region.x,
            fleet_id.region.width - nickname.region.width,
            fleet_id.region.y >= nickname.region.bottom,
        )
        panel = view.query_one(HelpPanel)
        seen: dict[str, tuple[int, int, str]] = {}
        for row_id in ("#pause-row", "#fresh-row"):
            row = view.query_one(row_id, SettingRow)
            # As a mouse comes: across the page first. Pause and Resume are greyed with no agent:
            # Textual sends a greyed button no mouse event, nor the keyboard.
            await pilot.hover("#settings-title")
            await pilot.hover(row_id)
            await settle_app(app)
            seen[row_id] = (
                row.control.region.x - label.region.x,
                row.region.height,
                panel.said,
            )
        return in_column, status, seen

    in_column, status, seen = drive_app(go, size=size)
    assert in_column is True, "the nickname's field in the control column"
    assert status == (0, 0, True), "the codename's line under the field, the row's width"
    assert seen["#pause-row"] == (0, 1, PAUSE_ABOUT), seen
    assert seen["#fresh-row"] == (0, 1, FRESH_ABOUT), seen


@pytest.mark.parametrize("size", SIZES, ids=lambda size: f"{size[0]}x{size[1]}")
def test_select_and_input_share_one_width_unless_their_row_is_wide(
    size: tuple[int, int],
) -> None:
    """One size each: every Select and Input of a row is the kit's width, but a ``wide`` row's,
    which is at least that; every control is one line tall, and leaves a cell clear of its row's
    right edge, so at 80x24, where a wide row has no more room than the kit's width, every
    select's arrow is in one column."""
    from aisquare.cli.ui.settings_kit import CONTROL_WIDTH, SettingRow

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle_app(app)
        tabs = app.query_one("#app-settings-tabs", TabbedContent)
        widths: dict[str, int] = {}
        wide: dict[str, int] = {}
        heights: set[int] = set()
        clear: set[int] = set()
        ends: set[int] = set()
        for tab, body_id in TABS.items():
            tabs.active = tab
            await settle_app(app)
            body = app.query_one(body_id)
            for fold in body.query(Collapsible):
                fold.collapsed = False
            await settle_app(app)
            for row in body.query(SettingRow):
                control = row.control
                if not _shown(row, body) or not control.region.area:
                    continue
                heights.add(control.region.height)
                if isinstance(control, (Select, Input)):
                    shelf = wide if row.has_class("-wide") else widths
                    shelf[control.id or ""] = control.region.width
                    line = control.parent
                    assert isinstance(line, Widget)
                    clear.add(line.region.right - control.region.right)
                    ends.add(control.region.right)
        return {"widths": widths, "wide": wide, "heights": heights, "clear": clear, "ends": ends}

    seen = drive_app(go, size=size)
    widths, wide = seen["widths"], seen["wide"]
    assert isinstance(widths, dict) and isinstance(wide, dict)
    assert len(widths) > 20 and wide, seen
    assert set(widths.values()) == {CONTROL_WIDTH}, widths
    assert min(wide.values()) >= CONTROL_WIDTH, wide
    assert seen["heights"] == {1}, "every control one line tall"
    clear, ends = seen["clear"], seen["ends"]
    assert isinstance(clear, set) and isinstance(ends, set)
    assert min(clear) >= 1, seen
    if size == (80, 24):
        assert len(ends) == 1, seen


# --- Search settings ------------------------------------------------------------------------


async def _search(pilot: Pilot[None], host: AppHost, query: str) -> list[str]:
    """Type ``query`` into *Search settings*; what its list shows."""
    field = host.query_one("#settings-search", Input)
    field.focus()
    await settle(pilot)
    field.value = ""
    await pilot.press(*query)
    await settle(pilot)
    listed = host.query_one("#settings-search-results", OptionList)
    if not listed.display:
        return []
    return [str(listed.get_option_at_index(at).prompt) for at in range(listed.option_count)]


def test_search_finds_a_setting_by_its_label_and_enter_lands_on_it_inside_advanced() -> None:
    """*escape key* is folded in Agent settings' Advanced, which is closed as the page opens:
    Enter on its result opens the fold and puts the keyboard on its field."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, object]:
        await settle(pilot)
        tabs = host.query_one("#app-settings-tabs", TabbedContent)
        tabs.active = PREFERENCES_TAB
        await settle(pilot)
        fold = host.query_one(f"#{AGENT_ADVANCED}", Collapsible)
        seen: dict[str, object] = {"folded": fold.collapsed}
        seen["listed"] = await _search(pilot, host, "Escape KEY")
        await pilot.press("enter")
        await settle(pilot)
        focused = host.focused
        seen["tab"] = tabs.active
        seen["unfolded"] = not fold.collapsed
        seen["focused"] = focused.id if focused is not None else None
        body = host.query_one("#agent-settings")
        seen["in view"] = body.scrollable_content_region.contains_region(
            host.query_one("#escape-key").region
        )
        seen["list shown"] = host.query_one("#settings-search-results").display
        return seen

    seen = drive(scenario)
    assert seen["folded"] is True
    assert seen["listed"] == ["Agent settings \u203a Fleet \u203a escape key"]
    assert seen["tab"] == AGENT_TAB and seen["unfolded"] is True
    assert seen["focused"] == "escape-key"
    assert seen["in view"] is True, "scrolled into view"
    assert seen["list shown"] is False, "the list closes as it goes"


def test_search_finds_a_setting_by_a_word_of_its_help_and_a_click_goes_there() -> None:
    """*PyPI* is only in the help under *Check for a new release daily*; a click on the result
    lands on its switch, on User preferences."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, object]:
        await settle(pilot)
        seen: dict[str, object] = {"listed": await _search(pilot, host, "pypi")}
        listed = host.query_one("#settings-search-results", OptionList)
        await pilot.click(listed, offset=(2, 0))
        await settle(pilot)
        focused = host.focused
        seen["tab"] = host.query_one("#app-settings-tabs", TabbedContent).active
        seen["focused"] = focused.id if focused is not None else None
        return seen

    seen = drive(scenario)
    assert seen["listed"] == [
        "User preferences \u203a Updates \u203a Check for a new release daily"
    ]
    assert seen["tab"] == PREFERENCES_TAB
    assert seen["focused"] == "updates-check"


def test_search_lists_a_role_s_field_under_its_role_and_esc_clears() -> None:
    """A role's fields are said under the role (``Roles / coder / worktree``), a search
    matches the role's name with the field's, and Esc empties the field and closes the list.
    A query nothing matches says so; a button with no row of its own is no setting."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, object]:
        await settle(pilot)
        seen: dict[str, object] = {"role": await _search(pilot, host, "coder worktree")}
        await pilot.press("escape")
        await settle(pilot)
        seen["cleared"] = (
            host.query_one("#settings-search", Input).value,
            host.query_one("#settings-search-results").display,
        )
        seen["none"] = await _search(pilot, host, "no such setting anywhere")
        listed = host.query_one("#settings-search-results", OptionList)
        seen["said"] = (
            listed.display,
            [str(listed.get_option_at_index(at).prompt) for at in range(listed.option_count)],
        )
        seen["ask"] = await _search(pilot, host, "again before")
        return seen

    seen = drive(scenario)
    assert seen["role"] == ["Agent settings \u203a Roles \u203a coder \u203a worktree"]
    assert seen["cleared"] == ("", False)
    assert seen["said"] == (True, ["no setting matches"])
    assert seen["ask"] == ["no setting matches"], "a button with no row is no setting"


def test_a_row_mounted_later_is_found_with_no_other_change() -> None:
    """The index is the rows themselves: a SettingRow mounted on Display after the page opened
    is listed, under the tab and the section above it."""
    from aisquare.cli.ui.settings_kit import SettingRow

    async def scenario(pilot: Pilot[None], host: AppHost) -> list[str]:
        await settle(pilot)
        body = host.query_one("#display-settings")
        await body.mount(SettingRow("A setting added later", Switch(id="added-later")))
        await settle(pilot)
        return await _search(pilot, host, "added later")

    assert drive(scenario) == ["Display \u203a A setting added later"], "Display said once"


def test_search_sits_on_the_title_line_and_the_page_keeps_its_title() -> None:
    async def scenario(pilot: Pilot[None], host: AppHost) -> tuple[str, int, int]:
        await settle(pilot)
        title = host.query_one("#settings-title", Static)
        field = host.query_one("#settings-search", Input)
        return str(title.render()), title.region.y, field.region.y

    title, title_y, field_y = drive(scenario)
    assert title == "App settings"
    assert field_y == title_y, "one line: the field costs the tabs no row"


def test_an_action_s_row_is_no_setting_to_search() -> None:
    """A row of a line that says what is so and a button beside it (the tray's *Start* under
    a service that is not running) sits on the grid, and is not listed: only settings are."""
    from textual.widgets import Button

    from aisquare.cli.ui.settings_kit import SettingRow

    async def scenario(pilot: Pilot[None], host: AppHost) -> list[str]:
        await settle(pilot)
        body = host.query_one("#display-settings")
        await body.mount(SettingRow(Label("Something is not running"), Button("Start it")))
        await body.mount(SettingRow("Something to set", Switch()))
        await settle(pilot)
        return await _search(pilot, host, "something")

    assert drive(scenario) == ["Display \u203a Something to set"]


@pytest.mark.parametrize("size", SIZES, ids=lambda size: f"{size[0]}x{size[1]}")
def test_rows_are_a_blank_line_apart_and_a_status_spans_the_row(size: tuple[int, int]) -> None:
    """One blank line after each row (a group's rows, one list, packed, the line after the
    group), and a row's status (what is so: Start at login's) under its label and control
    both, the row's width, not squeezed into the label column. A row's help is drawn nowhere
    on it (SU2): the page's panel says it."""
    from aisquare.cli.ui.settings_kit import RowGroup, SettingRow

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle_app(app)
        tabs = app.query_one("#app-settings-tabs", TabbedContent)
        gaps: set[int] = set()
        packed: set[int] = set()
        for tab, body_id in TABS.items():
            tabs.active = tab
            await settle_app(app)
            body = app.query_one(body_id)
            for fold in body.query(Collapsible):
                fold.collapsed = False
            await settle_app(app)
            for row in body.query(SettingRow):
                after = _next_shown(row)
                if not _shown(row, body) or after is None:
                    continue
                gap = after.region.y - row.region.bottom
                (packed if isinstance(row.parent, RowGroup) else gaps).add(gap)
        tabs.active = PREFERENCES_TAB
        await settle_app(app)
        # A row last in its container (Start at login's) leaves the line after it to what
        # follows (the Tray section's margin): one blank line, not two.
        login = app.query_one(f"#{start_at_login.ABOUT}").parent
        assert isinstance(login, SettingRow)
        gaps_after = app.query_one("#tray-title").region.y - login.region.bottom
        line = app.query_one(f"#{start_at_login.SWITCH}").parent
        assert isinstance(line, Widget) and isinstance(line.parent, SettingRow)
        status = app.query_one(f"#{start_at_login.ABOUT}")
        label = line.parent.query_one(Label)
        return {
            "gaps": gaps,
            "packed": packed,
            "status": (status.region.x - label.region.x, status.region.width - line.region.width),
            "under": status.region.y >= line.region.bottom,
            "login to tray": gaps_after,
        }

    seen = drive_app(go, size=size)
    assert seen["gaps"] == {1}, seen
    assert seen["packed"] == {0}, seen
    assert seen["status"] == (0, 0), "the status starts with the label and is the row's width"
    assert seen["under"] is True, seen
    assert seen["login to tray"] == 1, seen


def _next_shown(widget: Widget) -> Widget | None:
    """The next shown sibling of ``widget``, if any: what a gap after it is measured to."""
    parent = widget.parent
    if not isinstance(parent, Widget):
        return None
    siblings = list(parent.children)
    for after in siblings[siblings.index(widget) + 1 :]:
        if after.display and after.region.area:
            return after
    return None


def test_an_on_switch_in_a_row_is_drawn_on() -> None:
    """The kit greys an off switch's knob; an on one keeps Switch's own colour (green), as a
    switch outside a row has it: a kit rule that outranked Switch's own ``.-on`` drew every knob
    grey, on and off alike."""
    from aisquare.cli.ui.settings_kit import SettingRow

    async def scenario(pilot: Pilot[None], host: AppHost) -> tuple[object, object, object]:
        await settle(pilot)
        body = host.query_one("#display-settings")
        await body.mount(SettingRow("on", Switch(True, id="kit-on")))
        await body.mount(SettingRow("off", Switch(False, id="kit-off")))
        await body.mount(Switch(True, id="bare-on"))
        await settle(pilot)

        def knob(wid: str) -> object:
            return host.query_one(wid, Switch).get_component_rich_style("switch--slider").color

        return knob("#kit-on"), knob("#kit-off"), knob("#bare-on")

    on, off, bare = drive(scenario)
    assert on == bare, (on, bare)
    assert on != off, (on, off)


def test_app_settings_opens_one_side_at_a_time_with_the_keyboard_on_its_tabs() -> None:
    """Below 70 columns one side shows at a time, and the page takes the keyboard as it opens:
    on its tab strip, as before Search settings sat above it. In the field, the footer's one-key
    shortcuts (q, w, t, R, r) would be typed instead of done."""
    from textual.widgets import Tabs

    async def go(pilot: Pilot[None]) -> tuple[str, bool]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle_app(app)
        focused = app.focused
        tabs = app.query_one("#app-settings-tabs", TabbedContent)
        return type(focused).__name__, isinstance(focused, Tabs) and tabs in focused.ancestors

    kind, on_the_tabs = drive_app(go, size=(60, 24))
    assert on_the_tabs, kind


def test_arrows_in_the_search_field_are_the_page_s_while_no_list_shows() -> None:
    """With nothing listed, up and down pass on (``SkipAction``); with a list, they move its
    highlight."""
    from textual.actions import SkipAction

    from aisquare.cli.ui.settings_kit import SettingsSearch

    async def scenario(pilot: Pilot[None], host: AppHost) -> tuple[bool, int | None]:
        await settle(pilot)
        search = host.query_one(SettingsSearch)
        try:
            search.action_step(1)
        except SkipAction:
            skipped = True
        else:
            skipped = False
        await _search(pilot, host, "icon")
        search.action_step(1)
        return skipped, host.query_one("#settings-search-results", OptionList).highlighted

    skipped, highlighted = drive(scenario)
    assert skipped is True
    assert highlighted == 1


def _apart(widget: Widget) -> int:
    """How far ``widget``'s own background is from what is behind it: the largest step of a
    channel, of 255."""
    behind, own = widget.background_colors
    return max(abs(own.r - behind.r), abs(own.g - behind.g), abs(own.b - behind.b))


def test_a_field_in_a_fold_is_drawn_as_a_field() -> None:
    """A compact Input has no border: its ground is all that says it can be typed in. Inside
    Agent settings' *Advanced*, whose ground is within a step or two of the field's own, each
    field still stands apart from what is behind it, as one on the page's own ground does."""
    from aisquare.cli.ui.settings_kit import SettingRow

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, int]:
        await settle(pilot)
        fold = host.query_one(f"#{AGENT_ADVANCED}", Collapsible)
        fold.collapsed = False
        await settle(pilot)
        host.set_focus(None)
        await settle(pilot)
        return {
            row.control.id or "": _apart(row.control)
            for row in fold.query(SettingRow)
            if isinstance(row.control, Input)
        }

    apart = drive(scenario)
    assert {"escape-key", "worktree-dir"} <= apart.keys(), apart
    assert min(apart.values()) >= 8, apart


def test_a_refused_field_keeps_its_error_tint_focused_or_not() -> None:
    """The kit's field and focus tints sit under Input's own ``-invalid`` one: a refused value's
    field is tinted as a field outside a row is, with the keyboard in it or not."""
    from aisquare.cli.ui.settings_kit import SettingRow

    async def scenario(pilot: Pilot[None], host: AppHost) -> tuple[object, object, object]:
        await settle(pilot)
        body = host.query_one("#display-settings")
        kit = Input("x", id="kit-refused")
        bare = Input("x", id="bare-refused", compact=True)
        await body.mount(SettingRow("refused", kit))
        await body.mount(bare)
        kit.add_class("-invalid")
        bare.add_class("-invalid")
        await settle(pilot)
        unfocused = kit.styles.background_tint
        kit.focus()
        await settle(pilot)
        return unfocused, kit.styles.background_tint, bare.styles.background_tint

    unfocused, focused, bare = drive(scenario)
    assert unfocused == bare, (unfocused, bare)
    assert focused == bare, (focused, bare)


def test_a_pick_in_a_fold_is_drawn_as_a_field_and_focused_like_one() -> None:
    """A compact Select has no border either: inside Agent settings' *Advanced* its closed pick
    drew exactly the fold's ground, while the fields beside it stood apart. It carries the
    fields' tint, and their focus tint with the keyboard on it."""
    from textual.color import Color
    from textual.widgets._select import SelectCurrent

    from aisquare.cli.ui.settings_kit import SettingRow

    async def scenario(
        pilot: Pilot[None], host: AppHost
    ) -> tuple[dict[str, int], list[Color], list[Color]]:
        await settle(pilot)
        fold = host.query_one(f"#{AGENT_ADVANCED}", Collapsible)
        fold.collapsed = False
        await settle(pilot)
        host.set_focus(None)
        await settle(pilot)
        controls = [row.control for row in fold.query(SettingRow)]
        picks = [c for c in controls if isinstance(c, Select) and c.focusable]
        field = next(c for c in controls if isinstance(c, Input) and c.focusable)
        current = picks[0].query_one(SelectCurrent)
        apart = {pick.id or "": _apart(pick.query_one(SelectCurrent)) for pick in picks}
        tints = [current.styles.background_tint, field.styles.background_tint]
        picks[0].focus()
        await settle(pilot)
        focused = [current.styles.background_tint]
        field.focus()
        await settle(pilot)
        focused.append(field.styles.background_tint)
        return apart, tints, focused

    apart, (pick, field), (pick_focused, field_focused) = drive(scenario)
    assert apart, "no Select in Advanced"
    assert min(apart.values()) >= 8, apart
    assert pick == field, (pick, field)
    assert pick_focused == field_focused, (pick_focused, field_focused)


def test_app_settings_names_no_first_stop_before_it_is_composed() -> None:
    """``first_stop`` looks the tab strip up. Before the page is composed there is none, and it
    says so (``None``) rather than raise ``NoMatches``, which ``Panes._focus_content``'s
    ``getattr`` default does not catch."""
    from aisquare.cli.ui.views.app_settings import AppSettingsView

    assert AppSettingsView().first_stop is None
