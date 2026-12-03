"""A Kimi-backed Claude Code slot where rlx reasons about quota, models and cost (KIMI A2).

A Kimi-backed slot is a managed Claude Code slot whose marker records a ``provider`` (A1's seam,
``core.agent_adapters.claude_provider``). Each part here has the control that would catch it
reading the slot as an Anthropic account:

- **Usage.** ``/usages`` is asked with the slot's key and read into its 5-hour, weekly and monthly
  windows; a refusal is the plain note, never Anthropic's numbers or a 0 % nobody read.
- **Limits.** Kimi's three quota messages, as Claude Code hands them to ``StopFailure`` (measured
  against a stand-in on 2026-12-02: ``API Error: Request rejected (429) · You've reached your
  5-hour usage limit. …``), park the row ``limited`` with a reset; a hand-over stays within the
  provider, and with no Kimi slot to go to the row waits.
- **Automatic selection.** A new Kimi slot is out of it until ``accounts enable``; a flag, a
  binding and a default use it.
- **Models and effort.** Only Kimi ids reach a Kimi slot, thinking on; an Anthropic id is refused.
- **Cost.** Kimi models are never priced, least of all at Claude's prices: included in the plan.
- **Doctor.** One row per Kimi slot.

Keys are fake (``sk-kimi-test-…``); nothing here reaches Kimi.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core import harness, pricing
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.core.agent_adapters.claude_code import ClaudeCodeAdapter
from aisquare.core.agent_adapters.claude_usage import scan
from aisquare.core.store import store_session
from aisquare.models import ClaudeAccount, ClaudeUsage, ProjectInfo, UsageCause
from aisquare.services import claude_accounts as service
from aisquare.services import hooks as hooks_service
from aisquare.services import team as team_service
from tests.test_claude_accounts import NOW
from tests.test_usage_aware_accounts import (
    _events,
    _fleet_row,
    _payload,
    _session,
    _settings,
    _slot,
    _state,
    _Usage,
)

#: Kimi's three quota messages as Claude Code 2.1.335 gave them to ``StopFailure`` as
#: ``last_assistant_message``, run against a stand-in answering every request with Kimi's
#: HTTP 429 body (``{"type":"error","error":{"type":"exceeded_current_quota_error",
#: "message":…}}``) on 2026-12-02; the texts are Kimi's error reference's.
_TAIL = (
    " To continue now, purchase extra usage or upgrade your plan: "
    "https://www.kimi.com/membership/subscription?tab=quota"
)
KIMI_5H = (
    "API Error: Request rejected (429) · You've reached your 5-hour usage limit. Your quota "
    "will reset when the current 5-hour window ends." + _TAIL
)
KIMI_WEEK = (
    "API Error: Request rejected (429) · You've reached your weekly (7-day) usage limit. Your "
    "quota will reset when the current 7-day window ends." + _TAIL
)
KIMI_MONTH = (
    "API Error: Request rejected (429) · You've reached your monthly usage limit for this "
    "billing cycle. Your quota will be refreshed in the next cycle." + _TAIL
)
#: The rest of that run's StopFailure payload, as it came (the error is ``rate_limit``).
STOP_FAILURE = {
    "hook_event_name": "StopFailure",
    "error": "rate_limit",
    "effort": {"level": "high"},
}


# --------------------------------------------------------------------------- helpers


def _kimi_slot(name: str, *, model: str = "k3.1-pro", auto: bool = False) -> ClaudeAccount:
    """A managed Claude Code slot backed by Kimi, as A1's add makes it: the marker's ``provider``
    and a 0600 key file holding a fake key ``sk-kimi-test-<name>``."""
    account = core.create_account()
    marker = account.config_dir / core.MARKER
    data = json.loads(marker.read_text(encoding="utf-8"))
    data[claude_provider.MARKER_FIELD] = claude_provider.marker_record("global", model)
    if auto:
        data[claude_kimi.AUTO_FIELD] = True
    marker.write_text(json.dumps(data), encoding="utf-8")
    key = account.config_dir / claude_provider.KEY_FILE
    key.write_text(f"sk-kimi-test-{name}\n", encoding="utf-8")
    key.chmod(0o600)
    return account


class _Kimi:
    """A scripted Kimi endpoint: ``/usages`` and ``/models`` answers by key, every request kept
    (url, key) to show where the key went."""

    def __init__(
        self,
        usages: Mapping[str, dict[str, Any] | int] | None = None,
        models: Mapping[str, dict[str, Any] | int] | None = None,
    ) -> None:
        self.usages = dict(usages or {})
        self.models = dict(models or {})
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        key = headers["Authorization"].removeprefix("Bearer ")
        self.calls.append((url, key))
        table = self.usages if url.endswith("/usages") else self.models
        answer = table.get(key, 401)
        if isinstance(answer, int):
            return answer, b'{"error":"unauthorized"}'
        return 200, json.dumps(answer).encode()


def _usages(
    five: float, *, week: float | None = None, month: float = 0.1, now: datetime = NOW
) -> dict[str, Any]:
    """``/usages`` as Kimi Code CLI's reader parses it (``managed-usage.ts``)."""
    usages: dict[str, Any] = {
        "limit_5h": {"used_ratio": five, "reset_time": (now + timedelta(hours=2)).isoformat()},
        "limit_month_total": {
            "used_ratio": month,
            "reset_time": (now + timedelta(days=20)).isoformat(),
        },
        "limit_month_code": {"used_ratio": month / 2, "reset_time": None},
    }
    if week is not None:
        usages["limit_7d"] = {
            "used_ratio": week,
            "reset_time": int((now + timedelta(days=3)).timestamp()),
        }
    return {"usages": usages, "boosterWallet": {"balance": {"type": "BOOSTER", "amount": 0}}}


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectInfo:
    from aisquare.core.orchestrator import team_project

    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    project = team_project(root)
    with store_session() as store:
        store.onboard_project(project)
    return project


# --------------------------------------------------------------------------- usage


