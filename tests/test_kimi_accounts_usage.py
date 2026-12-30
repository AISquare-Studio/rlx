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
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core import harness, paths, pricing
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.core.agent_adapters.claude_code import ClaudeCodeAdapter
from aisquare.core.agent_adapters.claude_usage import scan
from aisquare.core.agent_adapters.types import option_values
from aisquare.core.store import store_session
from aisquare.models import (
    CheckStatus,
    ClaudeAccount,
    ClaudeUsage,
    OutcomeEffort,
    ProjectInfo,
    UsageCause,
)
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
#: Kimi's refusals of a key, and the edge's 403 in front of it. The 401 body is the one a fake
#: key got from /usages (2026-12-03); the Cloudflare body is the shape a request with no
#: User-Agent got there (hard reviewer, board seq 31307: ``cloudflare_error: true``).
KIMI_401 = (401, b'{"error":{"type":"invalid_authentication_error","message":"Invalid Auth"}}')
#: A 403 that is Kimi's own authentication error. Never a permission error's type: Kimi sends
#: ``permission_denied_error`` once it has taken the key (manager, board seq 16548).
KIMI_AUTH_403 = (403, b'{"error":{"type":"authentication_error","message":"key revoked"}}')
#: Kimi's other 403: it took the key and would not answer (its error reference's words for
#: membership it could not verify just then, which it asks to retry). Held against nothing.
KIMI_TURNED_AWAY_403 = (
    403,
    b'{"error":{"type":"permission_denied_error","message":"We\'re unable to verify your '
    b'membership benefits at this time."}}',
)
#: Kimi's 403 to a good key on a plan without Kimi Code, as ``POST /v1/messages`` answered a Kimi
#: Business account (2026-12-13): the key taken, the plan refused.
PLAN_WORDS = (
    "Your current subscription does not have access to Kimi Code right now. Upgrade your plan to "
    "keep coding with Kimi Code: https://www.kimi.com/code/#pricing"
)
KIMI_PLAN_403 = (
    403,
    json.dumps(
        {"error": {"type": "permission_error", "message": PLAN_WORDS}, "type": "error"}
    ).encode(),
)
#: The same refusal on Kimi's OpenAI-compatible path (``/chat/completions``), as Kimi's own CLI got
#: it (manager, board seq 16548, 2026-12-13): the same words, typed ``permission_denied_error``.
KIMI_PLAN_403_OPENAI = (
    403,
    json.dumps({"error": {"type": "permission_denied_error", "message": PLAN_WORDS}}).encode(),
)
EDGE_403 = (403, b'{"cloudflare_error":true,"status":403,"title":"Attention Required!"}')
EDGE_403_HTML = (403, b"<!DOCTYPE html><title>Attention Required! | Cloudflare</title>")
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
        usages: Mapping[str, dict[str, Any] | int | tuple[int, bytes]] | None = None,
        models: Mapping[str, dict[str, Any] | int | tuple[int, bytes]] | None = None,
    ) -> None:
        self.usages = dict(usages or {})
        self.models = dict(models or {})
        self.calls: list[tuple[str, str]] = []
        self.agents: list[str | None] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        key = headers["Authorization"].removeprefix("Bearer ")
        self.calls.append((url, key))
        self.agents.append(headers.get("User-Agent"))
        table = self.usages if url.endswith("/usages") else self.models
        answer = table.get(key, KIMI_401)
        if isinstance(answer, tuple):
            return answer
        if isinstance(answer, int):
            return KIMI_401 if answer == 401 else (answer, b'{"error":"unavailable"}')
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


def test_a_new_plan_has_no_week_and_no_figures_is_the_plain_note_never_a_false_zero(
    fake_home: Path,
) -> None:
    account = _kimi_slot("a")
    provider = claude_provider.provider_of(account)
    assert provider is not None

    new_plan = claude_kimi.usage(provider, now=NOW, fetch=_Kimi({"sk-kimi-test-a": _usages(0.1)}))
    assert [w.name for w in new_plan.windows] == ["session", "month"]  # no weekly limit

    # No usage endpoint for the key (the CLI's own reader: "Usage endpoint not available").
    unreported = claude_kimi.usage(provider, now=NOW, fetch=_Kimi({"sk-kimi-test-a": 404}))
    assert not unreported.available and unreported.windows == ()
    assert unreported.cause is UsageCause.not_reported
    assert unreported.reason == "Kimi's usage endpoint has no figures for this key"
    assert unreported.ranked_percent is None  # ranks nowhere, never as 0 % used
    # An answer with no window it knows is the same note, not a reading of 0 %.
    empty = claude_kimi.usage(provider, now=NOW, fetch=_Kimi({"sk-kimi-test-a": {"usages": {}}}))
    assert empty.cause is UsageCause.not_reported and empty.windows == ()
    # The control: a reading with a window is one, at its figure.
    assert new_plan.available and new_plan.ranked_percent == pytest.approx(10.0)


@pytest.mark.parametrize(
    ("answer", "words"),
    [(KIMI_401, "Invalid Auth"), (KIMI_AUTH_403, "key revoked")],
    ids=["401", "kimi-403"],
)
def test_a_key_kimi_refuses_is_key_refused_never_the_plain_note(
    fake_home: Path, answer: tuple[int, bytes], words: str
) -> None:
    """R1's B2: a valid Console key is answered (HTTP 200, measured 2026-12-03), so a 401, or a
    403 whose body is Kimi's own authentication error, is the key itself refused: revoked or
    wrong. Never "not reported", which counts as room. Kimi's own words go with it."""
    provider = claude_provider.provider_of(_kimi_slot("a"))
    assert provider is not None

    reading = claude_kimi.usage(provider, now=NOW, fetch=_Kimi({"sk-kimi-test-a": answer}))

    assert not reading.available and reading.windows == ()
    assert reading.cause is UsageCause.key_refused
    assert reading.reason == f'Kimi refused the slot\'s key (HTTP {answer[0]}): Kimi said "{words}"'
    assert "sk-kimi-test-a" not in (reading.reason or "")


@pytest.mark.parametrize(
    "answer",
    [EDGE_403, EDGE_403_HTML, (500, b""), (503, b'{"error":"overloaded"}')],
    ids=["cloudflare-403", "html-403", "500", "503"],
)
def test_an_edge_403_or_a_5xx_is_no_reading_now_nothing_said_of_the_key(
    fake_home: Path, answer: tuple[int, bytes]
) -> None:
    """R1's B2, refined (manager, board seq 31309): a 403 from the edge in front of Kimi, or a
    5xx, says nothing of the key: usage not readable now, the next read asks again. Kimi's own
    words, when it gave some, say why; an edge's page says none."""
    provider = claude_provider.provider_of(_kimi_slot("a"))
    assert provider is not None
    kimi = _Kimi({"sk-kimi-test-a": answer})

    reading = claude_kimi.usage(provider, now=NOW, fetch=kimi)

    assert reading.cause is UsageCause.http_error, reading
    said = ': Kimi said "overloaded"' if answer[0] == 503 else ""
    assert reading.reason == f"HTTP {answer[0]} from Kimi's usage endpoint{said}"
    # Every request carries a User-Agent: without one, Cloudflare answers 403 itself.
    assert kimi.agents and all(agent and agent.startswith("aisquare-cli/") for agent in kimi.agents)


def test_every_kimi_request_sends_a_user_agent(fake_home: Path) -> None:
    kimi_slot = _kimi_slot("a")
    provider = claude_provider.provider_of(kimi_slot)
    assert provider is not None
    kimi = _Kimi({"sk-kimi-test-a": _usages(0.1)}, {"sk-kimi-test-a": _models_list("k3.1-pro")})

    claude_kimi.usage(provider, now=NOW, fetch=kimi)
    claude_kimi.checks(provider, fetch=kimi)

    assert [url.rsplit("/", 1)[-1] for url, _key in kimi.calls] == ["usages", "models"]
    assert all(agent and agent.startswith("aisquare-cli/") for agent in kimi.agents)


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
    # The Kimi slot's /me (its plan tier, #106) follows its usages: Kimi's, as its usage is.
    assert asked == [
        "https://api.kimi.ai/coding/v1/usages",
        "https://api.kimi.ai/coding/v1/me",
        core.USAGE_URL,
    ]


def test_a_kimi_slot_with_no_key_is_given_a_key_never_a_login(
    fake_home: Path, runner: CliRunner
) -> None:
    """The tester on #106: with its key file gone, a Kimi row said Claude Code's "no credentials
    file — not signed in", fix "press Log in (… then /login)", beside its one button, *Replace
    key*. Now it says what its key file says, and a refused key's fix: a new key, the re-key
    command at a shell and the row's *Replace key* in asq. The '!' words say a key, not a
    login."""
    from aisquare.cli.ui.views import accounts as accounts_view
    from aisquare.core import program

    kimi = _kimi_slot("a")
    key = kimi.config_dir / claude_provider.KEY_FILE
    key.unlink()
    status = service.describe(kimi)
    problem = service.usage_problem(status, None)
    assert problem is not None and problem.cause is UsageCause.token_missing
    assert problem.reason == claude_kimi.NO_KEY == "no Kimi Code key in the slot"
    assert problem.fix is not None and f"accounts add --kimi --slot {kimi.slot}" in problem.fix
    assert "/login" not in problem.fix and "Log in" not in problem.fix
    assert accounts_view.problem_words(status, None).plain == "! no key found"
    program.enter_app()
    try:
        in_app = service.usage_problem(status, None)
    finally:
        program.leave_app()
    assert in_app is not None and in_app.fix is not None
    assert in_app.fix.startswith("press Replace key on its row"), in_app.fix

    key.write_text("sk-kimi-test one two\n", encoding="utf-8")  # not one key
    broken = service.usage_problem(service.describe(kimi), None)
    assert broken is not None and broken.reason is not None
    assert broken.reason.startswith("the slot's Kimi Code key file is not one key")

    result = runner.invoke(app, ["accounts", "usage", str(kimi.slot)], env={"COLUMNS": "250"})
    text = " ".join(result.output.split())
    assert "is not one key" in text and f"accounts add --kimi --slot {kimi.slot}" in text, text
    assert "/login" not in text and "no credentials file" not in text, text


