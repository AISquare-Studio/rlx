"""Amazon Ergo as a Claude Code provider (EG2): the provider table, an Ergo slot's settings and
launch, its refusals, its crossing, its limits, its spend and its Doctor row.

Ergo runs on Amazon Bedrock through rlx's own local bridge (EG1, ``services.bedrock_bridge``),
which these tests never start: ``services.provider_bridge.bridge`` answers with a stand-in that
records what it was asked. Every slot is made in a redirected home (``fake_home``), every key is
a fake, and no test sends anything anywhere.

Each Ergo claim has Kimi's beside it, unchanged: the seam grew a second row, and the first
reads as it did.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core import pricing
from aisquare.core.agent_adapters import claude_ergo, claude_kimi, claude_provided
from aisquare.core.agent_adapters import claude_provider as provider
from aisquare.models import AccountProvider, ClaudeAccount, ClaudeAccountStatus, UsageSpend
from aisquare.services import (
    account_provider,
    diagnostics,
    metrics,
    provider_bridge,
    provider_slots,
)
from aisquare.services import claude_accounts as service
from tests.fsperms import can_symlink

ERGO_KEY = "ABSKZmFrZS1lcmdvLWtleS1mb3ItdGVzdHMtb25seQ=="
GLOBAL_ID = "global.amazon.ergo-1.0"
US_ID = "us.amazon.ergo-1.0"
BRIDGE_URL = "http://127.0.0.1:53211"


class Bridge:
    """A stand-in for ``services.bedrock_bridge`` as EG1 round 2 (#953 at 48b1c938) has it:
    what it was asked, never a process. ``port`` is where the next ``ensure_running`` answers
    (a new port is a new token there, so the slot's settings must name it again)."""

    def __init__(self, *, state: str = "running", fails: bool = False) -> None:
        self.ensured: list[Any] = []
        self.forgotten: list[Path] = []
        self.state = state
        self.fails = fails
        self.port = 53211

    def BridgeSlot(self, **fields: Any) -> SimpleNamespace:
        return SimpleNamespace(**fields)

    def ensure_running(self, slot: Any) -> SimpleNamespace:
        if self.fails:
            raise OSError(f"port {self.port} is taken by another program")
        self.ensured.append(slot)
        return SimpleNamespace(
            base_url=f"http://127.0.0.1:{self.port}", port=self.port, pid=4242, token_path=None
        )

    def settings_for(self, slot: Any, running: Any) -> dict[str, Any]:
        return {
            "apiKeyHelper": "rlx-bridge-token-helper",
            "env": {"ANTHROPIC_BASE_URL": running.base_url},  # EG1 sets no TTL (seq 11485)
        }

    def status(self, config_dir: Path) -> SimpleNamespace:
        return SimpleNamespace(state=self.state, port=53211, pid=4242, last_error=None)

    def forget(self, config_dir: Path) -> None:
        self.forgotten.append(config_dir)

    def stop(self, config_dir: Path) -> bool:
        return True  # round 2: whether no bridge runs after it


@pytest.fixture
def bridge(monkeypatch: pytest.MonkeyPatch) -> Bridge:
    found = Bridge()
    monkeypatch.setattr(provider_bridge, "bridge", lambda: found)
    return found


def _slot(region: str = "us-west-2", model: str = GLOBAL_ID, *, key: str | None = ERGO_KEY) -> Any:
    """An Ergo slot on disk as the add leaves it: marker, key file, settings (the stand-in
    bridge's)."""
    account = core.create_account(core.AGENT)
    provider_slots.write_slot(
        account, key or "x", provider=provider.ERGO, region=region, model=model
    )
    if key is None:
        (account.config_dir / provider.ERGO_KEY_FILE).unlink()
    return account


def _kimi_slot() -> Any:
    account = core.create_account(core.AGENT)
    provider_slots.write_slot(
        account,
        "sk-kimi-test-0000-fake",
        provider=provider.KIMI,
        region="global",
        model=provider.DEFAULT_MODEL,
    )
    return account


def _settings(account: ClaudeAccount) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(sharing.settings_path(account).read_text())
    return loaded


# --------------------------------------------------------------------- the table


def test_the_table_has_kimi_first_and_ergo_beside_it_with_kimis_row_as_it_was() -> None:
    assert list(provider.PROVIDERS) == [provider.KIMI, provider.ERGO]
    kimi = provider.PROVIDERS[provider.KIMI]
    assert (kimi.label, kimi.identity, kimi.key_file) == (
        "Kimi Code",
        "Kimi Code key",
        "kimi-code.key",
    )
    assert kimi.base_url("global") == provider.REGIONS["global"]
    assert kimi.base_url("us-west-2") is None
    assert kimi.effort == provider.EFFORT and not kimi.extra_env and not kimi.denied
    assert not kimi.bridged and not kimi.priced

    ergo = provider.PROVIDERS[provider.ERGO]
    assert ergo.label == "Amazon Ergo" and "Bedrock" in ergo.identity
    assert ergo.base_url("us-west-2") == "https://bedrock-runtime.us-west-2.amazonaws.com"
    assert ergo.base_url("eu-central-1") == "https://bedrock-runtime.eu-central-1.amazonaws.com"
    assert ergo.base_url("global") is None and ergo.base_url("kimi.ai") is None
    assert ergo.bridged and ergo.priced
    assert set(ergo.models) == {GLOBAL_ID, US_ID}


def test_a_region_or_profile_that_cannot_serve_ergo_is_said_before_any_request() -> None:
    assert provider.ergo_misfit("us-west-2", "global") is None
    assert provider.ergo_misfit("eu-central-1", "global") is None
    assert provider.ergo_misfit("us-east-1", "us") is None
    us_only = provider.ergo_misfit("eu-central-1", "us")
    assert us_only is not None and "eu-central-1" in us_only
    assert provider.ergo_misfit("us west 2", "global") is not None
    assert provider.ergo_misfit("us-west-2", "eu") is not None


def test_each_slot_is_its_own_providers_and_the_plain_slot_is_nobodys(
    fake_home: Path, bridge: Bridge
) -> None:
    ergo, kimi = _slot(), _kimi_slot()
    plain = core.create_account(core.AGENT)
    assert provider.is_ergo(ergo) and provider.is_provided(ergo) and not provider.is_kimi(ergo)
    assert provider.is_kimi(kimi) and provider.is_provided(kimi) and not provider.is_ergo(kimi)
    assert not provider.is_provided(plain) and provider.provider_of(plain) is None
    found = provider.provider_of(ergo)
    assert found is not None
    assert (found.region, found.model, found.profile) == ("us-west-2", GLOBAL_ID, "global")
    assert found.key == "ergo@us-west-2/global"
    assert provider.provider_of(kimi).key == "kimi@global"  # type: ignore[union-attr]


def test_a_region_is_matched_whole() -> None:
    """Review nit 11: a Region with a newline after it is no Region (``fullmatch``, not ``$``)."""
    assert provider.bedrock_url("us-east-1") == "https://bedrock-runtime.us-east-1.amazonaws.com"
    assert provider.bedrock_url("us-east-1\n") is None
    assert provider.ergo_misfit("us-east-1\n", "global") is not None


def test_a_marker_naming_a_region_bedrock_has_no_spelling_for_is_no_ergo_slot(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    provider.update_marker(
        account,
        lambda data: data[provider.MARKER_FIELD].update(region="not a region") or True,
    )
    assert provider.provider_of(account) is None


# --------------------------------------------------------------------- settings


def test_an_ergo_slots_env_pins_every_model_var_the_window_and_the_bridge_spec_vars() -> None:
    env = provider.settings_env(US_ID, BRIDGE_URL, provider=provider.ERGO)
    assert env[provider.BASE_URL_VAR] == BRIDGE_URL
    assert all(env[name] == US_ID for name in provider.MODEL_VARS)
    assert all(env[name] == "1000000" for name in provider.WINDOW_VARS)
    assert env["CLAUDE_CODE_ALWAYS_ENABLE_EFFORT"] == "1"
    assert env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "32000"
    assert env["CLAUDE_CODE_ATTRIBUTION_HEADER"] == "0"
    assert env["CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS"] == "1"
    # No pinned effort: /effort stays the person's, Ergo's own default (medium) holds.
    assert provider.EFFORT_VAR not in env and provider.ERGO_EFFORT == "medium"

    kimi = provider.settings_env(provider.DEFAULT_MODEL, provider.REGIONS["global"])
    assert kimi[provider.EFFORT_VAR] == provider.EFFORT
    assert "CLAUDE_CODE_ALWAYS_ENABLE_EFFORT" not in kimi


def test_an_ergo_slots_settings_are_its_bridges_and_deny_web_search(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    settings = _settings(account)
    assert settings["apiKeyHelper"] == "rlx-bridge-token-helper"
    assert settings["env"]["ANTHROPIC_BASE_URL"] == BRIDGE_URL
    assert settings["env"]["CLAUDE_CODE_API_KEY_HELPER_TTL_MS"] == "60000"
    assert "bedrock-runtime" not in json.dumps(settings)  # Claude Code talks to the bridge
    assert ERGO_KEY not in json.dumps(settings)  # the key is the bridge's to read
    assert settings["permissions"]["deny"] == ["WebSearch"]
    assert set(provider.board_rules()) <= set(settings["permissions"]["allow"])
    (slot,) = bridge.ensured
    assert (slot.region, slot.profile) == ("us-west-2", GLOBAL_ID)
    assert slot.key_path == account.config_dir / provider.ERGO_KEY_FILE


def test_a_bridged_providers_settings_are_refused_without_its_bridge(
    fake_home: Path, bridge: Bridge
) -> None:
    found = provider.provider_of(_slot())
    assert found is not None
    with pytest.raises(ValueError, match="bridge"):
        provider.apply_settings({}, found)
    with pytest.raises(ValueError, match="ANTHROPIC_BASE_URL"):
        provider.apply_settings({}, found, bridge={"apiKeyHelper": "x", "env": {}})


def test_a_deny_of_its_own_is_kept_beside_web_search(fake_home: Path, bridge: Bridge) -> None:
    found = provider.provider_of(_slot())
    assert found is not None
    merged = provider.apply_settings(
        {"permissions": {"deny": ["Bash(rm:*)"]}, "hooks": {"Stop": []}},
        found,
        bridge=Bridge().settings_for(None, SimpleNamespace(base_url=BRIDGE_URL)),
    )
    assert merged["permissions"]["deny"] == ["Bash(rm:*)", "WebSearch"]
    assert merged["hooks"] == {"Stop": []}


# --------------------------------------------------------------------- launch


def test_every_model_a_launch_names_is_the_slots_profile_and_effort_is_ergos_scale(
    fake_home: Path, bridge: Bridge
) -> None:
    found = provider.provider_of(_slot(model=US_ID))
    assert found is not None
    args, notes = provider.map_launch_args(
        ["--model", "opus", "--effort", "ultracode", "-p", "hi"],
        found,
        claude_ergo.RULES,
        slot=1,
    )
    assert args == ["--model", US_ID, "--effort", "max", "-p", "hi"]
    assert notes
    with pytest.raises(provider.ModelRefused, match="Ergo"):
        provider.map_launch_args(["--model", "k3.1-pro"], found, claude_ergo.RULES, slot=1)
    assert claude_provided.refusal(_slot(), ["gpt-5"]) is not None
    assert claude_provided.refusal(_slot(), ["sonnet", None]) is None


def test_a_launch_onto_an_ergo_slot_makes_sure_of_its_bridge_first(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    bridge.ensured.clear()
    routed = account_provider.of_account(account)
    assert routed is not None
    account_provider.allow_board(routed)
    assert len(bridge.ensured) == 1


def test_a_bridge_that_will_not_start_stops_the_launch_before_anything_runs(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    bridge.fails = True
    routed = account_provider.of_account(account)
    assert routed is not None
    with pytest.raises(provider.ModelRefused, match="did not start"):
        account_provider.allow_board(routed)


def test_settings_that_cannot_name_the_bridge_stop_the_launch_and_a_link_is_left_alone(
    fake_home: Path, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding 6: the bridge's key helper fails closed, so a launch whose settings.json
    cannot be made to name the bridge stops before anything runs. A settings.json that is a
    link is refused, never unlinked: what it points to keeps what it holds."""
    from aisquare.core import atomic

    account = _slot()
    routed = account_provider.of_account(account)
    assert routed is not None
    bridge.port = 53299  # a new port: the settings must be written again

    def refused(*args: Any, **kwargs: Any) -> None:
        raise PermissionError("read-only")

    with monkeypatch.context() as patched:
        patched.setattr(atomic, "write_replacing", refused)
        with pytest.raises(provider.ModelRefused, match="does not name its Bedrock bridge"):
            account_provider.allow_board(routed)

    if not can_symlink():  # pragma: no cover - a privilege CI holds and a laptop does not
        pytest.skip("this machine cannot create symlinks (needs privilege on Windows)")
    settings = sharing.settings_path(account)
    shared = fake_home / "shared-settings.json"
    shared.write_text('{"hooks": {"Stop": []}}\n')
    settings.unlink()
    settings.symlink_to(shared)
    with pytest.raises(provider.ModelRefused, match="a link"):
        account_provider.allow_board(routed)
    assert settings.is_symlink() and shared.read_text() == '{"hooks": {"Stop": []}}\n'


# --------------------------------------------------------------------- refusals


def _ergo_env() -> dict[str, str]:
    env = provider.settings_env(GLOBAL_ID, BRIDGE_URL, provider=provider.ERGO)
    env["ANTHROPIC_API_KEY"] = "sk-ant-not-a-real-key"
    return env


def test_every_kimi_refusal_applies_to_an_ergo_slot(fake_home: Path, bridge: Bridge) -> None:
    account = _slot()
    routed = account_provider.of_account(account)
    assert routed is not None
    remote = account_provider.remote_control_refusal(routed)
    assert remote is not None and "Amazon Ergo" in remote and "Remote Control" in remote
    home_var = core.kind(core.AGENT).home_env
    traced = account_provider.tracing_refusal({home_var: str(account.config_dir)})
    assert traced is not None and "Amazon Ergo" in traced
    direct = account_provider.anthropic_api_refusal(_ergo_env())
    assert direct is not None and "Amazon Ergo" in direct
    assert "sk-ant-not-a-real-key" not in direct


def test_an_operators_own_loopback_gateway_is_no_ergo_session() -> None:
    env = {"ANTHROPIC_BASE_URL": "http://127.0.0.1:4000", "ANTHROPIC_MODEL": "claude-opus-4-5"}
    assert account_provider.routing_provider(env) is None
    assert account_provider.anthropic_api_refusal(env) is None


# --------------------------------------------------------------------- crossing


def test_a_session_never_moves_between_kimi_ergo_or_two_ergo_routes(
    fake_home: Path, bridge: Bridge
) -> None:
    west = _slot("us-west-2")
    east = _slot("us-east-1")
    west_too = _slot("us-west-2")
    kimi = _kimi_slot()
    agent = core.AGENT
    refused = account_provider.crossing(agent, west.slot, kimi)
    assert refused is not None and "Amazon Ergo" in refused and "Kimi Code" in refused
    assert account_provider.crossing(agent, kimi.slot, west) is not None
    assert account_provider.crossing(agent, west.slot, east) is not None
    assert account_provider.crossing(agent, west.slot, west_too) is None
    plain = core.create_account(agent)
    assert account_provider.crossing(agent, plain.slot, west) is not None


def test_a_session_keeps_the_route_it_ran_on_after_a_rekey_moves_its_slot(
    fake_home: Path, bridge: Bridge
) -> None:
    """Review nit 12: the launch spec records an Ergo session's route, not the name alone, so
    a re-key that moves its slot to another Region leaves the session on the route that wrote
    its thinking. Kimi's still records its bare name, as every Kimi spec on disk says it."""
    agent = core.AGENT
    west, east = _slot("us-west-2"), _slot("us-east-1")
    ran = account_provider.recorded(agent, account_provider.of_account(west))
    assert ran == f"{provider.ERGO}@us-west-2/global"
    assert provider.provider_named(ran) == provider.ERGO
    kimi_ran = account_provider.recorded(agent, account_provider.of_account(_kimi_slot()))
    assert kimi_ran == provider.KIMI
    provider_slots.write_slot(
        west, ERGO_KEY, provider=provider.ERGO, region="us-east-1", model=GLOBAL_ID
    )  # re-keyed in place: the slot now calls us-east-1
    assert account_provider.crossing(agent, west.slot, east, ran_on=ran) is not None
    assert account_provider.crossing(agent, west.slot, east) is None  # a session from now on


# --------------------------------------------------------------------- limits


def test_a_bedrock_throttle_is_a_per_minute_limit_on_that_slot_alone() -> None:
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    said = "ThrottlingException: Too many tokens, please wait before trying again."
    assert claude_ergo.limit_window(said) == claude_ergo.THROTTLED
    notice = core.ergo_limit_notice(said, now=now)
    assert notice is not None and notice.resets_at == now + timedelta(minutes=1)
    assert claude_ergo.limit_window("AccessDeniedException: not authorized") is None
    assert claude_kimi.limit_window(said) is None  # Kimi's reading is Kimi's
    assert not hasattr(claude_ergo, "failure_words")  # no words nothing reads (review 8)
    assert "busy" in claude_ergo.BUSY and "quota" in claude_ergo.BUSY  # the feed line's


def test_a_kimi_slots_429_never_reads_as_bedrocks_one_minute_throttle(
    fake_home: Path, bridge: Bridge
) -> None:
    """``parse_limit_notice`` with the slot in hand: Bedrock's throttle on an Ergo slot, Kimi's
    reading alone on a Kimi slot (review 10). "Too many requests" is in Bedrock's words."""
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    said = "API Error: Request rejected (429) · Too many requests"
    on_ergo = core.parse_limit_notice(said, account=_slot(), now=now)
    assert on_ergo is not None and on_ergo.window == claude_ergo.THROTTLED
    on_kimi = core.parse_limit_notice(said, account=_kimi_slot(), now=now)
    assert on_kimi is None or on_kimi.window != claude_ergo.THROTTLED


# --------------------------------------------------------------------- price and spend


def test_ergo_is_priced_as_bedrock_lists_it_never_as_anthropics() -> None:
    tokens = pricing.RequestTokens(input=1_000_000, output=1_000_000)
    assert pricing.cost_usd(GLOBAL_ID, tokens) == pytest.approx(4.0)
    assert pricing.cost_usd(US_ID, tokens) == pytest.approx(4.4)
    cached = pricing.RequestTokens(cache_read=1_000_000)
    assert pricing.cost_usd(GLOBAL_ID, cached) == pytest.approx(0.03)
    assert pricing.cost_usd(f"{GLOBAL_ID}[1m]", tokens) == pytest.approx(4.0)


def test_a_summary_of_ergo_turns_cites_bedrocks_list_and_claudes_still_anthropics() -> None:
    """Review finding 2: Ergo's dollars are Bedrock's, so the list a summary prints under them
    is Bedrock's and its date, while Claude turns keep Anthropic's (``metrics._price_lists``,
    what ``metrics stats`` and the token summary print)."""
    bedrock = {
        "agent": "Amazon Ergo",
        "as_of": pricing.ERGO_PRICES_AS_OF,
        "source": pricing.ERGO_PRICES_SOURCE,
    }
    assert metrics._price_lists([GLOBAL_ID]) == [bedrock]
    assert metrics._price_lists([f"{US_ID}[1m]"]) == [bedrock]
    [anthropic] = metrics._price_lists(["claude-opus-5-5"])
    assert (anthropic["agent"], anthropic["source"]) == ("Claude Code", pricing.PRICES_SOURCE)
    both = metrics.price_lists_with_cost({"claude-opus-5-5": 2.0, GLOBAL_ID: 1.0})
    assert [(listed["agent"], cost) for listed, cost in both] == [
        ("Claude Code", 2.0),
        ("Amazon Ergo", 1.0),
    ]


def _turn(ident: str, stamp: str, model: str, *, out: int, cache_read: int = 0) -> str:
    return json.dumps(
        {
            "type": "assistant",
            "timestamp": stamp,
            "message": {
                "id": ident,
                "model": model,
                "usage": {
                    "input_tokens": 1_000_000,
                    "output_tokens": out,
                    "cache_read_input_tokens": cache_read,
                },
            },
        }
    )


def test_spend_prices_each_request_once_by_local_day_and_month(tmp_path: Path) -> None:
    zone = timezone(timedelta(hours=-8))
    project = tmp_path / "projects" / "work"
    project.mkdir(parents=True)
    lines = [
        # Today (local): one request written as two blocks, the larger usage counts.
        _turn("msg_1", "2026-12-13T18:00:00Z", GLOBAL_ID, out=0),
        _turn("msg_1", "2026-12-13T18:00:01Z", GLOBAL_ID, out=1_000_000),
        # 07:30 UTC on the 13th is still the 12th at UTC-8: this month, not today.
        _turn("msg_2", "2026-12-13T07:30:00Z", US_ID, out=0),
        # Last month: neither.
        _turn("msg_3", "2026-11-30T12:00:00Z", GLOBAL_ID, out=1_000_000),
        # A model no price is known for: counted apart, never priced like a neighbour.
        _turn("msg_4", "2026-12-13T19:00:00Z", "mystery-model", out=5),
    ]
    (project / "session.jsonl").write_text("\n".join(lines) + "\n")
    now = datetime(2026, 12, 13, 20, 0, tzinfo=UTC)
    spent = claude_ergo.spend_of(tmp_path, now=now, tz=zone)
    assert spent.today_usd == pytest.approx(4.0)
    assert spent.month_usd == pytest.approx(4.0 + 1.1)
    assert spent.unpriced == 1
    assert spent.said == "$4.00 today · $5.10 this month"
    assert "estimate" in spent.basis


def test_an_ergo_slot_reads_its_spend_as_room_and_says_pay_per_token(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    reading = claude_provided.usage(account, now=datetime(2026, 12, 13, tzinfo=UTC), fetch=None)  # type: ignore[arg-type]
    assert reading is not None and reading.available and reading.spend is not None
    assert claude_provided.plan_label(account) == "Amazon Ergo · pay per token"
    missing = _slot(key=None)
    none = claude_provided.usage(missing, now=datetime(2026, 12, 13, tzinfo=UTC), fetch=None)  # type: ignore[arg-type]
    assert none is not None and not none.available


def test_the_fleet_line_says_a_pay_per_token_slot_is_one_not_that_it_went_unread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An Ergo slot has no allowance, so the share left is over the others: the line says so
    (``1 pay per token``), not ``2 read``, which read as the Ergo slot left unread."""
    monkeypatch.setattr(service, "counts_in_fleet", lambda account: True)

    def status(slot: int, name: str | None) -> ClaudeAccountStatus:
        listed = None
        if name is not None:
            listed = AccountProvider(name=name, region="us-west-2", base_url="", model=GLOBAL_ID)
        account = ClaudeAccount(slot=slot, config_dir=Path(f"/nowhere/{slot}"), managed=True)
        return ClaudeAccountStatus(account=account, label=str(slot), provider=listed)

    three = [status(1, None), status(2, None), status(9, provider.ERGO)]
    assert service.counted_words(three, 2) == "All 3 accounts, 1 pay per token"
    assert service.counted_words(three, 1) == "All 3 accounts, 1 pay per token, 1 read"
    assert service.counted_words(three[:2], 2) == "All 2 Claude Code accounts"
    kimi = [status(1, None), status(4, provider.KIMI)]
    assert service.counted_words(kimi, 1) == "All 2 accounts, 1 read"  # Kimi has an allowance


def test_a_cached_read_and_a_launch_pick_keep_an_ergo_slots_spend(
    fake_home: Path, bridge: Bridge
) -> None:
    """Review finding 1: the five-minute cache kept windows alone, so the second read of an Ergo
    slot had no dollars and a launch pick within the minute passed both slots over as unread.
    A pay-per-token reading is a local scan, never cached: every read has its spend."""
    first, second = _slot(), _slot()
    for account in (first, second):
        claude_kimi.set_auto(account, True)  # opted in: an automatic pick may take them
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    for _ in range(2):
        read = service.cached_usage([first], now=now, max_age=60)[first.slot]
        assert read.available and read.spend is not None, read
    shown = service.cached_usage_with_trends([first], now=now)
    assert all(reading.spend is not None for reading, _ in shown.values()), shown
    for _ in range(2):
        picked = service.choose(spread=True, max_age=60)
        assert picked.account is not None and picked.account.slot in (first.slot, second.slot)
        assert not any("no reading" in note for note in picked.notes), picked.notes


def test_a_reading_with_no_spend_serialises_as_it_always_did() -> None:
    from aisquare.models import ClaudeUsage

    assert "spend" not in ClaudeUsage(available=True).model_dump(mode="json")
    spent = ClaudeUsage(available=True, spend=UsageSpend(today_usd=0.004, month_usd=3.1, basis="b"))
    assert spent.model_dump(mode="json")["spend"]["month_usd"] == 3.1
    assert spent.spend is not None and spent.spend.today_said == "<$0.01 today"


# --------------------------------------------------------------------- the doctor


def test_the_doctor_has_an_ergo_row_with_its_key_route_and_bridge(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot("us-east-1", US_ID)
    rows = {row.name: row for row in diagnostics._provider_slot_checks(live=False)}
    row = rows[f"ergo-slot-{account.slot}"]
    assert row.status == "ok", row
    for said in ("key file", "us-east-1", "us profile", US_ID, "running on 127.0.0.1:53211"):
        assert said in row.detail, (said, row.detail)
    assert ERGO_KEY not in row.detail

    (account.config_dir / provider.ERGO_KEY_FILE).unlink()
    rows = {row.name: row for row in diagnostics._provider_slot_checks(live=False)}
    broken = rows[f"ergo-slot-{account.slot}"]
    assert broken.status != "ok" and "--ergo --slot" in (broken.fix or "")


def test_a_stopped_bridge_is_no_problem_on_the_slots_row(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped = Bridge(state="stopped")
    monkeypatch.setattr(provider_bridge, "bridge", lambda: stopped)
    account = _slot()
    rows = {row.name: row for row in diagnostics._provider_slot_checks(live=False)}
    row = rows[f"ergo-slot-{account.slot}"]
    assert row.status == "ok" and "starts with the slot's next agent" in row.detail


def test_removing_a_live_ergo_slot_names_amazon_ergo_not_kimi(
    fake_home: Path, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding 5: a slot fleet agents still run on is refused in its own provider's
    name."""
    account = _slot()
    monkeypatch.setattr(service, "_live_on", lambda account: [SimpleNamespace(label="coder-1")])
    monkeypatch.setattr(service, "_stop_or_reap", lambda live: "stop coder-1")
    with pytest.raises(service.LiveOnSlot) as refused:
        service.remove(account)
    assert "runs on Amazon Ergo" in str(refused.value)
    assert "Kimi" not in str(refused.value)


def test_the_slots_key_helper_ttl_is_the_bridges_own() -> None:
    """Review nit 14: :data:`claude_provider.BRIDGE_TTL_MS` is the bridge's ``HELPER_TTL_MS``
    (EG1's lifecycle), which the provider side spells for it. Runs once EG1 is in the tree."""
    lifecycle = pytest.importorskip("aisquare.services.bedrock_bridge.lifecycle")
    assert lifecycle.HELPER_TTL_MS == provider.BRIDGE_TTL_MS


def test_removing_an_ergo_slot_forgets_its_bridge_and_its_key(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    key = account.config_dir / provider.ERGO_KEY_FILE
    service.remove(account)
    assert bridge.forgotten == [account.config_dir]
    assert not key.exists()
