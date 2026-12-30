"""The AISquare login in rlx's app: hidden in 0.10.6, behind one switch (LG1).

The login is moving to an identity service of its own. ``ui.tui_login.TUI_LOGIN`` is off, so no
screen shows a sign-in, a sign-out or a hint to sign in to AISquare; on, the app is as it was.
The sweep below opens every page both ways: on is the control, which shows that the look would
have found it. The login's own tests (``tests/test_ui_accounts.py`` and the rest that ask for
``tui_login_on``) run with it on, unchanged.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Button, Input, OptionList, Static

from aisquare.cli.ui import tui_login
from aisquare.cli.ui.app import FleetApp, HelpScreen
from aisquare.cli.ui.settings_kit import HelpPanel, SettingRow
from aisquare.cli.ui.sidebar import AddButton, AddProject, SettingsRow, SpawnAgent
from aisquare.cli.ui.views import accounts as accounts_view
from aisquare.cli.ui.views import settings_hub, usage_sharing
from aisquare.cli.ui.views.accounts import AccountsView
from aisquare.cli.ui.views.project import ProjectView
from aisquare.cli.ui.views.settings_hub import SettingsHubView
from aisquare.core import program
from aisquare.core.claude_accounts import account_agents_named
from aisquare.models import SharingStatus
from aisquare.services import iam
from tests.projects import add_project
from tests.test_ui_accounts import (
    _overview,
    _session,
    _status,
    no_network,  # noqa: F401 — an autouse fixture: nothing here asks a server or a browser
    no_real_tmux,  # noqa: F401 — an autouse fixture: no tmux command reaches a real server
)
from tests.test_ui_usage_share import SENT, FakeSharing
from tests.ui_workers import settle_page

SIZES = [(80, 24), (120, 40)]

LOGIN = re.compile(r"\b(?:sign|log)(?:ed|ged|ging|ing)?[ -]?(?:in|out)\b|one-time code", re.I)
"""Signing in or out. With *AISquare* in the same words it is the AISquare login; alone it is
Claude Code's, Codex's or ngrok's, or a phone's on Remote, which all stay."""


def test_the_app_ships_with_the_login_hidden() -> None:
    """The switch's pin. Bringing the login back (``ui/tui_login.py`` says how) turns this
    round with it; nothing else here reads what it ships as."""
    assert tui_login.TUI_LOGIN is False


# --- the sweep --------------------------------------------------------------------------


def _words(widget: Widget) -> Iterator[str]:
    """What ``widget`` says: drawn, on hover, and in the settings pages' help panel."""
    if isinstance(widget, Static):
        yield str(getattr(widget.visual, "plain", ""))
    if isinstance(widget, HelpPanel):
        yield widget.said
    if isinstance(widget, Button):
        yield str(widget.label)
    if isinstance(widget, Input):
        yield widget.placeholder
    if isinstance(widget, SettingRow):
        yield widget.help
    if isinstance(widget, OptionList):
        yield from (str(option.prompt) for option in widget.options)
    if widget.tooltip is not None:
        yield str(widget.tooltip)


def _found(app: FleetApp) -> set[str]:
    """The AISquare login on the screen on top: each widget of it by its id, and each text that
    names AISquare and signing in. A text off the bottom of its page counts, as it is a scroll
    away, and so does one in a page behind this one."""
    found: set[str] = set()
    for widget in app.screen.query("*"):
        if (widget.id or "").startswith("aisquare-"):
            found.add(f"#{widget.id}")
        for said in _words(widget):
            if "aisquare" in said.lower() and LOGIN.search(said):
                found.add(" ".join(said.split()))
    for strip in app.screen._compositor.render_strips():
        line = " ".join(strip.text.split())
        if "aisquare" in line.lower() and LOGIN.search(line):
            found.add(line)
    return found


