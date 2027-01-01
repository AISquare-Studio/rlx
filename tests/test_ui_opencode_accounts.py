"""opencode's accounts on the Accounts page and in ``rlx accounts``: how one signs in, what it
costs, and the person's own opencode, which no agent is started on.

The shell and the tmux recorder are ``test_ui_accounts.py``'s, the accounts real folders with
made-up sign-ins (:mod:`tests.opencode_account`); no request leaves the machine.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, OptionList, Static
from typer.testing import CliRunner

from aisquare.cli import accounts as accounts_cli
from aisquare.cli.app import app
from aisquare.cli.ui.account_menus import AddAccountMenu
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.attach import NewAccountRequested, ReturnTo
from aisquare.cli.ui.sidebar import AgentHeadroom, status_line_text
from aisquare.cli.ui.views.accounts import (
    AccountsView,
    OwnHome,
    SignInLanded,
    account_cells,
    enable_step,
)
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts as core
from aisquare.core import experimental
from aisquare.core.agent_adapters import opencode_home
from aisquare.models import (
    ClaudeAccount,
    ClaudeInstall,
    ClaudeUsage,
    HeadroomSummary,
    UsageSpend,
)
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import iam
from tests import fakebin, rendered
from tests.opencode_account import EMAIL, account, key, sign_in
from tests.test_ui_accounts import (  # noqa: F401 — `no_real_tmux` is an autouse fixture
    add_account_of,
    drive,
    fleet_app,
    no_real_tmux,
    notice,
    open_accounts,
    press,
    row,
    settle,
    shown,
)
from tests.test_ui_codex_accounts import _Alive, windows  # noqa: F401 — a fixture, by name
from tests.ui_workers import settle_until

AGENT = opencode_home.AGENT
WAYS = [
    ("account", "OpenCode account"),
    ("opencode-go", "OpenCode Go key"),
    ("anthropic", "Anthropic key"),
    ("openai", "OpenAI key"),
    ("google", "Google Gemini key"),
    ("openrouter", "OpenRouter key"),
]
INSTALLED = {
    core.AGENT: ClaudeInstall(installed=True, binary="/opt/bin/claude", version="2.1.358"),
    AGENT: ClaudeInstall(installed=True, binary="/opt/bin/opencode", version="2.7.0"),
}

RUNS_HERE = pytest.mark.skipif("sys.platform == 'win32'", reason="its agents run in WSL2 there")
"""On Windows outside WSL2 rlx signs no opencode in: the page says so, and opens nothing."""


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(experimental.OPENCODE.env, "1")

    def no_request(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        raise OSError("no request leaves this machine")

    monkeypatch.setattr(accounts_service, "http_get", no_request)
    monkeypatch.setattr(iam, "current_session", lambda api_url=None: None)


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, windows: list[dict[str, Any]]) -> list[dict[str, Any]]:  # noqa: F811
    """opencode installed; every sign-in window the page opens."""
    monkeypatch.setattr(accounts_service, "install", lambda agent=core.AGENT: INSTALLED[agent])
    monkeypatch.setattr(core, "offered_agents", lambda: (core.AGENT, AGENT))
    monkeypatch.setattr("aisquare.core.tmux.TmuxServer.pane_facts", lambda *_: _Alive())
    return windows


def _slots() -> list[ClaudeAccount]:
    return core.managed_accounts(AGENT)


def _use_opencode() -> Path:
    """The person has run opencode themselves: its database is in their home, which this names."""
    home = core._home()
    data = home / ".local" / "share" / "opencode"
    data.mkdir(parents=True)
    (data / "opencode.db").touch()
    return home


def _files_of(home: Path) -> list[Path]:
    """The person's own files: rlx's home may lie in theirs."""
    ours = core.accounts_root(AGENT).parents[1]
    return sorted(path for path in home.rglob("*") if ours not in (path, *path.parents))


async def _ways(pilot: Pilot[None]) -> OptionList:
    """The menu that asks how the new account signs in."""
    return fleet_app(pilot).screen.query_one("#account-sign-in-options", OptionList)


@RUNS_HERE
def test_adding_opencode_asks_how_it_signs_in_and_opens_that_sign_in(
    machine: list[dict[str, Any]],
) -> None:
    async def go(pilot: Pilot[None]) -> tuple[list[tuple[str | None, str]], str, str, str]:
        view = await open_accounts(pilot)
        await add_account_of(pilot, AGENT)
        menu = await _ways(pilot)
        ways = [(option.id, str(option.prompt)) for option in menu.options]
        assert not _slots(), "nothing is made before the choice"
        menu.highlighted = 2
        await pilot.press("enter")
        await settle(fleet_app(pilot))
        header = shown(view.query_one("#login-header", Static))
        (slot,) = _slots()
        sign_in(slot.config_dir, "anthropic", key())
        view._poll_login()
        await settle(fleet_app(pilot))
        return ways, header, notice(view), str(view.query_one("#claude-add", Button).label)

    ways, header, said, button = drive(go, overview=accounts_service.overview())
    assert ways == WAYS
    (opened,) = machine
    assert opened["command"][-5:] == ["auth", "login", "anthropic", "--method", "key"]
    assert "opencode's sign-in runs in this pane: paste the key" in header
    (slot,) = _slots()
    assert said == f"✓ account {slot.slot}: Anthropic key", "no word of hooks: it takes none"
    assert button == "+ Add opencode account"


async def _signed_in(pilot: Pilot[None], view: AccountsView) -> ClaudeAccount:
    """A new opencode account, its sign-in landed."""
    await add_account_of(pilot, AGENT)
    await _ways(pilot)
    await pilot.press("enter")
    await settle(fleet_app(pilot))
    (slot,) = _slots()
    sign_in(slot.config_dir, "opencode", account())
    view._poll_login()
    await settle(fleet_app(pilot))
    return slot


def _step(ref: int | str) -> str:
    return f"Next: enable slot {ref},\nor rlx never picks it by itself"


@RUNS_HERE
@pytest.mark.parametrize("by", ["the step", "the row"])
@pytest.mark.parametrize("back", [None, "welcome"])
def test_a_new_account_is_to_be_enabled_before_anything_else(
    machine: list[dict[str, Any]], back: str | None, by: str
) -> None:
    """Else *Start manager*, or Welcome by itself, passes it by: a person who has only opencode
    was sent there and told to install Claude Code."""

    async def go(pilot: Pilot[None]) -> tuple[Any, ...]:
        fleet = fleet_app(pilot)
        fleet._accounts = accounts_service.overview
        view = await open_accounts(pilot)
        fleet.after_sign_in = ReturnTo("welcome") if back else None
        slot = await _signed_in(pilot, view)
        first, on = view.next_step_shown(), fleet.content.current
        enable, welcome = (
            view.query_one(f"#accounts-next-{name}", Button) for name in ("enable", "welcome")
        )
        assert enable.display and not welcome.display
        assert not core.auto_selectable(slot), "it is the person's to enable"
        if by == "the step":
            await press(pilot, "#accounts-next-enable")
        else:
            view.act_on_row(row(view, slot.slot), "toggle")
        await settle(fleet)
        assert core.auto_selectable(slot)
        return first, on, notice(view), view.next_step_shown(), fleet.content.current

    first, on, said, then, there = drive(go, overview=accounts_service.overview())
    assert (first, on) == (_step(_slots()[0].slot), "accounts")
    assert said.endswith("enabled — it runs on opencode, and is now in automatic selection")
    if back is None:
        assert (then, there) == ("Next: add a project (+ at the top-left)", "accounts")
    else:
        assert (then, there) == (None, "welcome"), "where the sign-in was asked for"


@RUNS_HERE
@pytest.mark.parametrize("way", ["the step", "another terminal", "removed"])
def test_the_step_and_the_way_back_stand_until_the_account_is_enabled_or_gone(
    machine: list[dict[str, Any]], way: str
) -> None:
    """What the page says of another account meanwhile took the step away and kept the way back:
    Enable led nowhere, and the next account added there led to Welcome."""

    async def go(pilot: Pilot[None]) -> tuple[Any, ...]:
        fleet = fleet_app(pilot)
        fleet._accounts = accounts_service.overview
        view = await open_accounts(pilot)
        fleet.after_sign_in = ReturnTo("welcome")
        slot = await _signed_in(pilot, view)
        view.arrange_accounts(lambda: None, done="✓ slot 9 moved")
        await settle(fleet)
        said, step = notice(view), view.next_step_shown()
        assert fleet.after_sign_in == ReturnTo("welcome")
        if way == "the step":
            await press(pilot, "#accounts-next-enable")
        elif way == "another terminal":
            accounts_service.set_disabled(str(slot.slot), False)
            fleet.refresh_accounts()
        else:
            view.remove_claude_account(slot.slot)
        await settle(fleet)
        there = fleet.content.current
        return said, step, slot.slot, view.next_step_shown(), there, fleet.after_sign_in

    said, step, slot, then, there, back = drive(go, overview=accounts_service.overview())
    assert (said, step) == ("✓ slot 9 moved", _step(slot))
    assert (then, back) == (None, None)
    assert there == ("accounts" if way == "removed" else "welcome")


@RUNS_HERE
@pytest.mark.parametrize("another", ["landed", "cancelled"])
def test_another_accounts_sign_in_takes_neither_the_step_nor_its_way_back(
    machine: list[dict[str, Any]], another: str
) -> None:
    async def go(pilot: Pilot[None]) -> tuple[Any, ...]:
        fleet = fleet_app(pilot)
        fleet._accounts = accounts_service.overview
        view = await open_accounts(pilot)
        fleet.after_sign_in = ReturnTo("welcome") if another == "cancelled" else None
        slot = await _signed_in(pilot, view)
        if another == "landed":  # one that needs no enabling
            view.post_message(SignInLanded(9))
        else:
            await add_account_of(pilot, AGENT)
            await pilot.press("enter")
            await settle(fleet)
            assert view.login is not None
            view._cancel_login()
        await settle(fleet)
        step = view.next_step_shown()
        await press(pilot, "#accounts-next-enable")
        await settle(fleet)
        assert core.auto_selectable(slot)
        return step, slot.slot, view.next_step_shown(), fleet.content.current

    step, slot, then, there = drive(go, overview=accounts_service.overview())
    assert step == _step(slot)
    if another == "landed":
        assert (then, there) == ("Next: add a project (+ at the top-left)", "accounts")
    else:
        assert (then, there) == (None, "welcome")


@RUNS_HERE
@pytest.mark.parametrize("size", [(80, 24), (120, 40)], ids=lambda s: f"{s[0]}x{s[1]}")
def test_the_button_that_enables_it_is_on_the_screen_and_has_not_the_keyboard(
    machine: list[dict[str, Any]], size: tuple[int, int]
) -> None:
    """Whole, in a small window too, with the new account's row there, and whatever line comes
    above it later, unless the person scrolled. An Enter more than the sign-in took presses
    nothing."""

    async def run() -> None:
        fleet = FleetApp(
            refresh_seconds=3600, doctor=lambda: [], accounts=accounts_service.overview
        )
        async with fleet.run_test(size=size) as pilot:
            await settle(fleet)
            view = await open_accounts(pilot)
            slot = await _signed_in(pilot, view)
            fleet.refresh_accounts()
            await settle(fleet)
            assert row(view, slot.slot).is_mounted
            enable, words = (
                view.query_one("#accounts-next-enable"),
                view.query_one("#accounts-next"),
            )
            body = view.query_one("#accounts-body")
            page = body.content_region

            def in_view() -> bool:
                return all(page.contains_region(each.region) for each in (enable, words))

            assert in_view(), (page, enable.region, words.region)
            for ref in (f"{AGENT}:12", str(slot.slot)):  # a number that another agent's has too
                view.show_next_step(enable_step(SignInLanded(slot.slot, ref, held=slot)))
                await settle(fleet)
                assert view.next_step_shown() == _step(ref) and in_view(), (page, enable.region)
            tall = body.virtual_size.height
            view.arrange_accounts(lambda: None, done="✓ slot 9 moved\n" * 20)
            await settle(fleet)
            assert body.virtual_size.height > max(tall, page.height) and in_view()
            body.scroll_home(animate=False)
            view.arrange_accounts(lambda: None, done="✓ slot 9 moved\n" * 21)
            await settle(fleet)
            assert body.scroll_y == 0, "where the person went"
            body.scroll_end(animate=False)
            await settle(fleet)
            await pilot.press("enter")
            await settle(fleet)
            assert not core.auto_selectable(slot)
            await pilot.click(enable)
            await settle(fleet)
            assert core.auto_selectable(slot)

    asyncio.run(run())


@RUNS_HERE
def test_one_that_the_spawn_dialog_names_needs_no_enabling(
    monkeypatch: pytest.MonkeyPatch, machine: list[dict[str, Any]]
) -> None:
    async def go(pilot: Pilot[None]) -> tuple[list[str], str | None]:
        fleet, reopened = fleet_app(pilot), list[str]()
        monkeypatch.setattr(fleet, "_reopen_spawn", lambda back, slot: reopened.append(slot))
        view = await open_accounts(pilot)
        fleet.after_sign_in = ReturnTo("spawn", "prj_alpha")
        await _signed_in(pilot, view)
        return reopened, view.next_step_shown()

    reopened, step = drive(go, overview=accounts_service.overview())
    assert (reopened, step) == ([str(_slots()[0].slot)], None)


def test_one_installed_while_the_page_is_open_is_said_to_be(
    monkeypatch: pytest.MonkeyPatch, machine: list[dict[str, Any]]
) -> None:
    """In the open menu, which adds it then, and in what the page said of it."""
    monkeypatch.setattr(agent_core, "_outside_wsl", lambda: False)
    there = accounts_service.overview()
    missing = there.model_copy(
        update={"installs": {**there.installs, AGENT: ClaudeInstall(installed=False)}}
    )

    async def go(pilot: Pilot[None]) -> tuple[list[str], list[str], str | None, bool]:
        fleet = fleet_app(pilot)
        view = await open_accounts(pilot)
        await add_account_of(pilot, AGENT)
        said = [notice(view)]
        fleet.refresh_accounts()  # a frame that has it missing still
        await settle(fleet)
        said.append(notice(view))
        fleet._accounts = lambda: there
        fleet.refresh_accounts()
        await settle(fleet)
        said.append(notice(view))
        fleet._accounts = lambda: missing
        fleet.refresh_accounts()
        await settle(fleet)
        await press(pilot, "#accounts-add-kinds")
        # Open, not only there: its opening puts the cursor on the default entry.
        await settle_until(
            fleet, lambda: isinstance(fleet.screen, AddAccountMenu) and fleet.screen.is_mounted
        )
        menu = fleet.screen.query_one("#accounts-add-options", OptionList)
        kinds = [option.id for option in menu.options]
        menu.highlighted = kinds.index(AGENT)
        texts = [str(menu.get_option(AGENT).prompt)]
        fleet._accounts = lambda: there
        fleet.refresh_accounts()
        await settle(fleet)
        texts.append(str(menu.get_option(AGENT).prompt))
        cursor = menu.highlighted_option
        await pilot.press("enter")
        await settle(fleet)
        asks = bool(fleet.screen.query("#account-sign-in-options"))
        return said, texts, cursor.id if cursor is not None else None, asks

    said, listed, cursor, asks = drive(go, overview=missing)
    assert said[0].startswith("opencode is not installed — install it from") and said[1] == said[0]
    assert said[2] == "opencode is installed now: add the account"
    assert "not installed" in listed[0] and "2.7.0 · /opt/bin/opencode" in listed[1]
    assert (cursor, asks) == (AGENT, True)


@pytest.mark.parametrize("why", [None, "opencode 1.17.20 is too old: rlx drives 2.7.0"])
def test_adding_one_that_rlx_does_not_start_says_why(
    monkeypatch: pytest.MonkeyPatch, machine: list[dict[str, Any]], why: str | None
) -> None:
    """It is there, so it is not said to be missing; one that is missing is. Where it can run:
    on Windows outside WSL2 the page says that first, whatever is installed."""
    monkeypatch.setattr(agent_core, "_outside_wsl", lambda: False)
    overview = accounts_service.overview()
    found = overview.installs[AGENT].model_copy(update={"installed": bool(why), "too_old": why})

    async def go(pilot: Pilot[None]) -> str:
        view = await open_accounts(pilot)
        await add_account_of(pilot, AGENT)
        return notice(view)

    installs = {**overview.installs, AGENT: found}
    said = drive(go, overview=overview.model_copy(update={"installs": installs}))
    assert said == why if why else said.startswith("opencode is not installed — install it from")
    assert not machine and not _slots()


async def _listed(pilot: Pilot[None]) -> dict[str | None, str]:
    """What *Add account*'s ▾ lists, each by what it says."""
    app = fleet_app(pilot)
    await press(pilot, "#accounts-add-kinds")
    await settle_until(app, lambda: bool(app.screen.query("#accounts-add-options")))
    options = app.screen.query_one("#accounts-add-options", OptionList).options
    said = {option.id: " ".join(str(option.prompt).split()) for option in options}
    await pilot.press("escape")
    await settle(app)
    return said


