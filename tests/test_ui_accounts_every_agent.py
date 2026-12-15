"""The Accounts page for every agent (#106): one table whose window columns read alike for
Claude Code, Codex and Kimi, each row two lines tall, and one *+ Add account ▾*.

Each test is a text snapshot of the table as the screen draws it (:func:`table_text`: every
cell's text where its widget is on screen), at the suite's 140 columns and at 120, where the
table is narrow and each row's buttons fold into its ⋯. The four machines are the contract's:
Claude-only, Claude + Kimi, Claude + Codex + Kimi, and Kimi-only.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len, set_cell_size
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Button, OptionList, Select, Static

from aisquare.cli.ui.account_menus import ERGO, KIMI_KEY
from aisquare.cli.ui.views import accounts as accounts_view
from aisquare.cli.ui.views.accounts import AccountsTable, AccountsView
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.models import (
    MONTH_WINDOW,
    SESSION_WINDOW,
    WEEK_WINDOW,
    AccountProvider,
    AccountsOverview,
    ClaudeAccount,
    ClaudeAccountStatus,
    ClaudeIdentity,
    ClaudeInstall,
    ClaudeUsage,
    UsageCause,
    UsageWindow,
)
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
    painted,
    settle,
)
from tests.ui_workers import settle_until

NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
"""The page's clock (``accounts_service._now``): every reset is a fixed distance from it."""

CODEX = "codex"
INSTALLS = {
    core.AGENT: ClaudeInstall(installed=True, binary="/opt/bin/claude", version="2.1.266"),
    CODEX: ClaudeInstall(installed=True, binary="/opt/bin/codex", version="0.162.1"),
}


def _window(name: str, used: float, resets_in: timedelta) -> UsageWindow:
    return UsageWindow(name=name, used_percent=used, resets_at=NOW + resets_in)


def _reading(*windows: UsageWindow, fetched_at: datetime | None = None) -> ClaudeUsage:
    return ClaudeUsage(available=True, windows=windows, fetched_at=fetched_at or NOW)


CLAUDE_ONE = _reading(
    _window(SESSION_WINDOW, 12, timedelta(hours=3, minutes=10)),
    _window(WEEK_WINDOW, 40, timedelta(days=6, hours=12)),
)
CLAUDE_TWO = _reading(
    _window(SESSION_WINDOW, 64, timedelta(minutes=48)),
    _window(WEEK_WINDOW, 71, timedelta(days=2, hours=4)),
)
CODEX_THREE = _reading(
    _window(SESSION_WINDOW, 42, timedelta(hours=1, minutes=50)),
    _window(WEEK_WINDOW, 7, timedelta(days=5, hours=1)),
    fetched_at=datetime.now(tz=UTC) - timedelta(hours=3, minutes=5),  # its last turn's
)
KIMI_FOUR = _reading(
    _window(SESSION_WINDOW, 20, timedelta(hours=2, minutes=5)),
    _window(MONTH_WINDOW, 35, timedelta(days=18, hours=16)),
)
"""A Kimi Code reading: a five-hour window and the month, no week (measured 2026-12-03)."""


def _codex(slot: int, email: str) -> ClaudeAccountStatus:
    account = ClaudeAccount(
        slot=slot, agent=CODEX, config_dir=Path(f"/h/.aisquare/codex-accounts/{slot}"), managed=True
    )
    return ClaudeAccountStatus(
        account=account,
        label=core.label(account),
        identity=ClaudeIdentity(email=email),
        signed_in=True,
        subscription="plus",
        hooks_installed=True,
    )


def _kimi(slot: int, tier: str = "Kimi Ultra") -> ClaudeAccountStatus:
    """A Kimi-backed Claude Code slot as ``describe`` reads one: ``Kimi Code key`` for its
    login, its region for the organisation, its tier from ``/me`` for its plan."""
    account = ClaudeAccount(
        slot=slot, config_dir=Path(f"/h/.aisquare/claude-accounts/{slot}"), managed=True
    )
    return ClaudeAccountStatus(
        account=account,
        label=core.label(account),
        identity=ClaudeIdentity(email="Kimi Code key", organization="global"),
        signed_in=True,
        subscription=tier,
        hooks_installed=True,
        provider=AccountProvider(
            name="kimi",
            region="global",
            base_url="https://api.kimi.com/coding/",
            model="k3.1-pro",
        ),
    )


