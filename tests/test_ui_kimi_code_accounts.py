"""Kimi Code the agent on the Accounts page (#112 part 2, KB3 of #111): its slots (#853) read in
#106's columns as every other account's, and *+ Add account* ▾ offers *Kimi Code*, which signs a
new slot in with Kimi Code's own device-code sign-in. A Claude Code account on a Kimi key reads
apart from them, and none is offered (0.10.8).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.containers import Vertical
from textual.pilot import Pilot
from textual.widgets import Button, Static

from aisquare.cli.ui.account_menus import ERGO
from aisquare.cli.ui.views import accounts as accounts_view
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts as core
from aisquare.core import kimi_accounts as kimi
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.core.tmux import TmuxServer
from aisquare.models import (
    AccountsOverview,
    ClaudeAccount,
    ClaudeAccountStatus,
    ClaudeIdentity,
    ClaudeInstall,
)
from aisquare.services import claude_accounts as accounts_service
from tests.test_kimi_cli_accounts import ME, _Kimi, _sign_in
from tests.test_ui_accounts import (  # noqa: F401 - the two fixtures guard every test here
    PRIVATE_SOCKET,
    add_account_of,
    drive,
    fleet_app,
    no_network,
    no_real_tmux,
    notice,
    open_accounts,
    settle,
    shown,
)
from tests.test_ui_accounts_every_agent import (
    EVERY_AGENT,
    EVERY_AGENT_NARROW,
    EVERY_AGENT_TABLE,
    INSTALLS,
    KIMI_CODE,
    KIMI_FOUR,
    NOW,
    READINGS,
    _reset,
    _snapshot,
)
from tests.test_ui_codex_accounts import _Alive, offline, windows  # noqa: F401 - fixtures

KIMI_INSTALLED = ClaudeInstall(installed=True, binary="/opt/bin/kimi", version="2.9.0")
WITH_KIMI_CODE = {**INSTALLS, KIMI_CODE: KIMI_INSTALLED}
"""The installs of a machine with Kimi Code 2.9.0 beside Claude Code and Codex: the frame offers
Kimi Code (decision 103)."""

MENU = """\
✓ ✻  Claude Code         2.1.266 · /opt/bin/claude · the default
  >_ Codex               0.162.1 · /opt/bin/codex
  ⬢  Kimi Code           2.9.0 · /opt/bin/kimi
  ✻  Amazon Ergo (beta)  Claude Code on an Amazon Bedrock API key"""
"""The add button's ▾ where Kimi Code is installed: its own entry, with no mark, and none that adds
a Claude Code account on a Kimi key; Amazon Ergo's last, beta (0.10.5)."""