def test_usages_reads_the_5_hour_weekly_and_monthly_windows_with_their_resets(
    fake_home: Path,
) -> None:
    account = _kimi_slot("a")
    provider = claude_provider.provider_of(account)
    assert provider is not None
    kimi = _Kimi({"sk-kimi-test-a": _usages(0.4, week=0.25, month=0.6)})

    reading = claude_kimi.usage(provider, now=NOW, fetch=kimi)

    assert reading.available and reading.cause is None
    assert [(w.name, w.minutes) for w in reading.windows] == [
        ("session", 300),
        ("week", 10080),
        ("month", 43200),
    ]
    assert reading.window("session").used_percent == pytest.approx(40.0)  # type: ignore[union-attr]
    assert reading.window("week").used_percent == pytest.approx(25.0)  # type: ignore[union-attr]
    # The fuller of the month's two keys (its total quota, its coding share).
    assert reading.window("month").used_percent == pytest.approx(60.0)  # type: ignore[union-attr]
    assert reading.window("session").resets_at == NOW + timedelta(hours=2)  # type: ignore[union-attr]
    assert reading.window("week").resets_at == NOW + timedelta(days=3)  # type: ignore[union-attr]
    assert reading.limiting is not None and reading.limiting.name == "month"
    # The key went to Kimi's endpoint for its region, and only there.
    assert kimi.calls == [("https://api.kimi.ai/coding/v1/usages", "sk-kimi-test-a")]


def test_a_new_plan_has_no_week_and_a_refusal_is_the_plain_note_never_a_false_zero(
    fake_home: Path,
) -> None:
    account = _kimi_slot("a")
    provider = claude_provider.provider_of(account)
    assert provider is not None

    new_plan = claude_kimi.usage(provider, now=NOW, fetch=_Kimi({"sk-kimi-test-a": _usages(0.1)}))
    assert [w.name for w in new_plan.windows] == ["session", "month"]  # no weekly limit

    for status in (401, 403, 404):
        refused = claude_kimi.usage(provider, now=NOW, fetch=_Kimi({"sk-kimi-test-a": status}))
        assert not refused.available and refused.windows == ()
        assert refused.cause is UsageCause.not_reported
        assert refused.reason == "Kimi reports usage to its own CLI only"
        assert refused.ranked_percent is None  # ranks nowhere, never as 0 % used
    # An answer with no window it knows is the same note, not a reading of 0 %.
    empty = claude_kimi.usage(provider, now=NOW, fetch=_Kimi({"sk-kimi-test-a": {"usages": {}}}))
    assert empty.cause is UsageCause.not_reported and empty.windows == ()
    # The control: a reading with a window is one, at its figure.
    assert new_plan.available and new_plan.ranked_percent == pytest.approx(10.0)


