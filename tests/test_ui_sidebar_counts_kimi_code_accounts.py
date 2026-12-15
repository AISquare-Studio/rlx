"""The sidebar's accounts line counts a Kimi Code account a person can spawn on (task #9, 1).

The owner's first run on rc/kimi-cli (2026-12-15): two signed-in Kimi Code accounts, the plain
``~/.kimi-code`` and slot 8, and the line under *Settings* said ``● Kimi: 0 accounts``. Neither
was opted into automatic selection yet (decision 100: ``accounts enable``), and the line's read
left such an account out as it leaves out a disabled one, though ``--account 8``, a role's
preset and a default all run it, and the read had asked Kimi for its usage all the same.

Kimi Code's line counts the accounts a spawn can be put on: every one that is signed in and
not disabled. Automatic selection is as it was (``core.auto_selectable``), and so is the
Accounts page's own sentence, which counts the accounts in it and says ``enabled``.

The review of #980 (board 17373, the manager's 17375 and 17376):

- **A token that has expired.** rlx never renews a Kimi Code token (its next session does),
  and a reading kept behind a failed read stops counting after five minutes, so an hour
  after the owner's last session the line read ``0 accounts`` again. Such an account
  counts, with its last reading drawn as an old one (``~80%``), or with none.
- **Native Kimi Code accounts alone.** Claude Code's line, the tray's room and ``fleet.json``
  are as released: a Claude Code slot on a Kimi key that is not enabled stays out of them.
- **One rule for ``fleet.json``**, whoever writes it: the released one.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.content import Content
from textual.pilot import Pilot

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import StatusLine
from aisquare.cli.ui.views.accounts import AccountsChanged
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_kimi
from aisquare.models import ClaudeAccount, ClaudeUsage, HeadroomSummary, UsageCause
from aisquare.services import claude_accounts as accounts_service
from aisquare.statusline import FLEET_FILE
from tests.test_kimi_accounts_usage import _kimi_slot, _usages
from tests.test_kimi_cli_accounts import ME, _Kimi, _sign_in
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


def fleet_json() -> dict[str, Any]:
    """``fleet.json``, which Claude Code's status line prints the fleet's figure from."""
    path = accounts_service.statusline_dir() / FLEET_FILE
    written: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return written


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
    accounts_service.statusline_dir().mkdir(parents=True, exist_ok=True)  # so the read writes

    summary = accounts_service.read_fleet_headroom(listed)

    assert (summary.usable, summary.percent_left, summary.level) == (1, 100.0 - USED, "good")
    assert summary.stale == 0, "a live reading"
    assert summary.limit_by_account == {(KIMI, account.slot): USED}
    assert usage_read == [(KIMI, account.slot)], "the disabled one is never asked"
    # fleet.json is Claude Code's status line's: a read of Kimi Code's accounts writes none
    # (tests/test_fleet_json_is_the_status_lines_agents.py).
    assert not (accounts_service.statusline_dir() / FLEET_FILE).exists()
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
    counts it under Kimi Code's mark with its room, at 80x24 and 120x40. It read ``● Kimi: 0
    accounts``, on a line of its own under Claude Code's."""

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
    # Claude Code's plain account is signed out here: its ⚠, and none usable.
    assert before == ["● Accounts: 0 ⚠"], before
    assert (kimi.usable, kimi.percent_left) == (1, 100.0 - USED)
    # Each agent's count under its own mark, and Kimi Code's own figure beside its count.
    assert after == ["● Accounts: ✻0 ⬢1 80% ⚠"], after


# --- Claude Code's line is as released (review of #980, MAJOR 2) --------------------------------