async def _sweep(pilot: Pilot[None], root: Path) -> dict[str, set[str]]:
    """Every page, menu and box a person can open, by name, with what :func:`_found` found
    there: a first run's (no project yet), then those of a project added at ``root``."""
    app = pilot.app
    assert isinstance(app, FleetApp)

    async def over(name: str) -> None:
        """What is open over the page now, read and closed."""
        await settle_page(app)
        assert len(app.screen_stack) == 2, name
        seen[name] = _found(app)
        app.pop_screen()
        await settle_page(app)

    seen = {"start": _found(app)}
    await app.action_welcome()
    await settle_page(app)
    seen["welcome"] = _found(app)
    await pilot.click(app.query_one(SettingsRow))
    await settle_page(app)
    seen["settings"] = _found(app)  # with what its panel says of each link (SettingRow.help)
    # App settings last: its 800 widgets stay in the app, and slow every page opened after it.
    stems = [stem for stem, _label, _about in settings_hub.links()]
    for stem in sorted(stems, key=lambda stem: stem in ("app-settings", "experimental")):
        await pilot.click(app.query_one(SettingsRow))
        await settle_page(app)
        app.query_one(f"#hub-{stem}", Button).press()
        await settle_page(app)
        seen[stem] = _found(app)
        if stem == "remote":  # over the hub
            await over("remote")
        if stem == "accounts":
            app.query_one("#accounts-add-kinds", Button).press()
            await over("the add button's menu")
    app.query_one(AddButton).activate()
    await over("the + menu")
    await app.on_add_project(AddProject())
    await settle_page(app)
    seen["add a project"] = _found(app)
    app.push_screen(usage_sharing.ConsentDialog(FakeSharing().seam()))
    await over("sharing question")
    app.push_screen(HelpScreen("f12", remote_on=True))
    await over("help")
    root.mkdir()
    project = add_project(root)
    app.refresh_data()
    await settle_page(app)
    await app.go_home()
    for tab in ProjectView.TAB_IDS:
        app.query_one(ProjectView).active = tab
        await settle_page(app)
        seen[f"project, {tab}"] = _found(app)
    app.post_message(SpawnAgent(project.id))
    await over("spawn")
    seen["palette"] = {
        f"{command.title}: {command.help}"
        for command in app.get_system_commands(app.screen)
        if LOGIN.search(f"{command.title} {command.help}")
    }
    return seen