@pytest.fixture
def readings(
    no_network: dict[str, Any],  # noqa: F811
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each account's own reading, a Kimi Code slot's among them, on the every-agent clock: the
    service's and the one ``fake_home`` set for the resets (``core._now``) alike."""
    no_network["usage"] = lambda account: READINGS[(account.agent, account.slot)]
    monkeypatch.setattr(accounts_service, "_now", lambda: NOW)
    monkeypatch.setattr(core, "_now", lambda: NOW)


def _native(
    monkeypatch: pytest.MonkeyPatch, *, opted_in: bool, name: str = "owner@kimi.example"
) -> ClaudeAccountStatus:
    """A Kimi Code slot rlx made (``core.create_account``, #853) as ``describe`` reads one once
    ``/me`` named it: its name, and its tier in the plan column's words (``Kimi Ultra``,
    ``KimiAccounts.subscription``). Its reading is a Kimi Code one, the five-hour window and the
    month. ``opted_in`` is the owner's ``accounts enable`` (decision 100), on its real marker."""
    account = core.create_account(KIMI_CODE)
    if opted_in:
        assert claude_kimi.set_auto(account, True)
    monkeypatch.setitem(READINGS, (KIMI_CODE, account.slot), KIMI_FOUR)
    return ClaudeAccountStatus(
        account=account,
        label=core.label(account),
        identity=ClaudeIdentity(email=name),
        signed_in=True,
        subscription=claude_kimi.tier_label("Ultra"),
        hooks_installed=True,
    )


def _with(*statuses: ClaudeAccountStatus) -> AccountsOverview:
    return AccountsOverview(
        claude=INSTALLS[core.AGENT],
        accounts=[*EVERY_AGENT.accounts, *statuses],
        installs=WITH_KIMI_CODE,
    )


@pytest.mark.usefixtures("readings")
def test_a_kimi_code_slot_reads_in_every_column_as_the_others_whole_and_narrow(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its row is #106's: its mark ⬢, the name ``/me`` gave, nothing under it where a beta
    kind's slot says ``beta`` (RP3c's style), its five-hour window and its month with their
    resets under them, its week a dim dash as a Kimi key slot's is, and its plan in
    the same words as that slot's (``Kimi Ultra``). Its action is *Log in again* (Kimi Code
    signs in by a device code, as Codex does; never *Replace key*, a key slot's). Opted in, its
    figures join the fleet line's: the month counts both Kimi accounts. Narrow, its buttons
    fold into its ⋯ as every row's do."""
    native = _native(monkeypatch, opted_in=True)
    slot = native.account.slot
    overview = _with(native)
    table, fleet, menu = _snapshot(overview)
    assert table == EVERY_AGENT_TABLE + (
        f"\n↑ ↓ {slot}  ⬢  owner@kimi.example    ▮▯▯▯▯ 20%        —          ▮▮▯▯▯ 35%  "
        "Kimi Ultra Log in again Disable Remove\n"
        "                                ↻ 2h 05m                    ↻ 18d 16h"
    )
    # Its fullest window, the month's 35%, leaves 65 as the Kimi key slot's does: (60 + 29 + 58
    # + 65 + 65) / 5. The month counts both Kimi accounts.
    assert fleet == (
        "All 5 accounts: 55% left now · week: 1.8 of 3 accounts left · "
        "month: 1.3 of 2 accounts left · "
        f"next weekly reset {_reset(timedelta(days=2, hours=4))} (two@example.com)"
    )
    assert menu == MENU
    narrow, narrow_fleet, _ = _snapshot(overview, width=120)
    assert narrow == EVERY_AGENT_NARROW + (
        "\n↑ ↓ ⬢  owner@kimi.example    ▮▯▯▯▯ 20%        —          ▮▮▯▯▯ 35%  Kimi Ultra ⋯\n"
        "                             ↻ 2h 05m                    ↻ 18d 16h"
    )
    assert narrow_fleet == fleet


@pytest.mark.usefixtures("readings")
def test_a_kimi_code_slot_not_opted_in_offers_enable_as_a_held_out_kimi_slot_does(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new Kimi Code slot stays out of automatic selection until the owner opts it in
    (decision 100): its row's arranging button is *Enable*, in the warning ink, as a Kimi-backed
    slot's is before its opt-in."""
    native = _native(monkeypatch, opted_in=False)
    slot = native.account.slot

    async def go(pilot: Pilot[None]) -> tuple[str, str]:
        await pilot.resize_terminal(160, 40)
        view = await open_accounts(pilot)
        await settle(fleet_app(pilot))
        # Its number, or `N-kimi` where another agent's slot holds it too (`row_key`).
        [toggle] = [
            button
            for key in (f"{slot}-{KIMI_CODE}", str(slot))
            for button in view.query(f"#account-toggle-{key}").results(Button)
        ][:1]
        return str(toggle.label), toggle.variant

    assert drive(go, overview=_with(native)) == ("Enable", "warning")


@pytest.mark.parametrize("connected", [True, False])
@pytest.mark.usefixtures("readings")
def test_enable_on_the_persons_own_kimi_code_takes_it_into_the_automatic_pick(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, connected: bool
) -> None:
    """The way in for who signed in to Kimi Code by themselves: pressed, *Enable* said that a file
    in ``~/.kimi-code`` was missing, and the row stayed *not enabled* (tester-108's walk). Without
    rlx's hooks there no agent starts in it, and the notice says so, with the app's way on and no
    command (R13)."""
    monkeypatch.delenv(kimi.HOME_VAR, raising=False)
    own = fake_home / ".kimi-code"
    _sign_in(own, "theirs")
    core.take_on_plain_home(KIMI_CODE)
    if connected:
        assert agent_core.install_hooks(KIMI_CODE, own)
    account = core.default_account(agent=KIMI_CODE)
    monkeypatch.setitem(READINGS, (KIMI_CODE, account.slot), KIMI_FOUR)
    status = ClaudeAccountStatus(
        account=account,
        label=core.label(account),
        identity=ClaudeIdentity(email="theirs@kimi.example"),
        signed_in=True,
        hooks_installed=connected,
    )
    before = sorted(path.name for path in own.rglob("*"))
    assert not account.managed and not core.auto_selectable(account)

    async def go(pilot: Pilot[None]) -> str:
        await pilot.resize_terminal(80, 24)
        view = await open_accounts(pilot)
        await settle(fleet_app(pilot))
        [toggle] = [
            button
            for button in view.query(Button)
            if (button.id or "").startswith("account-toggle-") and str(button.label) == "Enable"
        ]
        toggle.press()
        await settle(fleet_app(pilot))
        await pilot.pause()
        page = view.query_one("#accounts-body").region
        seen = page.contains_region(view.query_one("#accounts-notice").region)
        assert connected or seen, "a warning is in view, however small the window"
        return notice(view)

    said = drive(go, overview=_with(status))
    assert core.auto_selectable(account), said
    assert said.startswith(f"✓ slot {account.slot} enabled"), said
    way = "Disable this one and add a Kimi Code account on the Accounts page instead"
    assert (f"rlx's hooks are not in {own}" in said, way in said) == (not connected,) * 2, said
    assert "agents connect" not in said and "--config-dir" not in said, said
    assert sorted(path.name for path in own.rglob("*")) == before


def test_kimi_code_native_opens_its_device_sign_in_in_a_new_kimi_code_slot(
    fake_home: Path,
    windows: list[dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """*Kimi Code* makes a Kimi Code slot, its region marker the global one
    unless told (``prepare_slot``), and opens ``kimi login`` (its device code) in the sign-in
    pane, which says whose sign-in runs there and never its command (R13). When a login lands,
    the page asks ``/me`` who it is (the real ``refresh_profile``, on a fake Kimi API) before it
    wires the slot, so the landing names the person ``/me`` gave, not
    :data:`kimi.PENDING_IDENTITY`: wired first, it read ``Kimi Code account`` (S1 of #861)."""
    steps: list[str] = []  # `/me` and the wiring, in the order the landing took them
    api = _Kimi(me={"kimi-test-access-new": ME})

    def kimi_api(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        if url.endswith("/me"):
            steps.append("me")
        return api(url, headers, timeout)

    def complete(account: ClaudeAccount) -> ClaudeAccountStatus:
        steps.append(f"wire {account.slot} {account.agent}")
        return accounts_service.describe(account).model_copy(
            update={"hooks_installed": True, "detail": ""}
        )

    monkeypatch.setattr(accounts_service, "http_get", kimi_api)
    monkeypatch.setattr(accounts_service, "complete_sign_in", complete)
    monkeypatch.setattr(accounts_service, "install", lambda agent=core.AGENT: WITH_KIMI_CODE[agent])
    overview = accounts_service.overview().model_copy(
        update={"claude": WITH_KIMI_CODE[core.AGENT], "installs": WITH_KIMI_CODE}
    )

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)
        await add_account_of(pilot, KIMI_CODE)
        login = view.login
        assert login is not None and login.fresh
        header = shown(view.query_one("#login-header", Static))
        region = kimi.region(login.account.config_dir)
        _sign_in(login.account.config_dir, "new")  # …then `kimi login` writes its login
        view._poll_login()
        await pilot.pause()
        await settle(app)
        return {
            "account": login.account,
            "header": header,
            "region": region,
            "box": view.query_one("#login-box", Vertical).display,
            "notice": notice(view),
            "screen": type(app.screen).__name__,
        }

    monkeypatch.setattr(TmuxServer, "pane_facts", lambda self, pane: _Alive())
    seen = drive(go, overview=overview)
    account = seen["account"]
    assert account.agent == KIMI_CODE and account.managed and seen["region"] == "global"
    assert account.config_dir.parent == core.accounts_root(KIMI_CODE)
    [window] = windows
    assert window["socket"] == PRIVATE_SOCKET and window["session"] == "asq-accounts"
    assert window["command"][-4:] == ["accounts", "run", str(account.slot), *kimi.SIGN_IN_ARGS]
    assert "CLAUDE_CONFIG_DIR" not in window["env"]  # a Kimi Code window carries its own home
    assert "Kimi Code's sign-in runs in this pane" in seen["header"]
    assert "Claude Code's login" not in seen["header"] and "kimi login" not in seen["header"]
    assert seen["screen"] != "KimiKeyScreen"  # that box is for a Claude Code slot's key
    assert steps == ["me", f"wire {account.slot} {KIMI_CODE}"]
    assert not seen["box"]
    assert seen["notice"].startswith(f"✓ account {account.slot}: {ME['email']}"), seen["notice"]
    assert kimi.PENDING_IDENTITY not in seen["notice"]


def test_kimi_code_and_an_account_on_a_kimi_key_are_told_apart_by_name() -> None:
    """The agent by its adapter's label, a Claude Code slot on a Kimi key by its provider row's:
    neither name holds the other, and the menu has the agent alone."""
    kinds = {entry.kind: entry for entry in accounts_view.account_kinds(_with())}
    assert (kinds[KIMI_CODE].name, kinds[KIMI_CODE].shown) == ("Kimi Code", "Kimi Code")
    assert list(kinds)[-2:] == [KIMI_CODE, ERGO]
    key = claude_provider.KIMI_ROW
    assert (key.label, key.shown) == ("Claude Code on Kimi", "Claude Code on Kimi (beta)")
    assert "Kimi Code" not in key.shown and "Kimi Code" not in key.service
    assert (key.short, key.service) == ("Kimi", "Kimi")
    plan = claude_kimi.plan_label(ClaudeAccount(slot=8, config_dir=Path("/nonexistent/8")))
    assert plan == "Kimi", "its plan, its tier not read"
