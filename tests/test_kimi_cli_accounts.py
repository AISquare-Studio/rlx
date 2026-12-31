"""Kimi Code CLI's account slots (#111, KB2): each slot its own ``KIMI_CODE_HOME``.

Off recorded shapes and fakes alone: no real ``kimi``, no network, fake tokens (never a real
key). The ``/usages`` answer is the one Kimi Code CLI's own reader parses
(``tests/test_kimi_accounts_usage._usages``, measured 2026-12-03); ``/me`` is the answer its
``parseManagedUserInfoPayload`` reads (2.9.0's bundle); the failed ``turn.ended`` is the record
Kimi Code 2.9.0 wrote under tmux when its model answered with Kimi's monthly-quota 429
(2026-12-05, the loopback stub).
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core import kimi_accounts as kimi
from aisquare.core.agent_adapters import claude_kimi, claude_provider, get_adapter
from aisquare.core.config import load_config, save_config
from aisquare.core.store import store_session
from aisquare.models import ClaudeAccount, FleetAgent, ProjectInfo, TeamSession, UsageCause
from aisquare.services import agent_events, handoff
from aisquare.services import claude_accounts as service
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks as hooks_service
from aisquare.services import team as team_service
from tests import fakebin
from tests.test_adapter_contract import _moments, _written
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _command,
    _flag,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_hand_off_across_agents import _ran, _ready_as
from tests.test_kimi_accounts_usage import _kimi_slot, _usages
from tests.test_usage_aware_accounts import _payload, _Usage
from tests.test_usage_aware_accounts import _slot as _claude_account

KIMI = get_adapter("kimi")
WIRE = "wire.jsonl"
GLOBAL_API = "https://api.kimi.ai/coding/v1"
CHINA_API = "https://api.kimi.com/coding/v1"
QUOTA = (
    "You've reached your monthly usage limit for this billing cycle. Your quota will be "
    "refreshed in the next cycle. To continue now, purchase extra usage or upgrade your plan: "
    "https://www.kimi.com/membership/subscription?tab=quota"
)
#: The record Kimi Code 2.9.0 wrote for the turn its monthly quota failed (its modelSteps out).
QUOTA_TURN_ENDED: dict[str, Any] = {
    "type": "turn.ended",
    "agentId": "main",
    "turnId": 10,
    "reason": "failed",
    "error": {
        "code": "provider.api_error",
        "message": QUOTA,
        "name": "APIProviderQuotaExhaustedError",
        "details": {"requestId": None, "statusCode": 429},
        "retryable": False,
    },
    "durationMs": 17,
    "continuation": "none",
    "time": 1796460468548,
}
#: ``/me`` as Kimi Code's ``parseManagedUserInfoPayload`` reads it (more than rlx keeps).
ME = {
    "user_id": "d1kimi000test",
    "nickname": "owner",
    "status": "active",
    "region": "global",
    "user_level": 30,
    "user_level_name": "Allegretto",
    "email": "owner@example.com",
    "phone": {"number": "+10000000000"},
}


def _config(base_url: str = GLOBAL_API, key: str = "oauth/kimi-code") -> str:
    """``config.toml`` as ``kimi login`` writes it."""
    return (
        '[providers."managed:kimi-code"]\n'
        'type = "kimi"\n'
        f'base_url = "{base_url}"\n'
        'api_key = ""\n'
        f'oauth = {{ storage = "file", key = "{key}" }}\n'
    )


def _sign_in(
    home: Path,
    name: str = "one",
    *,
    base_url: str = GLOBAL_API,
    expires_at: datetime | None = None,
    revoked: bool = False,
    access: bool = True,
    refresh: str | None = None,
) -> None:
    """A Kimi Code login in ``home``, as ``kimi login`` leaves it: fake tokens. ``refresh`` keeps
    another login's refresh token, as Kimi's renewal of the access token does."""
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(_config(base_url), encoding="utf-8")
    body: dict[str, Any] = {
        "refresh_token": refresh or f"kimi-test-refresh-{name}",
        "expires_at": (expires_at or datetime.now(UTC) + timedelta(minutes=15)).timestamp(),
        "scope": "kimi-code",
        "token_type": "Bearer",
        "expires_in": 900,
    }
    if access:
        body["access_token"] = f"kimi-test-access-{name}"
    if revoked:
        body["revoked_reason_code"] = "user_logout"
    (home / "credentials").mkdir(exist_ok=True)
    (home / "credentials" / "kimi-code.json").write_text(json.dumps(body), encoding="utf-8")


class _Kimi:
    """Kimi's API by bearer: ``/usages`` and ``/me`` answers per token, and every request kept
    as (url, the bearer it carried)."""

    def __init__(
        self,
        usages: Mapping[str, dict[str, Any] | int] | None = None,
        me: Mapping[str, dict[str, Any] | int] | None = None,
    ) -> None:
        self.usages = dict(usages or {})
        self.me = dict(me or {})
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        token = headers["Authorization"].removeprefix("Bearer ")
        self.calls.append((url, token))
        table = self.me if url.endswith("/me") else self.usages
        answer = table.get(token, 404)
        if isinstance(answer, int):
            return answer, b'{"error":{"type":"invalid_authentication_error"}}'
        return 200, json.dumps(answer).encode()


def _slot(name: str = "one", **login: Any) -> ClaudeAccount:
    account = core.create_account("kimi")
    _sign_in(account.config_dir, name, **login)
    return account


# --- the slot and its region ----------------------------------------------------------------


def test_a_new_slot_names_its_sign_ins_region_global_unless_told(fake_home: Path) -> None:
    """``kimi login`` with no ``--region`` signs in to the region its home's marker names:
    a new slot's is global, or the one ``accounts add --agent kimi --region`` chose; no other
    agent's slot gets one."""
    plain = core.create_account("kimi")
    china = core.create_account("kimi", region="china")
    claude = core.create_account()
    codex = core.create_account("codex")

    assert (plain.config_dir / "region").read_text(encoding="utf-8") == "global\n"
    assert (china.config_dir / "region").read_text(encoding="utf-8") == "mainland-cn\n"
    assert (kimi.region(plain.config_dir), kimi.region(china.config_dir)) == ("global", "china")
    assert not (claude.config_dir / "region").exists()
    assert not (codex.config_dir / "region").exists()
    assert kimi.provider(china.config_dir).api == CHINA_API  # signed in nowhere yet: its region's
    with pytest.raises(ValueError, match="no Kimi Code region"):
        kimi.write_region(plain.config_dir, "moon")