@pytest.mark.parametrize(
    "key_file", ["missing", "empty", "not one key"], ids=["missing", "empty", "not-one-key"]
)
def test_the_reading_of_a_kimi_slot_with_no_key_carries_a_key_fix_never_a_login(
    key_file: str, fake_home: Path, runner: CliRunner
) -> None:
    """#118 N1 (the #106 tester's nit): the reading itself (``service.usage``), not only the
    surfaces' ``usage_problem``, gave a key slot with no key Claude Code's sign-in, "press Log
    in (… then /login)", from its cause alone. A future surface that showed a reading's fix
    would have told a key slot to log in. Now its fix is a refused key's, as its rows say:
    the re-key command at a shell, the row's *Replace key* in asq. Nothing is sent. And
    ``accounts list`` says why in the same words (``no_key_reason``), where it said "(key
    missing)" for a file that is there (the tester's verdict on #785)."""
    from aisquare.core import program

    kimi = _kimi_slot("a")
    key = kimi.config_dir / claude_provider.KEY_FILE
    if key_file == "missing":
        key.unlink()
    else:
        key.write_text("" if key_file == "empty" else "sk-kimi-test one two\n", encoding="utf-8")
    endpoint = _Kimi()

    reading = service.usage(kimi, now=NOW, fetch=endpoint)
    program.enter_app()
    try:
        in_app = service.usage(kimi, now=NOW, fetch=endpoint)
    finally:
        program.leave_app()

    assert reading.cause is UsageCause.token_missing and not reading.available
    assert reading.fix is not None, reading
    assert f"accounts add --kimi --slot {kimi.slot}" in reading.fix, reading.fix
    assert "/login" not in reading.fix and "Log in" not in reading.fix, reading.fix
    assert in_app.fix is not None and in_app.fix.startswith("press Replace key on its row")
    assert endpoint.calls == [], "no key, nothing sent"
    reason = service.no_key_reason(kimi)
    assert (reading.reason or "").startswith(reason), reading.reason
    listed = runner.invoke(app, ["accounts", "list"], env={"COLUMNS": "400"})
    shown = " ".join(listed.output.split())
    assert f"({reason})" in shown and "(key missing)" not in shown, shown
    # The control: an Anthropic slot whose login is gone keeps Claude Code's sign-in fix.
    plain = core.create_account()
    signed_out = service.usage(plain, now=NOW, fetch=endpoint)
    assert signed_out.fix is not None and "/login" in signed_out.fix, signed_out