@pytest.mark.parametrize("elsewhere", [False, True], ids=["here", "windows-outside-wsl2"])
def test_turned_on_and_not_installed_it_is_listed_with_where_to_get_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    elsewhere: bool,
) -> None:
    monkeypatch.setattr(agent_core, "_outside_wsl", lambda: elsewhere)
    monkeypatch.setenv(experimental.KIMI.env, "1")
    with monkeypatch.context() as bare:
        bare.setenv("PATH", str(tmp_path))
        overview = accounts_service.overview()
        assert AGENT not in core.offered_agents(), "for a hand-over and the rest it is not here"
        terminal = CliRunner().invoke(app, ["accounts", "list"]).output
    assert overview.installs[AGENT] == ClaudeInstall(installed=False)
    assert "kimi" not in overview.installs, "a switch with no box in Settings lists nothing"
    assert "--agent codex | opencode (experimental)" in " ".join(terminal.split())

    async def go(pilot: Pilot[None]) -> tuple[dict[str | None, str], str]:
        view = await open_accounts(pilot)
        listed = await _listed(pilot)
        await add_account_of(pilot, AGENT)
        assert view.login is None and not view.app.screen.query("#account-sign-in-options")
        return listed, notice(view)

    listed, said = drive(go, overview=overview)
    assert listed[AGENT].startswith("◩ opencode (experimental)")
    if elsewhere:
        assert "runs inside WSL2" in listed[AGENT] and "runs inside WSL2" in said
        assert "install it from" not in listed[AGENT] + said
    else:
        assert listed[AGENT].endswith("not installed · install it from https://opencode.ai")
        assert said.startswith("opencode is not installed — install it from https://opencode.ai")
    assert not _slots()