def test_add_takes_a_region_for_kimi_alone(fake_home: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["accounts", "add", "--region", "china"])
    assert result.exit_code != 0
    assert (
        "--region go with --kimi only, or with --ergo (--region also with --agent kimi)"
        in result.output
    )
    result = runner.invoke(app, ["accounts", "add", "--agent", "kimi", "--region", "moon"])
    assert result.exit_code != 0 and "--region is global or china for Kimi Code" in result.output
    assert core.managed_accounts() == []


@pytest.fixture
def stub_kimi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A ``kimi`` on PATH whose ``login`` writes a login (fake tokens) into ``$KIMI_CODE_HOME``,
    keeping beside it the region marker it found there (``stub-saw-region``)."""
    helper = tmp_path / "stub-kimi.py"
    helper.write_text(
        "import json, os, sys\n"
        "if sys.argv[1:2] == ['login']:\n"
        "    home = os.environ['KIMI_CODE_HOME']\n"
        "    with open(os.path.join(home, 'region')) as f:\n"
        "        saw = f.read()\n"
        "    with open(os.path.join(home, 'stub-saw-region'), 'w') as f:\n"
        "        f.write(saw)\n"
        f"    config = {_config(CHINA_API)!r}\n"
        "    with open(os.path.join(home, 'config.toml'), 'w') as f:\n"
        "        f.write(config)\n"
        "    os.makedirs(os.path.join(home, 'credentials'), exist_ok=True)\n"
        "    login = {'access_token': 'kimi-test-access-stub', 'refresh_token': 'kimi-test-r',\n"
        "             'expires_at': 4102444800.0, 'expires_in': 900}\n"
        "    with open(os.path.join(home, 'credentials', 'kimi-code.json'), 'w') as f:\n"
        "        json.dump(login, f)\n"
        "    print('signed in')\n",
        encoding="utf-8",
    )
    script = fakebin.executable_fake(
        tmp_path / "kimi-bin",
        "kimi",
        posix=f'"{sys.executable}" "{helper}" "$@"',
        windows=f'"{sys.executable}" "{helper}" %*',
    )
    fakebin.prepend_to_path(script.parent, monkeypatch)
    return script


def test_add_signs_a_new_slot_in_to_the_region_it_names_and_holds_it_out(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, stub_kimi: Path
) -> None:
    """``accounts add --agent kimi --region china``: the slot's marker names the region
    before ``kimi login`` runs in it, the login lands, ``/me`` is asked as it lands (in the
    region's host) so the add names who signed in, and the add ends saying the slot is out of
    automatic selection until the owner enables it (decision 100)."""
    from aisquare.cli import accounts as accounts_cli

    monkeypatch.setattr(accounts_cli, "not_interactive_reason", lambda: None)
    api = _Kimi(me={"kimi-test-access-stub": ME})
    monkeypatch.setattr(service, "http_get", api)

    result = CliRunner().invoke(app, ["accounts", "add", "--agent", "kimi", "--region", "china"])

    assert result.exit_code == 0, result.output
    [slot] = core.managed_accounts("kimi")
    assert (slot.config_dir / "stub-saw-region").read_text(encoding="utf-8") == "mainland-cn\n"
    assert api.calls == [  # who it is, and the workspace it is on (#5)
        (f"{CHINA_API}/me", "kimi-test-access-stub"),
        (f"{CHINA_API}/workspaces", "kimi-test-access-stub"),
    ]
    assert f"Added Kimi Code account {slot.slot}: owner@example.com" in result.stderr
    assert f"out of automatic selection until you opt in: rlx accounts enable {slot.slot}" in (
        " ".join(result.stderr.split())
    )
    assert not core.auto_selectable(slot) and "kimi-test-" not in result.output


# --- the login: landing, its states ----------------------------------------------------------


def test_the_sign_in_lands_when_the_credential_file_holds_a_new_login(fake_home: Path) -> None:
    account = core.create_account("kimi")
    accounts = KIMI.accounts
    assert accounts is not None
    assert accounts.login_fingerprint(account) is None and not accounts.signed_in(account)
    assert accounts.token_state(account) == "missing" and accounts.identity(account) is None
    assert service.sign_in_landed(account) is None

    _sign_in(account.config_dir, "one")
    first = accounts.login_fingerprint(account)
    landed = service.sign_in_landed(account)
    assert first is not None and accounts.token_state(account) == "ok"
    assert landed is not None and landed.email == kimi.PENDING_IDENTITY
    assert landed.account_uuid == f"kimi-slot:{account.slot}"  # its own until /me says
    assert service.sign_in_landed(account, since=first) is None  # the same login: not yet

    _sign_in(account.config_dir, "two")  # a log-in over it, or Kimi's renewal
    assert accounts.login_fingerprint(account) not in (None, first)
    assert service.sign_in_landed(account, since=first) is not None

    _sign_in(account.config_dir, "two", revoked=True)  # /logout, or Kimi revoked it
    assert accounts.login_fingerprint(account) is None and not accounts.signed_in(account)
    assert accounts.token_state(account) == "expired"


def test_its_login_is_the_credential_its_config_names_and_never_a_path(fake_home: Path) -> None:
    home = core.create_account("kimi").config_dir
    (home / "config.toml").write_text(_config(key="oauth/work"), encoding="utf-8")
    assert kimi.credentials_path(home) == home / "credentials" / "work.json"
    (home / "config.toml").write_text(_config(key="oauth/../../secrets"), encoding="utf-8")
    assert kimi.credentials_path(home) == home / "credentials" / "kimi-code.json"
    (home / "config.toml").write_text("not toml [", encoding="utf-8")
    assert kimi.credentials_path(home) == home / "credentials" / "kimi-code.json"
    (home / "credentials").mkdir()
    (home / "credentials" / "kimi-code.json").mkdir()  # a folder where the file goes
    assert (
        KIMI.accounts is not None
        and KIMI.accounts.token_state(ClaudeAccount(slot=99, config_dir=home, agent="kimi"))
        == "unreadable"
    )


# --- usage and who it is -------------------------------------------------------------------


def test_usages_reads_its_windows_and_me_names_the_slot_once_a_day(fake_home: Path) -> None:
    now = datetime.now(UTC)
    account = _slot("one", expires_at=now + timedelta(days=3))  # outlives the reads below
    accounts = KIMI.accounts
    assert accounts is not None
    api = _Kimi(
        {"kimi-test-access-one": _usages(0.4, month=0.6, now=now)}, me={"kimi-test-access-one": ME}
    )

    reading = accounts.usage(account, now=now, fetch=api)

    assert reading.available and [w.name for w in reading.windows] == ["session", "month"]
    assert reading.window("month").used_percent == pytest.approx(60.0)  # type: ignore[union-attr]
    # The token went to Kimi's host alone, as the bearer, for /usages, then /me and the
    # workspaces the login may be on (#5).
    assert api.calls == [
        (f"{GLOBAL_API}/usages", "kimi-test-access-one"),
        (f"{GLOBAL_API}/me", "kimi-test-access-one"),
        (f"{GLOBAL_API}/workspaces", "kimi-test-access-one"),
    ]
    who = accounts.identity(account)
    assert who is not None and (who.email, who.account_uuid) == ("owner@example.com", None)
    assert accounts.subscription(account) == "Kimi Allegretto"  # as a Kimi key slot's (#112)
    kept = (account.config_dir / kimi.PROFILE_FILE).read_bytes()
    assert b"kimi-test-" not in kept and b"+10000000000" not in kept  # no token, no phone
    assert b"d1kimi000test" not in kept  # no id (decision 104)

    accounts.usage(account, now=now + timedelta(hours=1), fetch=api)
    assert [url for url, _ in api.calls].count(f"{GLOBAL_API}/me") == 1  # fresh: not asked
    accounts.usage(account, now=now + timedelta(days=1, minutes=1), fetch=api)
    assert [url for url, _ in api.calls].count(f"{GLOBAL_API}/me") == 2  # a day on: asked


def test_its_plan_reads_as_a_kimi_key_slots_does(fake_home: Path) -> None:
    """A Kimi Code CLI slot's plan column says its tier as a Kimi-backed Claude Code slot's does,
    so the two read alike side by side on the Accounts page and in ``accounts list`` (#112):
    ``claude_kimi.tier_label``. While ``/me`` has not been asked it is the brand, ``Kimi Code``;
    a slot with no sign-in has none."""
    accounts = KIMI.accounts
    assert accounts is not None
    assert accounts.subscription(core.create_account("kimi")) is None
    assert accounts.subscription(_slot("one")) == claude_provider.LABEL == "Kimi Code"
    named = ("Allegretto", "Ultra", "Kimi Ultra", None)
    assert [claude_kimi.tier_label(tier) for tier in named] == [
        "Kimi Allegretto",
        "Kimi Ultra",
        "Kimi Ultra",
        "Kimi Code",
    ]


def test_a_new_login_never_reads_as_the_last_and_its_landing_asks_who_it_is(
    fake_home: Path,
) -> None:
    """A profile names the login it was read for (by its refresh token's digest). Kimi's
    renewal of the access token keeps the refresh token: the same name, ``/me`` not asked
    again. A log-in over the slot, as another account, never reads as the last one, its name
    or its plan: until ``/me`` says, it is :data:`kimi.PENDING_IDENTITY` on the brand's plan
    (``Kimi Code``, #112), and the landing asks (``refresh_profile``, which the add command and
    the Accounts page run)."""
    now = datetime.now(UTC)
    account = _slot("one", expires_at=now + timedelta(days=3))
    accounts = KIMI.accounts
    assert accounts is not None
    second = {**ME, "email": "second@example.com", "user_level_name": "Moderato"}
    api = _Kimi(
        {
            "kimi-test-access-one": _usages(0.4, now=now),
            "kimi-test-access-renewed": _usages(0.5, now=now),
        },
        me={"kimi-test-access-one": ME, "kimi-test-access-two": second},
    )
    accounts.usage(account, now=now, fetch=api)
    assert _named(account) == ("owner@example.com", "Kimi Allegretto")

    _sign_in(account.config_dir, "renewed", expires_at=now + timedelta(days=3), refresh=_one())
    assert _named(account) == ("owner@example.com", "Kimi Allegretto")
    accounts.usage(account, now=now + timedelta(minutes=5), fetch=api)
    assert [url for url, _ in api.calls].count(f"{GLOBAL_API}/me") == 1

    before = accounts.login_fingerprint(account)
    _sign_in(account.config_dir, "two", expires_at=now + timedelta(days=3))
    landed = service.sign_in_landed(account, since=before)
    assert landed is not None and landed.email == kimi.PENDING_IDENTITY
    assert _named(account) == (kimi.PENDING_IDENTITY, "Kimi Code")

    service.refresh_profile(account, fetch=api)

    assert api.calls[-2:] == [
        (f"{GLOBAL_API}/me", "kimi-test-access-two"),
        (f"{GLOBAL_API}/workspaces", "kimi-test-access-two"),
    ]
    assert _named(account) == ("second@example.com", "Kimi Moderato")


def _one() -> str:
    return "kimi-test-refresh-one"


def _named(account: ClaudeAccount) -> tuple[str | None, str | None]:
    """Who the slot reads as and its plan, as the Accounts page shows them."""
    accounts = KIMI.accounts
    assert accounts is not None
    who = accounts.identity(account)
    return (who.email if who is not None else None), accounts.subscription(account)


def test_a_usage_read_that_fails_says_why_and_sends_no_token_it_should_not(
    fake_home: Path,
) -> None:
    accounts = KIMI.accounts
    assert accounts is not None
    now = datetime.now(UTC)
    api = _Kimi({"kimi-test-access-one": 401, "kimi-test-access-two": 429})

    def read(account: ClaudeAccount) -> tuple[UsageCause | None, str]:
        reading = accounts.usage(account, now=now, fetch=api)
        assert not reading.available and "kimi-test-" not in (reading.reason or "")
        return reading.cause, reading.reason or ""

    unsigned = core.create_account("kimi")
    revoked = _slot("gone", revoked=True)
    expired = _slot("old", expires_at=now - timedelta(minutes=1))
    elsewhere = _slot("away", base_url="https://kimi.example.net/coding/v1")
    assert read(unsigned)[0] == UsageCause.token_missing
    assert read(revoked)[0] == UsageCause.token_rejected
    assert read(expired)[0] == UsageCause.token_expired
    cause, said = read(elsewhere)
    assert cause == UsageCause.read_failed and "nothing was sent" in said
    assert api.calls == []  # none of those four sent its token anywhere

    assert read(_slot("one")) == (UsageCause.token_rejected, f"{kimi.LOGIN_REFUSED} (HTTP 401)")
    assert read(_slot("two"))[0] == UsageCause.rate_limited
    assert [url for url, _ in api.calls] == [f"{GLOBAL_API}/usages"] * 2  # no /me on a refusal


# --- limits ----------------------------------------------------------------------------------


def test_its_quota_stop_failure_is_a_usage_limit_and_its_throttle_is_not() -> None:
    def error(error_type: str) -> str | None:
        payload = {
            "hook_event_name": "StopFailure",
            "session_id": "session_d727e00c-8647-48d4-a474-1caa155f6db6",
            "cwd": "/repo",
            "error_type": error_type,
            "error_message": QUOTA,
        }
        event = KIMI.decode_event(payload)
        assert event is not None and event.kind == "turn_failed"
        return event.error

    assert error(kimi.QUOTA_ERROR) == "rate_limit"
    assert error("APIProviderRateLimitError") == "APIProviderRateLimitError"


def _wire(path: Path, *records: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def test_the_wire_names_the_quota_its_newest_turn_failed_on(tmp_path: Path) -> None:
    now = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    began = {"type": "turn.prompt", "input": [{"type": "text", "text": "go"}], "time": 1}
    done = {**QUOTA_TURN_ENDED, "reason": "completed", "error": None, "turnId": 11}
    other = {**QUOTA_TURN_ENDED, "error": {"name": "APIStatusError", "message": "boom"}}

    notice = kimi.limit_from_transcript(
        _wire(tmp_path / "w.jsonl", began, QUOTA_TURN_ENDED), now=now
    )
    assert notice is not None and notice.window == claude_kimi.MONTHLY
    assert notice.resets_at == now + claude_kimi.WINDOW_BOUNDS[claude_kimi.MONTHLY]
    later = _wire(tmp_path / "x.jsonl", QUOTA_TURN_ENDED, began, done)
    assert kimi.limit_from_transcript(later, now=now) is None  # a newer turn went through
    assert kimi.limit_from_transcript(_wire(tmp_path / "y.jsonl", other), now=now) is None
    assert kimi.limit_from_transcript(tmp_path / "gone.jsonl", now=now) is None


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_home: Path) -> ProjectInfo:
    from aisquare.core.orchestrator import team_project

    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("AISQUARE_TEAM", "1")
    monkeypatch.setattr(team_service, "_nudge_manager", lambda project_id, *, reason, board: None)
    monkeypatch.setattr(hooks_service, "_detach", lambda argv: None)
    found = team_project(root)
    with store_session() as store:
        store.onboard_project(found)
    return found


def _running(board: ProjectInfo, account: ClaudeAccount, session_id: str, wire: Path) -> None:
    """A Kimi agent's board session on ``account`` and its fleet row."""
    now = datetime.now(UTC)
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id=session_id,
                project_id=board.id,
                role="coder",
                started_at=now,
                last_seen_at=now,
                transcript_path=str(wire),
                agent="kimi",
                account=str(account.config_dir),
            )
        )
        store.upsert_fleet_agent(
            FleetAgent(
                id=f"agt_{session_id}",
                project_id=board.id,
                label=f"coder-{session_id}",
                role="coder",
                pane_id="%3",
                session_id=session_id,
                cwd=board.root,
                created_at=now,
                agent="kimi",
                account_slot=account.slot,
            )
        )


def _marks(account: ClaudeAccount) -> list[str]:
    return [mark.window for mark in service.limit_marks().get(service.account_key(account), [])]


@pytest.mark.parametrize("said", [QUOTA, ""], ids=["its-words", "the-wire"])
def test_a_quota_parks_the_session_and_marks_its_kimi_slot_monthly(
    board: ProjectInfo, tmp_path: Path, said: str
) -> None:
    """The StopFailure's words name the monthly quota; where they name none, the wire's failed
    turn does (``AgentAccounts.limit_from_transcript``). Either way the session is limited and
    its Kimi slot, never the Kimi-backed Claude Code slot beside it, takes the monthly mark
    (decision 32: every monthly limit marks)."""
    slot = _slot("one")
    beside = _kimi_slot("route-a")
    wire = _wire(tmp_path / "wire.jsonl", QUOTA_TURN_ENDED)
    _running(board, slot, "sess-kimi", wire)

    hooks_service.turn_failed(
        session_id="sess-kimi",
        error="rate_limit",
        message=said,
        transcript_path=str(wire),
        cwd=board.root,
        agent="kimi",
    )

    with store_session() as store:
        session = store.get_session("sess-kimi")
    assert session is not None and session.state == "limited"
    assert session.limit_resets_at is not None
    assert _marks(slot) == [claude_kimi.MONTHLY] and _marks(beside) == []


def test_a_reading_of_a_fresh_month_lifts_its_monthly_mark(board: ProjectInfo) -> None:
    full, fresh = _slot("one"), _slot("two")
    until = datetime.now(UTC) + timedelta(days=31)
    for account in (full, fresh):
        service.remember_limit(account.slot, claude_kimi.MONTHLY, until, agent="kimi")
    api = _Kimi(
        {
            "kimi-test-access-one": _usages(0.1, month=1.0),
            "kimi-test-access-two": _usages(0.1, month=0.2),
        }
    )

    service.read_usage([full, fresh], fetch=api)

    assert _marks(full) == [claude_kimi.MONTHLY] and _marks(fresh) == []


@pytest.mark.parametrize("usages", ["a-week-spent", "none-spent", "unread"])
def test_a_quota_whose_words_name_no_window_still_marks_its_slot(
    board: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, usages: str
) -> None:
    """A quota error in words outside Kimi's three (another language's, ``quota exhausted``),
    its wire naming no window either: the hook reads the slot's ``/usages`` and marks the
    window it shows spent, with its reset; with none spent, or none read, a short mark of the
    session window (``core.UNNAMED_LIMIT_WAIT``). Either way the next automatic pick does not
    take the slot straight back (decision 32)."""
    now = datetime.now(UTC)
    slot = _slot("one", expires_at=now + timedelta(days=3))
    unnamed = {**QUOTA_TURN_ENDED, "error": {**QUOTA_TURN_ENDED["error"], "message": "配额已用尽"}}
    wire = _wire(tmp_path / "wire.jsonl", unnamed)
    _running(board, slot, "sess-kimi", wire)
    answers = {
        "a-week-spent": {"kimi-test-access-one": _usages(0.3, week=1.0, month=0.5, now=now)},
        "none-spent": {"kimi-test-access-one": _usages(0.3, week=0.6, month=0.5, now=now)},
        "unread": {},
    }[usages]
    api = _Kimi(answers)
    monkeypatch.setattr(service, "http_get", api)

    hooks_service.turn_failed(
        session_id="sess-kimi",
        error="rate_limit",
        message="quota exhausted",
        transcript_path=str(wire),
        cwd=board.root,
        agent="kimi",
    )

    assert api.calls[0] == (f"{GLOBAL_API}/usages", "kimi-test-access-one")  # then /me, if due
    with store_session() as store:
        session = store.get_session("sess-kimi")
    assert session is not None and session.state == "limited"
    resets = session.limit_resets_at
    assert resets is not None
    if usages == "a-week-spent":
        assert _marks(slot) == [claude_kimi.WEEKLY]
        assert abs(resets - (now + timedelta(days=3))) < timedelta(minutes=1)
    else:
        assert _marks(slot) == [claude_kimi.SESSION]
        assert abs(resets - (now + core.UNNAMED_LIMIT_WAIT)) < timedelta(minutes=1)


def test_a_claude_code_rate_limit_naming_no_window_reads_nothing_more(
    board: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code's limit names its reset in its own words: the Kimi fallback asks nothing
    for it, neither a usage read nor the store (its limits are its readings)."""

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("asked for a Claude Code limit")

    monkeypatch.setattr(service, "unnamed_limit_notice", refused)
    assert hooks_service._unnamed_notice("sess-claude", "claude-code") is None
    assert hooks_service._unnamed_notice("sess-claude", None) is None


#: ``/me`` with a name of each kind rlx might keep, each unlike any other text in the suite.
PRIVATE_ME = {
    **ME,
    "user_id": "zq-user-id-0104",
    "email": "zq-owner-0104@example.test",
    "nickname": "zq-nickname-0104",
}
PRIVATE = (b"zq-user-id-0104", b"zq-owner-0104@example.test", b"zq-nickname-0104")


def _holding(root: Path) -> dict[str, list[bytes]]:
    """Every file under ``root`` that holds any of :data:`PRIVATE`, by its path, with those
    it holds."""
    found: dict[str, list[bytes]] = {}
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            raw = path.read_bytes()
            if held := [text for text in PRIVATE if text in raw]:
                found[str(path.relative_to(root))] = held
    return found


def test_who_a_kimi_slot_is_stays_in_its_profile_and_goes_with_the_slot(
    board: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision 104, by a search of every byte the test's machine holds. ``/me``'s email is
    kept for display in the slot's 0600 profile alone, as a Claude Code slot's email is in its
    ``.claude.json``; the nickname (with an email to show) and the user id nowhere. After the
    listings, a usage wait (a 429, kept in the store per login), the quota hook (the board,
    metrics) and a role binding that names the slot: nothing else holds any of it, the
    ``--json`` names no id; and the slot's removal takes the profile with it, its retired
    folder keeps none, and no binding is retargeted to the email."""
    from aisquare.services import settings as settings_service

    now = datetime.now(UTC)
    slot = _slot("one", expires_at=now + timedelta(days=3))
    api = _Kimi(
        {"kimi-test-access-one": _usages(0.4, month=0.6, now=now)},
        me={"kimi-test-access-one": PRIVATE_ME},
    )
    monkeypatch.setattr(service, "http_get", api)
    runner = CliRunner()

    service.read_usage([slot], fetch=api)  # /usages, then /me
    assert runner.invoke(app, ["accounts", "list", "--usage"]).exit_code == 0
    listed = runner.invoke(app, ["--json", "accounts", "list", "--usage"])
    assert listed.exit_code == 0 and "zq-user-id-0104" not in listed.output
    [row] = [
        row for row in json.loads(listed.output)["accounts"] if row["account"]["agent"] == "kimi"
    ]
    assert row["identity"] == {  # what the Accounts page shows: the email, no id
        "email": "zq-owner-0104@example.test",
        "organization": None,
        "account_uuid": None,
    }
    api.usages["kimi-test-access-one"] = 429  # a usage wait, kept per login
    service.read_usage([slot], fetch=api, now=now + timedelta(minutes=6))
    wire = _wire(tmp_path / "wire.jsonl", QUOTA_TURN_ENDED)
    _running(board, slot, "sess-kimi", wire)
    hooks_service.turn_failed(
        session_id="sess-kimi",
        error="rate_limit",
        message=QUOTA,
        transcript_path=str(wire),
        cwd=board.root,
        agent="kimi",
    )
    settings_service.bind_role("coder", account=str(slot.slot))
    profile = slot.config_dir / kimi.PROFILE_FILE

    assert _holding(tmp_path) == {
        str(profile.relative_to(tmp_path)): [b"zq-owner-0104@example.test"]
    }
    if sys.platform != "win32":
        assert profile.stat().st_mode & 0o777 == 0o600

    retired = service.remove(slot, force=True)  # its agent still runs

    assert retired.is_dir() and not (retired / kimi.PROFILE_FILE).exists()
    assert _holding(tmp_path) == {}


# --- the hand-over -----------------------------------------------------------------------------


@pytest.fixture
def kimi_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = fakebin.executable_fake(
        tmp_path / "kimi-bin",
        "kimi",
        windows='echo fake kimi: "%*"\nset /p line=',
        posix='echo "fake kimi: $*"\nread line',
    )
    fakebin.prepend_to_path(script.parent, monkeypatch)
    return script


def _limited_kimi_agent(board: ProjectInfo, on: ClaudeAccount) -> tuple[FleetAgent, Path]:
    """A Kimi agent spawned on ``on`` whose session its monthly quota parked ``limited``, its
    wire in the slot's home ending on the failed turn."""
    agent = fleet_service.spawn(
        board, "coder", agent="kimi", worktree=False, account=str(on.slot)
    ).agent
    assert agent.agent == "kimi" and agent.account_slot == on.slot
    wire = _wire(
        on.config_dir / "sessions" / "wd_repo_000000000000" / "s1" / "agents" / "main" / WIRE,
        QUOTA_TURN_ENDED,
    )
    now = datetime.now(UTC)
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id="kimi-session-one",
                project_id=board.id,
                role="coder",
                started_at=now,
                last_seen_at=now,
                transcript_path=str(wire),
                agent="kimi",
                account=str(on.config_dir),
            )
        )
        stored = store.get_fleet_agent(agent.id)
        assert stored is not None
        store.upsert_fleet_agent(stored.model_copy(update={"session_id": "kimi-session-one"}))
        store.mark_limited("kimi-session-one", now + timedelta(days=31))
    return agent, wire