READINGS: dict[tuple[str, int], ClaudeUsage] = {
    (core.AGENT, 1): CLAUDE_ONE,
    (core.AGENT, 2): CLAUDE_TWO,
    (CODEX, 3): CODEX_THREE,
    (core.AGENT, 4): KIMI_FOUR,
}


@pytest.fixture(autouse=True)
def readings(no_network: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Each account's own reading, on a fixed clock."""
    no_network["usage"] = lambda account: READINGS[(account.agent, account.slot)]
    monkeypatch.setattr(accounts_service, "_now", lambda: NOW)


def _overview(*statuses: ClaudeAccountStatus) -> AccountsOverview:
    return AccountsOverview(claude=INSTALLS[core.AGENT], accounts=list(statuses), installs=INSTALLS)


CLAUDE_ONLY = _overview(
    _status(1, "me@example.com"), _status(2, "two@example.com", subscription="max 20x")
)
CLAUDE_AND_KIMI = _overview(*CLAUDE_ONLY.accounts, _kimi(4))
EVERY_AGENT = _overview(*CLAUDE_ONLY.accounts, _codex(3, "codex@example.com"), _kimi(4))
KIMI_ONLY = _overview(_kimi(4, tier="Kimi Code"))


def _text_of(widget: Widget) -> str:
    if isinstance(widget, Button):
        return str(widget.label)
    plain = getattr(widget.visual, "plain", None) if isinstance(widget, Static) else None
    return plain if isinstance(plain, str) else ""


def table_text(view: AccountsView) -> str:
    """The table as the screen draws it: each cell's text at its widget's place on screen,
    cut to its width with ``…`` as the cell cuts it, trailing blanks dropped."""
    table = view.query_one("#accounts-table", AccountsTable)
    origin = table.region
    grid: dict[int, list[str]] = {}
    for widget in table.query("Static, Button"):
        region = widget.content_region if isinstance(widget, Static) else widget.region
        if not region or not widget.region:
            continue  # not displayed, or scrolled out of the table
        for offset, said in enumerate(_text_of(widget).split("\n")[: region.height]):
            if cell_len(said) > region.width:
                said = set_cell_size(said, region.width - 1) + "…"
            row = grid.setdefault(region.y - origin.y + offset, [" "] * origin.width)
            for column, char in enumerate(said):
                x = region.x - origin.x + column
                if 0 <= x < len(row):
                    row[x] = char
    lines = ["".join(grid.get(y, [])).rstrip() for y in range(max(grid, default=-1) + 1)]
    return "\n".join(lines)


def _snapshot(overview: AccountsOverview, *, width: int = 160) -> tuple[str, str, str]:
    """The table, the fleet line and the add menu's entries, as the page shows them on a
    terminal ``width`` columns wide (160: the whole line; 120: the narrow one)."""

    async def go(pilot: Pilot[None]) -> tuple[str, str, str]:
        app = fleet_app(pilot)
        await pilot.resize_terminal(width, 40)
        view = await open_accounts(pilot)
        slots = [status.account.slot for status in overview.accounts]
        await settle_until(app, lambda: painted(view, *slots))
        await pilot.wait_for_scheduled_animations()
        table = table_text(view)
        fleet = _text_of(view.query_one("#fleet-summary", Static))
        await pilot.click("#accounts-add-kinds")
        await settle(app)
        options = app.screen.query_one("#accounts-add-options", OptionList)
        menu = "\n".join(
            str(options.get_option_at_index(index).prompt).rstrip()
            for index in range(options.option_count)
        )
        await pilot.press("escape")
        return table, fleet, menu

    return drive(go, overview=overview)


def _reset(after: timedelta) -> str:
    """A reset as the fleet line says it, its clock time in this machine's zone."""
    return core.format_reset(NOW + after, now=NOW)


MENU = """\
✓ ✻  Claude Code         2.1.266 · /opt/bin/claude · the default
  >_ Codex               0.162.1 · /opt/bin/codex
  ✻  Kimi Code (beta)    Claude Code on a Kimi Code Console key
  ✻  Amazon Ergo (beta)  Claude Code on an Amazon Bedrock API key"""
"""The add button's ▾ on every machine here: each kind, whatever the accounts are, Kimi Code
and Amazon Ergo with their beta mark (0.10.5), but Kimi Code the agent, which none of these
machines has (decision 103), so the Kimi-key entry reads as before."""


def test_a_claude_only_machine_reads_as_before_with_two_line_rows_and_no_month() -> None:
    """No month column, no agent mark: the columns a Claude-only machine always had, each
    reset now under its bar; the fleet line names the accounts it counts."""
    table, fleet, menu = _snapshot(CLAUDE_ONLY)
    assert (
        table
        == """\
↑ ↓ #  account                  session used     week used  plan
↑ ↓ 1  me@example.com           ▮▯▯▯▯ 12%        ▮▮▯▯▯ 40%  max 5x     Log in again Disable
                                ↻ 3h 10m         ↻ 6d 12h
↑ ↓ 2  two@example.com          ▮▮▮▯▯ 64%        ▮▮▮▮▯ 71%  max 20x    Log in again Disable Remove
                                ↻ 48m            ↻ 2d 4h"""
    )
    assert fleet == (
        "All 2 Claude Code accounts: 44% left now · week: 0.9 of 2 accounts left · "
        f"next weekly reset {_reset(timedelta(days=2, hours=4))} (two@example.com)"
    )
    assert menu == MENU


def test_claude_and_kimi_kimis_month_in_its_column_and_replace_key_on_its_row() -> None:
    """A Kimi account brings the month column: its month there, its week a dim dash, as a
    Claude account's month is; its plan its Kimi tier; its action *Replace key*."""
    table, fleet, menu = _snapshot(CLAUDE_AND_KIMI)
    assert (
        table
        == """\
↑ ↓ #  account                  session used     week used  month used plan
↑ ↓ 1  me@example.com           ▮▯▯▯▯ 12%        ▮▮▯▯▯ 40%  —          max 5x     \
Log in again Disable
                                ↻ 3h 10m         ↻ 6d 12h
↑ ↓ 2  two@example.com          ▮▮▮▯▯ 64%        ▮▮▮▮▯ 71%  —          max 20x    \
Log in again Disable Remove
                                ↻ 48m            ↻ 2d 4h
↑ ↓ 4  Kimi Code key            ▮▯▯▯▯ 20%        —          ▮▮▯▯▯ 35%  Kimi Ultra \
Replace key  Disable Remove
       beta                     ↻ 2h 05m                    ↻ 18d 16h"""
    )
    # Claude Code and Kimi together are no longer one agent's: "accounts", with no agent.
    assert fleet == (
        "All 3 accounts: 51% left now · week: 0.9 of 2 accounts left · "
        "month: 0.7 of 1 account left · "
        f"next weekly reset {_reset(timedelta(days=2, hours=4))} (two@example.com)"
    )
    assert menu == MENU


EVERY_AGENT_TABLE = """\
↑ ↓ #  agent account            session used     week used  month used plan
↑ ↓ 1  ✻  me@example.com        ▮▯▯▯▯ 12%        ▮▮▯▯▯ 40%  —          max 5x     \
Log in again Disable
                                ↻ 3h 10m         ↻ 6d 12h
↑ ↓ 2  ✻  two@example.com       ▮▮▮▯▯ 64%        ▮▮▮▮▯ 71%  —          max 20x    \
Log in again Disable Remove
                                ↻ 48m            ↻ 2d 4h
↑ ↓ 3  >_ codex@example.com     ▮▮▯▯▯ 42% · 3h   ▯▯▯▯▯ 7%   —          plus       \
Log in again Disable Remove
                                ↻ 1h 50m         ↻ 5d 1h
↑ ↓ 4  ✻  Kimi Code key         ▮▯▯▯▯ 20%        —          ▮▮▯▯▯ 35%  Kimi Ultra \
Replace key  Disable Remove
          beta                  ↻ 2h 05m                    ↻ 18d 16h"""

EVERY_AGENT_NARROW = """\
↑ ↓ agent account            session used     week used  month used plan
↑ ↓ ✻  me@example.com        ▮▯▯▯▯ 12%        ▮▮▯▯▯ 40%  —          max 5x     ⋯
                             ↻ 3h 10m         ↻ 6d 12h
↑ ↓ ✻  two@example.com       ▮▮▮▯▯ 64%        ▮▮▮▮▯ 71%  —          max 20x    ⋯
                             ↻ 48m            ↻ 2d 4h
↑ ↓ >_ codex@example.com     ▮▮▯▯▯ 42% · 3h   ▯▯▯▯▯ 7%   —          plus       ⋯
                             ↻ 1h 50m         ↻ 5d 1h
↑ ↓ ✻  Kimi Code key         ▮▯▯▯▯ 20%        —          ▮▮▯▯▯ 35%  Kimi Ultra ⋯
       beta                  ↻ 2h 05m                    ↻ 18d 16h"""
"""At 120 columns: the names keep their whole column, and each row's buttons fold into its ⋯
(the owner's pick); the number is in the name's tooltip."""


def test_claude_codex_and_kimi_read_alike_whole_and_narrow() -> None:
    """Codex's reading's age stays on its first line (approved call b); its plan has no
    month, a dim dash, as Claude's."""
    table, fleet, menu = _snapshot(EVERY_AGENT)
    assert table == EVERY_AGENT_TABLE
    assert fleet == (
        "All 4 accounts: 53% left now · week: 1.8 of 3 accounts left · "
        "month: 0.7 of 1 account left · "
        f"next weekly reset {_reset(timedelta(days=2, hours=4))} (two@example.com)"
    )
    assert menu == MENU
    narrow, narrow_fleet, _ = _snapshot(EVERY_AGENT, width=120)
    assert narrow == EVERY_AGENT_NARROW and narrow_fleet == fleet


def test_a_kimi_only_machine() -> None:
    """Its tier unread yet (no ``/me`` answer): the plan says the brand, ``Kimi Code``."""
    table, fleet, menu = _snapshot(KIMI_ONLY)
    assert (
        table
        == """\
↑ ↓ #  account                  session used     week used  month used plan
↑ ↓ 4  Kimi Code key            ▮▯▯▯▯ 20%        —          ▮▮▯▯▯ 35%  Kimi Code  \
Replace key  Disable Remove
       beta                     ↻ 2h 05m                    ↻ 18d 16h"""
    )
    assert fleet == "1 Kimi account: 65% left now · month: 0.7 of 1 account left"
    assert menu == MENU
    narrow, _, _ = _snapshot(KIMI_ONLY, width=120)
    assert (
        narrow
        == """\
↑ ↓ account                  session used     week used  month used plan
↑ ↓ Kimi Code key            ▮▯▯▯▯ 20%        —          ▮▮▯▯▯ 35%  Kimi Code  ⋯
    beta                     ↻ 2h 05m                    ↻ 18d 16h"""
    )


def _kimi_on_disk(folder: Path, slot: int) -> ClaudeAccountStatus:
    """:func:`_kimi`, its marker on disk as a fresh ``accounts add --kimi`` writes it: out of
    automatic selection until the owner enables it (decision 100), which ``core.auto_selectable``
    reads there. ``folder`` holds the slot's folder: only its ``config_dir`` is read, so it is
    no home and takes none of a home's names (``test_home_layout``)."""
    folder = folder / f"kimi-slot-{slot}"
    folder.mkdir(parents=True)
    record = {claude_provider.MARKER_FIELD: claude_provider.marker_record("global", "k3.1-pro")}
    (folder / core.MARKER).write_text(json.dumps(record), encoding="utf-8")
    account = ClaudeAccount(slot=slot, config_dir=folder, managed=True)
    return _kimi(slot).model_copy(update={"account": account})


def test_a_kimi_slot_not_yet_enabled_is_left_out_of_the_line_as_a_disabled_one_is(
    tmp_path: Path,
) -> None:
    """The line's count and its figures agree (#124 FL1). A Kimi slot held out of automatic
    selection is no account of the fleet's room, as a disabled one is not: its row offers
    *Enable*, and the line counts the enabled accounts it read, never "All 3 accounts, 2 read"
    over three read. Once enabled, it counts, its month with it."""
    kimi = _kimi_on_disk(tmp_path, 4)
    overview = _overview(*CLAUDE_ONLY.accounts, kimi)
    table, fleet, _ = _snapshot(overview)
    assert table.splitlines()[-2].endswith("Kimi Ultra Replace key  Enable  Remove"), table
    assert fleet == (
        "2 enabled Claude Code accounts: 44% left now · week: 0.9 of 2 accounts left · "
        f"next weekly reset {_reset(timedelta(days=2, hours=4))} (two@example.com)"
    )

    assert claude_kimi.set_auto(kimi.account, True)
    table, fleet, _ = _snapshot(overview)
    assert table.splitlines()[-2].endswith("Replace key  Disable Remove"), table
    assert fleet == (
        "All 3 accounts: 51% left now · week: 0.9 of 2 accounts left · "
        "month: 0.7 of 1 account left · "
        f"next weekly reset {_reset(timedelta(days=2, hours=4))} (two@example.com)"
    )


def test_a_tier_past_ultra_reads_whole_on_the_rows_second_line() -> None:
    """The tester on #106: the plan column is 10 cells, so ``Kimi Allegretto`` read
    ``Kimi Alle…``. The row is two lines tall: the words that do not fit go under the first, and
    a plan that fits stays on one line."""
    assert accounts_view.plan_cell("Kimi Allegretto").plain == "Kimi\nAllegretto"
    assert accounts_view.plan_cell("Kimi Pro Max Plus").plain == "Kimi Pro\nMax Plus"
    for fits in ("max 20x", "Kimi Ultra", "Kimi Code", "plus"):
        assert accounts_view.plan_cell(fits).plain == fits
    table, _, _ = _snapshot(_overview(_kimi(4, tier="Kimi Allegretto")))
    assert (
        table
        == """\
↑ ↓ #  account                  session used     week used  month used plan
↑ ↓ 4  Kimi Code key            ▮▯▯▯▯ 20%        —          ▮▮▯▯▯ 35%  Kimi       \
Replace key  Disable Remove
       beta                     ↻ 2h 05m                    ↻ 18d 16h  Allegretto"""
    )


@pytest.fixture
def broken(monkeypatch: pytest.MonkeyPatch) -> AccountsOverview:
    """Every agent's machine with a Claude login expired and a Kimi key refused."""
    monkeypatch.setitem(
        READINGS,
        (core.AGENT, 2),
        ClaudeUsage(
            available=False,
            reason="the login expired",
            cause=UsageCause.token_expired,
            needs_login=True,
            fetched_at=NOW,
        ),
    )
    monkeypatch.setitem(
        READINGS,
        (core.AGENT, 4),
        ClaudeUsage(
            available=False,
            reason="Kimi refused the slot's key (HTTP 401)",
            cause=UsageCause.key_refused,
            fetched_at=NOW,
        ),
    )
    return _overview(
        _status(1, "me@example.com"),
        _status(2, "two@example.com", subscription="max 20x", token_state="expired"),
        _codex(3, "codex@example.com"),
        _kimi(4),
    )


def test_a_row_with_no_reading_keeps_its_fix_in_view_when_narrow(
    broken: AccountsOverview,
) -> None:
    """Why across the usage columns; the fix — *Log in* for an expired login, *Replace key* for
    a refused Kimi key — is the row's action, and on a narrow table it stays in view at the
    end of the words (approved call a), where the rest folds into ⋯."""
    table, fleet, _ = _snapshot(broken)
    assert (
        table
        == """\
↑ ↓ #  agent account            session used     week used  month used plan
↑ ↓ 1  ✻  me@example.com        ▮▯▯▯▯ 12%        ▮▮▯▯▯ 40%  —          max 5x     \
Log in again Disable
                                ↻ 3h 10m         ↻ 6d 12h
↑ ↓ 2  ✻  two@example.com       ! login expired                        max 20x    \
Log in       Disable Remove

↑ ↓ 3  >_ codex@example.com     ▮▮▯▯▯ 42% · 3h   ▯▯▯▯▯ 7%   —          plus       \
Log in again Disable Remove
                                ↻ 1h 50m         ↻ 5d 1h
↑ ↓ 4  ✻  Kimi Code key         ! Kimi refused the key                 Kimi Ultra \
Replace key  Disable Remove
          beta"""
    )
    assert fleet == (
        "All 4 accounts, 2 read: 59% left now · week: 1.5 of 2 accounts left · "
        f"next weekly reset {_reset(timedelta(days=5, hours=1))} (codex@example.com)"
    )
    narrow, _, _ = _snapshot(broken, width=120)
    assert (
        narrow
        == """\
↑ ↓ agent account            session used     week used  month used plan
↑ ↓ ✻  me@example.com        ▮▯▯▯▯ 12%        ▮▮▯▯▯ 40%  —          max 5x     ⋯
                             ↻ 3h 10m         ↻ 6d 12h
↑ ↓ ✻  two@example.com       ! login expired               Log in   max 20x    ⋯

↑ ↓ >_ codex@example.com     ▮▮▯▯▯ 42% · 3h   ▯▯▯▯▯ 7%   —          plus       ⋯
                             ↻ 1h 50m         ↻ 5d 1h
↑ ↓ ✻  Kimi Code key         ! Kimi refused the key   Replace key   Kimi Ultra ⋯
       beta"""
    )


def test_the_narrow_rows_menu_holds_its_action_and_replace_key_opens_the_kimi_box_on_it(
    broken: AccountsOverview,
) -> None:
    """A narrow row's ⋯: its action and its arranging buttons. A Kimi row's *Replace key*
    opens the Kimi box chosen on that account, never a sign-in; the inline fix does too."""
    from aisquare.cli.ui.kimi_dialog import KimiAddScreen

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await pilot.resize_terminal(120, 40)
        view = await open_accounts(pilot)
        await settle_until(app, lambda: painted(view, 1, 2, 3, 4))
        seen: dict[str, Any] = {}
        for slot in (1, 4):
            await pilot.click(f"#account-more-{slot}")
            await settle(app)
            options = app.screen.query_one("#account-row-options", OptionList)
            seen[f"menu {slot}"] = [
                str(options.get_option_at_index(index).prompt)
                for index in range(options.option_count)
            ]
            if slot == 1:
                await pilot.press("escape")
                await settle(app)
        await pilot.press("enter")  # the Kimi row's first entry: Replace key
        await settle(app)
        box = app.screen
        seen["box"] = isinstance(box, KimiAddScreen) and box._replacing is not None
        seen["chosen"] = box.query_one("#kimi-target", Select).value if seen["box"] else None
        seen["login"] = view.login
        await pilot.press("escape")
        await settle(app)
        await pilot.click("#account-fix-4")
        await settle(app)
        seen["inline"] = isinstance(app.screen, KimiAddScreen)
        return seen

    seen = drive(go, overview=broken)
    assert seen["menu 1"] == ["Log in again", "Disable"]  # the plain slot: no Remove
    assert seen["menu 4"] == ["Replace key", "Disable", "Remove"]
    assert seen["box"] and seen["chosen"] == "4" and seen["login"] is None
    assert seen["inline"]


def test_without_claude_code_its_entry_and_kimis_say_how_to_install_it() -> None:
    """Kimi runs on Claude Code: without it both entries link Claude Code's install page (a
    command asq names none, R13); *+ Add account* and the Kimi entry say it on the page and
    make nothing."""
    install = "install it from https://code.claude.com/docs/en/setup"
    missing = AccountsOverview(claude=ClaudeInstall(installed=False), installs={})
    kinds = {entry.kind: entry for entry in accounts_view.account_kinds(missing)}
    assert list(kinds) == [core.AGENT, CODEX, KIMI_KEY, ERGO]
    assert not kinds[core.AGENT].installed and not kinds[KIMI_KEY].installed
    assert not kinds[ERGO].installed
    assert kinds[core.AGENT].detail == f"not installed · {install}"
    assert kinds[KIMI_KEY].detail == f"needs Claude Code · {install}"
    assert kinds[ERGO].detail == f"needs Claude Code · {install}"

    async def go(pilot: Pilot[None]) -> list[tuple[str, object, object]]:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)
        seen: list[tuple[str, object, object]] = []
        for add in (lambda: pilot.click("#claude-add"), lambda: add_account_of(pilot, KIMI_KEY)):
            view.query_one("#accounts-notice", Static).update("")
            await add()
            await settle(app)
            seen.append((notice(view), type(app.screen).__name__, view.login))
        return seen

    said = f"Claude Code is not installed — {install}, then add the account again"
    for words, screen, login in drive(go, overview=missing):
        assert words == said and core.INSTALL_COMMAND not in words
        assert screen != "KimiAddScreen" and login is None