@pytest.mark.parametrize("installed", [False, True])
def test_turned_off_nothing_of_it_is_listed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, installed: bool
) -> None:
    monkeypatch.setenv(experimental.OPENCODE.env, "0")
    if installed:
        fakebin.executable_fake(tmp_path, AGENT, posix=":", windows="rem")
    with monkeypatch.context() as bare:
        bare.setenv("PATH", str(tmp_path))
        overview = accounts_service.overview()
        terminal = CliRunner().invoke(app, ["accounts", "list"]).output
    assert "opencode" not in f"{overview.model_dump_json()}{terminal}"

    async def go(pilot: Pilot[None]) -> dict[str | None, str]:
        await open_accounts(pilot)
        return await _listed(pilot)

    listed = drive(go, overview=overview)
    assert core.AGENT in listed and "opencode" not in str(listed)


@RUNS_HERE
def test_leaving_the_question_makes_nothing(machine: list[dict[str, Any]]) -> None:
    async def go(pilot: Pilot[None]) -> None:
        await open_accounts(pilot)
        await add_account_of(pilot, AGENT)
        await _ways(pilot)
        await pilot.press("escape")
        await settle(fleet_app(pilot))

    drive(go, overview=accounts_service.overview())
    assert not machine and not _slots()


@pytest.mark.parametrize("choice", ["enter", "escape"])
def test_a_new_account_asked_for_elsewhere_asks_how_too(
    machine: list[dict[str, Any]], choice: str
) -> None:
    """Welcome's *Sign in* and the Spawn dialog's *+ New account* end on the same question, and
    leaving it is no sign-in: a later one does not go back to Welcome."""

    async def go(pilot: Pilot[None]) -> tuple[ReturnTo | None, int]:
        fleet = fleet_app(pilot)
        fleet.post_message(NewAccountRequested(ReturnTo("welcome"), agent=AGENT))
        await settle(fleet)
        assert [option.id for option in (await _ways(pilot)).options] == [n for n, _ in WAYS]
        await pilot.press(choice)
        await settle(fleet)
        return fleet.after_sign_in, len(_slots())

    back, made = drive(go, overview=accounts_service.overview())
    assert (len(machine), made) == ((1, 1) if choice == "enter" else (0, 0))
    assert (back is None) is (choice == "escape")