def _swept(size: tuple[int, int], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The sweep over an app with sharing on, unlinked, and a Claude Code account."""
    monkeypatch.setenv("HOME", str(tmp_path))  # what the Onboard view's folder tree lists

    async def run() -> dict[str, set[str]]:
        app = FleetApp(
            refresh_seconds=3600,
            doctor=lambda: [],
            accounts=lambda: _overview(_status(1, "me@example.com")),
            sharing=FakeSharing(enabled=True).seam(),
        )
        async with app.run_test(size=size) as pilot:
            await settle_page(app)
            return await _sweep(pilot, tmp_path / "work")

    return asyncio.run(run())


@pytest.mark.parametrize("size", SIZES, ids=["80x24", "120x40"])
def test_no_screen_shows_the_login(
    size: tuple[int, int],
    tui_login_off: None,
    no_network: dict[str, Any],  # noqa: F811 — pytest resolves fixtures by NAME
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a login stored on this machine, when the app had the most of it to show."""
    no_network["session"] = _session()

    seen = _swept(size, tmp_path, monkeypatch)

    assert {page: found for page, found in seen.items() if found} == {}
    pages = len(settings_hub.links()) + len(ProjectView.TAB_IDS)
    assert len(seen) == pages + 10, "every page, menu and box was opened"


def test_the_same_look_finds_the_login_everywhere_it_is_while_it_is_shown(
    tui_login_on: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: the sweep sees each place the login was, so finding none means there is
    none. The hub's line is there from its first showing, the page's from when it is opened."""
    seen = _swept((80, 24), tmp_path, monkeypatch)

    hub = f"the AISquare sign-in and the {account_agents_named('and')} accounts"
    assert seen["start"] == seen["welcome"] == set()
    assert hub in seen["settings"]
    page = {"#aisquare-status", "#aisquare-credits", "#aisquare-sign-in", "#aisquare-sign-out"}
    assert page <= seen["accounts"]
    assert any(said.startswith("Not signed in — sign in to link") for said in seen["accounts"])
    assert any("(sign in to AISquare to link it" in said for said in seen["usage-stats"])
    assert any("If you are signed in to AISquare" in said for said in seen["sharing question"])


# --- each surface -----------------------------------------------------------------------


@pytest.mark.parametrize("size", SIZES, ids=["80x24", "120x40"])
def test_the_accounts_page_opens_on_the_agents_accounts_and_reads_no_stored_login(
    size: tuple[int, int], tui_login_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hidden, the AISquare half is not there at all: its buttons take no place in the Tab
    order, and the page neither reads the login stored on this machine nor asks a server for
    a workspace's credits, as it is opened, on a frame, on its minute tick or on ↻."""
    asked: list[str] = []
    monkeypatch.setattr(accounts_view, "_read_credits", lambda session: asked.append("credits"))

    def read() -> iam.Session | None:
        asked.append("session")
        return _session()

    real = AccountsView.__init__

    def with_reader(self: AccountsView, **kwargs: Any) -> None:
        real(self, **{**kwargs, "session_reader": read})

    monkeypatch.setattr(AccountsView, "__init__", with_reader)

    async def run() -> tuple[str, list[str | None], int, list[str]]:
        app = FleetApp(
            refresh_seconds=3600,
            doctor=lambda: [],
            accounts=lambda: _overview(_status(1, "me@example.com"), _status(2, "two@b.co")),
        )
        async with app.run_test(size=size) as pilot:
            await settle_page(app)
            await pilot.click(app.query_one(SettingsRow))
            await settle_page(app)
            app.query_one("#hub-accounts", Button).press()
            await settle_page(app)
            view = app.query_one(AccountsView)
            app.refresh_accounts()
            await settle_page(app)
            view.refresh_readings()
            view.query_one("#usage-refresh", Button).press()
            await settle_page(app)
            body = view.query_one("#accounts-body")
            top = next(child for child in body.children if child.display)
            chain = [widget.id for widget in app.screen.focus_chain]
            return str(top.id), chain, len(view.rows()), list(asked)

    top, chain, rows, asked_for = asyncio.run(run())
    assert top == "accounts-title"
    assert rows == 2
    assert "claude-add" in chain
    assert not [each for each in chain if (each or "").startswith("aisquare-")]
    assert asked_for == []


def test_the_hubs_accounts_line_names_the_sign_in_only_while_it_is_shown(
    tui_login_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> str:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [])
        async with app.run_test(size=(120, 40)) as pilot:
            await settle_page(app)
            await pilot.click(app.query_one(SettingsRow))
            await settle_page(app)
            return app.query_one(SettingsHubView).query_one("#hub-accounts-row", SettingRow).help

    agents = f"the {account_agents_named('and')} accounts"  # with Kimi Code's, while it is on
    assert asyncio.run(run()) == agents
    monkeypatch.setattr(tui_login, "TUI_LOGIN", True)
    assert asyncio.run(run()) == f"the AISquare sign-in and {agents}"


@pytest.mark.parametrize("kimi_on", [False, True])
@pytest.mark.parametrize("login_shown", [False, True])
def test_the_hubs_accounts_line_follows_kimi_codes_switch_and_the_logins_each_its_own(
    tui_login_off: None, monkeypatch: pytest.MonkeyPatch, kimi_on: bool, login_shown: bool
) -> None:
    """Two switches meet in one line (native Kimi Code's, KM1; the login's, LG1): it names
    Kimi Code's accounts while that agent is on, and the AISquare sign-in while the app shows
    it, each whatever the other says, as the hub draws it."""
    monkeypatch.setenv("AISQUARE_EXPERIMENTAL_KIMI", "1" if kimi_on else "0")
    monkeypatch.setattr(tui_login, "TUI_LOGIN", login_shown)

    async def run() -> str:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [])
        async with app.run_test(size=(120, 40)) as pilot:
            await settle_page(app)
            await pilot.click(app.query_one(SettingsRow))
            await settle_page(app)
            return app.query_one(SettingsHubView).query_one("#hub-accounts-row", SettingRow).help

    line = asyncio.run(run())
    assert ("Kimi Code" in line) is kimi_on, line
    assert ("AISquare sign-in" in line) is login_shown, line
    assert "Claude Code" in line and "Codex" in line, line


def test_sharing_says_what_is_linked_and_never_to_sign_in(tui_login_off: None) -> None:
    """A login stored on this machine still links what is sent (``services.usage_share``), so
    the line and the question say so whether or not the app shows that login."""
    base = SharingStatus(enabled=True, switch=True, last_sent_at=SENT)

    def said(**fields: object) -> str:
        return usage_sharing.status_text(base.model_copy(update=fields)).partition(" · ")[2]

    assert said() == "anonymous"
    assert said(signed_in=True, linked=True) == "linked to your AISquare account"
    assert said(signed_in=True) == "the next shipment is linked to your AISquare account"
    question = usage_sharing.consent_text()
    assert "anonymous, or linked to your AISquare account if rlx has one" in question
    assert not LOGIN.search(question)


def test_the_dormant_explainability_view_sends_no_one_to_a_sign_in_that_is_not_there(
    tui_login_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing mounts that view today. Mounted again with the login still hidden, its credits
    row says they are unavailable, not to sign in on a page with no sign-in."""
    from types import SimpleNamespace

    from aisquare.cli.ui.views import explainability

    monkeypatch.setattr(iam, "current_session", lambda api_url=None: None)
    target: Any = SimpleNamespace(destination=object())

    assert explainability._credits_row(target) == "(unavailable)"
    monkeypatch.setattr(tui_login, "TUI_LOGIN", True)
    assert explainability._credits_row(target) == "(sign in to read them on the Accounts page)"


@pytest.mark.parametrize("shown", [True, False], ids=["shown", "hidden"])
def test_the_command_lines_login_does_not_read_the_switch(
    shown: bool, runner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.cli.app import app

    monkeypatch.setattr(tui_login, "TUI_LOGIN", shown)
    monkeypatch.delenv(program.IN_APP_ENV, raising=False)

    assert runner.invoke(app, ["login", "--help"]).exit_code == 0
    said = runner.invoke(app, ["whoami"])
    assert said.exit_code != 0 and " login" in said.output
