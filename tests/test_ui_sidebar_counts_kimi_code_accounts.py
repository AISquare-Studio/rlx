"""The sidebar's accounts line counts a Kimi Code account a person can spawn on (task #9, 1).

The owner's first run on rc/kimi-cli (2026-12-15): two signed-in Kimi Code accounts, the plain
``~/.kimi-code`` and slot 8, and the line under *Settings* said ``● Kimi: 0 accounts``. Neither
was opted into automatic selection yet (decision 100: ``accounts enable``), and the line's read
left such an account out as it leaves out a disabled one, though ``--account 8``, a role's
preset and a default all run it, and the read had asked Kimi for its usage all the same.

The line counts the accounts a spawn can be put on: every one that is signed in and not
disabled. Automatic selection is as it was (``core.auto_selectable``), and so is the Accounts
page's own sentence, which counts the accounts in it and says ``enabled``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import StatusLine
from aisquare.cli.ui.views.accounts import AccountsChanged
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_kimi
from aisquare.models import ClaudeAccount, ClaudeUsage, HeadroomSummary
from aisquare.services import claude_accounts as accounts_service
from tests.test_kimi_cli_accounts import _sign_in
from tests.test_ui_shell import to_the_sidebar
from tests.ui_workers import settle_page, settle_until

KIMI = "kimi"
USED = 20.0
"""The five-hour window's share used that every account here reads: 80% left."""


@pytest.fixture
def usage_read(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    """Every usage read answers :data:`USED` of the five hours; the accounts asked, in order."""
    asked: list[tuple[str, int]] = []

    def usage(account: ClaudeAccount, **kwargs: Any) -> ClaudeUsage:
        asked.append((account.agent, account.slot))
        return ClaudeUsage(available=True, session_percent=USED)

    monkeypatch.setattr(accounts_service, "usage", usage)
    return asked


def painted(app: FleetApp) -> list[str]:
    """The line under *Settings* as the screen's composited frame draws it, a row each."""
    region = app.query_one(StatusLine).region
    strips = app.screen._compositor.render_full_update(simplify=True).strips
    return [
        "".join(strip.crop(region.x, region.right).text for strip in strips[y]).strip()
        for y in range(region.y, region.bottom)
    ]


def _kimi_account() -> ClaudeAccount:
    """A Kimi Code slot as *+ Add account* leaves it: signed in, and not opted into automatic
    selection."""
    account = core.create_account(KIMI)
    _sign_in(account.config_dir)
    assert not core.auto_selectable(account), "the premise: a new Kimi Code slot is not opted in"
    return account


def test_the_lines_read_counts_a_kimi_code_account_that_is_not_in_automatic_selection(
    fake_home: Path, usage_read: list[tuple[str, int]]
) -> None:
    """``read_fleet_headroom`` is the sidebar's read (and the service's, for the tray): a
    signed-in Kimi Code account counts in it before ``accounts enable``, with its room and its
    window that limits, which an agent's row shows beside its account. A disabled one counts
    for nothing, as before; and the sentence over the Accounts page's table, which is built
    from ``fleet_headroom`` itself, still leaves out an account that is not enabled."""
    account = _kimi_account()
    off = _kimi_account()
    accounts_service.set_disabled(str(off.slot), True)
    listed = [each for each in accounts_service.list_accounts() if each.agent == KIMI]

    summary = accounts_service.read_fleet_headroom(listed)

    assert (summary.usable, summary.percent_left, summary.level) == (1, 100.0 - USED, "good")
    assert summary.limit_by_account == {(KIMI, account.slot): USED}
    assert usage_read == [(KIMI, account.slot)], "the disabled one is never asked"
    reading = ClaudeUsage(available=True, session_percent=USED)
    page = accounts_service.fleet_headroom([account], {account.slot: reading})
    assert (page.usable, page.level) == (0, "empty"), "the page's sentence counts enabled accounts"
    assert claude_kimi.set_auto(account, True)
    page = accounts_service.fleet_headroom([account], {account.slot: reading})
    assert (page.usable, page.percent_left) == (1, 100.0 - USED)


@pytest.mark.usefixtures("usage_read")
@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_the_sidebar_counts_a_kimi_code_account_added_since_it_started(
    fake_home: Path, size: tuple[int, int]
) -> None:
    """The owner's steps, on the real readers: the TUI is up with no Kimi Code account, one is
    added and signed in (the Accounts page's ``AccountsChanged``), and the line under *Settings*
    counts it with its room, at 80x24 and 120x40. It read ``● Kimi: 0 accounts``."""

    async def go(pilot: Pilot[None]) -> tuple[list[str], list[str], HeadroomSummary]:
        app = pilot.app
        assert isinstance(app, FleetApp)
        await settle_until(app, lambda: app.sidebar.headroom is not None)
        await to_the_sidebar(app)
        before = painted(app)
        added = _kimi_account()
        app.on_accounts_changed(AccountsChanged())  # what the page posts once it added one
        await settle_until(app, lambda: bool(app.sidebar.more_headroom))
        await settle_page(app)
        (kimi,) = app.sidebar.more_headroom
        assert (KIMI, added.slot) in app.session_usage, "an agent's row on it shows its use"
        return before, painted(app), kimi.headroom

    async def run() -> tuple[list[str], list[str], HeadroomSummary]:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], headroom_seconds=3600)
        async with app.run_test(size=size) as pilot:
            await settle_page(app)
            return await go(pilot)

    before, after, kimi = asyncio.run(run())
    assert not [row for row in before if "Kimi" in row], before
    assert (kimi.usable, kimi.percent_left) == (1, 100.0 - USED)
    assert [row for row in after if "Kimi" in row] == ["● Kimi: 1 account · 80% left"], after