@RUNS_HERE
def test_a_second_add_while_one_signs_in_says_so_and_asks_nothing(
    machine: list[dict[str, Any]],
) -> None:
    async def go(pilot: Pilot[None]) -> str:
        view = await open_accounts(pilot)
        await add_account_of(pilot, AGENT)
        await pilot.press("enter")
        await settle(fleet_app(pilot))
        view.query_one("#claude-add", Button).press()
        await settle(fleet_app(pilot))
        assert not fleet_app(pilot).screen.query("#account-sign-in-options")
        return notice(view)

    assert drive(go, overview=accounts_service.overview()).endswith("is already open below")
    assert len(machine) == 1


@RUNS_HERE
@pytest.mark.parametrize("size", [(80, 24), (120, 40), (190, 50)], ids=lambda s: f"{s[0]}x{s[1]}")
def test_the_persons_own_opencode_is_shown_and_left_alone(
    machine: list[dict[str, Any]], size: tuple[int, int]
) -> None:
    home = _use_opencode()
    before = _files_of(home)
    slot = core.create_account(AGENT)
    sign_in(slot.config_dir, "opencode", account())

    async def go(pilot: Pilot[None]) -> tuple[str, list[str | None]]:
        await pilot.resize_terminal(*size)
        view = await open_accounts(pilot)
        line = view.query_one(OwnHome)
        said = shown(line.query_one(".own-home-name", Static))
        assert row(view, slot.slot).marked is line.has_class("-marked")
        assert view.query_one("#own-homes").region.height == 4, "two lines, a blank row around"
        await press(pilot, ".own-home-add")
        await settle(fleet_app(pilot))
        assert line.query_one(Button).region.right <= size[0]
        return said, [option.id for option in (await _ways(pilot)).options]

    said, ways = drive(go, overview=accounts_service.overview())
    assert said == "your own opencode\nnot used for agents"
    assert ways == [name for name, _ in WAYS]
    assert _files_of(home) == before
    assert not machine


