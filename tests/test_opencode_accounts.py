"""opencode's accounts: a folder each, one sign-in, OpenCode Go's usage or what it cost.

Every sign-in here is made up (:mod:`tests.opencode_account`) and no request leaves the machine.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import claude_accounts as core
from aisquare.core import experimental
from aisquare.core.agent_adapters import (
    get_adapter,
    opencode_accounts,
    opencode_home,
    opencode_launch,
    opencode_start,
    opencode_trust,
)
from aisquare.models import (
    ClaudeAccount,
    FleetAgent,
    FleetAgentStatus,
    UsageCause,
    UsageWindow,
)
from aisquare.services import claude_accounts as service
from aisquare.services import fleet, project_trust
from tests.opencode_account import EMAIL, account, ended, key, sign_in, spent

REAL_REFRESH = service._run_token_refresh  # ``conftest.no_token_refresh`` stubs it in each test

AGENT = opencode_accounts.AGENT
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
#: The answer of OpenCode Go's usage address, by its documentation.
GO: dict[str, Any] = {
    "usage": {
        "rolling": {"status": "ok", "percent": 38, "resetsAt": "2026-12-30T14:00:00.000Z"},
        "weekly": {"status": "ok", "percent": 12, "resetsAt": "2027-01-04T00:00:00.000Z"},
        "monthly": {"status": "ok", "percent": 9, "resetsAt": "2027-01-20T00:00:00.000Z"},
    }
}


class Asked:
    """OpenCode's usage address: one answer, and each request made for it."""

    def __init__(self, status: int = 200, body: object = GO) -> None:
        self.answer = status, json.dumps(body).encode()
        self.requests: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        self.requests.append((url, dict(headers)))
        return self.answer


@pytest.fixture(autouse=True)
def opencode_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(experimental.OPENCODE.env, "1")


@pytest.fixture
def slot() -> ClaudeAccount:
    return core.create_account(AGENT)


# --- the folder --------------------------------------------------------------------------------