def test_the_claude_code_slot_reads_a_kimi_slot_from_kimi_and_an_anthropic_one_as_before(
    fake_home: Path,
) -> None:
    kimi_slot = _kimi_slot("a")
    anthropic = _slot("work@example.com", "tok-work")
    asked: list[str] = []

    def fetch(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        asked.append(url)
        if url.endswith("/usages"):
            return 200, json.dumps(_usages(0.3)).encode()
        return 200, json.dumps(_payload(20)).encode()

    kimi_reading = core.kind(kimi_slot.agent).usage(kimi_slot, now=NOW, fetch=fetch)
    anthropic_reading = core.kind(anthropic.agent).usage(anthropic, now=NOW, fetch=fetch)

    assert [w.name for w in kimi_reading.windows] == ["session", "month"]
    assert anthropic_reading.window("session").used_percent == 20  # type: ignore[union-attr]
    assert asked == ["https://api.kimi.ai/coding/v1/usages", core.USAGE_URL]


def test_accounts_usage_shows_the_kimi_windows_or_the_plain_note(
    fake_home: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    _kimi_slot("a")
    _kimi_slot("b")
    now = datetime.now(tz=UTC)
    kimi = _Kimi(
        {"sk-kimi-test-a": _usages(0.4, week=0.25, month=0.6, now=now), "sk-kimi-test-b": 401}
    )
    monkeypatch.setattr(service, "_http_get", kimi)

    result = runner.invoke(app, ["accounts", "usage", "--refresh"])

    assert result.exit_code == 0, result.output
    text = " ".join(result.output.split())
    assert "session 40%" in text and "week 25%" in text and "month 60%" in text
    assert "Kimi reports usage to its own CLI only" in text
    assert "its limits come from the errors its sessions hit" in text
    assert "month 60% · resets in 19d" in text and "· limits" in text
    kimi_rows = text[text.index("Kimi Code key") :]
    assert "Log in" not in kimi_rows  # not a login problem: nothing to log in to


def test_a_kimi_reading_is_cached_under_a_digest_of_its_key_never_the_key(
    fake_home: Path,
) -> None:
    account = _kimi_slot("a")
    kimi = _Kimi({"sk-kimi-test-a": _usages(0.4)})

    first = service.cached_usage([account], fetch=kimi)
    again = service.cached_usage([account], fetch=kimi)

    assert first[account.slot].available and again[account.slot].available
    assert len(kimi.calls) == 1  # the second read is the cache's
    fingerprint = core.provider_fingerprint(account)
    assert fingerprint is not None and "sk-kimi-test-a" not in fingerprint
    assert fingerprint == core.kind(account.agent).login_fingerprint(account)  # one digest
    with store_session() as store:
        dump = "\n".join(store._conn.iterdump())  # type: ignore[attr-defined]
    assert "sk-kimi-test-a" not in dump


# --------------------------------------------------------------------------- limits


@pytest.mark.parametrize(
    ("message", "window", "bound"),
    [
        (KIMI_5H, "session", timedelta(hours=5)),
        (KIMI_WEEK, "weekly", timedelta(days=7)),
        (KIMI_MONTH, "monthly", None),
    ],
)
def test_kimis_three_limit_messages_read_for_their_window_and_reset(
    message: str, window: str, bound: timedelta | None
) -> None:
    notice = core.parse_limit_notice(message, now=NOW)
    assert notice is not None and notice.window == window
    # The message names no time: the most the window can still run, a month none.
    assert notice.resets_at == (NOW + bound if bound is not None else None)

    # A reading on record says when its window resets: that is the reset.
    reading = ClaudeUsage(
        available=True,
        windows=claude_kimi.windows_in(_usages(1.0, week=1.0, month=1.0)),
    )
    read = core.parse_limit_notice(message, now=NOW, reading=reading)
    expected = {
        "session": NOW + timedelta(hours=2),
        "weekly": NOW + timedelta(days=3),
        "monthly": NOW + timedelta(days=20),
    }[window]
    assert read is not None and read.window == window and read.resets_at == expected


def test_throttles_and_claude_codes_own_notices_are_not_read_as_kimi_quotas() -> None:
    for transient in (
        "API Error: Request rejected (429) · You've reached your concurrent request limit.",
        "API Error: Request rejected (429) · We're receiving too many requests at the moment.",
        "API Error: Request rejected (429) · The engine is currently overloaded",
    ):
        assert claude_kimi.limit_window(transient) is None
        assert core.parse_limit_notice(transient, now=NOW) is None
    # Claude Code's own wording is read as it always was (the Anthropic path is untouched).
    own = core.parse_limit_notice("You've hit your session limit · resets 3pm (UTC)", now=NOW)
    assert own is not None and own.window == "session"


@pytest.mark.parametrize("message", [KIMI_5H, KIMI_WEEK])
def test_a_kimi_limit_parks_the_row_limited_with_its_reset_through_stop_failure(
    fake_home: Path,
    work: ProjectInfo,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    message: str,
) -> None:
    monkeypatch.setattr(team_service, "_nudge_manager", lambda project_id, *, reason, board: None)
    started: list[list[str]] = []
    monkeypatch.setattr(hooks_service, "_detach", lambda argv: started.append(list(argv)))
    kimi_slot = _kimi_slot("a")
    _session(work, "sess-kimi")
    _fleet_row(work, "agt_kimi", "coder-kimi", "sess-kimi")
    with store_session() as store:
        row = store.fleet_agent_for_session("sess-kimi")
        assert row is not None
        store.upsert_fleet_agent(row.model_copy(update={"account_slot": kimi_slot.slot}))
    before = datetime.now(tz=UTC)  # the hook's clock
    payload = {**STOP_FAILURE, "session_id": "sess-kimi", "cwd": str(work.root)}
    payload["last_assistant_message"] = message

    result = runner.invoke(app, ["hook", "stop-failure"], input=json.dumps(payload))

    assert result.exit_code == 0
    state, resets = _state("sess-kimi")
    assert state == "limited" and resets is not None
    window = "session" if message == KIMI_5H else "weekly"
    bound = timedelta(hours=5) if window == "session" else timedelta(days=7)
    assert before + bound - timedelta(minutes=1) <= resets <= datetime.now(tz=UTC) + bound
    # The limit mark keeps the slot out of every pick until then.
    marks = service.limit_marks(now=before)
    assert [m.window for m in marks.get(kimi_slot.slot, [])] == [window]
    # No other Kimi slot: no hand-over started, the row waits for its reset.
    assert started == []
    assert [kind for kind, _ in _events(work)].count("limited") == 1


def test_a_monthly_kimi_limit_parks_the_row_with_no_reset_and_the_reading_gives_one(
    fake_home: Path, work: ProjectInfo, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(team_service, "_nudge_manager", lambda project_id, *, reason, board: None)
    monkeypatch.setattr(hooks_service, "_detach", lambda argv: None)
    now = datetime.now(tz=UTC)
    monkeypatch.setattr(core, "_now", lambda: now)  # the hook's clock and the cache's agree
    monkeypatch.setattr(service, "_now", lambda: now)
    kimi_slot = _kimi_slot("a")
    # A reading on record for the slot (taken a moment ago): its month resets in 20 days.
    service.cached_usage([kimi_slot], fetch=_Kimi({"sk-kimi-test-a": _usages(0.9, now=now)}))
    _session(work, "sess-kimi")
    _fleet_row(work, "agt_kimi", "coder-kimi", "sess-kimi")
    with store_session() as store:
        row = store.fleet_agent_for_session("sess-kimi")
        assert row is not None
        store.upsert_fleet_agent(row.model_copy(update={"account_slot": kimi_slot.slot}))
    payload = {**STOP_FAILURE, "session_id": "sess-kimi", "cwd": str(work.root)}
    payload["last_assistant_message"] = KIMI_MONTH

    assert runner.invoke(app, ["hook", "stop-failure"], input=json.dumps(payload)).exit_code == 0

    state, resets = _state("sess-kimi")
    assert state == "limited"
    assert resets is not None and abs(resets - (now + timedelta(days=20))) < timedelta(seconds=5)


def _kimi_and_anthropic(fetch_room: bool = True) -> tuple[ClaudeAccount, ...]:
    anthropic_a = _slot("work@example.com", "tok-work")
    anthropic_b = _slot("home@example.com", "tok-home")
    kimi_a = _kimi_slot("a", auto=True)
    kimi_b = _kimi_slot("b", auto=True)
    return anthropic_a, anthropic_b, kimi_a, kimi_b


def _room(**percents: float) -> Any:
    """One fetch for both providers: Anthropic's payload by token, Kimi's by key."""
    anthropic = _Usage(
        {token: _payload(percent) for token, percent in percents.items() if token.startswith("tok")}
    )
    kimi = _Kimi(
        {
            f"sk-kimi-test-{name.removeprefix('kimi_')}": _usages(percent / 100)
            for name, percent in percents.items()
            if name.startswith("kimi_")
        }
    )

    def fetch(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        return kimi(url, headers, timeout) if "kimi" in url else anthropic(url, headers, timeout)

    return fetch


def test_a_kimi_row_hands_over_only_to_a_kimi_slot_with_headroom(
    fake_home: Path, work: ProjectInfo
) -> None:
    _anthropic_a, _anthropic_b, kimi_a, kimi_b = _kimi_and_anthropic()
    # The Anthropic accounts are emptier: still never the target of a Kimi session.
    fetch = _room(**{"tok-work": 1, "tok-home": 2, "kimi_a": 99, "kimi_b": 30})

    choice = service.choose_for_handover(
        role="coder", project=work, exclude=(kimi_a.slot,), automatic=True, fetch=fetch
    )

    assert choice.account is not None and choice.account.slot == kimi_b.slot
    assert service.somewhere_to_hand_over(kimi_a.slot)

    # With the other Kimi slot full too, nothing: the row waits (no Anthropic account taken).
    full = _room(**{"tok-work": 1, "tok-home": 2, "kimi_a": 99, "kimi_b": 97})
    none = service.choose_for_handover(
        role="coder", project=work, exclude=(kimi_a.slot,), automatic=True, fetch=full
    )
    assert none.account is None
    # By hand too, the least bad answer is the full Kimi slot, never an Anthropic account.
    by_hand = service.choose_for_handover(
        role="coder", project=work, exclude=(kimi_a.slot,), fetch=full
    )
    assert by_hand.account is not None and by_hand.account.slot == kimi_b.slot


def test_an_anthropic_row_never_goes_to_a_kimi_slot_nor_a_kimi_row_to_an_anthropic_one(
    fake_home: Path, work: ProjectInfo
) -> None:
    anthropic_a, anthropic_b, kimi_a, kimi_b = _kimi_and_anthropic()
    # The Kimi slots are emptier: still never the target of an Anthropic session.
    fetch = _room(**{"tok-work": 99, "tok-home": 98, "kimi_a": 1, "kimi_b": 1})

    anthropic_row = service.choose_for_handover(
        role="coder", project=work, exclude=(anthropic_a.slot,), fetch=fetch
    )
    assert anthropic_row.account is not None
    assert anthropic_row.account.slot == anthropic_b.slot  # the least bad of ITS provider

    # `--to` names the account (the flag rung); the switch refuses the crossing itself, before
    # anything stops (A3's `account_provider.crossing`, tests/test_kimi_fleet.py), and says so.
    from aisquare.services import account_provider

    to_kimi = service.choose_for_handover(
        str(kimi_b.slot), role="coder", project=work, exclude=(anthropic_a.slot,), fetch=fetch
    )
    assert to_kimi.account is not None and to_kimi.source == "flag"
    said = account_provider.crossing(anthropic_a.agent, anthropic_a.slot, to_kimi.account)
    assert said is not None and "cannot move between model providers" in said
    to_anthropic = service.choose_for_handover(
        str(anthropic_b.slot), role="coder", project=work, exclude=(kimi_a.slot,), fetch=fetch
    )
    assert to_anthropic.account is not None
    assert account_provider.crossing(kimi_a.agent, kimi_a.slot, to_anthropic.account) is not None
    # The control: `--to` within the provider is the flag rung, as always.
    assert (
        service.choose_for_handover(
            str(kimi_b.slot), role="coder", project=work, exclude=(kimi_a.slot,), fetch=fetch
        ).source
        == "flag"
    )

    # With only Anthropic accounts besides it, a Kimi row has nowhere to go: it waits.
    only_one_kimi = [kimi_b]
    service.set_disabled(str(only_one_kimi[0].slot), True)
    assert not service.somewhere_to_hand_over(kimi_a.slot)
    assert service.somewhere_to_hand_over(anthropic_a.slot)  # and the reverse still has one
    blind = service.choose_for_handover(
        role="coder", project=work, exclude=(kimi_a.slot,), fetch=fetch
    )
    assert blind.account is None or claude_provider.is_kimi(blind.account)


def _park(
    work: ProjectInfo, runner: CliRunner, session: str, slot: int, message: str = KIMI_5H
) -> None:
    """A session on ``slot`` that hit Kimi's limit, through the hook: the slot's limit mark."""
    _session(work, session)
    _fleet_row(work, f"agt_{session}", f"coder-{session}", session)
    with store_session() as store:
        row = store.fleet_agent_for_session(session)
        assert row is not None
        store.upsert_fleet_agent(row.model_copy(update={"account_slot": slot}))
    payload = {**STOP_FAILURE, "session_id": session, "cwd": str(work.root)}
    payload["last_assistant_message"] = message
    assert runner.invoke(app, ["hook", "stop-failure"], input=json.dumps(payload)).exit_code == 0


def test_with_usages_refused_an_unmarked_opted_in_kimi_slot_has_room(
    fake_home: Path, work: ProjectInfo, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester's blocker 2 (board seq 31235): /usages refuses both Kimi keys, so Kimi's
    limits come from its errors alone. A Kimi row's automatic hand-over and a switch by hand
    with no --to both take the other opted-in Kimi slot, which has no limit mark, never the
    whole order's Anthropic rank 1; once that slot is marked too, neither moves it and the hook
    starts no hand-over that could only refuse."""
    monkeypatch.setattr(team_service, "_nudge_manager", lambda project_id, *, reason, board: None)
    monkeypatch.setattr(hooks_service, "_detach", lambda argv: None)
    anthropic = _slot("work@example.com", "tok-work")  # rank 1 of the whole order
    kimi_a = _kimi_slot("a", auto=True)
    kimi_b = _kimi_slot("b", auto=True)
    anthropic_usage = _Usage({"tok-work": _payload(5)})

    def refused(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        if "kimi" in url:
            return 401, b'{"error":{"type":"invalid_authentication_error"}}'
        return anthropic_usage(url, headers, timeout)

    for automatic in (True, False):
        choice = service.choose_for_handover(
            role="coder", project=work, exclude=(kimi_a.slot,), automatic=automatic, fetch=refused
        )
        assert choice.account is not None and choice.account.slot == kimi_b.slot, choice.notes
        assert any("no limit mark: counted as having room" in note for note in choice.notes)
    assert service.somewhere_to_hand_over(kimi_a.slot)

    # kimi_b hits its 5-hour limit: it has a mark, and no room.
    _park(work, runner, "sess-b", kimi_b.slot)
    for automatic in (True, False):
        none = service.choose_for_handover(
            role="coder", project=work, exclude=(kimi_a.slot,), automatic=automatic, fetch=refused
        )
        assert none.account is None, (automatic, none.notes)  # not the Anthropic rank 1
    # The hook agrees with the chooser: nowhere to go, so no worker starts.
    assert not service.somewhere_to_hand_over(kimi_a.slot)
    # The control: an Anthropic row's question is as it was.
    assert service.somewhere_to_hand_over(anthropic.slot) is False  # its only other is Kimi


def test_a_kimi_limit_with_another_kimi_slot_starts_the_hand_over_and_with_none_waits(
    fake_home: Path, work: ProjectInfo, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(team_service, "_nudge_manager", lambda project_id, *, reason, board: None)
    started: list[list[str]] = []
    monkeypatch.setattr(hooks_service, "_detach", lambda argv: started.append(list(argv)))
    _slot("work@example.com", "tok-work")  # an Anthropic account: never somewhere to go
    kimi_a = _kimi_slot("a", auto=True)
    _settings(wait_if_reset_within_minutes=15)
    _session(work, "sess-kimi")
    _fleet_row(work, "agt_kimi", "coder-kimi", "sess-kimi")
    with store_session() as store:
        row = store.fleet_agent_for_session("sess-kimi")
        assert row is not None
        store.upsert_fleet_agent(row.model_copy(update={"account_slot": kimi_a.slot}))
    payload = {**STOP_FAILURE, "session_id": "sess-kimi", "cwd": str(work.root)}
    payload["last_assistant_message"] = KIMI_WEEK

    runner.invoke(app, ["hook", "stop-failure"], input=json.dumps(payload))
    assert started == []  # one Kimi slot: it waits for its reset
    assert _state("sess-kimi")[0] == "limited"

    _kimi_slot("b", auto=True)
    with store_session() as store:
        store.touch_session("sess-kimi", state="working")
    runner.invoke(app, ["hook", "stop-failure"], input=json.dumps(payload))
    assert len(started) == 1 and started[0][-2:] == ["--reason", "weekly limit"]


# --------------------------------------------------------------------------- automatic selection


def test_a_new_kimi_slot_is_out_of_automatic_selection_until_enabled(
    fake_home: Path, work: ProjectInfo
) -> None:
    kimi = _kimi_slot("a")
    service.reorder([str(kimi.slot)])  # rank 1: the machine default
    anthropic = _slot("work@example.com", "tok-work")
    fetch = _room(**{"tok-work": 50, "kimi_a": 1})
    assert service.list_accounts()[0].slot == kimi.slot

    # The headroom pick (fleet spawn with no --account) never takes it, however empty.
    picked = service.choose(role="coder", project=work, spread=True, fetch=fetch)
    assert picked.account is not None and picked.account.slot == anthropic.slot
    assert kimi.slot not in [a.slot for a in service.usable_accounts(service.list_accounts())]
    # A hand-over from the Anthropic account has nowhere else to go.
    assert not service.somewhere_to_hand_over(anthropic.slot)

    # The flag, a binding and a default run it.
    flagged = service.choose(str(kimi.slot), role="coder", project=work)
    assert flagged.account is not None and flagged.account.slot == kimi.slot
    from aisquare.services import settings as settings_service

    settings_service.bind_role("tester", account=str(kimi.slot))
    bound = service.choose(role="tester", project=work, fetch=fetch)
    assert bound.account is not None and bound.account.slot == kimi.slot
    assert bound.source == "role binding"
    service.set_default(str(kimi.slot), project=work)
    by_default = service.choose(role="coder", project=work, fetch=fetch)
    assert by_default.account is not None and by_default.account.slot == kimi.slot
    service.set_default(None, project=work)
    # Rank 1 by itself is no choice of the owner's: with the headroom pick off, the order
    # passes over it to the Anthropic account (manager's decision, board seq 31237).
    _settings(pick="default")
    ranked = service.choose(role="coder", project=work)
    assert ranked.account is not None and ranked.account.slot == anthropic.slot
    # Making it the machine default is refused, saying how to opt it in, as for a disabled one.
    with pytest.raises(service.AccountsError, match=f"accounts enable {kimi.slot}"):
        service.set_default(str(kimi.slot))

    # `accounts enable` opts it in; then the headroom pick takes it like any (the Anthropic
    # account full, so the Kimi slot is the one under the line).
    _settings()
    service.set_disabled(str(kimi.slot), False)
    assert core.auto_selectable(service.resolve(str(kimi.slot)))
    fetch = _room(**{"tok-work": 99, "kimi_a": 1})
    picked = service.choose(role="coder", project=work, spread=True, fetch=fetch)
    assert picked.account is not None and picked.account.slot == kimi.slot
    # And `disable` takes the opt-in back with it.
    service.set_disabled(str(kimi.slot), True)
    assert not core.auto_selectable(service.resolve(str(kimi.slot)))


def test_the_order_passes_over_a_kimi_slot_not_opted_in_wherever_it_stands(
    fake_home: Path,
) -> None:
    anthropic = _slot("work@example.com", "tok-work")
    kimi = _kimi_slot("a")
    other = _slot("home@example.com", "tok-home")
    service.reorder([str(kimi.slot), str(anthropic.slot), str(other.slot)])

    # Rank 1 included: the walk starts past it.
    first = service.preferred_account(service.list_accounts())
    assert first is not None and first.slot == anthropic.slot
    walked = service.preferred_account(service.list_accounts(), skip=(anthropic.slot,))
    assert walked is not None and walked.slot == other.slot
    # Opted in, it is the next in the order like any.
    service.set_disabled(str(kimi.slot), False)
    walked = service.preferred_account(service.list_accounts(), skip=(anthropic.slot,))
    assert walked is not None and walked.slot == kimi.slot


@pytest.mark.parametrize("pick", ["headroom", "default"])
def test_a_launch_with_only_a_kimi_slot_not_opted_in_fails_plainly(
    fake_home: Path, work: ProjectInfo, monkeypatch: pytest.MonkeyPatch, pick: str
) -> None:
    """The tester's case A (board seq 31235): the plain ~/.claude is not signed in and the only
    managed slot is a Kimi slot never enabled. The launch runs on neither by itself; it stops
    and says how to run there."""
    monkeypatch.setattr(service, "_http_get", _Kimi({"sk-kimi-test-a": _usages(0.1)}))
    kimi = _kimi_slot("a")
    _settings(pick=pick)

    with pytest.raises(service.HeldOut) as held:
        service.choose(role="coder", project=work)

    said = str(held.value)
    assert f"--account {kimi.slot}" in said and f"rlx accounts enable {kimi.slot}" in said
    with pytest.raises(service.NoSuchAccount):  # every caller that stops a launch stops it
        service.launch_default("coder", project=work)
    # The control: named, bound or opted in, it runs.
    assert service.choose(str(kimi.slot), role="coder", project=work).account is not None
    service.set_disabled(str(kimi.slot), False)
    opted = service.choose(role="coder", project=work)
    assert opted.account is not None and opted.account.slot == kimi.slot


def test_a_kimi_slot_made_first_is_not_the_default_for_being_first(
    fake_home: Path, work: ProjectInfo
) -> None:
    """The tester's case B (board seq 31235): the Kimi slot was made before an Anthropic one,
    so creation order put it first; with ``pick = "default"`` the launch takes the Anthropic
    account."""
    kimi = _kimi_slot("a")
    anthropic = _slot("work@example.com", "tok-work")
    _settings(pick="default")
    assert next(a.slot for a in service.list_accounts() if a.managed) == kimi.slot

    chosen = service.choose(role="coder", project=work)

    assert chosen.account is not None and chosen.account.slot == anthropic.slot


def test_the_opt_in_hint_names_the_command(fake_home: Path) -> None:
    kimi = _kimi_slot("a")
    hint = claude_kimi.opt_in_hint(kimi)
    assert f"rlx accounts enable {kimi.slot}" in hint and f"--account {kimi.slot}" in hint


def test_enable_on_the_cli_opts_a_kimi_slot_in(fake_home: Path, runner: CliRunner) -> None:
    kimi = _kimi_slot("a")
    assert not core.auto_selectable(kimi)
    assert runner.invoke(app, ["accounts", "enable", str(kimi.slot)]).exit_code == 0
    assert core.auto_selectable(service.resolve(str(kimi.slot)))
    # The marker keeps everything else A1 wrote.
    provider = claude_provider.provider_of(service.resolve(str(kimi.slot)))
    assert provider is not None and provider.model == "k3.1-pro"


# --------------------------------------------------------------------------- models and effort


def _provider(model: str = "k3.1-pro") -> claude_provider.SlotProvider:
    return claude_provider.SlotProvider(
        name="kimi",
        region="global",
        base_url="https://api.kimi.ai/coding/",
        model=model,
        key_path=Path("/nonexistent/kimi-code.key"),
    )


def test_every_ladder_rung_and_tier_maps_to_the_slots_kimi_model() -> None:
    provider = _provider()
    rungs = {rung for profile in harness.ROLE_PROFILES.values() for rung in profile.ladder}
    assert rungs  # the control: the ladders have rungs to map
    for rung in [*rungs, "default", "best", "opusplan", None, ""]:
        assert claude_kimi.model_for(rung, provider) == "k3.1-pro"
    assert claude_kimi.model_for("opus[1m]", provider) == "k3.1-pro[1m]"
    assert claude_kimi.model_for("sonnet", _provider("k3.1-pro[1m]")) == "k3.1-pro[1m]"
    for kimi_id in claude_kimi.KIMI_IDS:
        assert claude_kimi.model_for(kimi_id, provider) == kimi_id
        assert claude_kimi.model_for(f"kimi-code/{kimi_id}", provider) == kimi_id


@pytest.mark.parametrize(
    "model", ["claude-opus-5-5", "claude-sonnet-5-5[1m]", "us.anthropic.claude-haiku-4-5", "gpt-6"]
)
def test_a_model_the_kimi_slot_cannot_run_is_refused_in_plain_words(model: str) -> None:
    with pytest.raises(claude_kimi.ModelRefused) as refused:
        claude_kimi.model_for(model, _provider(), slot=8)
    assert str(refused.value) == (
        f"slot 8 runs on Kimi Code (k3.1-pro): {model!r} is not a Kimi model and would not run "
        "there. Use one of k3.1-pro, k3.1-pro[1m], k3.1-pro-highspeed, k3, k3-256k, "
        "kimi-for-coding, kimi-for-coding-highspeed, or a tier (opus, sonnet…) for the slot's own "
        "model"
    )


def test_every_effort_maps_onto_kimis_scale_and_none_turns_thinking_off() -> None:
    for level in (*harness.EFFORT_SCALE, harness.ULTRACODE):
        mapped = claude_kimi.effort_for(level)
        assert mapped in ("low", "high", "max"), level
    assert claude_kimi.effort_for("medium") == "high"  # never weaker than asked
    assert claude_kimi.effort_for("xhigh") == "max"
    assert claude_kimi.effort_for(None) is None
    env = {"MAX_THINKING_TOKENS": "0", "OTHER": "1"}
    assert claude_kimi.thinking_kept(env, "k3.1-pro") == ["MAX_THINKING_TOKENS"]
    assert env == {"OTHER": "1"}
    kept = {"MAX_THINKING_TOKENS": "0"}
    assert claude_kimi.thinking_kept(kept, "kimi-for-coding") == []  # not thinking-only


def test_a_launch_on_a_kimi_slot_asks_only_kimi_ids_and_refuses_an_anthropic_one(
    fake_home: Path,
) -> None:
    kimi = _kimi_slot("a")
    env = {"MAX_THINKING_TOKENS": "0"}

    mapped = claude_kimi.launch_argv(
        kimi,
        ["--model", "opus", "--effort=xhigh", "--", "--model claude-opus-5-5 in a prompt"],
        env,
    )

    assert mapped is not None
    args, notes = mapped
    assert args == [
        "--model",
        "k3.1-pro",
        "--effort=max",
        "--",
        "--model claude-opus-5-5 in a prompt",  # the prompt's words are its own
    ]
    assert "MAX_THINKING_TOKENS" not in env
    assert any("'opus' → 'k3.1-pro'" in note for note in notes)
    # No --model given: the slot's model is asked for all the same.
    bare = claude_kimi.launch_argv(kimi, ["--resume", "abc"], {})
    assert bare is not None and bare[0] == ["--model", "k3.1-pro", "--resume", "abc"]
    with pytest.raises(claude_kimi.ModelRefused):
        claude_kimi.launch_argv(kimi, ["--model", "claude-opus-5-5"], {})
    # The fleet's early refusal says the same, before a window opens.
    refused = claude_kimi.refusal(kimi, ["sonnet", "claude-opus-5-5"])
    assert refused is not None and "'claude-opus-5-5' is not a Kimi model" in refused
    assert claude_kimi.refusal(kimi, ["sonnet", None]) is None
    # The control: an Anthropic slot's launch is left as it is.
    anthropic = _slot("work@example.com", "tok-work")
    assert claude_kimi.launch_argv(anthropic, ["--model", "claude-opus-5-5"], {}) is None
    assert claude_kimi.refusal(anthropic, ["claude-opus-5-5"]) is None


def test_the_launch_command_maps_the_argv_for_a_kimi_account(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.cli import launch as launch_cli

    kimi = _kimi_slot("a")
    printed: list[str] = []
    monkeypatch.setattr(
        launch_cli,
        "stderr_console",
        lambda: type("C", (), {"print": lambda *a, **k: printed.append(str(a[-1]))})(),
    )
    argv = launch_cli._on_provider(["claude", "--model", "sonnet"], kimi, {})
    assert argv == ["claude", "--model", "k3.1-pro"]
    anthropic = _slot("work@example.com", "tok-work")
    assert launch_cli._on_provider(["claude", "--model", "sonnet"], anthropic, {}) == [
        "claude",
        "--model",
        "sonnet",
    ]


# --------------------------------------------------------------------------- cost


def test_kimi_models_are_included_in_the_plan_with_their_source_never_priced() -> None:
    table = ClaudeCodeAdapter.price_table
    assert table is not None
    for model in (*claude_kimi.KIMI_IDS, "kimi-k3.1-pro", "kimi-code/k3"):
        assert table.price_for(model) is None, model  # never a Claude price
        assert table.included_note(model) == "included in the Kimi plan"
        assert pricing.included_in_plan(model) == "included in the Kimi plan"
    # The source and the day it was read are in the code beside the note.
    assert claude_kimi.INCLUDED_AS_OF == "2026-12-02"
    assert "https://www.kimi.com/code/docs/en/faq.html" in claude_kimi.INCLUDED_SOURCE
    assert "quota included" in claude_kimi.INCLUDED_SOURCE
    # The control: a Claude model is priced, and not included in anything.
    assert table.price_for("claude-opus-5-5") is not None
    assert pricing.included_in_plan("claude-opus-5-5") is None


def _kimi_transcript(path: Path) -> Path:
    lines = [
        {"type": "user", "timestamp": "2026-12-02T10:00:00Z", "message": {"content": "go"}},
        {
            "type": "assistant",
            "timestamp": "2026-12-02T10:00:05Z",
            "message": {
                "id": "msg_kimi_1",
                "model": "k3.1-pro",
                "content": [{"type": "text", "text": "done"}],
                "usage": {
                    "input_tokens": 1200,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 8000,
                    "output_tokens": 300,
                },
            },
        },
    ]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


def test_a_kimi_transcript_is_counted_not_priced_and_said_to_be_in_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.cli import fleet_top_render
    from aisquare.services import fleet_top, metrics

    usage, _state_after = scan(_kimi_transcript(tmp_path / "kimi.jsonl"), None)

    model = usage.models["k3.1-pro"]
    assert model.total == 9500 and not model.priced and model.cost_usd == 0.0
    totals = usage.totals()
    assert totals.cost_usd == 0.0 and not totals.priced
    assert fleet_top._included(usage) == "included in the Kimi plan"
    assert fleet_top_render._cost(0.0, False, "included in the Kimi plan") == "plan"
    assert fleet_top_render._cost(0.0, False) == "$0.00*"  # the control: plain unpriced

    summary = metrics.summarize_tokens([SimpleNamespace(usage=usage.to_dict(), turns=1)])  # type: ignore[list-item]
    assert summary.included_models == {"k3.1-pro": "included in the Kimi plan"}
    assert summary.included_tokens == 9500
    assert summary.unpriced_models == [] and summary.cost_usd == 0.0


# --------------------------------------------------------------------------- doctor


def _models_list(*ids: str) -> dict[str, Any]:
    return {"object": "list", "data": [{"id": name, "object": "model"} for name in ids]}


def test_the_doctor_row_of_a_kimi_slot(fake_home: Path) -> None:
    kimi = _kimi_slot("a")
    good = _Kimi(models={"sk-kimi-test-a": _models_list("k3.1-pro", "k3", "kimi-for-coding")})

    row = claude_kimi.doctor_row(kimi, fetch=good)
    assert row is not None and row.ok, row
    assert row.name == f"kimi-slot-{kimi.slot}"
    assert "key file ✓" in row.detail and "endpoint ✓" in row.detail
    assert "key ✓ accepted" in row.detail and "model ✓ k3.1-pro listed" in row.detail
    assert "sk-kimi-test-a" not in row.detail
    assert good.calls == [("https://api.kimi.ai/coding/v1/models", "sk-kimi-test-a")]

    offline = claude_kimi.doctor_row(kimi, fetch=None)
    assert offline is not None and offline.ok and "checked with --live" in offline.detail

    refused = claude_kimi.doctor_row(kimi, fetch=_Kimi(models={"sk-kimi-test-a": 401}))
    assert refused is not None and not refused.ok and "Kimi refused the key" in refused.detail

    missing = claude_kimi.doctor_row(
        kimi, fetch=_Kimi(models={"sk-kimi-test-a": _models_list("k3")})
    )
    assert missing is not None and not missing.ok and "k3.1-pro not listed" in missing.detail

    (kimi.config_dir / claude_provider.KEY_FILE).chmod(0o644)
    loose = claude_kimi.doctor_row(kimi, fetch=good)
    assert loose is not None and not loose.ok and "mode 0644" in loose.detail
    assert loose.fix is not None and loose.fix.startswith("chmod 600")

    anthropic = _slot("work@example.com", "tok-work")
    assert claude_kimi.doctor_row(anthropic, fetch=good) is None


def test_doctor_lists_one_row_per_kimi_slot(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.services import diagnostics

    first = _kimi_slot("a")
    second = _kimi_slot("b")
    _slot("work@example.com", "tok-work")
    monkeypatch.setattr(
        service,
        "_http_get",
        _Kimi(
            models={
                "sk-kimi-test-a": _models_list("k3.1-pro"),
                "sk-kimi-test-b": _models_list("k3.1-pro"),
            }
        ),
    )

    rows = diagnostics._provider_slot_checks(live=True)

    assert [row.name for row in rows] == [f"kimi-slot-{first.slot}", f"kimi-slot-{second.slot}"]
    assert all(row.status == "ok" for row in rows)
    assert not any("sk-kimi-test" in row.detail for row in rows)
    assert diagnostics._provider_slot_checks(live=False)[0].detail.endswith(
        "endpoint, key and model: checked with --live"
    )


# ------------------------------------------------------------- the add command and the page


class _KimiCheck:
    """The add command's key check (``services.kimi_slots``): Kimi's global region takes any
    fake key, by both of its headers."""

    def __call__(
        self, url: str, headers: Mapping[str, str], timeout: float
    ) -> tuple[int, bytes, Mapping[str, str]]:
        key = headers.get("Authorization", "").removeprefix("Bearer ")
        if "api.kimi.ai" in url and key.startswith("sk-kimi-test-"):
            return 200, b'{"data": [{"id": "k3.1-pro"}]}', {}
        return 401, b'{"error": {"message": "Invalid Authentication"}}', {}


def test_the_add_command_says_how_to_opt_in_and_a_new_key_keeps_the_choice(
    fake_home: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from aisquare.services import kimi_slots

    monkeypatch.setattr(kimi_slots, "_http_get", _KimiCheck())
    key = tmp_path / "key"
    key.write_text("sk-kimi-test-add\n", encoding="utf-8")
    key.chmod(0o600)

    added = runner.invoke(app, ["accounts", "add", "--kimi", "--key-file", str(key)])

    assert added.exit_code == 0, added.output
    account = next(a for a in service.list_accounts() if claude_provider.is_kimi(a))
    said = " ".join(added.output.split())
    assert (
        f"Kimi slot {account.slot} is out of automatic selection until you opt in: "
        f"rlx accounts enable {account.slot}." in said
    )
    assert "sk-kimi-test-add" not in added.output
    assert not core.auto_selectable(account)

    # Opted in, then its key replaced in place: the owner's choice stays, and the add says
    # nothing about opting in again.
    service.set_disabled(str(account.slot), False)
    key.write_text("sk-kimi-test-new\n", encoding="utf-8")
    again = runner.invoke(
        app, ["accounts", "add", "--kimi", "--key-file", str(key), "--slot", str(account.slot)]
    )
    assert again.exit_code == 0, again.output
    assert core.auto_selectable(service.resolve(str(account.slot)))
    assert "out of automatic selection" not in again.output


def test_the_page_offers_enable_on_a_kimi_slot_not_opted_in_and_it_opts_it_in(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from textual.pilot import Pilot
    from textual.widgets import Button

    from tests.test_ui_accounts import drive_registry, fleet_app, open_accounts, press, row, settle

    kimi = _kimi_slot("a")
    monkeypatch.setattr(service, "_http_get", _Kimi({"sk-kimi-test-a": _usages(0.2)}))

    async def go(pilot: Pilot[None]) -> tuple[str, str]:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)
        before = str(row(view, kimi.slot).query_one(f"#account-toggle-{kimi.slot}", Button).label)
        await press(pilot, f"#account-toggle-{kimi.slot}")
        await settle(app)
        await pilot.pause()
        after = str(row(view, kimi.slot).query_one(f"#account-toggle-{kimi.slot}", Button).label)
        return before, after

    before, after = drive_registry(go)

    assert before == "Enable"  # held out, as a disabled slot is
    assert core.auto_selectable(service.resolve(str(kimi.slot)))  # the press opted it in
    assert not service.resolve(str(kimi.slot)).disabled
    assert after == "Disable"


# ------------------------------------------------------------- what goes wrong, said as itself


def _answering(status: int, body: bytes) -> Any:
    def fetch(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        return status, body

    return fetch


def _unreachable(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
    raise OSError("connection refused")


def test_a_usage_read_that_fails_says_why_never_a_reading(fake_home: Path) -> None:
    provider = claude_provider.provider_of(_kimi_slot("a"))
    assert provider is not None
    cases = [
        (_unreachable, UsageCause.unreachable, "could not reach Kimi's usage endpoint (OSError)"),
        (_answering(429, b"{}"), UsageCause.rate_limited, "rate-limited"),
        (_answering(502, b"bad gateway"), UsageCause.http_error, "HTTP 502"),
        (_answering(200, b"<html>"), UsageCause.bad_answer, "did not answer with JSON"),
        (_answering(200, b"[1, 2]"), UsageCause.not_reported, NOT := claude_kimi.NOT_REPORTED),
    ]
    for fetch, cause, said in cases:
        reading = claude_kimi.usage(provider, now=NOW, fetch=fetch)
        assert not reading.available and reading.cause is cause, cause
        assert reading.reason is not None and said in reading.reason
        assert reading.windows == ()
    assert NOT == "Kimi reports usage to its own CLI only"
    provider.key_path.write_text("", encoding="utf-8")
    missing = claude_kimi.usage(provider, now=NOW, fetch=_unreachable)
    assert missing.cause is UsageCause.token_missing


def test_a_reset_reads_as_iso_seconds_or_milliseconds_and_nothing_else() -> None:
    at = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
    stamp = int(at.timestamp())
    for raw in (
        at.isoformat(),
        "2026-12-03T08:00:00Z",
        "2026-12-03T08:00:00",
        stamp,
        stamp * 1000,
        str(stamp),
        float(stamp),
    ):
        assert claude_kimi._when(raw) == at, raw
    nothing: tuple[object, ...] = (None, True, 0, -5, "", "soon", {"t": 1}, 10**20)
    for bad in nothing:
        assert claude_kimi._when(bad) is None, bad
    # A ratio that is no number is no window; one past 1 is full, never more.
    windows = claude_kimi.windows_in(
        {"usages": {"limit_5h": {"used_ratio": "half"}, "limit_7d": {"used_ratio": 1.7}}}
    )
    assert [(w.name, w.used_percent) for w in windows] == [("week", 100.0)]
    assert claude_kimi.windows_in({"usages": []}) == ()
    # A reading's reset already past is no reset: the bound is.
    past = ClaudeUsage(
        available=True,
        windows=claude_kimi.windows_in(_usages(1.0, now=NOW - timedelta(hours=3))),
    )
    assert claude_kimi.limit_reset("session", now=NOW, reading=past) == NOW + timedelta(hours=5)


def test_the_doctor_says_each_way_a_kimi_slot_can_be_broken(fake_home: Path) -> None:
    kimi = _kimi_slot("a")
    provider = claude_provider.provider_of(kimi)
    assert provider is not None

    unreachable = claude_kimi.checks(provider, fetch=_unreachable)
    assert [(c.name, c.ok) for c in unreachable] == [("key file", True), ("endpoint", False)]
    assert unreachable[-1].fix == "check the network"

    server_error = claude_kimi.checks(provider, fetch=_answering(500, b""))
    assert [(c.name, c.ok) for c in server_error][-1] == ("key", False)
    assert "HTTP 500" in server_error[-1].detail

    # /models answering a bare list, or a list with the CLI's prefix, still names the model.
    bare = claude_kimi.checks(provider, fetch=_answering(200, b'["kimi-code/k3.1-pro"]'))
    assert all(c.ok for c in bare)
    assert claude_kimi.listed_models(b"not json") == set()
    assert claude_kimi.listed_models(b'{"data": [{"id": 7}, "K3"]}') == {"k3"}

    provider.key_path.write_text("", encoding="utf-8")
    empty = claude_kimi.checks(provider, fetch=_unreachable)
    assert [(c.name, c.ok) for c in empty][-1] == ("key file", False)
    assert "is empty" in empty[-1].detail

    provider.key_path.unlink()
    gone = claude_kimi.doctor_row(kimi, fetch=_unreachable)
    assert gone is not None and not gone.ok and "is missing" in gone.detail


def test_a_kimi_session_is_off_no_ladder() -> None:
    """Live, coder-kimi-fleet saw a Kimi session on the board as ``[k3.1-pro] ⚠ off-ladder``:
    on a Kimi slot every rung of every ladder runs the slot's Kimi model, so none is off one."""
    for role in harness.ROLE_PROFILES:
        for model in (*claude_kimi.KIMI_IDS, "kimi-code/k3.1-pro"):
            assert harness.model_mismatch(role, model, agent="claude-code") is None, (role, model)
    # The control: an Anthropic model off the role's ladder is still said.
    assert harness.model_mismatch("tester", "claude-haiku-5-5", agent="claude-code") is not None
