"""The Accounts page's add button names the kind of account it adds, and keeps the last one chosen.

It read *+ Add account* and always added a Claude Code account, which nothing on it said, and
every Codex or Kimi account went through its ▾. Now it reads *+ Add Claude Code account*; a kind
chosen from the ▾ starts its add at once, as before, and is the button's own from then on, in the
next start of the app too (``ui_state``'s ``accounts.add_kind``).

Each test drives the real ``FleetApp`` (``tests.test_ui_accounts``'s harness) on the suite's
scratch home, with the sign-in's slot and window scripted: no tmux, no agent.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from rich.text import Text
from textual.pilot import Pilot
from textual.widgets import Button, OptionList

from aisquare.cli.ui.account_menus import ERGO, KIMI_KEY, NATIVE_KIMI
from aisquare.cli.ui.kimi_dialog import KimiAddScreen
from aisquare.cli.ui.views import accounts as accounts_view
from aisquare.cli.ui.views.accounts import AccountsTable, AccountsView, account_kinds
from aisquare.core import claude_accounts as core
from aisquare.core import experimental, kimi_accounts
from aisquare.core.store import store_session
from aisquare.core.tmux import WindowInfo
from aisquare.models import AccountsOverview, ClaudeAccount, ClaudeInstall
from aisquare.services import agents as agents_service
from aisquare.services import claude_accounts as accounts_service
from tests.test_ui_accounts import (  # noqa: F401 - the two fixtures guard every test here
    _status,
    add_account_of,
    drive,
    fleet_app,
    no_network,
    no_real_tmux,
    notice,
    open_accounts,
    press,
    settle,
)
from tests.ui_workers import settle_until

CLAUDE = core.AGENT
CODEX = "codex"
KEY = "accounts.add_kind"
RC_KIMI_KEY = "kimi"
"""The word rc/0.10.5 kept a Kimi-key choice as, still the one kept (NIT-1 of the test of #993)."""
LABELS = {
    CLAUDE: "+ Add Claude Code account",
    CODEX: "+ Add Codex account",
    KIMI_KEY: "+ Add Kimi Code account",
}
ROOT = Path(__file__).resolve().parent.parent


def _machine(*installed: str) -> AccountsOverview:
    """The page's frame on a machine with ``installed``'s agents, one Claude Code account listed."""
    installs = {
        agent: ClaudeInstall(installed=True, binary=f"/opt/bin/{agent}", version="1.2.3")
        if agent in installed
        else ClaudeInstall(installed=False)
        for agent in (CLAUDE, CODEX)
    }
    return AccountsOverview(
        claude=installs[CLAUDE], accounts=[_status(1, "me@example.com")], installs=installs
    )


EVERYTHING = _machine(CLAUDE, CODEX)


@pytest.fixture(autouse=True)
def started(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """Every sign-in the page starts, by the agent it is for, with no tmux and no agent: its
    slot and its window are scripted, and its poll is never due."""
    agents: list[str] = []

    def begin(slot: int | str | None, *, agent: str = CLAUDE, **_: Any) -> ClaudeAccount:
        assert slot is None, "an add is a fresh slot's"
        agents.append(agent)
        return ClaudeAccount(
            slot=1 + len(agents), agent=agent, config_dir=tmp_path / "slot", managed=True
        )

    def window(account: ClaudeAccount, *_: Any, **__: Any) -> WindowInfo:
        return WindowInfo(
            session=accounts_service.SIGN_IN_SESSION,
            window_id="@7",
            name="an-add",
            pane_id="%7",
            dead=False,
            dead_status=None,
            current_command="python",
            activity=False,
        )

    monkeypatch.setattr(accounts_view, "LOGIN_POLL_SECONDS", 3600.0)
    monkeypatch.setattr(accounts_service, "begin_sign_in", begin)
    monkeypatch.setattr(accounts_service, "open_sign_in_window", window)
    monkeypatch.setattr(accounts_service, "sign_in_landed", lambda account, since=None: None)
    monkeypatch.setattr(accounts_service, "abandon_sign_in", lambda account: True)
    return agents


def stored() -> str | None:
    with store_session() as store:
        return store.ui_state(KEY)


def remember(kind: str | None) -> None:
    with store_session() as store:
        store.set_ui_state(KEY, kind)


def button(view: AccountsView) -> tuple[str, str]:
    """The add button's words and its tooltip's."""
    add = view.query_one("#claude-add", Button)
    return str(add.label), str(add.tooltip)


async def menu(pilot: Pilot[None]) -> tuple[dict[str, str], str | None]:
    """The ▾'s entries by kind, and the one the cursor is on as it opens; closed again."""
    app = fleet_app(pilot)
    await press(pilot, "#accounts-add-kinds")
    await settle_until(app, lambda: bool(app.screen.query("#accounts-add-options")))
    options = app.screen.query_one("#accounts-add-options", OptionList)
    entries = [options.get_option_at_index(index) for index in range(options.option_count)]
    assert options.highlighted is not None
    at = entries[options.highlighted].id
    await pilot.press("escape")
    await settle(app)
    return {str(entry.id): str(entry.prompt) for entry in entries}, at


def marked(entries: dict[str, str]) -> list[str]:
    return [kind for kind, words in entries.items() if words.startswith("✓ ")]


async def leave(pilot: Pilot[None], view: AccountsView) -> None:
    """Give up what an add opened: the Kimi box, or the sign-in below."""
    if isinstance(pilot.app.screen, KimiAddScreen):
        await pilot.press("escape")
    elif view.login is not None:
        view._abandon_login("the test is done with it")
    await settle(fleet_app(pilot))


def test_a_fresh_homes_button_says_it_adds_a_claude_code_account_and_does(
    started: list[str],
) -> None:
    async def go(pilot: Pilot[None]) -> tuple[tuple[str, str], dict[str, str], str | None]:
        view = await open_accounts(pilot)
        said = button(view)
        entries, at = await menu(pilot)
        await press(pilot, "#claude-add")
        await settle(fleet_app(pilot))
        return said, entries, at

    (label, tooltip), entries, at = drive(go, overview=EVERYTHING)
    assert label == LABELS[CLAUDE]
    assert tooltip == "add a new Claude Code account · ▾ changes which kind this button adds"
    assert list(entries) == [CLAUDE, CODEX, KIMI_KEY, ERGO]
    assert marked(entries) == [CLAUDE] and at == CLAUDE
    assert started == [CLAUDE]
    assert stored() is None, "nothing was chosen: nothing is kept"


@pytest.mark.parametrize("kind", [CODEX, KIMI_KEY])
def test_a_kind_chosen_from_the_menu_starts_at_once_and_is_the_buttons_own_from_then_on(
    kind: str, started: list[str]
) -> None:
    """One choice: its add is open with no second click, the button says it, the ▾ marks it,
    and the button's next press starts the same kind's."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)

        def opened() -> str | None:
            if isinstance(app.screen, KimiAddScreen):
                return KIMI_KEY
            return view.login.account.agent if view.login is not None else None

        await add_account_of(pilot, kind)
        seen: dict[str, Any] = {"chosen": opened()}
        await leave(pilot, view)
        seen["button"] = button(view)
        seen["entries"], seen["at"] = await menu(pilot)
        await press(pilot, "#claude-add")
        await settle(app)
        seen["pressed"] = opened()
        await leave(pilot, view)
        return seen

    seen = drive(go, overview=EVERYTHING)
    assert seen["chosen"] == kind
    label, tooltip = seen["button"]
    assert label == LABELS[kind]
    name = label.removeprefix("+ Add ").removesuffix(" account")
    # The button says the kind by its name; its hover, with its beta mark as the ▾ says it.
    shown = name + (" (beta)" if kind == KIMI_KEY else "")
    assert tooltip == f"add a new {shown} account · ▾ changes which kind this button adds"
    assert marked(seen["entries"]) == [kind] and seen["at"] == kind
    assert [k for k, words in seen["entries"].items() if words.endswith("· the default")] == [kind]
    assert seen["pressed"] == kind
    assert started == ([] if kind == KIMI_KEY else [kind, kind])


def test_the_choice_is_there_in_the_next_start_of_the_app_and_claude_code_can_be_chosen_back() -> (
    None
):
    """A fresh app on the same home opens with the last one's kind on the button; choosing
    Claude Code is a choice like the others, kept as they are."""

    def choosing(kind: str | None) -> Callable[[Pilot[None]], Any]:
        async def go(pilot: Pilot[None]) -> tuple[str, list[str]]:
            view = await open_accounts(pilot)
            before = button(view)[0], marked((await menu(pilot))[0])
            if kind is not None:
                await add_account_of(pilot, kind)
                await leave(pilot, view)
            return before

        return go

    assert drive(choosing(CODEX), overview=EVERYTHING) == (LABELS[CLAUDE], [CLAUDE])
    assert stored() == CODEX
    assert drive(choosing(KIMI_KEY), overview=EVERYTHING) == (LABELS[CODEX], [CODEX])
    assert stored() == RC_KIMI_KEY
    assert drive(choosing(CLAUDE), overview=EVERYTHING) == (LABELS[KIMI_KEY], [KIMI_KEY])
    assert stored() == CLAUDE
    assert drive(choosing(None), overview=EVERYTHING) == (LABELS[CLAUDE], [CLAUDE])


@pytest.mark.parametrize(("kept", "chosen"), [(CODEX, CLAUDE), (CLAUDE, CODEX)])
def test_the_button_is_as_wide_as_the_words_of_the_kind_chosen(kept: str, chosen: str) -> None:
    """Longer words are drawn whole and shorter ones leave no slack: the button is laid out
    again for the kind it changed to, as a page opened on that kind has it."""
    remember(kept)

    async def go(pilot: Pilot[None]) -> tuple[str, int]:
        view = await open_accounts(pilot)
        await add_account_of(pilot, chosen)
        await leave(pilot, view)
        add = view.query_one("#claude-add", Button)
        await settle_until(fleet_app(pilot), lambda: str(add.label) == LABELS[chosen])
        return str(add.label), add.size.width

    label, width = drive(go, overview=EVERYTHING)
    assert (label, width) == (LABELS[chosen], len(LABELS[chosen]) + 2)


def test_a_choice_whose_agent_is_not_installed_makes_nothing_and_does_not_stick(
    started: list[str],
) -> None:
    remember(RC_KIMI_KEY)

    async def go(pilot: Pilot[None]) -> tuple[str, str, list[str]]:
        view = await open_accounts(pilot)
        await add_account_of(pilot, CODEX)
        return notice(view), button(view)[0], marked((await menu(pilot))[0])

    said, label, marks = drive(go, overview=_machine(CLAUDE))
    assert said.startswith("Codex is not installed — install it from "), said
    assert (label, marks) == (LABELS[KIMI_KEY], [KIMI_KEY]), "the one before it stands"
    assert started == [] and stored() == RC_KIMI_KEY


def test_a_choice_refused_while_a_sign_in_is_open_does_not_stick(started: list[str]) -> None:
    """One sign-in at a time: a kind chosen beside an open one starts nothing, so the button
    keeps the kind it had."""

    async def go(pilot: Pilot[None]) -> tuple[str, str]:
        view = await open_accounts(pilot)
        await press(pilot, "#claude-add")
        await settle(fleet_app(pilot))
        await add_account_of(pilot, CODEX)
        return notice(view), button(view)[0]

    said, label = drive(go, overview=EVERYTHING)
    assert "is already open below" in said
    assert label == LABELS[CLAUDE] and started == [CLAUDE] and stored() is None


@pytest.mark.parametrize(
    ("kept", "installed"),
    [(CODEX, (CLAUDE,)), (KIMI_KEY, (CODEX,)), ("an-agent-rlx-no-longer-offers", (CLAUDE, CODEX))],
    ids=["uninstalled", "kimi without claude code", "no longer offered"],
)
def test_a_kept_kind_that_cannot_be_added_now_falls_back_to_claude_code(
    kept: str, installed: tuple[str, ...], started: list[str]
) -> None:
    """Calmly: the button names Claude Code and adds it, and says nothing of the other. What
    was chosen is kept: once its agent is back, so is the button's."""
    remember(kept)

    async def go(pilot: Pilot[None]) -> tuple[str, list[str], str, str]:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)
        label, said = button(view)[0], notice(view)
        marks = marked((await menu(pilot))[0])
        await press(pilot, "#claude-add")
        await settle(app)
        await leave(pilot, view)
        view.show(EVERYTHING)
        await settle(app)
        return label, marks, said, button(view)[0]

    label, marks, said, once_back = drive(go, overview=_machine(*installed))
    assert (label, marks, said) == (LABELS[CLAUDE], [CLAUDE], "")
    assert started == ([CLAUDE] if CLAUDE in installed else [])
    assert stored() == kept
    assert once_back == LABELS.get(kept, LABELS[CLAUDE])


def test_a_store_that_cannot_be_read_or_written_costs_the_memory_alone(
    monkeypatch: pytest.MonkeyPatch, started: list[str]
) -> None:
    """The button reads Claude Code, and a choice still holds while the app is open."""

    def refuses() -> Any:
        raise OSError("the store is not there")

    async def go(pilot: Pilot[None]) -> tuple[str, str]:
        monkeypatch.setattr(accounts_view, "store_session", refuses)
        view = await open_accounts(pilot)
        before = button(view)[0]
        await add_account_of(pilot, CODEX)
        return before, button(view)[0]

    assert drive(go, overview=EVERYTHING) == (LABELS[CLAUDE], LABELS[CODEX])
    assert started == [CODEX]


@pytest.mark.parametrize("columns", [160, 80, 70])
@pytest.mark.parametrize("kind", [CLAUDE, CODEX, KIMI_KEY])
def test_the_button_and_its_menu_fit_a_narrow_page_and_take_nothing_from_the_table(
    kind: str, columns: int
) -> None:
    """80 columns, and 70, the narrowest page there is (the sidebar beside it; below that they
    take turns): the button's whole words and its ▾ are inside the page, *↻ Refresh usage*
    starts no further right than it did beside *+ Add account* and a ▾ as wide as it (35), the
    table has the page's whole width, and the ▾'s own line shows its ✓."""
    remember(kind)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await pilot.resize_terminal(columns, 24)
        view = await open_accounts(pilot)
        bar = view.query_one("#usage-bar")
        add, more, refresh = (
            view.query_one(which, Button)
            for which in ("#claude-add", "#accounts-add-kinds", "#usage-refresh")
        )
        seen: dict[str, Any] = {
            "inside": [bar.region.contains_region(each.region) for each in (add, more)],
            "room": add.content_region.width - len(str(add.label)),
            "refresh at": refresh.region.x - bar.region.x,
            "table": view.query_one(AccountsTable).size.width - bar.region.width,
        }
        await press(pilot, "#accounts-add-kinds")
        await settle_until(app, lambda: bool(app.screen.query("#accounts-add-options")))
        options = app.screen.query_one("#accounts-add-options", OptionList)
        assert options.highlighted is not None
        strip = options.render_line(options.highlighted)
        seen["line"] = strip.text.strip()
        await pilot.press("escape")
        return seen

    seen = drive(go, overview=EVERYTHING)
    assert seen["inside"] == [True, True] and seen["room"] >= 0, seen
    assert seen["refresh at"] <= 35 and seen["table"] == 0, seen
    assert seen["line"].startswith("✓ "), seen


def test_every_hint_that_names_the_button_is_true_whichever_kind_it_adds() -> None:
    """The Doctor's fix, Welcome's step 2 and first run name the ▾ and the entry to choose from
    it: the button itself may be any kind's by then. Each entry they name is on the ▾, and
    nothing left in the app or its docs names a bare *+ Add account*, or a *+ Add Claude
    account*, which the page no longer has. An opt-in agent (Kimi Code's) is on the ▾ only
    where it is installed, so the ▾ is read on a machine with every agent installed."""
    every = AccountsOverview(
        claude=EVERYTHING.claude,
        accounts=EVERYTHING.accounts,
        installs={
            agent: ClaudeInstall(installed=True, binary=f"/opt/bin/{agent}", version="1.2.3")
            for agent in core.account_agents()
        },
    )
    listed = {entry.kind: Text(entry.name).plain for entry in account_kinds(every)}
    for agent in core.account_agents():
        way = agents_service.add_own_account(agent, app=True)
        assert "the ▾ beside + Add, then " in way and way.endswith(", on the Accounts page"), way
        named = way.split("the ▾ beside + Add, then ", 1)[1].removesuffix(", on the Accounts page")
        assert listed[agent].startswith(named), (named, listed[agent])
    assert all(label.startswith("+ Add ") for label in LABELS.values())

    gone = ("+ Add account", "+ Add Claude account", "+ Add Codex account's")
    places = [*(ROOT / "src").rglob("*.py"), *(ROOT / "docs").glob("*.md"), ROOT / "README.md"]
    left = [
        (str(path.relative_to(ROOT)), words)
        for path in places
        for words in gone
        # As one line: a name wrapped over two is still the button's.
        if words in " ".join(path.read_text(encoding="utf-8").split())
    ]
    assert not left, left


NATIVE = ClaudeInstall(installed=True, binary="/opt/bin/kimi", version="2.9.0")
WITH_NATIVE = EVERYTHING.model_copy(
    update={"installs": {**EVERYTHING.installs, NATIVE_KIMI: NATIVE}}
)


@pytest.mark.parametrize("switch", ["0", "1"], ids=["native-off", "native-on"])
def test_a_kimi_key_choice_rc_0_10_5_kept_still_lands_on_the_key(
    switch: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NIT-1 of the test of #993: rc/0.10.5 kept a Kimi-key choice as ``kimi``, the id native
    Kimi Code has here. Read back it is the key's, with native Kimi Code off, and on and
    installed, where it would have been a native sign-in nobody chose."""
    assert NATIVE_KIMI == kimi_accounts.AGENT
    monkeypatch.setenv(experimental.KIMI_ENV, switch)
    on = switch == "1"
    remember(RC_KIMI_KEY)

    async def go(pilot: Pilot[None]) -> tuple[str, list[str]]:
        view = await open_accounts(pilot)
        return button(view)[0], marked((await menu(pilot))[0])

    label, marks = drive(go, overview=WITH_NATIVE)
    assert marks == [KIMI_KEY]
    # Beside native Kimi Code the key's entry has its long name (claude_provider.MENU_NAME).
    assert label == ("+ Add Kimi (Claude Code on a Kimi key) account" if on else LABELS[KIMI_KEY])
    assert stored() == RC_KIMI_KEY


def test_a_native_kimi_code_choice_is_kept_as_its_own_word_and_comes_back_native(
    monkeypatch: pytest.MonkeyPatch, started: list[str]
) -> None:
    monkeypatch.setenv(experimental.KIMI_ENV, "1")

    async def choose(pilot: Pilot[None]) -> None:
        view = await open_accounts(pilot)
        await add_account_of(pilot, NATIVE_KIMI)
        await leave(pilot, view)

    drive(choose, overview=WITH_NATIVE)
    assert started == [NATIVE_KIMI]
    assert stored() == "kimi-native"

    async def back(pilot: Pilot[None]) -> tuple[str, list[str]]:
        view = await open_accounts(pilot)
        return button(view)[0], marked((await menu(pilot))[0])

    label, marks = drive(back, overview=WITH_NATIVE)
    # The button names the kind, never its stage (RP3c): native Kimi Code is "Kimi Code" there,
    # and beside it the key's entry is "Kimi (Claude Code on a Kimi key)", as above.
    assert (label, marks) == ("+ Add Kimi Code account", [NATIVE_KIMI])