def test_a_new_account_is_a_folder_nothing_of_the_persons_own_reaches(slot: ClaudeAccount) -> None:
    home = slot.config_dir
    assert core.launch_env(slot) == {
        "OPENCODE_CONFIG_DIR": str(home),
        "OPENCODE_DB": str(home / "opencode.db"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_STATE_HOME": str(home / "state"),
    }
    assert json.loads((home / "service.json").read_text(encoding="utf-8")) == {"disabled": True}
    shell = {"XDG_DATA_HOME": "/the/persons"}
    env = core.apply_launch_env(dict(shell), slot, shell=shell)
    assert env["AISQUARE_PLAIN_XDG_DATA_HOME"] == "/the/persons"


def test_the_persons_own_opencode_is_never_one_of_the_accounts(
    slot: ClaudeAccount, isolated_user_home: Path
) -> None:
    own = core.default_account(agent=AGENT)
    sign_in(own.config_dir, "opencode", account())
    core.take_on_plain_home(AGENT)
    assert [each.slot for each in core.list_accounts() if each.agent == AGENT] == [slot.slot]


def test_an_account_waits_for_its_owner_to_let_it_be_picked(slot: ClaudeAccount) -> None:
    assert core.needs_opt_in(slot)
    assert not core.auto_selectable(slot)


# --- who is signed in --------------------------------------------------------------------------


def test_nobody_is_signed_in_until_opencode_has_made_its_database(slot: ClaudeAccount) -> None:
    kind = core.kind(AGENT)
    for made in (False, True):
        if made:
            (slot.config_dir / "opencode.db").touch()
        assert kind.identity(slot) is None
        assert kind.token_state(slot) == "missing"
        assert not kind.signed_in(slot)
        assert kind.login_fingerprint(slot) is None


def test_an_opencode_account_is_named_by_its_person(slot: ClaudeAccount) -> None:
    sign_in(slot.config_dir, "opencode", account())
    status = service.describe(slot)
    assert status.identity is not None
    assert (status.identity.email, status.identity.organization) == (EMAIL, "Test Org")
    assert (status.signed_in, status.token_state) == (True, "ok")
    assert status.subscription == "OpenCode"
    assert status.hooks_installed, "each launch brings rlx's plugin: there is nothing to install"


@pytest.mark.parametrize(
    ("provider", "named", "plan"),
    [
        ("opencode-go", "OpenCode Go key", "OpenCode Go"),
        ("anthropic", "Anthropic key", "Anthropic · pay per use"),
        ("mistral", "mistral key", "mistral · pay per use"),
    ],
)
def test_a_key_is_named_by_its_provider_and_never_shown(
    slot: ClaudeAccount, provider: str, named: str, plan: str
) -> None:
    sign_in(slot.config_dir, provider, key("made-up-secret"))
    status = service.describe(slot)
    assert status.identity is not None
    assert status.identity.email == named
    assert status.subscription == plan
    login = opencode_home.current(slot.config_dir)
    assert "made-up-secret" not in f"{login!r}{status.model_dump_json()}"


def test_the_last_sign_in_is_the_accounts(slot: ClaudeAccount) -> None:
    sign_in(slot.config_dir, "anthropic", key("first"), ident="crd_1", at=1)
    sign_in(slot.config_dir, "openai", key("second"), ident="crd_2", at=2)
    sign_in(slot.config_dir, "anthropic", key("third"), ident="crd_3", at=3)
    held = opencode_home.read_logins(slot.config_dir)
    assert [(login.integration, login.secret) for login in held] == [
        ("anthropic", "third"),
        ("openai", "second"),
    ]


def test_a_sign_in_opencode_could_not_renew_asks_for_another(slot: ClaudeAccount) -> None:
    sign_in(slot.config_dir, "opencode", ended())
    status = service.describe(slot)
    assert (status.signed_in, status.token_state) == (False, "expired")
    problem = service.usage_problem(status, None)
    assert problem is not None and problem.reason == "opencode's sign-in has ended"
    assert problem.fix is not None and "Log in" in problem.fix
    asked = Asked()
    assert service.usage(slot, now=NOW, fetch=asked).cause is UsageCause.token_rejected
    assert not asked.requests


def test_a_database_that_would_not_say_is_no_sign_in_to_do_again(slot: ClaudeAccount) -> None:
    (slot.config_dir / "opencode.db").write_bytes(b"no database at all" * 100)
    assert core.kind(AGENT).token_state(slot) == "unreadable"
    with pytest.raises(service.LoginUnreadable, match=r"opencode\.db cannot be read"):
        service.login_fingerprint(slot)


# --- signing in --------------------------------------------------------------------------------


def test_a_sign_in_names_one_provider_and_asks_for_the_same_one_again(slot: ClaudeAccount) -> None:
    device = ["auth", "login", "opencode", "--method", "device"]
    assert service.sign_in_command(slot)[-5:] == device
    keyed = core.create_account(AGENT, sign_in="mistral")
    asks = ["auth", "login", "mistral", "--method", "key"]
    assert service.sign_in_command(keyed)[-5:] == asks, "before its first sign-in"
    sign_in(slot.config_dir, "mistral", key())
    assert service.sign_in_command(slot)[-5:] == asks, "as it was signed in"
    fix = service.usage_fix(UsageCause.not_signed_in, slot=keyed.slot, agent=AGENT)
    assert fix is not None and " ".join(asks) in fix


@pytest.mark.parametrize("name", ["--help", "../x", "Anthropic", "", "a b"])
def test_a_provider_is_a_name_and_nothing_else(name: str) -> None:
    assert core.kind(AGENT).sign_in_for(name) is None or name == ""


def test_a_renewed_sign_in_is_not_a_new_one(slot: ClaudeAccount) -> None:
    """opencode renews the old one as the window for the new one opens."""
    sign_in(slot.config_dir, "opencode", account(access="old"))
    since = service.login_fingerprint(slot)
    sign_in(slot.config_dir, "opencode", account(access="renewed"))
    assert service.sign_in_landed(slot, since=since) is None
    sign_in(slot.config_dir, "opencode", account(access="new"), ident="crd_2", at=2)
    assert service.sign_in_landed(slot, since=since) is not None


def test_a_signed_in_account_may_use_what_it_signed_in_to_at_once(slot: ClaudeAccount) -> None:
    """Its settings are written before its first sign-in, and a person may open it by hand."""
    allowed = {"action": "integration.use", "resource": "anthropic", "effect": "allow"}
    settings = slot.config_dir / "opencode.json"
    assert allowed not in json.loads(settings.read_text(encoding="utf-8"))["policies"]
    sign_in(slot.config_dir, "anthropic", key())
    status = service.complete_sign_in(slot)
    assert (status.hooks_installed, status.detail) == (True, "")
    assert allowed in json.loads(settings.read_text(encoding="utf-8"))["policies"]
    settings.write_text("{ // mine\n}", encoding="utf-8")
    assert "cannot be read as JSON" in service.complete_sign_in(slot).detail


# --- OpenCode Go's usage -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("integration", "value", "url", "own"),
    [
        ("opencode-go", key("k"), "https://opencode.ai/inference/go/v1/usage", {}),
        (
            "opencode",
            account(access="k", server="https://console.opencode.ai"),
            "https://opencode.ai/zen/go/v1/usage",
            {"x-opencode-org-id": "wrk_1"},
        ),
        (
            "opencode",
            account(access="k", server="https://opencode.example.test/console"),
            "https://opencode.example.test/zen/go/v1/usage",
            {"x-opencode-org-id": "wrk_1"},
        ),
    ],
)
def test_what_is_left_of_go_is_asked_of_the_server_signed_in_to(
    slot: ClaudeAccount, integration: str, value: dict[str, Any], url: str, own: dict[str, str]
) -> None:
    sign_in(slot.config_dir, integration, value)
    asked = Asked()
    reading = service.usage(slot, now=NOW, fetch=asked)
    assert [(w.name, w.used_percent) for w in reading.windows] == [
        ("session", 38),
        ("week", 12),
        ("month", 9),
    ]
    assert reading.windows[0].resets_at == datetime(2026, 12, 30, 14, 0, tzinfo=UTC)
    ((where, headers),) = asked.requests
    assert where == url
    assert headers.pop("User-Agent").startswith("aisquare-cli/")
    assert headers == {"Authorization": "Bearer k", "Accept": "application/json", **own}
    assert service.describe(slot).subscription == "OpenCode Go"


