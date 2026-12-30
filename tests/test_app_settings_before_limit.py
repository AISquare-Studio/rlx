"""SL-6: App settings reaches ``[accounts] before_limit``, and the row beside it says what it sets.

``before_limit`` (off, warn, switch; ``core.config.AccountsSettings``) is what the fleet does when
an agent's account goes over ``switch_at`` before a usage limit. Only the config file reached it:
*Agent settings* ▸ *Advanced* offered ``switch_at`` alone, labelled *switch at (% used)*, which
reads as that setting, and changing it moved the line a new agent's account is picked under and
nothing else. Now *Advanced* holds a *before a usage limit* pick under that row, kept as it is
picked through the form's one writer like every other control, and ``switch_at``'s row says what
it sets: *new agents pick under (% used)*.
"""

from __future__ import annotations

import asyncio
from typing import Any, get_args

import pytest
from textual.app import App, ComposeResult
from textual.content import Content
from textual.pilot import Pilot
from textual.widgets import Collapsible, Input, Label, Select, Static
from textual.widgets._tooltip import Tooltip

from aisquare.cli.ui.settings_kit import HelpPanel, SettingRow
from aisquare.cli.ui.views.app_settings import (
    AGENT_ADVANCED,
    AUTO_PREFER_HELP,
    BEFORE_LIMIT_MODES,
    BEFORE_LIMIT_TIP,
    PICK_LINE_TIP,
    PREFER_HELP,
    PREFER_MODES,
    AppSettingsView,
)
from aisquare.core.config import AccountsSettings, load_config, overrides, save_config
from aisquare.services import settings as settings_service
from tests.settings_fields import leave_fields, reopen
from tests.test_ui_app_settings import AppHost, _config_toml, drive, settle

BEFORE_LIMIT = "#accounts-before-limit"
PICK_LINE = "#accounts-switch-at"
PREFER = "#accounts-prefer"


async def _advanced(pilot: Pilot[None], host: AppHost) -> None:
    """The page settled with *Agent settings*' *Advanced* open, as a person opens it."""
    await settle(pilot)
    host.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
    await settle(pilot)


def _shown(host: AppHost, wid: str) -> tuple[str, str]:
    """What the select ``wid`` holds and the words it shows for it."""
    select = host.query_one(wid, Select)
    return str(select.value), str(select.query_one("SelectCurrent #label", Static).render())


def _label(host: AppHost, wid: str) -> Label:
    """The label on the row of the control ``wid``."""
    parent = host.query_one(wid).parent
    assert parent is not None
    return parent.query_one(Label)


def test_before_a_usage_limit_is_kept_as_it_is_picked_and_ctrl_z_puts_it_back() -> None:
    """The pick writes ``before_limit`` and nothing else, said with its Undo key; ctrl+z takes
    the file back to the default (off), and the pick shows it."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        await _advanced(pilot, host)
        seen: dict[str, Any] = {"opened": _shown(host, BEFORE_LIMIT)}
        select = host.query_one(BEFORE_LIMIT, Select)
        select.focus()
        select.value = "switch"
        await settle(pilot)
        seen["on disk"] = _config_toml()["accounts"]
        seen["read"] = load_config().accounts.before_limit
        seen["saved"] = [m for m, _ in host.notices if m.startswith("Saved ")]
        await pilot.press("ctrl+z")
        await settle(pilot)
        seen["undone"] = (host.notices[-1][0], load_config().accounts.before_limit)
        seen["shown"] = _shown(host, BEFORE_LIMIT)
        return seen

    seen = drive(scenario)
    assert seen["opened"] == ("off", "do nothing until the limit"), "the default, in words"
    assert seen["on disk"] == {"before_limit": "switch"}, "this field alone"
    assert seen["read"] == "switch"
    assert seen["saved"] == ["Saved what an agent does before a limit · Undo: ctrl+z"]
    assert seen["undone"] == ("Undone: what an agent does before a limit", "off")
    assert seen["shown"] == ("off", "do nothing until the limit")
    assert overrides(load_config()) == {}, "every value at its default again"


def test_the_pick_opens_on_what_the_file_holds_and_follows_a_change_made_elsewhere() -> None:
    """The other way round: a file that says ``warn`` opens the pick on it; a value set from a
    shell meanwhile shows when the page is opened again (M5: there is no Reload)."""
    config = load_config()
    config.accounts.before_limit = "warn"
    save_config(config)

    async def scenario(pilot: Pilot[None], host: AppHost) -> tuple[tuple[str, str], ...]:
        await _advanced(pilot, host)
        opened = _shown(host, BEFORE_LIMIT)
        settings_service.set_value("accounts.before_limit", "switch")
        await reopen(pilot, host.query_one(AppSettingsView))
        return opened, _shown(host, BEFORE_LIMIT)

    opened, reopened = drive(scenario)
    assert opened == ("warn", "say so on the board")
    assert reopened == ("switch", "switch to an account under the line")


def test_every_value_the_setting_takes_is_offered_once() -> None:
    """The pick offers ``before_limit``'s values, all of them, in the order the file lists them."""
    annotation = AccountsSettings.model_fields["before_limit"].annotation
    offered = [value for _label, value in BEFORE_LIMIT_MODES]
    assert offered == list(get_args(annotation)) == ["off", "warn", "switch"]