def _monthly(account: ClaudeAccount) -> None:
    until = datetime.now(UTC) + timedelta(days=31)
    service.remember_limit(account.slot, claude_kimi.MONTHLY, until, agent="kimi")


def _enable(account: ClaudeAccount) -> None:
    """The owner's opt-in, as ``accounts enable`` and asq's Enable make it."""
    service.set_disabled(service.ref_for(account), False)


def _route(monkeypatch: pytest.MonkeyPatch, anthropic: dict[str, Any], kimi_api: _Kimi) -> None:
    """One fetch for both providers: Kimi's hosts to ``kimi_api``, Anthropic's to a scripted
    endpoint answering ``anthropic`` by token."""
    claude = _Usage(anthropic)

    def fetch(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        route = kimi_api if ".kimi." in url else claude
        return route(url, headers, timeout)

    monkeypatch.setattr(service, "http_get", fetch)


@pytest.mark.parametrize("idle", [False, True], ids=["read", "idle-past-its-token"])
def test_a_limited_kimi_agent_is_handed_to_the_kimi_slot_with_room_fresh(
    tmux: FakeTmux,  # noqa: F811 - pytest resolves fixtures by NAME
    kimi_on_path: Path,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    idle: bool,
) -> None:
    """Only among Kimi Code CLI slots: never the Kimi-backed Claude Code slot or the Claude
    Code slot beside them, with room as they have, nor a Kimi slot whose login Kimi revoked,
    and only one the owner enabled (decision 100: a new Kimi slot is no automatic pick until
    then). Its session lives in the home it leaves, so it starts fresh there with the
    hand-off brief (``resumes_across_homes`` False). A slot idle past its access token's
    life reads ``token_expired``, which its next session renews: with no limit mark it has
    room (``AgentAccounts.limits_from_errors``), as an unread Kimi-backed slot has."""
    full = _slot("full")
    _slot("revoked", revoked=True)  # before the roomy one on the ladder: never the target
    _kimi_slot("route-a")  # a Kimi-backed Claude Code slot on the ladder: never the target
    core.create_account()  # a Claude Code slot: never the target either
    roomy = _slot("roomy", expires_at=datetime.now(UTC) - timedelta(minutes=5) if idle else None)
    _monthly(full)
    api = _Kimi(
        {
            "kimi-test-access-roomy": _usages(0.1, month=0.2),
            "sk-kimi-test-route-a": _usages(0.0, month=0.0),
        }
    )
    monkeypatch.setattr(service, "http_get", api)
    agent, wire = _limited_kimi_agent(project, full)

    # Held out until the owner enables it: the hand-over finds nowhere, and stops nothing.
    with pytest.raises(fleet_service.FleetError, match="no account under the line"):
        fleet_service.switch(project, agent.label, reason="monthly limit", automatic=True)
    assert len(tmux.spawned) == 1
    _enable(roomy)

    receipt = fleet_service.switch(project, agent.label, reason="monthly limit", automatic=True)

    assert (receipt.from_slot, receipt.to_slot) == (full.slot, roomy.slot)
    assert receipt.to_agent == "kimi" and not receipt.crossed and receipt.resumed is False
    assert _flag(_command(tmux), "--account") == str(roomy.slot)
    assert str(wire) not in " ".join(_command(tmux))  # fresh: the old wire is never resumed


@pytest.mark.parametrize("enabled", [False, True], ids=["held", "enabled"])
def test_a_hand_over_crosses_onto_a_kimi_slot_only_once_the_owner_enabled_it(
    tmux: FakeTmux,  # noqa: F811 - pytest resolves fixtures by NAME
    kimi_on_path: Path,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    enabled: bool,
) -> None:
    """Decision 100: a Claude Code agent whose own accounts are all full crosses onto a Kimi
    Code CLI slot with room only once the owner enabled that slot; held, it is nowhere to go,
    for the hook's gate and the hand-over alike, and nothing is stopped."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    full = _claude_account("full@example.com", "tok-full", expires_in=timedelta(days=3650))
    target = _slot("roomy")
    _route(
        monkeypatch,
        {"tok-full": _payload(97)},
        _Kimi({"kimi-test-access-roomy": _usages(0.1, month=0.2)}),
    )
    if enabled:
        _enable(target)
    agent = fleet_service.spawn(project, "coder", worktree=False, account=str(full.slot)).agent
    _ran(agent, _written(_moments(get_adapter("claude-code"))["asked"], tmp_path / "t.jsonl"))
    _ready_as(tmux, monkeypatch, "kimi")

    assert handoff.somewhere_across(full.slot, "claude-code") is enabled
    if not enabled:
        with pytest.raises(fleet_service.FleetError, match="no account under the line"):
            fleet_service.switch(project, agent.label, reason="5h limit", automatic=True)
        assert len(tmux.spawned) == 1
        return
    receipt = fleet_service.switch(project, agent.label, reason="5h limit", automatic=True)
    assert receipt.crossed and (receipt.to_agent, receipt.to_slot) == ("kimi", target.slot)
    assert _flag(_command(tmux), "--account") == str(target.slot)


@pytest.mark.parametrize("crossing", [True, False], ids=["setting-on", "setting-off"])
def test_a_kimi_agent_crosses_off_kimi_once_every_kimi_slot_is_full_as_the_setting_says(
    tmux: FakeTmux,  # noqa: F811 - pytest resolves fixtures by NAME
    kimi_on_path: Path,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    crossing: bool,
) -> None:
    """Decision 100: off Kimi, like any agent. Every enabled Kimi slot marked full, the
    hand-over crosses to the Claude Code account with room while ``[accounts]
    cross_agent_handover`` is on (fresh, with the brief), and refuses while it is off."""
    if not crossing:
        config = load_config()
        config.accounts.cross_agent_handover = False
        save_config(config)
    full, other = _slot("full"), _slot("other")
    for account in (full, other):
        _enable(account)
        _monthly(account)
    claude = _claude_account("roomy@example.com", "tok-roomy", expires_in=timedelta(days=3650))
    _route(monkeypatch, {"tok-roomy": _payload(20)}, _Kimi())
    agent, _wire_path = _limited_kimi_agent(project, full)
    _ready_as(tmux, monkeypatch, "claude")

    assert handoff.somewhere_across(full.slot, "kimi") is crossing
    if not crossing:
        with pytest.raises(fleet_service.FleetError, match="no account under the line"):
            fleet_service.switch(project, agent.label, reason="monthly limit", automatic=True)
        assert len(tmux.spawned) == 1
        return
    receipt = fleet_service.switch(project, agent.label, reason="monthly limit", automatic=True)
    assert receipt.crossed and (receipt.to_agent, receipt.to_slot) == ("claude-code", claude.slot)
    assert receipt.resumed is False


def test_a_kimi_slot_needs_the_owners_opt_in_and_says_so(fake_home: Path) -> None:
    """Decision 100's rule, at its one predicate: every Kimi Code CLI slot needs the opt-in, a
    Claude Code or Codex one none; ``accounts enable`` gives it and says so, ``disable``
    takes it back, and a launch with no ``--account`` is refused while the only slot is
    held (``HeldOut``), naming both ways to run it."""
    slot = _slot("one")
    claude, codex = core.create_account(), core.create_account("codex")
    assert [core.needs_opt_in(a) for a in (slot, claude, codex)] == [True, False, False]
    assert service.auto_pickable([slot, claude, codex]) == [claude, codex]
    with pytest.raises(service.HeldOut, match=f"accounts enable {slot.slot}"):
        service.choose(None, agent="kimi")

    result = CliRunner().invoke(app, ["accounts", "enable", str(slot.slot)])
    assert result.exit_code == 0 and claude_kimi.ENABLED_NOTE in result.output, result.output
    assert core.auto_selectable(slot) and service.auto_pickable([slot]) == [slot]
    marker = json.loads((slot.config_dir / core.MARKER).read_text(encoding="utf-8"))
    assert marker[claude_kimi.AUTO_FIELD] is True and marker["agent"] == "kimi"

    assert CliRunner().invoke(app, ["accounts", "disable", str(slot.slot)]).exit_code == 0
    assert not core.auto_selectable(slot)


def test_a_machine_with_no_kimi_reads_as_before_and_one_with_it_offers_it(
    fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision 103: with no ``kimi`` installed and no Kimi slot, ``aisquare accounts`` lists no
    Kimi install (nor ``--json``'s ``installs``), its last line offers no ``--agent kimi``, a
    hand-over has nowhere on Kimi to go and the SSH refusal names no Kimi agent. Installed, each
    offers it but the hand-over (no slot to go to); with a slot, even uninstalled, the
    hand-over too. The accounts' ``--agent`` help never names it (drawn before any look)."""
    from aisquare.cli import accounts as accounts_cli

    bare = tmp_path / "bare-bin"
    bare.mkdir()
    monkeypatch.setenv("PATH", str(bare))
    every = handoff.other_agents("codex", which=lambda binary: "/bin/x")
    runner = CliRunner()

    def offered() -> tuple[bool, bool, bool, bool, bool, bool]:
        said = runner.invoke(app, ["accounts"]).output
        listed = json.loads(runner.invoke(app, ["--json", "accounts", "list"]).output)
        return (
            "kimi" in core.offered_agents(),
            "Kimi Code (experimental)" in said,  # its install's line
            "kimi (experimental)]"
            in said,  # the last line's `[--agent codex | kimi (experimental)]`
            "kimi" in listed["installs"],
            "kimi" in handoff.other_agents("codex", which=lambda binary: "/bin/x"),
            "Kimi Code agent" in fleet_service._file_login_agents(),
        )

    assert every == ("claude-code",)
    assert offered() == (False, False, False, False, False, False)
    found = fakebin.executable_fake(bare, "kimi", posix="exit 0", windows="exit /b 0")
    assert offered() == (True, True, True, True, False, True)
    found.unlink()
    _slot("one")
    assert offered() == (True, True, True, True, True, True)
    assert "kimi" not in accounts_cli.whose_account_help()


# --- a hook names its transcript ----------------------------------------------------------------


def test_a_hook_that_names_no_transcript_is_given_the_one_its_reader_lists(tmp_path: Path) -> None:
    """Kimi Code's hooks name no transcript: the event takes the one the agent's reader lists
    for the session in the hook's home; one it lists none for, or a reader that raises, keeps
    the event as it came."""
    from dataclasses import replace

    event = KIMI.decode_event(
        {"hook_event_name": "Stop", "session_id": "session_abc", "cwd": "/repo"}
    )
    assert event is not None and event.transcript_path is None
    wire = tmp_path / "wd_repo_x" / "session_abc" / "agents" / "main" / "wire.jsonl"

    class Reader:
        def conversations(self, home: Path) -> list[tuple[str, Path]]:
            assert home == tmp_path
            return [("session_other", tmp_path / "other.jsonl"), ("session_abc", wire)]

    class Broken:
        def conversations(self, home: Path) -> list[tuple[str, Path]]:
            raise OSError("gone")

    class _Adapter:
        def __init__(self, reader: object) -> None:
            self.transcript_reader = reader

    found = agent_events._with_transcript(_Adapter(Reader()), event, tmp_path)  # type: ignore[arg-type]
    assert found.transcript_path == str(wire)
    assert agent_events._with_transcript(_Adapter(Broken()), event, tmp_path) is event  # type: ignore[arg-type]
    assert agent_events._with_transcript(_Adapter(None), event, tmp_path) is event  # type: ignore[arg-type]
    named = replace(event, transcript_path="/elsewhere.jsonl")
    assert agent_events._with_transcript(_Adapter(Reader()), named, tmp_path) is named  # type: ignore[arg-type]