def test_accounts_usage_shows_the_kimi_windows_or_the_plain_note(
    fake_home: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    _kimi_slot("a")
    _kimi_slot("b")
    refused = _kimi_slot("c")
    now = service._now()  # the clock the table's resets are said by
    kimi = _Kimi(
        {
            "sk-kimi-test-a": _usages(0.4, week=0.25, month=0.6, now=now),
            "sk-kimi-test-b": 404,
            "sk-kimi-test-c": KIMI_401,
        }
    )
    monkeypatch.setattr(service, "http_get", kimi)

    result = runner.invoke(app, ["accounts", "usage", "--refresh"], env={"COLUMNS": "250"})

    assert result.exit_code == 0, result.output
    text = " ".join(result.output.split())
    # Each window in its own column, the month's too (#106: it was a line under the row).
    assert "40% · resets in 2h" in text and "25% · resets in 3d" in text, text
    assert "60% · resets in 20d" in text and "month used" in text, text
    assert not [line for line in result.output.splitlines() if line.strip().startswith("month ")]
    assert "Kimi's usage endpoint has no figures for this key" in text
    assert "its limits come from the errors its sessions hit" in text
    # A refused key says so, with the fix: re-add it (R1's B2).
    assert "Kimi refused the slot's key (HTTP 401)" in text
    assert f"re-add its key: rlx accounts add --kimi --slot {refused.slot}" in text
    kimi_rows = text[text.index("Kimi Code key") :]
    assert "Log in" not in kimi_rows  # not a login problem: nothing to log in to


def test_accounts_usage_counts_only_the_kimi_slots_whose_figures_it_shows(
    fake_home: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fleet line's count and its figures agree (#124 FL1): a fresh Kimi slot, read but out
    of automatic selection until enabled (decision 100), is left out of both, as a disabled one
    is; enabled, it is in both, its month with it. Its row is listed and read either way."""
    _kimi_slot("a", auto=True)
    fresh = _kimi_slot("b")
    now = service._now()
    kimi = _Kimi(
        {
            "sk-kimi-test-a": _usages(0.4, month=0.6, now=now),
            "sk-kimi-test-b": _usages(0.2, month=0.3, now=now),
        }
    )
    monkeypatch.setattr(service, "http_get", kimi)

    def line() -> str:
        result = runner.invoke(app, ["accounts", "usage", "--refresh"], env={"COLUMNS": "250"})
        assert result.exit_code == 0, result.output
        [said] = [row for row in result.output.splitlines() if "left now" in row]
        assert "20% · resets in 2h" in " ".join(result.output.split()), result.output
        return said

    assert line() == "1 Kimi account: 40% left now · month: 0.4 of 1 account left"
    assert claude_kimi.set_auto(fresh, True)
    assert line() == "All 2 Kimi accounts: 55% left now · month: 1.1 of 2 accounts left"


def test_a_kimi_reading_is_cached_under_a_digest_of_its_key_never_the_key(
    fake_home: Path,
) -> None:
    account = _kimi_slot("a")
    kimi = _Kimi({"sk-kimi-test-a": _usages(0.4)})

    first = service.cached_usage([account], fetch=kimi)
    again = service.cached_usage([account], fetch=kimi)

    assert first[account.slot].available and again[account.slot].available
    # The second read is the cache's (the first asked /me too, for the plan tier: #106).
    assert [url for url, _key in kimi.calls if url.endswith("/usages")] == [kimi.calls[0][0]]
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
        (KIMI_MONTH, "monthly", timedelta(days=31)),
    ],
)
def test_kimis_three_limit_messages_read_for_their_window_and_reset(
    fake_home: Path, message: str, window: str, bound: timedelta
) -> None:
    kimi = _kimi_slot("a")
    notice = core.parse_limit_notice(message, now=NOW, account=kimi)
    assert notice is not None and notice.window == window
    # The message names no time: the most the window can still run (a month: the longest
    # billing cycle), so every Kimi limit leaves a mark to wait out.
    assert notice.resets_at == NOW + bound

    # A reading on record says when its window resets: that is the reset.
    reading = ClaudeUsage(
        available=True,
        windows=claude_kimi.windows_in(_usages(1.0, week=1.0, month=1.0)),
    )
    read = core.parse_limit_notice(message, now=NOW, reading=reading, account=kimi)
    expected = {
        "session": NOW + timedelta(hours=2),
        "weekly": NOW + timedelta(days=3),
        "monthly": NOW + timedelta(days=20),
    }[window]
    assert read is not None and read.window == window and read.resets_at == expected


@pytest.mark.parametrize("message", [KIMI_5H, KIMI_WEEK, KIMI_MONTH], ids=["5h", "week", "month"])
def test_a_kimi_shaped_message_from_another_slot_is_no_kimi_quota(
    fake_home: Path,
    work: ProjectInfo,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    message: str,
) -> None:
    """#824's review, NIT 12: Kimi's quota wording was read for every agent's message, ungated,
    so an Anthropic slot's turn that failed with such words parked its row with Kimi's bound and
    left a limit mark that kept the slot out of every pick until then. Read for a Kimi-backed
    slot alone (``core.provider_fingerprint``); any other's is read as Claude Code's, as before
    Kimi: limited, with no reset and no mark."""
    monkeypatch.setattr(team_service, "_nudge_manager", lambda project_id, *, reason, board: None)
    monkeypatch.setattr(hooks_service, "_detach", lambda argv: None)
    anthropic = _slot("work@example.com", "tok-work")
    kimi = _kimi_slot("a")

    _park(work, runner, "sess-anthropic", anthropic.slot, message)

    state, resets = _state("sess-anthropic")
    assert (state, resets) == ("limited", None)
    assert service.limit_marks().get(service.account_key(anthropic)) is None
    for slot in (None, anthropic.slot, 99):
        assert service.provider_limit_notice(slot, message, now=NOW) is None
    assert service.provider_limit_notice(kimi.slot, message, now=NOW) is not None  # the control
    for account in (None, anthropic):
        assert core.parse_limit_notice(message, now=NOW, account=account) is None
    assert core.parse_limit_notice(message, now=NOW, account=kimi) is not None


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
    assert [m.window for m in marks.get(service.account_key(kimi_slot), [])] == [window]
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


def test_a_monthly_kimi_limit_with_no_reading_marks_the_slot_and_a_fresh_month_lifts_it(
    fake_home: Path, work: ProjectInfo, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hard reviewer's early check (board seq 31307): with no reading on record a monthly
    limit left no mark, so the slot counted as room for the rest of its billing cycle. It is
    held to the longest cycle now, the line says it resets with the billing cycle, and a
    reading that shows the month under 100 % lifts the mark."""
    monkeypatch.setattr(team_service, "_nudge_manager", lambda project_id, *, reason, board: None)
    monkeypatch.setattr(hooks_service, "_detach", lambda argv: None)
    kimi_slot = _kimi_slot("a", auto=True)
    before = datetime.now(tz=UTC)

    _park(work, runner, "sess-month", kimi_slot.slot, KIMI_MONTH)

    state, resets = _state("sess-month")
    assert state == "limited" and resets is not None
    assert before + timedelta(days=31) - timedelta(minutes=1) <= resets
    marks = service.limit_marks(now=before)
    assert [m.window for m in marks.get(service.account_key(kimi_slot), [])] == ["monthly"]
    lines = [text for kind, text in _events(work) if kind == "limited"]
    assert len(lines) == 1 and "hit its monthly limit · resets with the billing cycle" in lines[0]
    assert "at the latest" in lines[0]

    # A reading of the month still full keeps the mark; one of a fresh month lifts it.
    service.read_usage([kimi_slot], fetch=_Kimi({"sk-kimi-test-a": _usages(0.2, month=1.0)}))
    assert service.limit_marks().get(service.account_key(kimi_slot))
    service.read_usage([kimi_slot], fetch=_Kimi({"sk-kimi-test-a": _usages(0.2, month=0.05)}))
    assert service.limit_marks().get(service.account_key(kimi_slot)) is None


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


@pytest.mark.parametrize(
    "answer",
    [(404, b"{}"), EDGE_403, (503, b""), OSError("timed out"), KIMI_TURNED_AWAY_403],
    ids=["not-reported-404", "edge-403", "503", "timeout", "turned-away-403"],
)
@pytest.mark.parametrize("message", [KIMI_5H, KIMI_WEEK, KIMI_MONTH], ids=["5h", "week", "month"])
def test_with_no_kimi_figures_an_unmarked_opted_in_kimi_slot_has_room(
    fake_home: Path,
    work: ProjectInfo,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    message: str,
    answer: tuple[int, bytes] | OSError,
) -> None:
    """The tester's blocker 2 (board seq 31235), with R1's B2 refinement (seq 31309): /usages
    gives no figures for either Kimi key (none reported, or none readable now: an edge's 403, a
    5xx, a timeout; or Kimi took the key and would not answer, task #2), so Kimi's limits come
    from its errors alone. A Kimi row's automatic
    hand-over and a switch by hand with no --to both take the other opted-in Kimi slot, which
    has no limit mark, never the whole order's Anthropic rank 1; once that slot is marked by
    any of Kimi's three limits, neither moves it and the hook starts no hand-over that could
    only refuse."""
    monkeypatch.setattr(team_service, "_nudge_manager", lambda project_id, *, reason, board: None)
    monkeypatch.setattr(hooks_service, "_detach", lambda argv: None)
    anthropic = _slot("work@example.com", "tok-work")  # rank 1 of the whole order
    kimi_a = _kimi_slot("a", auto=True)
    kimi_b = _kimi_slot("b", auto=True)
    anthropic_usage = _Usage({"tok-work": _payload(5)})

    def refused(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        if "kimi" in url:
            if isinstance(answer, OSError):
                raise answer
            return answer
        return anthropic_usage(url, headers, timeout)

    for automatic in (True, False):
        choice = service.choose_for_handover(
            role="coder", project=work, exclude=(kimi_a.slot,), automatic=automatic, fetch=refused
        )
        assert choice.account is not None and choice.account.slot == kimi_b.slot, choice.notes
        assert any("no limit mark: counted as having room" in note for note in choice.notes)
    assert service.somewhere_to_hand_over(kimi_a.slot)

    # kimi_b hits a Kimi limit: it has a mark, and no room.
    _park(work, runner, "sess-b", kimi_b.slot, message)
    for automatic in (True, False):
        none = service.choose_for_handover(
            role="coder", project=work, exclude=(kimi_a.slot,), automatic=automatic, fetch=refused
        )
        assert none.account is None, (automatic, none.notes)  # not the Anthropic rank 1
    # The hook agrees with the chooser: nowhere to go, so no worker starts.
    assert not service.somewhere_to_hand_over(kimi_a.slot)
    # The control: an Anthropic row's question is as it was.
    assert service.somewhere_to_hand_over(anthropic.slot) is False  # its only other is Kimi


@pytest.mark.parametrize("answer", [KIMI_401, KIMI_AUTH_403], ids=["401", "kimi-403"])
def test_a_slot_whose_key_kimi_refuses_is_out_of_every_automatic_choice_until_re_added(
    fake_home: Path,
    work: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    answer: tuple[int, bytes],
) -> None:
    """R1's B2 (blocker): a revoked or wrong key counted as room and was picked automatically.
    Now no automatic choice takes it: not a hand-over, by itself or by hand, not the hook's
    question, not a launch's headroom pick or the order's rank 1. A flag still names it, and a
    re-added key is judged afresh."""
    anthropic = _slot("work@example.com", "tok-work")
    kimi_a = _kimi_slot("a", auto=True)
    kimi_b = _kimi_slot("b", auto=True)  # its key Kimi refuses
    service.reorder([str(kimi_b.slot), str(anthropic.slot), str(kimi_a.slot)])
    kimi = _Kimi({"sk-kimi-test-a": _usages(0.9), "sk-kimi-test-b": answer})
    anthropic_usage = _Usage({"tok-work": _payload(5)})

    def fetch(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        return (
            kimi(url, headers, timeout) if "kimi" in url else anthropic_usage(url, headers, timeout)
        )

    monkeypatch.setattr(service, "http_get", fetch)
    for automatic in (True, False):
        moved = service.choose_for_handover(
            role="coder", project=work, exclude=(kimi_a.slot,), automatic=automatic, fetch=fetch
        )
        assert moved.account is None, (automatic, moved.notes)  # never the refused slot
        if automatic:  # the first read found it refused, and said so
            assert any("Kimi refused the slot's key" in note for note in moved.notes)
    # The refusal is on record now, so the hook's question (no request) agrees.
    assert service.key_refused(kimi_b)
    assert not service.somewhere_to_hand_over(kimi_a.slot)
    # A launch's headroom pick, and rank 1 by itself, pass over it to the Anthropic account.
    picked = service.choose(role="coder", project=work, spread=True, fetch=fetch)
    assert picked.account is not None and picked.account.slot == anthropic.slot
    _settings(pick="default")
    ranked = service.choose(role="coder", project=work)
    assert ranked.account is not None and ranked.account.slot == anthropic.slot
    assert kimi_b.slot not in [a.slot for a in service.usable_accounts(service.list_accounts())]
    # Its row says why and what to do.
    reading = service.usage(kimi_b, fetch=fetch)
    assert reading.cause is UsageCause.key_refused
    assert service.explain_usage(reading).endswith(
        f"re-add its key: rlx accounts add --kimi --slot {kimi_b.slot} (until then no "
        "automatic choice takes it)"
    )
    # A flag still names it: the owner's choice.
    flagged = service.choose(str(kimi_b.slot), role="coder", project=work)
    assert flagged.account is not None and flagged.account.slot == kimi_b.slot

    # Its key re-added (another key, so another fingerprint): judged afresh, and answered.
    claude_provider.write_key(kimi_b.config_dir / claude_provider.KEY_FILE, "sk-kimi-test-b2")
    assert not service.key_refused(kimi_b)
    kimi.usages["sk-kimi-test-b2"] = _usages(0.1)
    _settings()
    again = service.choose_for_handover(
        role="coder", project=work, exclude=(kimi_a.slot,), automatic=True, fetch=fetch
    )
    assert again.account is not None and again.account.slot == kimi_b.slot, again.notes
    assert service.refused_keys() == {}  # the answer cleared the record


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


def test_naming_a_kimi_slot_the_machine_default_is_the_owners_opt_in(
    fake_home: Path, work: ProjectInfo, runner: CliRunner
) -> None:
    """The manager's call on the reviewer's nit (board seq 31309): decision 31237 lists an
    explicit default as a way in, so ``accounts default <kimi>`` (the machine's: rank 1) opts
    the slot in and says so, where it was refused."""
    anthropic = _slot("work@example.com", "tok-work")
    kimi = _kimi_slot("a")
    _settings(pick="default")
    assert service.choose(role="coder", project=work).account.slot == anthropic.slot  # type: ignore[union-attr]

    result = runner.invoke(app, ["accounts", "default", str(kimi.slot)])

    assert result.exit_code == 0, result.output
    said = " ".join(result.output.split())
    assert "machine default" in said
    assert "it runs on Kimi Code: as the default it is in automatic selection too" in said
    assert core.auto_selectable(service.resolve(str(kimi.slot)))
    chosen = service.choose(role="coder", project=work)
    assert chosen.account is not None and chosen.account.slot == kimi.slot
    # The control: an Anthropic account named the default says nothing of it.
    other = runner.invoke(app, ["accounts", "default", str(anthropic.slot)])
    assert other.exit_code == 0 and "automatic selection" not in other.output


def test_a_machine_default_the_store_refused_opts_nothing_in_and_move_top_never_does(
    fake_home: Path, work: ProjectInfo, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hard reviewer's N3 on #744. ``set_default`` wrote the opt-in before the order: a
    store that refused the rank left the slot opted in though it was not made the default.
    Now the opt-in follows the write. ``accounts move <kimi> top`` reorders and opts nothing
    in, and the default's help says that is the one difference between them."""
    import sqlite3

    _slot("work@example.com", "tok-work")
    kimi = _kimi_slot("a")

    def refused(store: Any, order: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(service, "_rank_first", refused)
        with pytest.raises(service.AccountsUnreadable):
            service.set_default(str(kimi.slot))
    assert not core.auto_selectable(service.resolve(str(kimi.slot)))

    service.move(str(kimi.slot), "top")
    assert service.list_accounts()[0].slot == kimi.slot
    assert not core.auto_selectable(service.resolve(str(kimi.slot)))

    helped = runner.invoke(app, ["accounts", "default", "--help"])
    said = " ".join(helped.output.split())
    assert "a Kimi Code slot named so is also opted in to automatic selection" in said, said


def test_held_out_says_per_surface_how_to_run_there(fake_home: Path, work: ProjectInfo) -> None:
    """R1's S6: ``HeldOut`` suggested ``--account`` everywhere, persona import included, which has
    no such flag: there the role's binding names the account."""
    kimi = _kimi_slot("a")
    service.reorder([str(kimi.slot)])

    with pytest.raises(service.HeldOut) as held:
        service.choose(role="manager", project=work, fetch=_Kimi({"sk-kimi-test-a": _usages(0.1)}))

    launch_said = str(held.value)
    assert f"Name it: --account {kimi.slot}, or opt it in: rlx accounts enable {kimi.slot}" in (
        launch_said
    )
    import_said = held.value.for_role("manager")
    assert import_said.startswith(
        f"no account to run on by itself: {claude_provider.KIMI_ROW.shown} slot {kimi.slot} is "
        "out of automatic selection until opted in"
    )
    assert (
        f"Bind manager to it: rlx team bind manager --account {kimi.slot}, or opt it in: "
        f"rlx accounts enable {kimi.slot}"
    ) in import_said
    assert "Name it: --account" not in import_said


def test_held_out_says_slots_of_several_and_slot_of_one(fake_home: Path) -> None:
    """The #785 pre-review's nit: two held Kimi slots read "Kimi Code (beta) slots 2, 3 are out
    of automatic selection"; several are "slots", one is "slot". And its verdict's: with several
    the tail names one of them ("Name one: --account 2"), not "it". The kind carries its beta
    mark, as every other place names it (RP3c tester, seq 12455)."""
    first, second = _kimi_slot("a"), _kimi_slot("b")

    several = str(service.HeldOut([first, second]))
    one = str(service.HeldOut([first]))

    assert several.startswith(
        f"no account to run on by itself: {claude_provider.KIMI_ROW.shown} slots {first.slot}, "
        f"{second.slot} "
        "are out of automatic selection until opted in"
    ), several
    assert one.startswith(
        f"no account to run on by itself: {claude_provider.KIMI_ROW.shown} slot {first.slot} "
        "is out of automatic "
        "selection until opted in"
    ), one
    assert f". Name one: --account {first.slot}, or opt it in: " in several, several
    assert f". Name it: --account {first.slot}, or opt it in: " in one, one


def test_persona_import_on_a_held_kimi_slot_names_the_binding_not_a_flag(
    fake_home: Path, work: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.services import persona_import

    kimi = _kimi_slot("a")
    monkeypatch.setattr(service, "http_get", _Kimi({"sk-kimi-test-a": _usages(0.1)}))
    selected = persona_import.manager()

    with pytest.raises(persona_import.EngineUnavailable) as stopped:
        persona_import._manager_env(selected)

    said = str(stopped.value)
    assert said.startswith("manager engine: no account to run on by itself")
    assert f"rlx team bind manager --account {kimi.slot}" in said
    assert "Name it: --account" not in said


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
    monkeypatch.setattr(service, "http_get", _Kimi({"sk-kimi-test-a": _usages(0.1)}))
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
    # the kind as the add menu names it, its beta mark on it (RP3c tester, seq 12455): Kimi
    # Code key (beta) beside native Kimi Code (KM1)
    kind = claude_provider.KIMI_ROW.shown
    assert hint.startswith(f"{kind} slot {kimi.slot} is out of automatic selection")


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
    # 1M context is the slot's (R1's S5): a [1m] tier, or the 1M id named outright, never
    # upgrades a slot pinned at 256K, whose settings cap its window there; on a slot pinned at
    # 1M every tier is its pin.
    assert claude_kimi.model_for("opus[1m]", provider) == "k3.1-pro"
    assert claude_kimi.model_for("k3.1-pro[1m]", provider) == "k3.1-pro"
    long = _provider("k3.1-pro[1m]")
    assert claude_kimi.model_for("sonnet", long) == "k3.1-pro[1m]"
    assert claude_kimi.model_for("opus[1m]", long) == "k3.1-pro[1m]"
    for kimi_id in claude_kimi.KIMI_IDS:
        expected = "k3.1-pro" if kimi_id == "k3.1-pro[1m]" else kimi_id
        assert claude_kimi.model_for(kimi_id, provider) == expected
        assert claude_kimi.model_for(f"kimi-code/{kimi_id}", provider) == expected
        assert claude_kimi.model_for(kimi_id, long) == kimi_id


@pytest.mark.parametrize(
    "model", ["claude-opus-5-5", "claude-sonnet-5-5[1m]", "us.anthropic.claude-haiku-4-5", "gpt-6"]
)
def test_a_model_the_kimi_slot_cannot_run_is_refused_in_plain_words(model: str) -> None:
    with pytest.raises(claude_kimi.ModelRefused) as refused:
        claude_kimi.model_for(model, _provider(), slot=8)
    assert str(refused.value) == (
        f"slot 8 runs on Kimi Code (k3.1-pro): {model!r} is not a Kimi model and would not run "
        "there. Use one of k3.1-pro, k3.1-pro[1m], k3.1-pro-highspeed, kimi-for-coding, "
        "kimi-for-coding-highspeed, or a tier (opus, sonnet…) for the slot's own model"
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
    provider = claude_provider.provider_of(kimi)
    assert provider is not None
    env = {"MAX_THINKING_TOKENS": "0"}

    args, notes = claude_kimi.launch_argv(
        provider,
        ["--model", "opus", "--effort=xhigh", "--", "--model claude-opus-5-5 in a prompt"],
        env,
        slot=kimi.slot,
    )

    assert args == [
        "--model",
        "k3.1-pro",
        "--effort=max",
        "--",
        "--model claude-opus-5-5 in a prompt",  # the prompt's words are its own
    ]
    assert "MAX_THINKING_TOKENS" not in env
    assert any("'opus' → 'k3.1-pro'" in note for note in notes)
    # Read as Claude Code reads its options (`types.option_occurrences`): what the rewrite left
    # is the one --model there is.
    assert option_values(args, "--model") == ["k3.1-pro"]
    assert option_values(args, "--effort") == ["max"]
    # No --model given: the slot's model is asked for all the same.
    bare = claude_kimi.launch_argv(provider, ["--resume", "abc"], {})
    assert bare[0] == ["--model", "k3.1-pro", "--resume", "abc"]
    joined = claude_kimi.launch_argv(provider, ["--model=sonnet", "-p", "hi"], {})
    assert joined[0] == ["--model=k3.1-pro", "-p", "hi"]
    with pytest.raises(claude_kimi.ModelRefused):
        claude_kimi.launch_argv(provider, ["--model", "claude-opus-5-5"], {})
    # The fleet's early refusal says the same, before a window opens.
    refused = claude_kimi.refusal(kimi, ["sonnet", "claude-opus-5-5"])
    assert refused is not None and "'claude-opus-5-5' is not a Kimi model" in refused
    assert claude_kimi.refusal(kimi, ["sonnet", None]) is None
    # The control: an Anthropic slot is refused nothing.
    anthropic = _slot("work@example.com", "tok-work")
    assert claude_kimi.refusal(anthropic, ["claude-opus-5-5"]) is None


def test_the_one_provider_rewrite_is_keyed_on_the_slot_the_environment_runs_on(
    fake_home: Path,
) -> None:
    """R1's B4: one rewrite of argv and env (``account_provider.on_provider``), keyed on the
    slot the launch's environment names (``in_env``), never on an account a caller chose."""
    from aisquare.services import account_provider

    kimi = _kimi_slot("a")
    anthropic = _slot("work@example.com", "tok-work")
    env = {
        "CLAUDE_CONFIG_DIR": str(kimi.config_dir),
        "MAX_THINKING_TOKENS": "0",
        "ANTHROPIC_API_KEY": "sk-ant-shell-test",
    }
    routed = account_provider.in_env(env, "claude-code")  # no account chosen: the pane's
    assert routed is not None

    done = account_provider.on_provider(
        ["claude", "--model", "sonnet", "--effort", "medium", "--permission-mode", "auto"],
        env,
        routed,
        agent="claude-code",
    )

    assert done.argv == [
        "claude",
        "--model",
        "k3.1-pro",
        "--effort",
        "high",
        "--permission-mode",
        "acceptEdits",
    ]
    assert "MAX_THINKING_TOKENS" not in env and "ANTHROPIC_API_KEY" not in env
    said = " | ".join(done.notes)
    assert "not passing ANTHROPIC_API_KEY" in said and "acceptEdits" in said
    assert "'sonnet' → 'k3.1-pro'" in said and "MAX_THINKING_TOKENS dropped" in said
    with pytest.raises(claude_kimi.ModelRefused):
        account_provider.on_provider(
            ["claude", "--model", "claude-opus-5-5"], {}, routed, agent="claude-code"
        )
    # The control: on an Anthropic account nothing of Kimi's is done.
    plain_env = {"CLAUDE_CONFIG_DIR": str(anthropic.config_dir), "MAX_THINKING_TOKENS": "0"}
    plain = account_provider.on_provider(
        ["claude", "--model", "sonnet"],
        plain_env,
        account_provider.in_env(plain_env, "claude-code"),
        agent="claude-code",
    )
    assert plain.argv == ["claude", "--model", "sonnet"] and plain.notes == ()
    assert plain_env["MAX_THINKING_TOKENS"] == "0"


# --------------------------------------------------------------------------- cost


def test_kimi_models_are_included_in_the_plan_with_their_source_never_priced() -> None:
    table = ClaudeCodeAdapter.price_table
    assert table is not None
    for model in (*claude_kimi.KIMI_IDS, *claude_kimi.RETIRED, "kimi-k3.1-pro", "kimi-code/k3"):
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


PLAN = "included in the Kimi plan"


def _use(label: str, cost: float, *, priced: bool = True, included: str | None = None) -> Any:
    from aisquare.services import fleet_top

    return fleet_top.AgentUse(
        agent_id=f"agt_{label}",
        project_id="prj_shop",
        project="shop",
        codename=None,
        label=label,
        role="coder",
        account=None,
        account_slot=None,
        session_id=None,
        pane_id="%1",
        state="running",
        cpu=1.0,
        rss_kb=1024,
        processes=1,
        uptime=60,
        tokens=1000,
        cost_usd=cost,
        priced=priced,
        included=included,
    )


def _top(*agents: Any) -> tuple[str, list[str], dict[str, Any]]:
    """The totals row as `rlx fleet top` (and asq's Agent resources page) draws it, the
    notes under the table, and the totals of `--json`."""
    from rich.console import Console

    from aisquare.cli import fleet_top_render
    from aisquare.services import fleet_top

    report = fleet_top.TopReport(agents=list(agents), sampled_at=NOW, took_ms=12.0)
    console = Console(width=200, record=True, color_system=None)
    console.print(fleet_top_render.top_table(report))
    total = next(line for line in console.export_text().splitlines() if line.startswith("total"))
    return " ".join(total.split()), fleet_top_render.notes(report), report.as_json()["totals"]


def test_fleet_tops_total_says_plan_as_its_kimi_rows_do_and_adds_up_the_priced_ones() -> None:
    """The docs walk (#31392): with only plan-included agents the total read "$0.00*" and the
    "no list price" footnote, while each row read "plan". The total says what the rows say;
    a mixed fleet totals its priced rows and names the plan beside them."""
    from aisquare.cli import fleet_top_render
    from aisquare.cli import usage_format as fmt

    plan_note = f"plan: tokens on models {PLAN}, not priced"
    unpriced = fleet_top_render.UNPRICED_NOTE

    kimi_only, notes, totals = _top(
        _use("kimi-1", 0.0, priced=False, included=PLAN),
        _use("kimi-2", 0.0, priced=False, included=PLAN),
    )
    assert kimi_only.endswith(" plan") and "$" not in kimi_only, kimi_only
    assert plan_note in notes and unpriced not in notes
    assert totals["included"] == PLAN and totals["cost_usd"] == 0.0

    mixed, notes, totals = _top(_use("claude", 1.2), _use("kimi", 0.0, priced=False, included=PLAN))
    assert mixed.endswith(f" {fmt.money(1.2)} + plan"), mixed
    assert plan_note in notes and unpriced not in notes
    assert totals["included"] == PLAN and totals["cost_usd"] == 1.2

    # Tokens no plan covers beside it: the footnote is theirs, as before.
    odd, notes, totals = _top(
        _use("claude", 1.2),
        _use("kimi", 0.0, priced=False, included=PLAN),
        _use("unlisted", 0.5, priced=False),
    )
    assert odd.endswith(f" {fmt.money(1.7)}*"), odd
    assert unpriced in notes and plan_note in notes and "included" not in totals


def test_an_anthropic_only_fleet_tops_total_reads_as_it_always_has() -> None:
    """The control: no plan-included agent, and the total row, the notes and the totals of
    `--json` are what they were (no ``included`` key, no plan word)."""
    from aisquare.cli import usage_format as fmt

    total, notes, totals = _top(_use("a", 1.2), _use("b", 0.3))

    assert total.endswith(f" {fmt.money(1.5)}") and "plan" not in total, total
    assert len(notes) == 1 and "list prices" in notes[0]
    assert set(totals) == {
        "agents",
        "running",
        "cpu_percent",
        "rss_kb",
        "processes",
        "tokens",
        "cost_usd",
        "priced",
    }
    assert totals["priced"] is True and totals["cost_usd"] == 1.5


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


@pytest.mark.usefixtures("project_capture")
def test_metrics_tokens_json_names_plan_tokens_only_when_a_session_has_some(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester's B1 on #827: with no Kimi model in its sessions, ``--json metrics tokens``
    prints 0.10.3's keys, with no ``included_models`` or ``included_tokens``; a Kimi model's
    tokens add both."""
    from tests.test_metrics_usage import SESSION, _assistant, _turn

    monkeypatch.chdir(tmp_path)
    transcript = tmp_path / f"{SESSION}.jsonl"
    _turn(tmp_path, transcript, _assistant("m1"))
    anthropic = json.loads(CliRunner().invoke(app, ["--json", "metrics", "tokens"]).stdout)
    assert anthropic["sessions"] == 1 and anthropic["total_tokens"] == 1155
    assert "included_models" not in anthropic and "included_tokens" not in anthropic

    kimi = _assistant("m2")
    kimi["message"]["model"] = "k3.1-pro"
    _turn(tmp_path, transcript, kimi)
    both = json.loads(CliRunner().invoke(app, ["--json", "metrics", "tokens"]).stdout)
    assert both["included_models"] == {"k3.1-pro": PLAN}
    assert both["included_tokens"] == 1155


def test_outcomes_json_names_plan_tokens_only_when_there_are_some(machine: Any) -> None:
    """The tester's B1 on #827: ``--json outcomes`` on a machine with no Kimi tokens prints
    0.10.3's ``effort``, with no ``included``; tokens a plan includes add it."""
    printed = CliRunner().invoke(app, ["--json", "outcomes", "--week", "2026-W40", "--no-gh"])
    assert printed.exit_code == 0, printed.output
    effort = json.loads(printed.output)["effort"]
    assert "tokens" in effort and "included" not in effort, effort
    planned = OutcomeEffort(included={PLAN: 9500}).model_dump(mode="json")
    assert planned["included"] == {PLAN: 9500}


def test_fleet_tops_json_rows_name_a_plan_only_for_an_agent_on_one() -> None:
    """Found beside the tester's B1 on #827, the same kind: an agent no plan includes prints
    0.10.3's ``fleet top --json`` row, with no ``included``, as the totals already did; a Kimi
    agent's row says its plan."""
    from aisquare.services import fleet_top

    def sample(*agents: Any) -> dict[str, Any]:
        return fleet_top.TopReport(agents=list(agents), sampled_at=NOW, took_ms=12.0).as_json()

    alone = sample(_use("claude", 1.2))
    assert all("included" not in row for row in alone["agents"]), alone["agents"]
    assert "included" not in alone["totals"]

    mixed = {
        row["label"]: row
        for row in sample(_use("claude", 1.2), _use("kimi", 0.0, priced=False, included=PLAN))[
            "agents"
        ]
    }
    assert "included" not in mixed["claude"]
    assert mixed["kimi"]["included"] == PLAN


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

    for answer in (KIMI_401, KIMI_AUTH_403):
        refused = claude_kimi.doctor_row(kimi, fetch=_Kimi(models={"sk-kimi-test-a": answer}))
        assert refused is not None and not refused.ok and "Kimi refused the key" in refused.detail
        rekey = claude_kimi.rekey_fix(kimi.slot)  # the one command (R2 S6)
        assert refused.fix == f"make a key in the Kimi Code Console, then {rekey}"
    # The edge's 403 says nothing of the key: no re-add asked for.
    edge = claude_kimi.doctor_row(kimi, fetch=_Kimi(models={"sk-kimi-test-a": EDGE_403}))
    assert edge is not None and not edge.ok and "Kimi refused" not in edge.detail
    assert "HTTP 403" in edge.detail and "nothing said of the key" in edge.detail

    missing = claude_kimi.doctor_row(
        kimi, fetch=_Kimi(models={"sk-kimi-test-a": _models_list("k3")})
    )
    assert missing is not None and not missing.ok and "k3.1-pro not listed" in missing.detail

    anthropic = _slot("work@example.com", "tok-work")
    assert claude_kimi.doctor_row(anthropic, fetch=good) is None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits; Windows reads the DACL")
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o620], ids=oct)
def test_the_doctor_says_a_key_file_others_can_read_on_posix(fake_home: Path, mode: int) -> None:
    """Any bit for the group or for others is a key someone else can read or replace: a
    group-readable 0640 as much as a world-readable 0644 (hard reviewer's N5 on #744: only
    0644 was tested, so a check that read the world bits alone passed)."""
    kimi = _kimi_slot("a")
    (kimi.config_dir / claude_provider.KEY_FILE).chmod(mode)

    loose = claude_kimi.doctor_row(kimi, fetch=None)

    assert loose is not None and not loose.ok and f"mode {mode:04o}" in loose.detail
    assert loose.fix is not None and loose.fix.startswith("chmod 600")
    assert paths.owner_only(kimi.config_dir / claude_provider.KEY_FILE) is False
    (kimi.config_dir / claude_provider.KEY_FILE).chmod(0o600)
    assert paths.owner_only(kimi.config_dir / claude_provider.KEY_FILE) is True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits; Windows reads the DACL")
def test_asqs_doctor_says_a_loose_key_file_in_words_never_a_chmod(fake_home: Path) -> None:
    """K1R of #824, MINOR 7: the shell's fix stays ``chmod 600 <path>``, but asq's Doctor shows
    a fix as written when it is no command of rlx's (``ui_way``), so the chmod reached asq
    verbatim. There it is said in words, with asq's own way (the Accounts page's re-key, which
    writes the file owner-only), naming no command (R13)."""
    from aisquare.cli.ui.views.doctor import names_a_command, ui_way
    from aisquare.services import diagnostics

    kimi = _kimi_slot("a")
    (kimi.config_dir / claude_provider.KEY_FILE).chmod(0o644)

    rows = diagnostics._provider_slot_checks(live=False)

    [row] = [each for each in rows if each.name == f"kimi-slot-{kimi.slot}"]
    assert row.fix is not None and row.fix.startswith("chmod 600 "), row  # the shell's, as was
    way = ui_way(row, {})
    assert way is not None and "chmod" not in way and not names_a_command(way), way
    assert claude_kimi.REKEY_IN_APP in way and "readable by you alone" in way, way


def test_on_windows_the_doctor_reads_the_key_files_dacl_not_its_mode_bits(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1's S1: on Windows ``st_mode`` says only read-only or not (0o666 for any writable
    file), so the mode check showed every Kimi slot red with a chmod that does nothing. The
    doctor asks the DACL there (``paths.owner_only``, read back as ``restrict_to_owner``
    leaves it). Simulated: the DACL reader is Windows' own API."""
    kimi = _kimi_slot("a")
    key = kimi.config_dir / claude_provider.KEY_FILE
    key.chmod(0o666)  # what Windows' st_mode says of any writable file
    windows = SimpleNamespace(platform="win32")
    monkeypatch.setattr(claude_kimi, "sys", windows)
    monkeypatch.setattr(paths, "sys", windows)
    monkeypatch.setattr(paths, "_current_user_sid", lambda: "S-1-5-21-1-2-3-1001")
    monkeypatch.setattr(paths, "_local_account_domain", lambda: None)

    owner = "D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x12019f;;;S-1-5-21-1-2-3-1001)"
    monkeypatch.setattr(paths, "dacl_sddl", lambda path: owner)
    ok = claude_kimi.doctor_row(kimi, fetch=None)
    assert ok is not None and ok.ok, ok
    assert "key file ✓ kimi-code.key present, owner-only" in ok.detail

    users = owner + "(A;;0x1200a9;;;BU)"  # BUILTIN\Users can read it
    monkeypatch.setattr(paths, "dacl_sddl", lambda path: users)
    wide = claude_kimi.doctor_row(kimi, fetch=None)
    assert wide is not None and not wide.ok
    assert "readable by other accounts on this machine" in wide.detail
    assert wide.fix == f"{claude_kimi.rekey_fix(kimi.slot)}, which writes it owner-only"
    assert "chmod" not in (wide.fix or "") and "0666" not in wide.detail

    monkeypatch.setattr(paths, "dacl_sddl", lambda path: None)  # Windows would not say
    unknown = claude_kimi.doctor_row(kimi, fetch=None)
    assert unknown is not None and unknown.ok
    assert "owner-only not verified (Windows did not say)" in unknown.detail
    assert "owner-only ACL set" not in unknown.detail  # never claimed unread


def test_a_kimi_rows_name_hover_names_no_flag(fake_home: Path) -> None:
    """K1R of #824, MINOR 7: the Accounts page's hover on a Kimi row's name said "picked only by
    --account": a flag to type, in asq (R13). In words, with the page's own Enable."""
    from rich.text import Text

    from aisquare.cli.ui.views.accounts import AccountRow
    from aisquare.cli.ui.views.doctor import names_a_command

    status = service.describe(_kimi_slot("a"))
    assert not core.auto_selectable(status.account), "a Kimi slot is off until enabled"

    hover = AccountRow(status)._cell_tooltip("name", Text("kimi a")) or ""

    assert "picked only where a spawn, a preset or a default names it" in hover, hover
    assert "until you press Enable" in hover, hover
    assert "--" not in hover and not names_a_command(hover), hover


def test_doctor_lists_one_row_per_kimi_slot(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.services import diagnostics

    first = _kimi_slot("a")
    second = _kimi_slot("b")
    _slot("work@example.com", "tok-work")
    monkeypatch.setattr(
        service,
        "http_get",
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
    from tests.test_codex_device_sign_in import _claude_installed

    # A new slot needs Claude Code on PATH: said here, not left to the runner (windows-latest
    # has no `claude`, so the add refused there: run 47284170718).
    _claude_installed(monkeypatch)
    monkeypatch.setattr(service, "http_get", _KimiCheck())
    key = tmp_path / "key"
    key.write_text("sk-kimi-test-add\n", encoding="utf-8")
    key.chmod(0o600)

    added = runner.invoke(app, ["accounts", "add", "--kimi", "--key-file", str(key)])

    assert added.exit_code == 0, added.output
    account = next(a for a in service.list_accounts() if claude_provider.is_kimi(a))
    said = " ".join(added.output.split())
    assert (
        f"{claude_provider.KIMI_ROW.shown} slot {account.slot} is out of automatic selection "
        "until you opt in: "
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


def test_a_kimi_add_names_its_slot_as_commands_take_it_and_enable_says_it_is_now_selectable(
    fake_home: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """H1's tester (#31413, #31421). With a Codex account holding the same number, the add's
    `open it:` line and its opt-in hint named the bare number, which every command refuses
    there: they name ``claude-code:N`` (``ref_for``), and what they say runs. `accounts enable`
    said only "enabled": on a Kimi slot it is also the opt-in, and says so
    (``claude_kimi.ENABLED_NOTE``). An Anthropic account's enable reads as before."""
    from tests.test_two_agents_accounts_in_one_number import _add_on_092, _drop_the_reserve

    monkeypatch.setattr(service, "http_get", _KimiCheck())
    # A number two agents hold, as an earlier build left one (#100's reopen): a Codex account
    # made before the reserve, and a Claude Code slot 0.9.2 then added in its number, which
    # A1's add made Kimi-backed (the marker's provider and its key).
    codex = core.create_account("codex")
    _drop_the_reserve(codex)
    shared = _add_on_092()
    assert shared.slot == codex.slot  # one number, two agents
    marker = shared.config_dir / core.MARKER
    data = json.loads(marker.read_text(encoding="utf-8"))
    data[claude_provider.MARKER_FIELD] = claude_provider.marker_record("global", "k3.1-pro")
    marker.write_text(json.dumps(data), encoding="utf-8")
    ref = f"claude-code:{shared.slot}"
    key = tmp_path / "key"
    key.write_text("sk-kimi-test-shared\n", encoding="utf-8")
    key.chmod(0o600)

    added = runner.invoke(app, ["accounts", "add", "--kimi", "--key-file", str(key), "--slot", ref])

    assert added.exit_code == 0, added.output
    kimi = service.resolve(ref)
    assert claude_provider.is_kimi(kimi) and not core.auto_selectable(kimi)
    said = " ".join(added.output.split())
    assert f"open it: rlx accounts run {ref} · as a role: rlx launch coder --account {ref}" in said
    assert f"opt in: rlx accounts enable {ref}. --account {ref}, a role binding" in said
    assert f"accounts enable {kimi.slot}." not in said and f"run {kimi.slot} " not in said

    enabled = runner.invoke(app, ["accounts", "enable", ref])

    assert enabled.exit_code == 0, enabled.output
    assert " ".join(enabled.output.split()).endswith(f"is enabled — {claude_kimi.ENABLED_NOTE}")
    assert core.auto_selectable(service.resolve(ref))
    work = _slot("work@example.com", "tok-work")
    plain = runner.invoke(app, ["accounts", "enable", str(work.slot)])
    assert plain.output.strip().endswith("(work@example.com) is enabled"), plain.output


def test_the_page_offers_enable_on_a_kimi_slot_not_opted_in_and_it_opts_it_in(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from textual.pilot import Pilot
    from textual.widgets import Button

    from tests.test_ui_accounts import (
        drive_registry,
        fleet_app,
        notice,
        open_accounts,
        press,
        row,
        settle,
    )

    kimi = _kimi_slot("a")
    monkeypatch.setattr(service, "http_get", _Kimi({"sk-kimi-test-a": _usages(0.2)}))

    async def go(pilot: Pilot[None]) -> tuple[str, str, str]:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)
        before = str(row(view, kimi.slot).query_one(f"#account-toggle-{kimi.slot}", Button).label)
        await press(pilot, f"#account-toggle-{kimi.slot}")
        await settle(app)
        await pilot.pause()
        after = str(row(view, kimi.slot).query_one(f"#account-toggle-{kimi.slot}", Button).label)
        return before, after, notice(view)

    before, after, said = drive_registry(go)

    assert before == "Enable"  # held out, as a disabled slot is
    assert core.auto_selectable(service.resolve(str(kimi.slot)))  # the press opted it in
    assert not service.resolve(str(kimi.slot)).disabled
    assert after == "Disable"
    # H1's tester (R1 S10, #31421): the notice says what the press also did, as the CLI does.
    assert said == f"✓ slot {kimi.slot} enabled — {claude_kimi.ENABLED_NOTE}", said


def test_the_pages_enable_on_an_anthropic_slot_says_what_it_always_said(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N2's tester (#31473 S1): the control for the notice above. An Anthropic slot's Enable
    reads as it did before Kimi, with nothing about Kimi Code or automatic selection."""
    from textual.pilot import Pilot

    from tests.test_ui_accounts import (
        drive_registry,
        fleet_app,
        notice,
        open_accounts,
        press,
        settle,
    )

    work = _slot("work@example.com", "tok-work")
    service.set_disabled(str(work.slot), True)

    def fetch(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        return 200, json.dumps(_payload(20)).encode()

    monkeypatch.setattr(service, "http_get", fetch)

    async def go(pilot: Pilot[None]) -> str:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)
        await press(pilot, f"#account-toggle-{work.slot}")
        await settle(app)
        await pilot.pause()
        return notice(view)

    assert drive_registry(go) == f"✓ slot {work.slot} enabled"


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
    assert NOT == "Kimi's usage endpoint has no figures for this key"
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


def test_every_way_to_a_new_kimi_key_names_the_one_command_that_re_keys_the_slot(
    fake_home: Path,
) -> None:
    """R2 S6 on #109: the doctor said "re-add the key (accounts add)", which starts an Anthropic
    sign-in, and the same advice was spelled four more ways. Now the doctor's rows (a key
    file missing, not one key, readable by others; a key Kimi refuses) and a key file's usage
    reason name one command, the shell's usage fix's: ``accounts add --kimi --slot N``."""
    kimi = _kimi_slot("a")
    command = f"accounts add --kimi --slot {kimi.slot}"
    rekey = claude_kimi.rekey_fix(kimi.slot)
    assert rekey.endswith(command) and rekey.startswith("re-add the key: ")
    shell = service.usage_fix(UsageCause.key_refused, slot=kimi.slot)
    assert shell is not None and command in shell, shell  # the shell's fix: the same command

    refused = claude_kimi.doctor_row(kimi, fetch=_Kimi(models={"sk-kimi-test-a": KIMI_401}))
    assert refused is not None and refused.fix is not None and refused.fix.endswith(rekey)

    key = kimi.config_dir / claude_provider.KEY_FILE
    key.write_text("sk-kimi-test one two\n", encoding="utf-8")
    not_one = claude_kimi.doctor_row(kimi, fetch=None)
    assert not_one is not None and not_one.fix == rekey
    reading = claude_kimi.account_usage(kimi, now=None, fetch=_unreachable)
    assert reading is not None and reading.reason is not None
    assert reading.reason.endswith(f"nothing was sent — {rekey}"), reading.reason

    key.unlink()
    gone = claude_kimi.doctor_row(kimi, fetch=None)
    assert gone is not None and gone.fix == rekey
    assert "(accounts add)" not in f"{refused.fix} {not_one.fix} {gone.fix} {reading.reason}"

    # asq names no command (R13): there the same fix is the page's way.
    from aisquare.core import program

    program.enter_app()
    try:
        assert claude_kimi.rekey_fix(kimi.slot) == claude_kimi.REKEY_IN_APP
    finally:
        program.leave_app()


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
    assert [(c.name, c.ok) for c in empty] == [("key file", False)]
    assert empty[-1].detail == claude_kimi.NO_KEY, "the usage read's words for it"

    provider.key_path.unlink()
    gone = claude_kimi.doctor_row(kimi, fetch=_unreachable)
    assert gone is not None and not gone.ok and "is missing" in gone.detail


_HEAD, _TAIL = "sk-kimi-test-HEAD7q", "TAIL9z"
"""A fake key's two halves: whatever a malformed key file holds between them, neither half
may reach any output (tester's S3 on #784)."""


def _never_said(*texts: str | bytes) -> None:
    for text in texts:
        raw = text if isinstance(text, bytes) else text.encode("utf-8", "replace")
        for piece in (_HEAD, _TAIL, "HEAD7q", "TAIL9z"):
            assert piece.encode() not in raw, piece


@pytest.mark.parametrize(
    ("between", "said"),
    [
        ("\n", "is not one key"),
        (" ", "is not one key"),
        ("\t", "is not one key"),
        ("\x7f", "is not one key"),
        ("\u2026", "is not a whole key"),
    ],
    ids=["line-break", "space", "tab", "control", "not-ascii"],
)
def test_a_key_file_that_is_not_one_key_is_never_sent_and_never_said(
    fake_home: Path, runner: CliRunner, between: str, said: str
) -> None:
    """The tester's S3 on #784 (pre-existing since #744): a hand-edited key file with a line
    break inside reached the HTTP client, whose "Invalid header value b'Bearer …'" carried the
    key out of `doctor --live` in a traceback. The reader applies the add's rule
    (``claude_provider.key_flaw``): such a file holds no key, nothing is sent, and the slot's
    usage, its doctor row and `rlx doctor --live` say what is wrong with the file, never what
    is in it. Byte-searched for both halves of the key."""
    kimi = _kimi_slot("a")
    provider = claude_provider.provider_of(kimi)
    assert provider is not None
    provider.key_path.write_text(f"{_HEAD}{between}{_TAIL}\n", encoding="utf-8")
    sent: list[str] = []

    def fetch(url: str, headers: Mapping[str, str], timeout: float) -> Any:
        sent.append(url)
        raise AssertionError("a key file that is not one key was sent")

    assert claude_provider.read_key(provider) is None
    reading = claude_kimi.usage(provider, now=NOW, fetch=fetch)
    rows = claude_kimi.checks(provider, fetch=fetch)
    result = runner.invoke(app, ["doctor", "--live"])

    assert sent == []
    assert reading.cause is UsageCause.token_missing and said in (reading.reason or "")
    assert (rows[-1].name, rows[-1].ok) == ("key file", False) and said in rows[-1].detail
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert said in " ".join(result.output.split()), result.output
    # One reason everywhere (the tester's verdict on #785): the doctor's row is one ✗ in the
    # usage read's words, with no ✓ for the file beside it, and `accounts list` names it, not
    # "(key missing)" for a file that is there.
    reason = claude_kimi.key_file_reason(provider)
    assert said in reason and (reading.reason or "").startswith(reason), reading.reason
    assert [(row.name, row.ok, row.detail) for row in rows] == [("key file", False, reason)]
    assert "present, owner-only" not in result.output, result.output
    listed = runner.invoke(app, ["accounts", "list"], env={"COLUMNS": "400"})
    shown = " ".join(listed.output.split())
    assert f"({reason})" in shown and "(key missing)" not in shown, shown
    _never_said(
        reading.model_dump_json(),
        *(f"{row.detail} {row.fix}" for row in rows),
        result.stdout_bytes,
        result.stderr_bytes or b"",
        repr(result.exception),
        listed.stdout_bytes,
    )


@pytest.mark.parametrize("error", ["header", "remote-closed", "incomplete"])
def test_a_request_the_http_client_refuses_or_drops_is_unreadable_and_never_quotes_the_key(
    fake_home: Path, error: str
) -> None:
    """S3's other half: :func:`claude_kimi.ask` reads the HTTP client's ``ValueError`` (a header
    it will not send, whose words quote the key) as ``unreadable``, under fixed words of its
    own; and its ``HTTPException`` (a connection dropped mid-answer: tester's KO-8, untested)
    the same. Through the real GET for the header, which http.client refuses before any
    socket; through a fetch that raises the client's own words for the key check, the usage
    read and the doctor, none of which may quote them."""
    import http.client

    from aisquare.services import kimi_slots

    if error == "header":
        real = claude_kimi.ask(
            "https://127.0.0.1:9/coding",
            claude_kimi.MODELS_PATH,
            f"{_HEAD}\n{_TAIL}",
            fetch=service.http_get,
        )
        assert real.reading == "unreadable"
        assert isinstance(real.error, claude_kimi.HeaderRefused)  # not a refused connect
        _never_said(repr(real), str(real.error))
    raised: dict[str, BaseException] = {
        "header": ValueError(f"Invalid header value {f'Bearer {_HEAD}{_TAIL}'.encode()!r}"),
        # As http.client words them: their own words hold no header.
        "remote-closed": http.client.RemoteDisconnected(
            "Remote end closed connection without response"
        ),
        "incomplete": http.client.IncompleteRead(b'{"data": ['),
    }

    def fetch(url: str, headers: Mapping[str, str], timeout: float) -> Any:
        raise raised[error]

    kimi = _kimi_slot("a")
    provider = claude_provider.provider_of(kimi)
    assert provider is not None
    provider.key_path.write_text(f"{_HEAD}{_TAIL}\n", encoding="utf-8")

    answer = claude_kimi.ask(
        provider.base_url, claude_kimi.MODELS_PATH, f"{_HEAD}{_TAIL}", fetch=fetch
    )
    reading = claude_kimi.usage(provider, now=NOW, fetch=fetch)
    rows = claude_kimi.checks(provider, fetch=fetch)
    with pytest.raises(kimi_slots.KimiUnreachable) as checked:
        kimi_slots.check_key(f"{_HEAD}{_TAIL}", "global", fetch=fetch)

    assert answer.status is None and answer.reading == "unreadable"
    assert reading.cause is UsageCause.unreachable
    assert (rows[-1].name, rows[-1].ok) == ("endpoint", False)
    _never_said(
        repr(answer),
        str(answer.error),
        str(checked.value),
        reading.model_dump_json(),
        *(row.detail for row in rows),
    )


def test_the_doctors_routing_row_names_a_kimi_slots_endpoint_as_kimi_codes(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The docs walk (#31392): `rlx doctor`'s "anthropic routing" row called a Kimi slot's
    base URL "your own gateway, left as it is". It names it as Kimi Code's endpoint for that
    slot and its region (``claude_provider.kimi_region``); a Kimi URL anywhere else (a shell a
    Kimi session started) as Kimi's endpoint; an operator's own gateway as before."""
    from aisquare.services import kimi_slots
    from tests.test_codex_device_sign_in import _claude_installed
    from tests.test_explainability_routing import FOREIGN, _configure, _row, _slot_settings

    # The Kimi add below needs Claude Code on PATH: said here, not left to the runner
    # (windows-latest has no `claude`, so the add refused there: run 47284170718).
    _claude_installed(monkeypatch)
    _configure(enabled=False)
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    _slot_settings({"ANTHROPIC_BASE_URL": FOREIGN})
    gateway = _row()
    assert gateway.status is CheckStatus.ok
    assert gateway.detail.startswith(f"your own gateway, left as it is: {FOREIGN} in ")
    assert "Kimi" not in gateway.detail and " · " not in gateway.detail  # as it always read

    added = kimi_slots.add("sk-kimi-test-route", region="global", fetch=_KimiCheck())
    kimi = service.resolve(str(added.status.account.slot))
    both = _row()
    endpoint = claude_provider.REGIONS["global"]
    assert both.status is CheckStatus.ok
    assert both.detail.startswith(gateway.detail + " · "), both.detail  # the gateway's, as is
    assert (
        f"Kimi Code · global (kimi.ai) for {core.label(kimi)}: {endpoint} in "
        f"{kimi.config_dir / 'settings.json'} (the slot's own endpoint)"
    ) in both.detail
    assert both.detail.count("your own gateway") == 1

    # N2's tester (#31473 S2): a global slot whose settings were hand-edited to China's URL
    # is not on its own endpoint: the row names the URL as Kimi's, not as the slot's.
    settings = kimi.config_dir / "settings.json"
    edited = json.loads(settings.read_text(encoding="utf-8"))
    edited["env"][claude_provider.BASE_URL_VAR] = claude_provider.REGIONS["china"]
    settings.write_text(json.dumps(edited), encoding="utf-8")
    moved = _row()
    assert (
        f"Kimi Code · China (kimi.com): {claude_provider.REGIONS['china']} in {settings} "
        "(Kimi's endpoint)"
    ) in moved.detail
    assert f"for {core.label(kimi)}" not in moved.detail, moved.detail

    # A Kimi URL in a shell's environment (one a Kimi session started) is Kimi's endpoint,
    # with no account: the slot goes back to its own URL first, so only the shell names China.
    edited["env"][claude_provider.BASE_URL_VAR] = endpoint
    settings.write_text(json.dumps(edited), encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", claude_provider.REGIONS["china"])
    shell = _row()
    assert (
        "Kimi Code · China (kimi.com): https://api.kimi.com/coding/ in this process's "
        "environment (Kimi's endpoint)"
    ) in shell.detail, shell.detail
    assert shell.detail.count("China") == 1 and shell.detail.count("your own gateway") == 1


def test_a_kimi_session_is_off_no_ladder() -> None:
    """Live, coder-kimi-fleet saw a Kimi session on the board as ``[k3.1-pro] ⚠ off-ladder``:
    on a Kimi slot every rung of every ladder runs the slot's Kimi model, so none is off one."""
    for role in harness.ROLE_PROFILES:
        for model in (*claude_kimi.KIMI_IDS, "kimi-code/k3.1-pro"):
            assert harness.model_mismatch(role, model, agent="claude-code") is None, (role, model)
    # The control: an Anthropic model off the role's ladder is still said.
    assert harness.model_mismatch("tester", "claude-haiku-5-5", agent="claude-code") is not None


# ------------------------------------------------------------- one answer each (R1's fold)

_MODEL_IDS = [
    *claude_kimi.KIMI_IDS,
    "kimi-code/k3.1-pro",
    "kimi-k3.1-pro",  # the Open Platform's spelling
    "k2.8-preview",  # what Kimi falls back to, silently, for an id it does not know
    "K3.1-PRO",
    "claude-opus-5-5",
    "claude-sonnet-5-5[1m]",
    "us.anthropic.claude-haiku-4-5",
    "opus",
    "sonnet[1m]",
    "gpt-6",
]


@pytest.mark.parametrize(
    ("url", "region"),
    [
        ("https://api.kimi.ai/coding/", "global"),
        ("https://API.Kimi.ai:443/coding", "global"),  # a host as typed: case and port aside
        ("https://api.kimi.ai/v1", "global"),  # any path on its host
        ("https://api.kimi.com/coding/", "china"),
        ("https://api.kimi.ai.gateway.example/coding/", None),  # a look-alike host
        ("https://llm-gateway.corp.example", None),  # an operator's own gateway
        ("api.kimi.ai/coding", None),  # no scheme: no host to read
    ],
)
def test_one_recogniser_of_a_kimi_url_answers_launch_routing_and_the_doctor_alike(
    url: str, region: str | None
) -> None:
    """N2: the doctor's routing row needed to know a Kimi URL, which launch's inherited routing
    already did by its host. One answer, ``claude_provider.kimi_region``, serves both; this
    pins it, and that a base URL alone (no Kimi model pinned beside it) is routing."""
    from aisquare.services import account_provider

    assert claude_provider.kimi_region(url) == region
    routed = account_provider.inherited_routing({claude_provider.BASE_URL_VAR: url})
    assert bool(routed) is (region is not None)


@pytest.mark.parametrize("model", _MODEL_IDS)
def test_one_kimi_model_predicate_answers_routing_pricing_and_the_ladder_alike(model: str) -> None:
    """R1's fold, row 4: five answers to "is this model Kimi's" disagreed (``k3.1-pro-highspeed``
    was Kimi's to three and not to the seam; ``k2.8-preview`` was priced as included and not
    routed as Kimi). Now one (``claude_kimi.is_kimi_model``), and this fails if any of them
    comes apart from it again. Its routing answer is for an environment with no base URL (a
    window of a tmux server a Kimi pane started); beside one, the base URL decides, a Kimi
    host's always and an operator's own gateway's never (#824's review, MINOR 5 and A)."""
    from aisquare.services import account_provider

    kimi = claude_kimi.is_kimi_model(model)
    pane = {name: model for name in claude_provider.MODEL_VARS}  # a pane's model pins
    assert bool(account_provider.inherited_routing(pane)) is kimi
    gateway = {claude_provider.BASE_URL_VAR: "https://llm-gateway.corp.example"}
    assert account_provider.inherited_routing({**pane, **gateway}) == ()
    assert account_provider.inherited_routing(pane, inherited=gateway) == ()
    kimi_url = {claude_provider.BASE_URL_VAR: claude_provider.REGIONS["global"]}
    assert account_provider.inherited_routing({**pane, **kimi_url})
    assert account_provider.inherited_routing(pane, inherited=kimi_url)
    assert (claude_kimi.included_note(model) is not None) is kimi
    assert (pricing.included_in_plan(model) is not None) is kimi
    if kimi:  # a Kimi model is off no ladder
        assert harness.model_mismatch("tester", model, agent="claude-code") is None


def test_the_models_a_slot_may_pin_are_kimi_ids_by_the_one_predicate() -> None:
    assert claude_provider.KIMI_MODELS  # the control: the seam has models to check
    for pinned in claude_provider.KIMI_MODELS:
        assert pinned in claude_kimi.KIMI_IDS and claude_kimi.is_kimi_model(pinned)
    assert not claude_kimi.is_kimi_model("") and not claude_kimi.is_kimi_model(None)


def test_the_hand_over_crosses_providers_by_the_one_rule_and_says_its_one_message(
    fake_home: Path, work: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1's B3: the chooser had its own crossing rule and its own refusal (``pool_refusal``),
    beside A3's (``account_provider.crosses``/``crossing``), so ``fleet switch`` and a hand-over
    said two things. Now the chooser asks A3's rule and says A3's message; with that rule
    knocked out the crossing goes through, so the chooser cannot have a second rule left."""
    from aisquare.services import account_provider

    anthropic = _slot("work@example.com", "tok-work")  # the row leaving it
    kimi = _kimi_slot("b", auto=True)
    service.set_default(str(kimi.slot), project=work)  # the ladder's fallback would take it
    fetch = _room(**{"tok-work": 99, "kimi_b": 1})

    by_hand = service.choose_for_handover(
        role="coder", project=work, exclude=(anthropic.slot,), fetch=fetch
    )

    assert by_hand.account is None, by_hand.notes
    said = account_provider.crossing(anthropic.agent, anthropic.slot, kimi)
    assert said is not None and said in by_hand.notes  # A3's words, the ones the switch says
    assert "cannot move between model providers" in said
    assert [
        a.slot
        for a in service.same_provider([anthropic, kimi], (anthropic.slot,), agent=anthropic.agent)
    ] == [anthropic.slot]

    # Knocked out, the one rule lets it through: nothing else in the chooser holds it back.
    monkeypatch.setattr(account_provider, "crosses", lambda *a, **k: False)
    crossed = service.choose_for_handover(
        role="coder", project=work, exclude=(anthropic.slot,), fetch=fetch
    )
    assert crossed.account is not None and crossed.account.slot == kimi.slot
