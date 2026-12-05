"""Each account's Keychain item is read when something can have changed it, never on a tick (AC4).

rc b545777b kept a read for ten seconds (``KEYCHAIN_MEMO_SECONDS``), and the shell reads every
account on its two-second frame, whatever page is open: ``security`` ran once per account every
ten seconds, six times a minute each, for a value that changes only when the person signs in or
out, Claude Code renews the token, or rlx moves or removes the slot.

A read now stands until something can have changed the item:

- the app starts (a new process: nothing is kept);
- the app gains focus (the person was elsewhere, maybe signing in), or the Accounts page opens;
  focus keeps an answer the Keychain would not give (locked, refused): asked again, its unlock
  dialog takes the focus, and Cancel gives it back (KC1);
- *↻ Refresh usage*, and the home's move (``home_migration``);
- rlx's own sign-in on a slot (its window reads that slot afresh), or its removal of the slot;
- a token the item gave that cannot be used: one found expired (Claude Code may have renewed
  it) or refused (a 401) is read once more, and a renewed token is sent once. One re-read, not
  a loop: a second failure stands until the next of the above;
- a read of a login that failed (expired, refused, or none) five minutes old
  (``USAGE_MAX_AGE_SECONDS``, #799 M1): the next reader reads it once. So the service, the tray
  and an asq nobody looks at, which no focus event reaches, show a sign-in done outside rlx
  within five minutes, at one read per five minutes while it fails.

A CLI command reads each item once, however long it runs.

Counted through the ``security`` stand-in (``FakeKeychain``, tests/test_claude_keychain.py), the
clock in-process: nothing sleeps, and nothing reads the login Keychain.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import pytest
from textual import events
from textual.widgets import Button
from typer.testing import CliRunner

from aisquare.cli.app import app as cli_app
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.views.accounts import AccountsView
from aisquare.core import claude_accounts as core
from aisquare.core.store import store_session
from aisquare.models import ClaudeAccount, UsageCause
from aisquare.services import claude_accounts as service
from aisquare.services import service_host
from tests.test_claude_accounts import NOW, _installed
from tests.test_claude_keychain import (  # noqa: F401 - the fixture, by name
    POSIX_ONLY,
    FakeKeychain,
    _identity,
    _item,
    keychain,
)
from tests.test_ui_accounts import accounts_read, open_accounts, settle
from tests.test_usage_aware_accounts import _payload, _Usage

pytestmark = POSIX_ONLY  # the stand-in is a POSIX script, as /usr/bin/security is a program


@pytest.fixture
def security(keychain: FakeKeychain) -> FakeKeychain:  # noqa: F811 - the fixture imported above
    """macOS, as far as the logins go: ``security`` is the stand-in, which logs each read."""
    return keychain


def _clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The memo's clock, in-process: a failed login's read lapses by it (rc's every read
    stood ten seconds by it; 2328ff5f had none, hence ``raising=False``)."""
    clock = [1000.0]
    monkeypatch.setattr(core, "_monotonic", lambda: clock[0], raising=False)
    return clock


def _signed_in(security: FakeKeychain, count: int) -> list[ClaudeAccount]:
    """``count`` Claude Code accounts signed in, the plain one first, each login in its item."""
    accounts = [core.default_account()] + [core.create_account() for _ in range(count - 1)]
    for account in accounts:
        _identity(account, f"slot{account.slot}@example.com")
        security.login(account, f"sk-ant-oat01-{account.slot}")
    return accounts


def _endpoint(monkeypatch: pytest.MonkeyPatch, accounts: list[ClaudeAccount]) -> _Usage:
    """The usage endpoint, scripted: each account's token answers with its own figure."""
    endpoint = _Usage({f"sk-ant-oat01-{a.slot}": _payload(10.0 * a.slot) for a in accounts})
    monkeypatch.setattr(service, "_http_get", endpoint)
    return endpoint


def _reads(security: FakeKeychain, accounts: list[ClaudeAccount]) -> dict[int, int]:
    """How many times ``security`` was asked for each account's item, by number."""
    names = {core.keychain_service(account): account.slot for account in accounts}
    counts = dict.fromkeys(sorted(names.values()), 0)
    for call in security.calls():
        slot = names.get(call[call.index("-s") + 1])
        if slot is not None:
            counts[slot] += 1
    return counts


def _plus(counts: Mapping[int, int], more: int, *, only: int | None = None) -> dict[int, int]:
    return {slot: n + (more if only in (None, slot) else 0) for slot, n in counts.items()}