KIMI_CODE = "kimi"
"""Kimi Code the agent (rc/kimi-cli's third agent, opt-in): not the menu's :data:`KIMI_KEY`."""


def test_kimi_code_the_agent_is_listed_beside_the_kimi_key_entry_only_where_offered() -> None:
    """The rc/kimi-0.10.3 sync into rc/kimi-cli: Kimi Code the agent is an opt-in agent, so
    the add button's ▾ lists it only where the frame offers it (its ``installs``: installed or
    with a slot, decision 103), and a machine without it reads as before, 0.10.5's Amazon Ergo
    entry last. Beside it the entry
    for Claude Code on a Kimi key keeps an id no agent has (:data:`KIMI_KEY`), so the menu never
    holds one id twice, and choosing the agent never opens the Kimi box."""

    def kinds_of(overview: AccountsOverview | None) -> list[str]:
        return [entry.kind for entry in accounts_view.account_kinds(overview)]

    def offering(found: ClaudeInstall) -> AccountsOverview:
        return CLAUDE_ONLY.model_copy(update={"installs": {**INSTALLS, KIMI_CODE: found}})

    assert kinds_of(None) == kinds_of(CLAUDE_ONLY) == [core.AGENT, CODEX, KIMI_KEY, ERGO]

    installed = offering(ClaudeInstall(installed=True, binary="/opt/bin/kimi", version="2.9.0"))
    kinds = {entry.kind: entry for entry in accounts_view.account_kinds(installed)}
    assert list(kinds) == [core.AGENT, CODEX, KIMI_CODE, KIMI_KEY, ERGO]
    assert kinds[KIMI_CODE].installed and kinds[KIMI_CODE].detail == "2.9.0 · /opt/bin/kimi"

    # Offered for a slot of its own, not installed: dim, with its install page (R13: no command).
    hint = accounts_view.install_hint(KIMI_CODE)
    slot_only = offering(ClaudeInstall(installed=False))
    kinds = {entry.kind: entry for entry in accounts_view.account_kinds(slot_only)}
    assert list(kinds) == [core.AGENT, CODEX, KIMI_CODE, KIMI_KEY, ERGO]
    assert not kinds[KIMI_CODE].installed
    assert kinds[KIMI_CODE].detail == f"not installed · {hint}"

    async def go(pilot: Pilot[None]) -> tuple[str, object, object]:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)
        await add_account_of(pilot, KIMI_CODE)
        await settle(app)
        return notice(view), type(app.screen).__name__, view.login

    words, screen, login = drive(go, overview=slot_only)
    label = core.agent_label(KIMI_CODE)
    assert words == f"{label} is not installed — {hint}, then add the account again"
    assert screen != "KimiAddScreen" and login is None