@pytest.mark.parametrize("why", ["asked its version alone", "off"])
def test_a_person_who_uses_no_opencode_has_no_line_of_it(
    machine: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    why: str,
) -> None:
    core.default_account(agent=AGENT).config_dir.mkdir(parents=True)
    if why == "off":
        _use_opencode()
        monkeypatch.setenv(experimental.OPENCODE.env, "0")
        monkeypatch.setattr(core, "offered_agents", lambda: (core.AGENT,))

    async def go(pilot: Pilot[None]) -> tuple[int, int]:
        view = await open_accounts(pilot)
        return len(view.query(OwnHome)), view.query_one("#own-homes").region.height

    assert drive(go, overview=accounts_service.overview()) == (0, 0), "and no room is kept for it"
    assert "own" not in accounts_service.overview().model_dump()


def test_an_account_paid_by_use_shows_what_it_cost_and_that_it_has_no_limit() -> None:
    slot = core.create_account(AGENT)
    sign_in(slot.config_dir, "anthropic", key())
    status = accounts_service.describe(slot)
    spend = UsageSpend(today_usd=0.42, month_usd=3.1, basis="opencode's own count", counted=True)
    cells = account_cells(status, ClaudeUsage(available=True, spend=spend))
    assert cells["session"].plain == "$0.42 today\nno limit to show"
    assert cells["month"].plain == "$3.10\nthis month"
    assert cells["name"].plain.startswith("Anthropic key")