def _app() -> FleetApp:
    """The shell, its own timers off: the test is the clock (:func:`_a_minute`)."""
    return FleetApp(
        refresh_seconds=3600,
        headroom_seconds=3600,
        doctor=lambda: [],
        accounts=service.overview,
    )


def _signed_in_shown(app: FleetApp) -> dict[int, bool]:
    """Whether the shell's last accounts frame shows each account signed in, by number."""
    overview = app.accounts_overview
    assert overview is not None
    return {status.account.slot: status.signed_in for status in overview.accounts}


async def _a_minute(app: FleetApp, clock: list[float], view: AccountsView | None = None) -> None:
    """A minute of the shell's ticks, nothing else: thirty two-second frames, each reading the
    accounts (``refresh_data`` → ``refresh_accounts``), then the minute's headroom read and, with
    the Accounts page open, its usage tick (``refresh_readings``)."""
    for _ in range(30):
        clock[0] += 2
        app.refresh_accounts()
        await accounts_read(app)
    app.refresh_headroom()
    if view is not None:
        view.refresh_readings()
    await settle(app)


# --------------------------------------------------------------------------- the shell


@pytest.mark.parametrize("count", [1, 4])
def test_with_accounts_open_a_minute_of_ticks_reads_no_item(
    count: int, security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """THE COUNT: one read per account at start, one more as the Accounts page opens, and none
    over a minute of ticks with it open (rc: six a minute per account)."""
    clock = _clock(monkeypatch)
    accounts = _signed_in(security, count)
    endpoint = _endpoint(monkeypatch, accounts)

    async def run() -> list[dict[int, int]]:
        app = _app()
        async with app.run_test(size=(240, 40)) as pilot:
            await settle(app)
            start = _reads(security, accounts)
            view = await open_accounts(pilot)
            await settle(app)
            opened = _reads(security, accounts)
            await _a_minute(app, clock, view)
            ticked = _reads(security, accounts)
            await _a_minute(app, clock, view)
            return [start, opened, ticked, _reads(security, accounts)]

    start, opened, ticked, again = asyncio.run(run())

    assert start == dict.fromkeys(start, 1), "at start: one read per account"
    assert opened == _plus(start, 1), "the page opened: one read per account more"
    assert (ticked, again) == (opened, opened), "a minute of ticks alone reads no item"
    assert sorted(endpoint.calls) == sorted(f"sk-ant-oat01-{a.slot}" for a in accounts)


def test_the_app_gaining_focus_reads_each_item_once_and_shows_a_sign_in_done_elsewhere(
    security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Account 2 signed in from another terminal while asq was in the background: its frame
    shows it once asq has focus again, by one read of each item (rc: the next ten seconds')."""
    _clock(monkeypatch)
    plain, two = core.default_account(), core.create_account()
    _identity(plain, "one@example.com")
    security.login(plain, "sk-ant-oat01-1")
    _identity(two, "two@example.com")  # an identity, no login: signed out
    _endpoint(monkeypatch, [plain, two])

    async def run() -> list[Any]:
        app = _app()
        async with app.run_test(size=(240, 40)) as pilot:
            await settle(app)
            start, shown = _reads(security, [plain, two]), _signed_in_shown(app)
            app.post_message(events.AppBlur())  # the person went to another terminal
            await pilot.pause()
            security.login(two, "sk-ant-oat01-2")  # ... and signed account 2 in there
            app.refresh_accounts()  # a frame while away: what it shows is what asq read
            await accounts_read(app)
            away, still = _reads(security, [plain, two]), _signed_in_shown(app)
            app.post_message(events.AppFocus())  # back to asq
            await pilot.pause()
            await accounts_read(app)
            await settle(app)
            back = _reads(security, [plain, two])
            return [start, shown, away, still, back, _signed_in_shown(app)]

    start, shown, away, still, back, now_shown = asyncio.run(run())

    assert (start, shown) == ({1: 1, 2: 1}, {1: True, 2: False})
    assert (away, still) == (start, shown), "away, nothing is read again"
    assert back == {1: 2, 2: 2}, "focus: one read per account"
    assert now_shown == {1: True, 2: True}


def test_a_signed_out_slot_is_read_once_per_start_and_focus_and_the_page_shows_a_sign_in(
    security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manager's pins (#7882). A missing token is read again for itself only once its read
    is five minutes old (#799 M1, below), not on these two minutes of ticks. Account 2 signed
    out (``/logout`` kept its identity) and account 3, never signed in, are read once at
    start, never on a tick, once per focus. And where asq gets no focus events (a terminal
    outside rlx's tmux that sends none), opening the Accounts page reads every item: a
    sign-in done elsewhere shows there, by the frame after it."""
    clock = _clock(monkeypatch)
    plain, two, three = core.default_account(), core.create_account(), core.create_account()
    _identity(plain, "one@example.com")
    security.login(plain, "sk-ant-oat01-1")
    _identity(two, "two@example.com")
    accounts = [plain, two, three]
    _endpoint(monkeypatch, accounts)

    async def run() -> list[dict[int, Any]]:
        app = _app()
        async with app.run_test(size=(240, 40)) as pilot:
            await settle(app)
            start = _reads(security, accounts)
            await _a_minute(app, clock)
            ticked = _reads(security, accounts)
            app.post_message(events.AppBlur())
            await pilot.pause()
            app.post_message(events.AppFocus())
            await pilot.pause()
            await accounts_read(app)
            await settle(app)
            focused = _reads(security, accounts)
            security.login(two, "sk-ant-oat01-2")  # signed in elsewhere; no focus event comes
            await _a_minute(app, clock)
            unseen = _signed_in_shown(app)
            await open_accounts(pilot)
            app.refresh_accounts()  # the shell's next two-second frame
            await accounts_read(app)
            await settle(app)
            opened = _reads(security, accounts)
            return [start, ticked, focused, unseen, opened, _signed_in_shown(app)]

    start, ticked, focused, unseen, opened, shown = asyncio.run(run())

    assert start == {1: 1, 2: 1, 3: 1}, "at start: one read each, signed in or out"
    assert ticked == start, "a minute of ticks: none, and none again for a missing token"
    assert focused == {1: 2, 2: 2, 3: 2}, "focus: one read each"
    assert unseen == {1: True, 2: False, 3: False}, "no focus event: the frame shows what it read"
    assert opened == {1: 3, 2: 3, 3: 3}, "the page opened: one read each"
    assert shown == {1: True, 2: True, 3: False}


# --------------------------------------------------------------------------- rlx's own sign-in


def test_a_sign_in_through_rlx_reads_that_account_only(
    security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Account 3 signed in again through rlx's window (``login_fingerprint`` as it opens, then
    ``sign_in_landed`` each second, then ``complete_sign_in``), over half a minute of the
    shell's frames: the window reads account 3, and nothing reads the others."""
    clock = _clock(monkeypatch)
    accounts = _signed_in(security, 4)
    three = accounts[2]
    _endpoint(monkeypatch, accounts)
    service.overview()  # the frame at start: one read each
    start = _reads(security, accounts)

    since = service.login_fingerprint(three)  # the window opens over account 3's login
    for second in range(30):  # the person signs in, in the window
        clock[0] += 1
        if second == 20:
            security.login(three, "sk-ant-oat01-3b")
        landed = service.sign_in_landed(three, since=since)
        if second % 2:
            service.overview()  # the shell's frame
        if landed is not None:
            break
    assert landed is not None and landed.email == "slot3@example.com"
    service.complete_sign_in(three)
    service.overview()  # the frame after the page's AccountsChanged
    service.cached_usage(accounts)  # and the usage read it triggers
    end = _reads(security, accounts)

    assert {slot: n for slot, n in end.items() if slot != 3} == {
        slot: n for slot, n in start.items() if slot != 3
    }, "a sign-in on account 3 reads no other account"
    assert end[3] > start[3], "the window reads account 3 afresh"
    creds = core.credentials(three)
    assert creds is not None and creds.access_token == "sk-ant-oat01-3b"


def test_a_slot_removed_through_rlx_leaves_no_read_for_the_next_one_on_its_number(
    security: FakeKeychain,
) -> None:
    """A removal is a change to the item (the next slot on the number has the same one): the
    slot's read is dropped with it, and its number's next login is read, not the last one's.
    Another account's read stands."""
    plain, two = core.default_account(), core.create_account()
    for account in (plain, two):
        _identity(account, f"slot{account.slot}@example.com")
        security.login(account, f"sk-ant-oat01-{account.slot}")
        assert core.credentials(account) is not None
    core.remove_account(two)
    security.login(two, "sk-ant-oat01-2-next")  # the next login on number 2's item

    creds = core.credentials(two)

    assert creds is not None and creds.access_token == "sk-ant-oat01-2-next"
    assert core.credentials(plain) is not None
    assert _reads(security, [plain, two]) == {1: 1, 2: 2}, "the plain account's read stands"


def test_a_slot_added_on_a_number_another_process_freed_reads_its_own_login(
    security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Account 2 was read here, then removed by another rlx (a CLI in another terminal), which
    this process's reads were not told of: the slot this one adds on number 2 reads its item,
    not the read kept for the last one."""
    two = core.create_account()
    _identity(two, "two@example.com")
    security.login(two, "sk-ant-oat01-2")
    assert core.credentials(two) is not None
    with monkeypatch.context() as elsewhere:
        elsewhere.setattr(core, "forget_keychain_reads", lambda account=None: None)
        core.remove_account(two)  # in another process: nothing here is forgotten
    security.login(two, "sk-ant-oat01-2-next")

    again = core.create_account()
    _identity(again, "next@example.com")

    assert again.slot == 2
    creds = core.credentials(again)
    assert creds is not None and creds.access_token == "sk-ant-oat01-2-next"


def test_a_slot_discarded_through_rlx_leaves_no_read_for_the_next_one_on_its_number(
    security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An abandoned add (``discard_account``) is a change to the item as a removal is: number
    2's read here (no login) is dropped with it. Another rlx then adds number 2 and signs it
    in, which this process's reads are not told of: the login is read here, not the none kept
    for the discarded slot. No clock passes, so no failed read lapses meanwhile."""
    _clock(monkeypatch)
    two = core.create_account()
    assert core.credentials(two) is None  # read here: no login
    core.discard_account(two)
    with monkeypatch.context() as elsewhere:
        elsewhere.setattr(core, "forget_keychain_reads", lambda account=None: None)
        again = core.create_account()  # in another process: nothing here is forgotten
    _identity(again, "next@example.com")
    security.login(again, "sk-ant-oat01-2-next")

    creds = core.credentials(again)

    assert again.slot == 2
    assert creds is not None and creds.access_token == "sk-ant-oat01-2-next"
    assert _reads(security, [again]) == {2: 2}


# --------------------------------------------------------------------------- a failed read


def test_a_refused_token_reads_the_item_once_more_and_sends_the_renewed_one(
    security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code renewed account 2's token and the old one is refused (a 401): the item is
    read once more and the request sent once more, with the new token (rc: refused, for as
    long as its read stood)."""
    _clock(monkeypatch)
    two = core.create_account()
    _identity(two, "two@example.com")
    security.login(two, "sk-ant-oat01-old")
    endpoint = _Usage({"sk-ant-oat01-new": _payload(42.0)})  # the old one: 401
    monkeypatch.setattr(service, "_http_get", endpoint)
    service.overview()
    security.login(two, "sk-ant-oat01-new")  # renewed by Claude Code, in another process

    reading = service.usage(two)

    assert reading.available and reading.session_percent == 42
    assert endpoint.calls == ["sk-ant-oat01-old", "sk-ant-oat01-new"]
    assert _reads(security, [two]) == {2: 2}


def test_a_refused_token_the_item_still_holds_is_read_once_more_not_in_a_loop(
    security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The item still holds the refused token: one re-read, one request, and the refusal stands
    (no read on the next try, nor on a minute of ticks) until something can have changed it,
    or its read lapses (below)."""
    _clock(monkeypatch)
    two = core.create_account()
    _identity(two, "two@example.com")
    security.login(two, "sk-ant-oat01-refused")
    endpoint = _Usage({})  # every token: 401
    monkeypatch.setattr(service, "_http_get", endpoint)
    service.overview()

    first = service.usage(two)
    second = service.usage(two)

    assert first.cause is second.cause is UsageCause.token_rejected
    assert endpoint.calls == ["sk-ant-oat01-refused"] * 2
    assert _reads(security, [two]) == {2: 2}, "one re-read, then the refusal stands"
    core.forget_keychain_reads()  # an event: focus, the page opened, ↻ Refresh usage
    service.usage(two)
    assert _reads(security, [two]) == {2: 4}, "after an event: read, and once more on refusal"


def test_a_token_found_expired_reads_the_item_once_more(
    security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Account 2's token expired while its read stood; Claude Code had renewed it: the next
    reader reads the item once more and has the new one. Expired again, it is not asked
    again until something can have changed it, or its read lapses (below)."""
    _clock(monkeypatch)
    now = [NOW]
    monkeypatch.setattr(core, "_now", lambda: now[0])
    monkeypatch.setattr(service, "_now", lambda: now[0])
    two = core.create_account()
    _identity(two, "two@example.com")
    security.login(two, "sk-ant-oat01-first")  # expires at NOW + 7 h
    assert service.describe(two).token_state == "ok"
    security.login(two, "sk-ant-oat01-renewed", expires_in=timedelta(hours=15))
    now[0] = NOW + timedelta(hours=8)  # the first has expired

    assert service.describe(two).token_state == "ok"
    creds = core.credentials(two)
    assert creds is not None and creds.access_token == "sk-ant-oat01-renewed"
    assert _reads(security, [two]) == {2: 2}
    now[0] = NOW + timedelta(hours=16)  # the renewed one has expired too, and was not renewed
    assert service.describe(two).token_state == "expired"
    assert service.describe(two).token_state == "expired"
    assert _reads(security, [two]) == {2: 3}, "one re-read for its expiry, not one per look"


# --------------------------------------------------------------------------- no focus events


def test_a_process_with_no_focus_learns_a_login_another_process_read_from_its_row(
    security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rlx service's usage part (every minute, writing ``fleet.json``), or an asq nobody
    looks at, gets no focus event. Account 2 was signed into another login in a bare terminal:
    its kept read, still a token the endpoint takes, is served, and nothing here reads the item
    by itself. Once another rlx process has read it afresh (asq on focus or the page opened, a
    CLI command, a hand-over, rlx's sign-in) and said it in the item's row, this one reads the
    item once more at its next look (``_note_login``) and serves the new login's figure."""
    _clock(monkeypatch)
    monkeypatch.setattr(service, "LOGIN_NOTE_SECONDS", 0.0)  # each look is past its last note
    two = core.create_account()
    _identity(two, "two@example.com")
    security.login(two, "sk-ant-oat01-old")
    endpoint = _Usage({"sk-ant-oat01-old": _payload(10.0), "sk-ant-oat01-new": _payload(70.0)})
    monkeypatch.setattr(service, "_http_get", endpoint)

    def look() -> float | None:
        return service.cached_usage([two])[2].session_percent

    assert look() == 10
    security.login(two, "sk-ant-oat01-new")  # in a bare terminal: no rlx process read it
    assert (look(), look()) == (10, 10)
    assert _reads(security, [two]) == {2: 1}, "nothing here reads the item by itself"
    new = core.credentials_in(json.loads(_item("sk-ant-oat01-new")))
    assert new is not None
    seen = service.SeenLogin(token=core.login_digest(new), expires_at=new.expires_at)
    key = service._seen_key(two)
    assert key is not None
    with store_session() as store:  # another process read the item afresh, and said so here
        store.set_ui_state(key, seen.dump())

    shown = [look(), look()]

    assert shown == [10, 70], "the look that finds the row reads the item; the next serves it"
    assert _reads(security, [two]) == {2: 2}, "one read, when the row named a login it had not"
    assert endpoint.calls == ["sk-ant-oat01-old", "sk-ant-oat01-new"]


# --------------------------------------------------------------------------- the CLI


@pytest.mark.parametrize(
    "command",
    [("accounts", "list", "--usage"), ("accounts", "usage"), ("--json", "accounts", "usage")],
    ids=" ".join,
)
def test_a_cli_command_reads_each_item_once(
    command: tuple[str, ...], security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """However long the command runs: here each request takes eleven seconds (rc read the
    items again once its reads were ten seconds old)."""
    clock = _clock(monkeypatch)
    _installed(monkeypatch)
    accounts = _signed_in(security, 4)
    endpoint = _endpoint(monkeypatch, accounts)
    answer = endpoint.__call__

    def slow(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        clock[0] += 11
        return answer(url, headers, timeout)

    monkeypatch.setattr(service, "_http_get", slow)

    result = CliRunner().invoke(cli_app, list(command))

    assert result.exit_code == 0, result.output
    assert len(endpoint.calls) == 4
    assert _reads(security, accounts) == {1: 1, 2: 1, 3: 1, 4: 1}


# --------------------------------------------------------------------------- a failed login lapses

FAILED = ["expired", "refused", "signed out"]
LAPSE_TICKS = int(service.USAGE_MAX_AGE_SECONDS // 60)
"""How many of the service's one-minute ticks a failed login's read stands: five."""


def _failing(
    failed: str, security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[ClaudeAccount], _Usage, list[datetime]]:
    """Accounts 1 and 2, account 2's login ``failed``: expired (eight hours on), refused by the
    endpoint (a 401), or none (signed out). The wall clock is the test's (``now``)."""
    now = [NOW + timedelta(hours=8) if failed == "expired" else NOW]
    monkeypatch.setattr(core, "_now", lambda: now[0])
    monkeypatch.setattr(service, "_now", lambda: now[0])
    accounts = _signed_in(security, 2)
    one, two = accounts
    security.login(one, "sk-ant-oat01-1", expires_in=timedelta(days=2))
    if failed == "expired":
        security.login(two, "sk-ant-oat01-2")  # expired at NOW + 7 h
    elif failed == "signed out":
        security.put(core.keychain_service(two), exit=44)  # no item: /logout, or never in
    endpoint = _Usage(
        {
            "sk-ant-oat01-1": _payload(10.0, resets_at=NOW + timedelta(days=2)),
            "sk-ant-oat01-2-new": _payload(20.0, resets_at=NOW + timedelta(days=2)),
        }
    )
    monkeypatch.setattr(service, "_http_get", endpoint)
    return accounts, endpoint, now


def _sign_in_elsewhere(security: FakeKeychain, account: ClaudeAccount) -> None:
    """``account`` signed in again in a bare terminal: no rlx process read it or said it."""
    security.login(account, "sk-ant-oat01-2-new", expires_in=timedelta(days=2))


@pytest.mark.parametrize("failed", FAILED)
def test_the_service_shows_a_sign_in_done_elsewhere_within_one_lapse_of_a_failed_login(
    failed: str, security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#799 M1, in the reviewer's order. Account 2's login failed (expired, refused by the
    endpoint, or signed out) and had its one re-read. The service's usage part runs every
    minute (the tray shows what it says); it gets no focus event. Fifteen minutes on, the
    person signs account 2 in again in a bare terminal: the service says it ok within one
    lapse (``USAGE_MAX_AGE_SECONDS``) of that, and while it failed its item was read once per
    lapse, never once a tick. At 2328ff5f it stayed failed for good, two reads in all; at rc
    it was read on every tick."""
    clock = _clock(monkeypatch)
    accounts, _, now = _failing(failed, security, monkeypatch)
    part = service_host.UsagePart(out_of_reach=lambda: False)
    part.start_part()

    def tick() -> str:
        clock[0] += 60
        now[0] += timedelta(seconds=60)
        detail = part.tick_part().detail
        assert detail is not None
        return detail

    said = [tick()]
    first = _reads(security, accounts)
    said += [tick() for _ in range(15)]
    failing = _reads(security, accounts)
    _sign_in_elsewhere(security, accounts[1])  # just after a lapse's read: the longest wait
    ok = ["2 usable" in line for line in (tick() for _ in range(10))]
    end = _reads(security, accounts)

    assert not any("2 usable" in line for line in said), "failed until the sign-in"
    if failed != "signed out":
        assert all("1 to sign in" in line for line in said)
    assert True in ok and ok.index(True) < LAPSE_TICKS, "ok within one lapse of the sign-in"
    assert all(ok[ok.index(True) :]), "and ok from then on"
    assert first == {1: 1, 2: 1 if failed == "signed out" else 2}, "a read, and its one re-read"
    assert failing == _plus(first, 15 // LAPSE_TICKS, only=2), "one read per lapse, not per tick"
    assert end == _plus(failing, 1, only=2), "one read found the sign-in; its login then stands"


def test_a_locked_keychain_is_not_asked_again_by_the_lapse(
    security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read the Keychain would not give (locked) is no failed login: it stands past the lapse
    until the person says (the page opened, *↻ Refresh usage*: focus keeps it, below), as
    before. In a desktop session each ask of a locked Keychain puts its unlock dialog up (r24
    1), so a lapse would put it up every five minutes. Fifteen minutes of the service's ticks
    read account 2's item once."""
    clock = _clock(monkeypatch)
    monkeypatch.setattr(core, "_now", lambda: NOW)
    monkeypatch.setattr(service, "_now", lambda: NOW)
    accounts = _signed_in(security, 2)
    security.put(
        core.keychain_service(accounts[1]), exit=36, stderr="User interaction is not allowed."
    )
    _endpoint(monkeypatch, accounts)
    part = service_host.UsagePart(out_of_reach=lambda: False)
    part.start_part()

    for _ in range(16):
        clock[0] += 60
        part.tick_part()

    assert _reads(security, accounts) == {1: 1, 2: 1}


# --------------------------------------------------------------------------- the focus, and a
# Keychain that would not say (KC1)

WOULD_NOT_SAY = {
    "locked": (36, "User interaction is not allowed."),
    "user canceled": (128, "User canceled the operation."),
    "refused": (51, "The user name or passphrase you entered is not correct."),
}
"""``security``'s exit and words for each answer the store would not give: locked with no
dialog to unlock it, the unlock dialog cancelled, Deny on the item's access prompt."""


@pytest.mark.parametrize("answer", list(WOULD_NOT_SAY))
def test_a_locked_or_refused_keychain_is_not_asked_again_on_focus_in(
    answer: str, security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RR1 (MAJOR 3): each ask of a locked Keychain puts its unlock dialog up, which takes the
    focus; its Cancel gives it back. At rc 338eb545 each focus-in dropped every kept read,
    refusals too, and asked again: the dialog came back at once, once per slot, for anyone
    whose login Keychain stays locked. Account 2's item answers ``answer``: two rounds of the
    focus going and coming back ask it nothing more, while account 1's login is read again on
    each focus-in. The person's own word asks it again, once: the Accounts page opened, and
    *↻ Refresh usage* (which its row says) once the Keychain is unlocked, whose next frame
    shows account 2 signed in."""
    _clock(monkeypatch)
    accounts = _signed_in(security, 2)
    two = accounts[1]
    code, said = WOULD_NOT_SAY[answer]
    security.put(core.keychain_service(two), exit=code, stderr=said)
    _endpoint(monkeypatch, accounts)

    async def run() -> list[Any]:
        app = _app()
        async with app.run_test(size=(240, 40)) as pilot:

            async def focus_out_and_in() -> dict[int, int]:
                app.post_message(events.AppBlur())  # the unlock dialog took the focus...
                await pilot.pause()
                app.post_message(events.AppFocus())  # ...and its Cancel gave it back
                await pilot.pause()
                await accounts_read(app)
                await settle(app)
                return _reads(security, accounts)

            await settle(app)
            start = _reads(security, accounts)
            focused = [await focus_out_and_in(), await focus_out_and_in()]
            view = await open_accounts(pilot)
            opened = _reads(security, accounts)
            on_page = await focus_out_and_in()
            security.login(two, "sk-ant-oat01-2")  # unlocked, or let in, in Keychain Access
            unlocked = await focus_out_and_in()
            await pilot.click(view.query_one("#usage-refresh", Button))
            await settle(app)
            app.refresh_accounts()  # the next frame
            await accounts_read(app)
            await settle(app)
            refreshed = _reads(security, accounts)
            return [start, focused, opened, on_page, unlocked, refreshed, _signed_in_shown(app)]

    start, focused, opened, on_page, unlocked, refreshed, shown = asyncio.run(run())

    assert start == {1: 1, 2: 1}
    assert focused == [{1: 2, 2: 1}, {1: 3, 2: 1}], "focus-in: account 1 read, account 2 not"
    assert opened == {1: 4, 2: 2}, "the page opened: the person's word, one read each"
    assert on_page == {1: 5, 2: 2}, "the page open, focus-in asks account 2 nothing either"
    assert unlocked == {1: 6, 2: 2}, "its answer stands until the person says"
    assert refreshed == {1: 7, 2: 3}, "↻ Refresh usage: one read each"
    assert shown == {1: True, 2: True}


@pytest.mark.parametrize("answer", list(WOULD_NOT_SAY))
def test_a_refusal_read_as_the_focus_comes_back_stands_after_it(
    answer: str, security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dialog's Cancel gives the focus back while its read is in flight, so the focus-in's
    forget can come before the answer is kept. A locked or refused answer is kept all the
    same, or the frame the focus-in asks for put the dialog straight back up; a login read in
    flight is not kept, so that frame reads the login again (as a forced refresh's forget
    does, tests/test_claude_keychain.py)."""
    one, two = _signed_in(security, 2)
    code, said = WOULD_NOT_SAY[answer]
    security.put(core.keychain_service(two), exit=code, stderr=said)
    ask = core._ask_keychain

    def focus_back_meanwhile(name: str, account: str) -> core.KeychainRead:
        read = ask(name, account)
        core.forget_keychain_logins()  # the focus came back as the dialog went
        return read

    monkeypatch.setattr(core, "_ask_keychain", focus_back_meanwhile)
    first = core.stored_login(one), core.stored_login(two)
    monkeypatch.setattr(core, "_ask_keychain", ask)
    again = core.stored_login(one), core.stored_login(two)

    assert first[1].unreadable is not None and first[1].problem == again[1].problem
    assert again[0].credentials is not None
    assert _reads(security, [one, two]) == {1: 2, 2: 1}


@pytest.mark.parametrize("failed", FAILED)
def test_an_asq_with_no_focus_shows_a_sign_in_done_elsewhere_within_one_lapse_of_a_failed_login(
    failed: str, security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#799 M1 in an asq that gets no focus event (nobody looks at it, or its terminal sends
    none), in the same order, over its two-second frames and its minute's headroom read: the
    dot's ⚠ counts account 2 until within one lapse of the sign-in, and its item is read once
    per lapse, not once a frame. With focus it is at once (above)."""
    clock = _clock(monkeypatch)
    accounts, _, now = _failing(failed, security, monkeypatch)

    async def minute(app: FleetApp) -> int:
        await _a_minute(app, clock)
        now[0] += timedelta(seconds=60)
        headroom = app.sidebar.headroom
        assert headroom is not None
        return headroom.needs_login

    async def run() -> list[Any]:
        app = _app()
        async with app.run_test(size=(240, 40)):
            await settle(app)
            first = _reads(security, accounts)
            said = [await minute(app) for _ in range(15)]
            failing = _reads(security, accounts)
            _sign_in_elsewhere(security, accounts[1])  # just after a lapse's read
            after = [await minute(app) for _ in range(7)]
            return [first, said, failing, after, _reads(security, accounts)]

    first, said, failing, after, end = asyncio.run(run())

    assert said == [1] * 15, "the dot's ⚠: account 2 to sign in, until the sign-in"
    ok = [n == 0 for n in after]
    assert True in ok and ok.index(True) < LAPSE_TICKS, "ok within one lapse of the sign-in"
    assert all(ok[ok.index(True) :])
    assert first == {1: 1, 2: 1 if failed == "signed out" else 2}, "a read, and its one re-read"
    assert failing == _plus(first, 15 // LAPSE_TICKS, only=2), (
        "one read per lapse, over 450 two-second frames and 15 headroom reads"
    )
    assert end == _plus(failing, 1, only=2), "one read found the sign-in; its login then stands"


def test_a_token_refused_once_that_then_works_is_not_read_again_every_lapse(
    security: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review of be7a2d2a (n1), in its probe's shape: account 2's token is refused once (a
    401), then taken. Its kept read was marked asked again for, so it read as failed and was
    read again every five minutes until an event: 8 reads in 31 minutes of the service's
    ticks. A token the endpoint takes drops that mark: 3 reads. They are the first, its one
    re-read for the 401, and one lapse, at the tick the service asks the endpoint again (the
    refusal it keeps is as old as the read then), whose answer drops the mark. None in the 25
    minutes after."""
    clock = _clock(monkeypatch)
    accounts, endpoint, now = _failing("refused", security, monkeypatch)
    answer = endpoint.__call__

    def refused_once(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        said = answer(url, headers, timeout)
        if headers["Authorization"].endswith("sk-ant-oat01-2"):  # refused once, then taken
            endpoint.by_token["sk-ant-oat01-2"] = _payload(20.0, resets_at=NOW + timedelta(days=2))
        return said

    monkeypatch.setattr(service, "_http_get", refused_once)
    part = service_host.UsagePart(out_of_reach=lambda: False)
    part.start_part()

    said: list[str] = []
    reads: list[dict[int, int]] = []
    for _ in range(31):
        clock[0] += 60
        now[0] += timedelta(seconds=60)
        detail = part.tick_part().detail
        assert detail is not None
        said.append(detail)
        reads.append(_reads(security, accounts))

    taken = next(tick for tick, line in enumerate(said) if "2 usable" in line)
    assert taken == LAPSE_TICKS + 1, "the refusal the service keeps, then the token taken"
    assert all("2 usable" in line for line in said[taken:])
    assert reads[0] == {1: 1, 2: 2}, "the read, and its one re-read for the 401"
    assert reads[taken] == {1: 1, 2: 3}, "one lapse, at the tick the token is taken"
    assert reads[-1] == reads[taken], "taken: not read again, in the 25 minutes after"