def test_the_threshold_row_says_it_is_where_new_agents_pick_not_a_switch() -> None:
    """``switch_at``'s row is *new agents pick under (% used)*, its tooltip says what the line
    does, and the *before a usage limit* row sits right under it. Saving it, and refusing a bad
    value, name it the same way."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        await _advanced(pilot, host)
        line = _label(host, PICK_LINE)
        before = _label(host, BEFORE_LIMIT)
        rows = [
            row.query_one(Label).render()
            for row in host.query(".row")
            if row.query(PICK_LINE) or row.query(BEFORE_LIMIT)
        ]
        seen: dict[str, Any] = {
            "labels": [str(label) for label in rows],
            "tips": (
                line.tooltip,
                host.query_one(PICK_LINE).tooltip,
                before.tooltip,
                host.query_one(BEFORE_LIMIT).tooltip,
            ),
            "every label": [str(label.render()) for label in host.query(Label)],
        }
        view = host.query_one(AppSettingsView)
        field = host.query_one(PICK_LINE, Input)
        field.value = "70"
        leave_fields(host)
        await settle(pilot)
        seen["saved"] = [m for m, _ in host.notices if m.startswith("Saved ")]
        field.value = "250"
        leave_fields(host)
        await settle(pilot)
        seen["refused"] = view.problem(field)
        return seen

    seen = drive(scenario)
    assert seen["labels"] == ["new agents pick under (% used)", "before a usage limit"]
    assert seen["tips"] == (PICK_LINE_TIP, PICK_LINE_TIP, BEFORE_LIMIT_TIP, BEFORE_LIMIT_TIP)
    assert not [label for label in seen["every label"] if "switch at" in label]
    assert seen["saved"] == ["Saved the line new agents pick under · Undo: ctrl+z"]
    assert "the line new agents pick under must be between 1 and 100" in seen["refused"]
    assert load_config().accounts.switch_at == 70, "a refused value never reaches the writer"


def test_prefer_says_what_a_pick_weighs_never_the_order() -> None:
    """``prefer``'s default took the first account in the order until 0.10.2, and its row went on
    saying so: since then a pick weighs each account's plan and week, and the order settles ties
    (``claude_accounts.balanced_pick``). The row's help says whose account it decides. The third
    is not ``prefer``'s own: it is the Accounts page's tick (OA10, ``auto_usage``)."""
    annotation = AccountsSettings.model_fields["prefer"].annotation
    assert [value for _label, value in PREFER_MODES] == [*get_args(annotation), "auto"]
    assert not [label for label, _value in PREFER_MODES if "order" in label or "first" in label]

    async def scenario(pilot: Pilot[None], host: AppHost) -> tuple[tuple[str, str], str]:
        await _advanced(pilot, host)
        row = next(row for row in host.query(SettingRow) if row.query(PREFER))
        return _shown(host, PREFER), row.help_text

    shown, helped = drive(scenario)
    assert shown == ("priority", "the most left, plan and week")
    assert helped == PREFER_HELP


def test_prefers_help_says_the_ticks_rule_while_the_row_shows_the_tick() -> None:
    """Automatic usage management orders every role alike, so while the row shows it the help
    does not say what a manager's or a reviewer's pick weighs; the panel follows at once, the
    keyboard on the row, and Undo puts the words back. Opened ticked, it says so from the
    start."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> list[tuple[str, str]]:
        await _advanced(pilot, host)
        select = host.query_one(PREFER, Select)
        row = next(row for row in host.query(SettingRow) if row.query(PREFER))
        select.focus()
        await settle(pilot)
        seen = [(row.help_text, host.query_one(HelpPanel).said)]
        select.value = "auto"
        await settle(pilot)
        seen.append((row.help_text, host.query_one(HelpPanel).said))
        await pilot.press("ctrl+z")
        await settle(pilot)
        seen.append((row.help_text, host.query_one(HelpPanel).said))
        return seen

    said = [(words, words) for words in (PREFER_HELP, AUTO_PREFER_HELP, PREFER_HELP)]
    assert drive(scenario) == said
    assert not [w for w in ("manager", "tester", "reviewer") if w in AUTO_PREFER_HELP.lower()]

    async def opened(pilot: Pilot[None], host: AppHost) -> str:
        await _advanced(pilot, host)
        return next(row for row in host.query(SettingRow) if row.query(PREFER)).help_text

    settings_service.set_auto_usage(True)
    assert drive(opened) == AUTO_PREFER_HELP


@pytest.mark.parametrize("tip", [PICK_LINE_TIP, BEFORE_LIMIT_TIP], ids=["line", "before"])
def test_the_tooltips_render_word_for_word_and_name_no_command(tip: str) -> None:
    """A tooltip is markup to Textual: none holds a square bracket, and each renders as it is
    written. And the app never points to the command line (R13): no command, no config key."""

    class Host(App[None]):
        def compose(self) -> ComposeResult:
            yield Tooltip()

    async def render() -> str:
        host = Host()
        async with host.run_test() as pilot:
            shown = host.query_one(Tooltip)
            shown.update(tip)
            await pilot.pause()
            visual = shown.visual
            assert isinstance(visual, Content)
            return visual.plain

    assert asyncio.run(render()) == tip
    assert "[" not in tip
    for command_words in ("config", "before_limit", "switch_at", "accounts.", "--", "`"):
        assert command_words not in tip, command_words