def test_claude_codes_line_the_trays_room_and_fleet_json_leave_out_a_kimi_key_slot_not_enabled(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two Anthropic accounts at 10% used and a Claude Code slot on a Kimi key that is not
    enabled, its plan spent: ``2 accounts · 90%``, as 0.10.4 reads it, never ``3 accounts ·
    60%``. The read is the sidebar's and the tray's (``read_fleet_headroom``, Claude Code's
    accounts), and what it leaves in ``fleet.json`` is what Claude Code's status line prints."""
    anthropic = [core.create_account(), core.create_account()]
    on_a_kimi_key = _kimi_slot("spent")
    assert not core.auto_selectable(on_a_kimi_key), "the premise: its owner has not enabled it"
    used = {account.slot: 10.0 for account in anthropic} | {on_a_kimi_key.slot: 100.0}
    monkeypatch.setattr(
        accounts_service,
        "usage",
        lambda account, **_: ClaudeUsage(available=True, session_percent=used[account.slot]),
    )
    monkeypatch.setattr(
        accounts_service,
        "signed_in_slots",
        lambda listed, **_: {account.slot for account in listed},
    )
    accounts_service.statusline_dir().mkdir(parents=True, exist_ok=True)
    listed = [*anthropic, on_a_kimi_key]

    summary = accounts_service.read_fleet_headroom(listed)

    assert (summary.usable, summary.percent_left, summary.stale) == (2, 90.0, 0)
    assert set(summary.limit_by_account) == {(a.agent, a.slot) for a in anthropic}
    assert (fleet_json()["accounts"], fleet_json()["percent_left"]) == (2, 90.0)
    # Enabled, it counts, in both: the released rule, unchanged.
    assert claude_kimi.set_auto(on_a_kimi_key, True)
    summary = accounts_service.read_fleet_headroom(listed, force=True)
    assert (summary.usable, summary.percent_left) == (3, 60.0)
    assert (fleet_json()["accounts"], fleet_json()["percent_left"]) == (3, 60.0)


# --- a token that has expired (review of #980, MAJOR 1) -----------------------------------------


def _read_then_expired(name: str, *, ago: timedelta, used: float = USED) -> ClaudeAccount:
    """A Kimi Code account as the owner's stood at 08:47: read ``ago`` (``used`` of its five
    hours), while its token was good, and the token expired since. Nothing renews it here:
    rlx never does, and no session of it has run. ``ago`` is by the suite's clock
    (``conftest.CLAUDE_ACCOUNTS_NOW``, which the readers' cache reads); the token has expired
    by that clock and by the wall's, which Kimi Code's own reader asks."""
    then = accounts_service._now() - ago
    account = core.create_account(KIMI)
    _sign_in(account.config_dir, name, expires_at=then + timedelta(minutes=15))
    bearer = f"kimi-test-access-{name}"
    api = _Kimi({bearer: _usages(used / 100, now=then)}, me={bearer: ME})
    live = accounts_service.read_fleet_headroom([account], now=then, fetch=api)
    assert (live.usable, live.stale) == (1, 0), "the premise: read while its token was good"
    return account


def _never_read() -> ClaudeAccount:
    """A Kimi Code account signed in an hour ago and never read: its token has expired."""
    account = core.create_account(KIMI)
    _sign_in(account.config_dir, "late", expires_at=accounts_service._now() - timedelta(minutes=45))
    return account


def test_a_kimi_code_account_whose_token_has_expired_still_counts_with_its_last_reading(
    fake_home: Path,
) -> None:
    """The owner's machine at 08:47: both Kimi Code accounts signed in, both tokens expired,
    their last readings 54 and 27 minutes old. On the real readers (no usage stubbed, and no
    request: an expired token is never sent), the line's read counts both, on those
    readings, and says they are old ones. It read ``0 accounts``."""
    older = _read_then_expired("one", ago=timedelta(minutes=54), used=20.0)
    newer = _read_then_expired("two", ago=timedelta(minutes=27), used=40.0)
    listed = [older, newer]
    accounts_service.statusline_dir().mkdir(parents=True, exist_ok=True)

    readings = accounts_service.cached_usage(listed)
    summary = accounts_service.read_fleet_headroom(listed)

    assert all(reading.kept for reading in readings.values()), "the premise: last readings, kept"
    assert {reading.last_failed_cause for reading in readings.values()} == {
        UsageCause.token_expired
    }
    assert (summary.usable, summary.stale, summary.percent_left) == (2, 2, 70.0)
    assert summary.needs_login == 0, "no login to give: its next session renews the token"
    assert summary.fetched_at == accounts_service._now() - timedelta(minutes=54), "how old"
    # An old figure is the line's alone: no agent's row shows it as its account's use, the
    # tray counts no room on it, and it is not Claude Code's status line's nor a pick's.
    assert (summary.limit_by_account, summary.left_by_slot) == ({}, {})
    released = accounts_service.fleet_headroom(listed, readings)
    assert (released.usable, released.level) == (0, "empty")
    assert not (accounts_service.statusline_dir() / FLEET_FILE).exists()


def test_one_never_read_counts_with_no_figure_and_a_claude_code_account_never_does(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Signed in, its token expired before anything was read of it: counted, with no figure
    to draw. The rule is a native Kimi Code account's alone: a Claude Code account's old kept
    reading is not the fleet's room (review of #408), and its expired token is a login to
    give, the line's ``⚠``."""
    late = _never_read()

    summary = accounts_service.read_fleet_headroom([late])

    assert (summary.usable, summary.stale, summary.percent_left) == (1, 1, None)
    assert summary.level == "unknown"

    claude = core.create_account()
    old = accounts_service._now() - timedelta(minutes=54)
    kept = ClaudeUsage(
        available=True,
        session_percent=USED,
        fetched_at=old,
        last_failed_reason="the stored token has expired",
        last_failed_cause=UsageCause.token_expired,
    )
    theirs = accounts_service.fleet_headroom([claude], {claude.slot: kept}, once_signed_in=True)
    assert (theirs.usable, theirs.stale, theirs.level) == (0, 0, "empty")


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_the_sidebar_counts_kimi_code_accounts_whose_tokens_have_expired(
    fake_home: Path, size: tuple[int, int]
) -> None:
    """The TUI an hour after the owner's last Kimi session, on the real readers, at 80x24 and
    120x40: one account last read 54 minutes ago (80% left then), one never read, both tokens
    expired. The line under *Settings* counts both and draws the figure as an old one, in the
    words' tone and never in a band's colour, under Kimi Code's mark. It read ``● Kimi: 0
    accounts``."""
    _read_then_expired("one", ago=timedelta(minutes=54))
    _never_read()

    async def run() -> tuple[list[str], HeadroomSummary, str]:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], headroom_seconds=3600)
        async with app.run_test(size=size):
            await settle_page(app)
            await settle_until(app, lambda: bool(app.sidebar.more_headroom))
            await to_the_sidebar(app)
            await settle_page(app)
            (kimi,) = app.sidebar.more_headroom
            line = app.query_one(StatusLine)
            drawn = line.render()
            assert isinstance(drawn, Content)
            at = drawn.plain.index("~80%")
            styles = {str(span.style) for span in drawn.spans if span.start <= at < span.end}
            word = drawn.plain.index("Accounts")
            words = {str(span.style) for span in drawn.spans if span.start <= word < span.end}
            assert styles and styles == words, (styles, words)
            return painted(app), kimi.headroom, drawn.plain

    after, kimi, _ = asyncio.run(run())
    assert (kimi.usable, kimi.stale, kimi.percent_left) == (2, 2, 100.0 - USED)
    assert after == ["● Accounts: ✻0 ⬢2 ~80% ⚠"], after