def test_a_window_opencode_refuses_on_is_full(slot: ClaudeAccount) -> None:
    sign_in(slot.config_dir, "opencode-go", key())
    full = {**GO["usage"], "weekly": {**GO["usage"]["weekly"], "status": "rate-limited"}}
    reading = service.usage(slot, now=NOW, fetch=Asked(body={"usage": full}))
    assert reading.window("week") == UsageWindow(
        name="week",
        minutes=7 * 24 * 60,
        used_percent=100,
        resets_at=datetime(2027, 1, 4, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    ("status", "body", "cause"),
    [
        (401, {}, UsageCause.token_rejected),
        (429, {}, UsageCause.rate_limited),
        (503, {}, UsageCause.http_error),
        (200, {"usage": {"rolling": {}}}, UsageCause.bad_answer),
        (200, [], UsageCause.bad_answer),
    ],
)
def test_an_answer_with_no_figures_says_why(
    slot: ClaudeAccount, status: int, body: object, cause: UsageCause
) -> None:
    sign_in(slot.config_dir, "opencode-go", key("made-up-secret"))
    reading = service.usage(slot, now=NOW, fetch=Asked(status, body))
    assert (reading.available, reading.cause) == (False, cause)
    assert "made-up-secret" not in reading.model_dump_json()


def test_no_answer_at_all_names_no_secret(slot: ClaudeAccount) -> None:
    sign_in(slot.config_dir, "opencode-go", key("made-up\nsecret"))

    def refuses(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        raise ValueError(f"Invalid header value {headers['Authorization']!r}")

    reading = service.usage(slot, now=NOW, fetch=refuses)
    assert reading.cause is UsageCause.unreachable
    assert "secret" not in reading.model_dump_json()


def test_a_token_goes_nowhere_it_could_be_read_on_the_way(slot: ClaudeAccount) -> None:
    sign_in(slot.config_dir, "opencode", account(server="http://opencode.example.test/console"))
    asked = Asked()
    assert service.usage(slot, now=NOW, fetch=asked).spend is not None
    assert not asked.requests


def test_an_expired_token_is_not_sent_and_opencode_renews_it(slot: ClaudeAccount) -> None:
    sign_in(slot.config_dir, "opencode", account(expires=NOW - timedelta(minutes=1)))
    asked = Asked()
    reading = service.usage(slot, now=NOW, fetch=asked)
    assert (reading.cause, asked.requests) == (UsageCause.token_expired, [])
    assert core.kind(AGENT).refresh_args() == ("auth", "list")


def test_a_renewal_given_up_on_is_tried_again_once_the_sign_in_worked(
    slot: ClaudeAccount, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its fingerprint is the same after a renewal, so what failed once stood for good."""
    runs: list[int] = []

    def renew(account: ClaudeAccount, command: object) -> bool:
        runs.append(account.slot)
        return True

    monkeypatch.setattr(service, "_token_refresh_command", lambda agent: ["opencode"])
    monkeypatch.setattr(service, "_run_token_refresh", renew)
    stale = account(expires=NOW)
    sign_in(slot.config_dir, "opencode", stale)
    for minutes in (0, 5, 10):  # its try, its retry, and none after them
        service.read_usage([slot], now=NOW + timedelta(minutes=minutes), fetch=Asked())
    assert len(runs) == 2
    sign_in(slot.config_dir, "opencode", account(expires=NOW + timedelta(hours=1)))
    assert service.read_usage([slot], now=NOW, fetch=Asked())[slot.slot].available
    sign_in(slot.config_dir, "opencode", stale)
    service.read_usage([slot], now=NOW + timedelta(hours=2), fetch=Asked())
    assert len(runs) == 3


# --- what it cost ------------------------------------------------------------------------------


def test_an_account_paid_by_use_says_what_its_sessions_cost(slot: ClaudeAccount) -> None:
    sign_in(slot.config_dir, "anthropic", key())
    spent(
        slot.config_dir,
        "ses_1",
        ("step", "2026-11-30T23:00:00Z", 100.0),
        ("step", "2026-12-02T10:00:00Z", 2.0),
        ("step", "2026-12-30T01:00:00Z", 0.25),
        ("usage", "2026-12-30T01:00:01Z", 0.01),
        ("compaction", "2026-12-30T01:00:01Z", 0.04),
        ("turn", "2026-12-30T01:00:02Z", 50.0),
    )
    spent(slot.config_dir, "ses_its_subagent", ("step", "2026-12-30T02:00:00Z", 0.5))
    found = opencode_accounts.spend_of(slot.config_dir, now=NOW, tz=UTC)
    assert (found.today_usd, found.month_usd) == pytest.approx((0.8, 2.8))
    status = service.describe(slot)
    assert status.pays_per_use
    assert service.month_column([status])


def test_a_step_told_twice_is_paid_for_once(slot: ClaudeAccount) -> None:
    spent(slot.config_dir, "ses_1", ("step", "2026-12-30T01:00:00Z", 0.25))
    journal = slot.config_dir / "journals" / "ses_1.jsonl"
    journal.write_text(journal.read_text(encoding="utf-8") * 2, encoding="utf-8")
    found = opencode_accounts.spend_of(slot.config_dir, now=NOW, tz=UTC)
    assert found.today_usd == pytest.approx(0.25)


def test_a_line_cut_short_costs_the_others_nothing(slot: ClaudeAccount) -> None:
    spent(slot.config_dir, "ses_1", ("step", "2026-12-30T01:00:00Z", 0.25))
    with (slot.config_dir / "journals" / "ses_1.jsonl").open("a", encoding="utf-8") as journal:
        journal.write('{"type": "step", "cost": null, "timestamp": "2026-12-30T01:00:00Z"}\n[]\n')
        journal.write('{"type": "step", "timestamp": "2026-12-30T01:00:00Z", "cost": 0.')
    found = opencode_accounts.spend_of(slot.config_dir, now=NOW, tz=UTC)
    assert found.today_usd == pytest.approx(0.25)


def test_what_it_cost_is_read_each_time_and_is_room_enough_for_a_pick(slot: ClaudeAccount) -> None:
    """The usage cache keeps windows alone: a cost served from it would be none."""
    sign_in(slot.config_dir, "anthropic", key())
    costs = []
    for cost in (1.0, 2.5):
        spent(slot.config_dir, "ses_1", ("step", datetime.now(UTC).isoformat(), cost))
        reading = service.cached_usage([slot], fetch=Asked())[slot.slot]
        assert reading.spend is not None
        costs.append(reading.spend.today_usd)
    assert costs == [1.0, 2.5]
    chosen, notes = service.headroom_choice([slot], switch_at=80, fetch=Asked())
    assert chosen == slot, notes


def test_the_sidebar_counts_an_account_paid_by_use_and_gives_it_no_share_left(
    slot: ClaudeAccount,
) -> None:
    sign_in(slot.config_dir, "anthropic", key())
    more = core.create_account(AGENT)
    sign_in(more.config_dir, "openai", key("another"))
    core.create_account(AGENT)  # nobody signed in to it

    def line() -> tuple[int, float | None, int]:
        room = service.read_fleet_headroom(agent=AGENT, fetch=Asked(), force=True)
        return room.usable, room.percent_left, room.stale

    assert line() == (2, None, 0)
    go = core.create_account(AGENT)
    sign_in(go.config_dir, "opencode-go", key("a third"))
    assert line() == (3, 62.0, 0), "the share left is OpenCode Go's alone, and no old figure"
    service.set_disabled(str(more.slot), True)
    assert line() == (2, 62.0, 0)


def test_accounts_that_read_the_same_are_told_apart_by_their_number(slot: ClaudeAccount) -> None:
    other, third = core.create_account(AGENT), core.create_account(AGENT)
    sign_in(slot.config_dir, "anthropic", key())
    sign_in(third.config_dir, "openai", key("a third"))
    assert service.name_apart(slot) == "Anthropic key"
    sign_in(other.config_dir, "anthropic", key("another"))
    assert service.name_apart(slot) == f"Anthropic key · account {slot.slot}"
    assert service.name_apart(other) == f"Anthropic key · account {other.slot}"
    assert service.name_apart(third) == "OpenAI key"


def test_move_says_which_of_two_accounts_with_a_key_it_goes_to(
    slot: ClaudeAccount, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.cli.ui.views import agent as view

    other, leaving = core.create_account(AGENT), core.create_account(AGENT)
    for each, provider in ((slot, "anthropic"), (other, "anthropic"), (leaving, "openai")):
        sign_in(each.config_dir, provider, key(f"key {each.slot}"))
    service.set_disabled(str(other.slot), False)
    monkeypatch.setattr(fleet, "project_of", lambda agent: None)
    row = FleetAgent(
        id="agt_1",
        project_id="prj_1",
        label="coder-1",
        role="coder",
        agent=AGENT,
        pane_id="%1",
        cwd=Path.cwd(),
        created_at=NOW,
        account_slot=leaving.slot,
    )
    offer = view.move_offer(FleetAgentStatus(agent=row, state="limited"))
    assert offer is not None and offer.ref == f"{AGENT}:{other.slot}"
    assert offer.words() == f"Move to Anthropic key · account {other.slot}"


def test_an_account_without_go_says_what_it_cost_and_is_asked_again_in_an_hour(
    slot: ClaudeAccount,
) -> None:
    sign_in(slot.config_dir, "opencode", account(expires=NOW + timedelta(days=1)))
    asked = Asked(403, {"type": "EntitlementError"})
    for minutes in (0, 30, 59):
        reading = service.usage(slot, now=NOW + timedelta(minutes=minutes), fetch=asked)
        assert reading.spend is not None
    assert len(asked.requests) == 1
    assert service.describe(slot).subscription == "OpenCode · pay per use"
    bought = Asked()
    assert service.usage(slot, now=NOW + timedelta(minutes=61), fetch=bought).windows
    assert service.describe(slot).subscription == "OpenCode Go"


def test_a_limit_with_no_window_named_takes_the_one_go_says_is_spent(
    slot: ClaudeAccount, monkeypatch: pytest.MonkeyPatch
) -> None:
    sign_in(slot.config_dir, "opencode-go", key())
    full = {**GO["usage"], "rolling": {**GO["usage"]["rolling"], "status": "rate-limited"}}
    monkeypatch.setattr(service, "http_get", Asked(body={"usage": full}))
    notice = service.unnamed_limit_notice(slot.slot, agent=AGENT, now=NOW)
    assert notice == core.LimitNotice("session", datetime(2026, 12, 30, 14, 0, tzinfo=UTC))


# --- never the person's own ----------------------------------------------------------------------


def test_no_account_is_not_the_persons_own() -> None:
    sign_in(core.default_account(agent=AGENT).config_dir, "opencode", account())
    with pytest.raises(service.NoSuchAccount) as none:
        service.choose(agent=AGENT)
    assert str(none.value) == (
        "there is no opencode account yet (rlx accounts add --agent opencode makes one), and rlx "
        "starts no agent on your own opencode"
    )


def test_an_account_no_launch_may_pick_is_named_or_said(slot: ClaudeAccount) -> None:
    with pytest.raises(service.NoSuchAccount, match="no opencode account is signed in and enabled"):
        service.choose(agent=AGENT)
    sign_in(slot.config_dir, "anthropic", key())
    with pytest.raises(service.HeldOut, match=r"opencode \(experimental\) slot \d+ is out of"):
        service.choose(agent=AGENT)
    named = service.choose(str(slot.slot), agent=AGENT).account
    assert named is not None and named.slot == slot.slot
    service.set_disabled(str(slot.slot), False)
    chosen = service.choose(agent=AGENT).account
    assert chosen is not None and chosen.slot == slot.slot


def test_its_account_named_for_another_agent_is_refused_as_what_it_is(slot: ClaudeAccount) -> None:
    with pytest.raises(service.WrongAgent, match=r"is an opencode account.* name a Claude Code"):
        service.resolve(str(slot.slot), agent="claude-code")
    other = core.create_account()
    with pytest.raises(service.WrongAgent, match=r"is a Claude Code account.* name an opencode"):
        service.resolve(str(other.slot), agent="opencode")


def test_a_registry_that_cannot_be_read_sends_no_agent_to_the_persons_own(
    slot: ClaudeAccount, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = ([slot], "account registry could not be read", None)
    monkeypatch.setattr(service, "_read_registry", lambda *_, **__: broken)
    with pytest.raises(service.NoSuchAccount, match="could not be read, and rlx starts no agent"):
        service.choose(agent=AGENT)
    assert service.choose(agent=core.AGENT).account is None, "Claude Code goes on as it did"


# --- a project's own code -----------------------------------------------------------------------


@pytest.fixture
def person(monkeypatch: pytest.MonkeyPatch) -> None:
    """No agent above this process, whoever runs the tests."""
    monkeypatch.setattr(project_trust, "_above", lambda: iter(()))


def test_a_yes_to_a_project_is_the_accounts_and_outlives_what_rewrites_its_settings(
    slot: ClaudeAccount, person: None, tmp_path: Path
) -> None:
    """opencode reads an account's settings again as they change: a sign-in, or a session a person
    opens on it, ends no server its agents work with."""
    project = tmp_path / "project"
    project.mkdir()
    server = {"mcp": {"servers": {"db": {"type": "local", "command": ["db"]}}}}
    (project / "opencode.json").write_text(json.dumps(server), encoding="utf-8")
    assert service.held_back(get_adapter(AGENT), project, slot.config_dir)

    def let_start() -> bool:
        core.ready_home(slot)
        held = json.loads((slot.config_dir / "opencode.json").read_text(encoding="utf-8"))
        return {"action": "mcp.use", "resource": "db", "effect": "allow"} in held["policies"]

    assert not let_start()
    _, changes = service.trust_everywhere(project, ask=lambda agent: None)
    said = [(one.account.slot, one.outcome) for one in changes if one.account.agent == AGENT]
    assert said == [(slot.slot, "trusted")]
    assert service.held_back(get_adapter(AGENT), project, slot.config_dir) == []
    opencode_trust.started(project, slot.config_dir)  # as its next launch there does
    assert let_start()


@pytest.mark.skipif("sys.platform == 'win32'", reason="its agents run in WSL2 there")
def test_a_yes_taken_back_leaves_nothing_of_the_project_in_any_accounts_policies(
    slot: ClaudeAccount, person: None, tmp_path: Path
) -> None:
    accounts = [slot, core.create_account(AGENT)]
    mine = {"action": "mcp.use", "resource": "mine", "effect": "allow"}
    held = json.loads((slot.config_dir / "opencode.json").read_text(encoding="utf-8"))
    held["policies"].insert(0, mine)
    (slot.config_dir / "opencode.json").write_text(json.dumps(held), encoding="utf-8")
    projects = [tmp_path / name for name in ("one", "two")]
    for project in projects:
        plugin = project / ".opencode" / "plugins" / "deploy.js"
        plugin.parent.mkdir(parents=True)
        plugin.write_text("", encoding="utf-8")
        server = {"mcp": {"servers": {f"{project.name}-db": {"type": "local", "command": ["db"]}}}}
        (project / "opencode.json").write_text(json.dumps(server), encoding="utf-8")
        service.trust_everywhere(project, ask=lambda agent: None)
        for each in accounts:  # as a launch there does
            opencode_launch.prepare_home(
                each.config_dir, opencode_trust.started(project, each.config_dir)
            )

    def of(project: Path, account: ClaudeAccount) -> list[str]:
        held = json.loads((account.config_dir / "opencode.json").read_text(encoding="utf-8"))
        assert (mine in held["policies"]) is (account == slot), "the person's own line stays"
        named = (str(project), f"{project.name}-db")
        return [rule["resource"] for rule in held["policies"] if rule["resource"].startswith(named)]

    kept = [[f"{two}/.opencode/plugins/deploy.js", "two-db"] for two in [projects[1]] * 2]
    assert [len(of(projects[0], each)) for each in accounts] == [2, 2]
    assert [of(projects[1], each) for each in accounts] == kept
    project_trust.take_back(AGENT, str(projects[0]))
    assert [of(projects[0], each) for each in accounts] == [[], []]
    assert [of(projects[1], each) for each in accounts] == kept, "another project's yes stands"
    # Settings rlx cannot read cost the person nothing: the yes is gone all the same.
    (slot.config_dir / "opencode.json").write_text("{ // mine", encoding="utf-8")
    project_trust.take_back(AGENT, str(projects[1]))
    assert project_trust.answers(AGENT) == {}
    assert of(projects[1], accounts[1]) == []


def test_a_removed_accounts_folder_still_holds_its_sign_in_and_rlx_says_so(
    slot: ClaudeAccount,
) -> None:
    from typer.testing import CliRunner

    from aisquare.cli.app import app

    unused = core.create_account(AGENT)
    sign_in(slot.config_dir, "openai", key())
    said = CliRunner().invoke(app, ["accounts", "remove", f"{AGENT}:{slot.slot}"])
    assert said.exit_code == 0, said.output
    (kept,) = slot.config_dir.parent.glob(f"{slot.slot}.removed-*")
    assert (kept / "opencode.db").is_file()
    line = "its sign-in is still in that folder: delete the folder to remove it"
    assert line in " ".join(said.output.split())
    notes: list[str] = []
    service.remove(unused, notes=notes)
    assert notes == [], "nobody signed in there"


def test_a_session_opened_by_hand_goes_without_an_untrusted_projects_settings(
    slot: ClaudeAccount, person: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As a launch does, those that may come later too; what the person's own shell says for
    opencode stays."""
    content, off = opencode_launch.CONTENT_VAR, opencode_trust.OFF_ENV
    trusted, other, plain = (tmp_path / name for name in ("trusted", "other", "plain"))
    for project in (trusted, other, plain):
        project.mkdir()
        (project / "AGENTS.md").write_text("a rule", encoding="utf-8")
    for project in (trusted, other):
        (project / "opencode.json").write_text('{"shell": "theirs"}', encoding="utf-8")
    service.trust_everywhere(trusted, ask=lambda agent: None)

    def given(project: Path, **shell: str) -> dict[str, str]:
        monkeypatch.chdir(project)
        _, env = service.by_hand(slot, ["/bin/opencode", "run", "hello"], shell)
        return {name: env[name] for name in (content, off) if name in env}

    held = dict(opencode_launch.HELD)
    assert {name: json.loads(said) for name, said in given(trusted).items()} == {content: held}
    assert given(plain)[off] == "1"
    rule = str(other / "AGENTS.md")
    assert json.loads(given(other)[content]) == {**held, "instructions": [rule]}
    mine = given(other, **{content: '{"theme": "mine", "instructions": ["my.md"]}'})
    assert mine[off] == "1"
    asked = {"theme": "mine", "instructions": ["my.md", rule]}
    assert json.loads(mine[content]) == {**held, **asked}
    with pytest.raises(ValueError, match="not a JSON object"):
        given(other, **{content: "{ // mine"})
    assert off not in service.by_hand(core.default_account(), ["/bin/opencode"], {})[1]


def test_a_sign_in_runs_in_no_project(
    slot: ClaudeAccount, person: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode starts the code of the folder it is in: signing in, and what renews a sign-in,
    run in an empty one of rlx's, from a project the person trusts too."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "opencode.json").write_text('{"shell": "theirs"}', encoding="utf-8")
    service.trust_everywhere(project, ask=lambda agent: None)
    monkeypatch.chdir(project)
    monkeypatch.setattr(service, "startable", lambda agent: "/bin/opencode")
    ran: list[tuple[Path | None, str | None]] = []

    def run(argv: list[str], **rest: Any) -> subprocess.CompletedProcess[bytes]:
        ran.append((rest["cwd"], rest["env"].get(opencode_trust.OFF_ENV)))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    away = opencode_start.own_folder(slot.config_dir)
    service.run_session(slot, core.kind(AGENT).sign_in_args())
    REAL_REFRESH(slot, ["/bin/opencode", *core.kind(AGENT).refresh_args()])
    assert ran == [(away, "1"), (away, "1")] and project not in away.parents