def test_enable_says_what_it_did(machine: list[dict[str, Any]]) -> None:
    slot = core.create_account(AGENT)
    sign_in(slot.config_dir, "opencode-go", key())

    async def go(pilot: Pilot[None]) -> str:
        view: AccountsView = await open_accounts(pilot)
        assert row(view, slot.slot).toggle_label == "Enable"
        view.act_on_row(row(view, slot.slot), "toggle")
        await settle(fleet_app(pilot))
        return notice(view)

    said = drive(go, overview=accounts_service.overview())
    assert said.endswith("enabled — it runs on opencode, and is now in automatic selection")
    assert core.auto_selectable(core.find_account(slot.slot) or slot)


# --- the command ---------------------------------------------------------------------------------


@pytest.fixture
def stub_opencode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An ``opencode`` that signs its account in as asked, and keeps what it was asked."""
    helper = tmp_path / "stub.py"
    helper.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(Path(__file__).parents[1])!r})\n"
        "from tests.opencode_account import account, key, sign_in\n"
        "if sys.argv[1:] == ['--version']:\n"
        "    print('opencode v2.7.0'); raise SystemExit\n"
        "home = Path(os.environ['OPENCODE_CONFIG_DIR'])\n"
        "(home / 'asked').write_text(' '.join(sys.argv[1:]), encoding='utf-8')\n"
        "whose = sys.argv[3]\n"
        "sign_in(home, whose, account() if 'device' in sys.argv else key())\n",
        encoding="utf-8",
    )
    script = fakebin.executable_fake(
        tmp_path / "opencode-bin",
        AGENT,
        posix=f'"{sys.executable}" "{helper}" "$@"',
        windows=f'"{sys.executable}" "{helper}" %*',
    )
    fakebin.prepend_to_path(script.parent, monkeypatch)
    monkeypatch.setattr(accounts_cli, "not_interactive_reason", lambda: None)
    return script


@RUNS_HERE
@pytest.mark.parametrize(
    ("given", "asked", "who"),
    [
        ([], "auth login opencode --method device", EMAIL),
        (["--provider", "anthropic"], "auth login anthropic --method key", "Anthropic key"),
        (["--provider", "mistral"], "auth login mistral --method key", "mistral key"),
    ],
)
def test_accounts_add_signs_in_with_the_account_or_a_providers_key(
    stub_opencode: Path, given: list[str], asked: str, who: str
) -> None:
    result = CliRunner().invoke(app, ["accounts", "add", "--agent", AGENT, *given])
    assert result.exit_code == 0, result.output
    (slot,) = _slots()
    assert (slot.config_dir / "asked").read_text(encoding="utf-8") == asked
    said = " ".join(result.stderr.split())
    assert f"`opencode {asked}` runs now in it" in said
    assert f"Added opencode account {slot.slot}: {who}" in said
    assert "hooks" not in said
    held = (
        f"opencode (experimental) slot {slot.slot} is out of automatic selection until you opt in"
    )
    assert f"{held}: rlx accounts enable {slot.slot}." in said


def test_the_sidebar_writes_opencode_as_it_writes_itself() -> None:
    room = HeadroomSummary(level="good", percent_left=70.0, usable=1)
    more = [AgentHeadroom(AGENT, room), AgentHeadroom("codex", room)]
    text = status_line_text(room, name="claude", more=more, one_line=False).plain
    named = [line.split(" ", 1)[1].split(":")[0] for line in text.splitlines()]
    assert named == ["Claude", "opencode", "Codex"]


def test_the_help_has_opencode_and_its_provider_only_while_it_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def said() -> str:
        shown = CliRunner().invoke(app, ["accounts", "add", "--help"]).output
        return rendered.plain(shown.replace("│", " "))

    assert "--provider" in said()
    assert "claude-code (the default) or codex or opencode" in said()
    monkeypatch.setenv(experimental.OPENCODE.env, "0")
    assert "--provider" not in said() and "opencode" not in said()


@RUNS_HERE
def test_an_account_opened_by_hand_may_use_what_it_is_signed_in_to(
    stub_opencode: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    slot = core.create_account(AGENT)
    sign_in(slot.config_dir, "openai", key())
    monkeypatch.chdir(tmp_path)
    (tmp_path / "opencode.json").write_text('{"mcp": {"servers": {"db": {}}}}', encoding="utf-8")
    opened: list[str] = []
    given: dict[str, str] = {}

    def opens(binary: str, argv: list[str], env: dict[str, str]) -> None:
        opened.extend(argv[1:])
        given.update(env)

    monkeypatch.setattr(accounts_cli, "_exec", opens)
    result = CliRunner().invoke(app, ["accounts", "run", str(slot.slot), "models"])
    assert (result.exit_code, opened) == (0, ["models"]), result.output
    assert given["OPENCODE_CONFIG_PROJECT_DISABLE"] == "1", "nobody trusted this project"
    assert "MCP server db" in result.output and "accounts trust" in result.output
    held = json.loads((slot.config_dir / "opencode.json").read_text(encoding="utf-8"))
    assert {"action": "integration.use", "resource": "openai", "effect": "allow"} in held[
        "policies"
    ]


def test_a_launch_never_runs_on_the_persons_own_opencode(
    stub_opencode: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    own = core.default_account(agent=AGENT).config_dir
    sign_in(own, "opencode", account())
    held = {path: path.read_bytes() for path in own.rglob("*") if path.is_file()}
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["launch", "coder", "--agent", AGENT])
    assert result.exit_code != 0
    why = agent_core.only_in_wsl(AGENT) or "there is no opencode account yet"
    assert why in " ".join(result.output.split())
    assert {path: path.read_bytes() for path in own.rglob("*") if path.is_file()} == held


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (["--agent", AGENT, "--provider", "../x"], "no provider is called '../x'"),
        (["--provider", "anthropic"], "--provider goes with --agent opencode only"),
    ],
)
def test_a_provider_nobody_could_sign_in_to_makes_no_account(args: list[str], why: str) -> None:
    result = CliRunner().invoke(app, ["accounts", "add", *args])
    assert result.exit_code != 0
    assert why in " ".join(result.output.split())
    assert not core.all_managed_accounts()


def test_the_list_says_what_an_account_cost_and_estimates_nothing() -> None:
    spend = UsageSpend(today_usd=0.42, month_usd=3.1, basis="opencode's own count", counted=True)
    reading = ClaudeUsage(available=True, spend=spend, fetched_at=datetime.now(UTC))
    assert "estimate" not in str(accounts_cli._usage_cells(reading))
