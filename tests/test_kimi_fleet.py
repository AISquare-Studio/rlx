"""A Kimi Code-backed Claude Code slot in the fleet (task #94, KIMI A3).

The agent on such a slot is still Claude Code, so the fleet's verbs hold on it as they are.
What these pin is what must NOT come with it, at every seam that launches Claude Code:

- tracing stands aside, with one dim line, and keeps Kimi's routing: the proxy forwards to
  Anthropic, and its headers (the workspace key among them) would reach Kimi's host;
- Remote Control stands aside, with one dim line;
- no credential crosses providers: a shell's login is not passed to a Kimi slot, and a Kimi
  pane's routing is not passed to an Anthropic account;
- no session crosses providers: ``fleet switch`` is refused, a restart or a fork starts fresh,
  judged from the provider the spawn recorded, so a slot removed since changes nothing; and
  ``accounts remove`` refuses a Kimi slot the fleet still runs on, unless forced;
- persona import's headless call runs on the slot's own model, with no shell login, and its
  api engine refuses in a Kimi pane;
- the captain, launched through its window's own ``aisquare launch``, runs confined in
  acceptEdits; the hand-off brief reads a Kimi transcript. Quiet compaction has no provider
  branch (it types the agent's own ``/compact``), so there is nothing of Kimi's to pin there.

Every key here is a fake ``sk-kimi-test…`` or ``sk-ant-…-test`` string; none is ever real.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core import program, spawn
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.core.config import (
    AppConfig,
    ExplainabilitySettings,
    FleetRoleSettings,
    PersonaImportSettings,
    load_config,
    save_config,
)
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import (
    ClaudeAccount,
    ClaudeUsage,
    FleetAgent,
    FleetAgentStatus,
    LaunchSpec,
    ProjectInfo,
    UsageCause,
)
from aisquare.services import (
    account_provider,
    agent_launch,
    fleet,
    handoff,
    hooks,
    persona_import,
)
from aisquare.services import claude_accounts as service
from aisquare.services import explainability as explainability_service
from aisquare.services.fleet import FleetError
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _command,
    _flag,
    _two_slots_with_usage,
    _with_transcript,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_one_priority_order_across_agents import (  # noqa: F401 - fixture, by name
    _claude,
    _usage,
    machine,
)
from tests.test_usage_aware_accounts import _slot

_REAL_MANAGER = persona_import.draft_with_manager
"""The real engine, captured before ``tests/conftest.py`` swaps it for one that never runs a
model (``no_real_llm_import``); its child process is faked below."""
_REAL_API = persona_import.draft_with_api
"""The api engine, captured likewise: run against a loopback Kimi stub, never a real host."""
#: What a Kimi Code session hands every process it starts (a shell in its pane): its
#: settings' base URL and model pins, which Claude Code puts into its own environment.
KIMI_PANE_MODEL_VARS = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
)

FAKE_KIMI_KEY = "sk-kimi-test-not-a-real-key-0000"
SHELL_ANTHROPIC_KEY = "sk-ant-api03-shell-test-secret"
WORKSPACE_HEADER = "X-AISquare-Key: ws-test-secret"


def _kimi(account: ClaudeAccount, *, region: str = "global") -> ClaudeAccount:
    """``account`` made Kimi-backed as A1's slot creation leaves it: the marker's ``provider``
    object and a 0600 key file holding a fake key."""
    marker = account.config_dir / core.MARKER
    data = json.loads(marker.read_text(encoding="utf-8"))
    data[claude_provider.MARKER_FIELD] = claude_provider.marker_record(
        region, claude_provider.DEFAULT_MODEL
    )
    marker.write_text(json.dumps(data, indent=2), encoding="utf-8")
    key = account.config_dir / claude_provider.KEY_FILE
    key.write_text(FAKE_KIMI_KEY + "\n", encoding="utf-8")
    key.chmod(0o600)
    assert claude_provider.is_kimi(account)
    return account


@pytest.fixture
def launched(machine: Path, monkeypatch: pytest.MonkeyPatch) -> Mock:  # noqa: F811
    """``aisquare launch`` with its ``exec`` taken: ``(binary, argv, env)`` of the agent."""
    execute = Mock()
    monkeypatch.setattr(import_module("aisquare.cli.launch"), "_exec", execute)
    monkeypatch.setattr(
        agent_launch, "executable", lambda selected: f"/opt/bin/{selected.binary.binary}"
    )
    for name in (
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_CUSTOM_HEADERS",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_MODEL",
        "CLAUDE_CODE_SUBAGENT_MODEL",
        "CLAUDE_CODE_EFFORT_LEVEL",
    ):
        monkeypatch.delenv(name, raising=False)
    return execute


def _said(result: Any) -> str:
    return str(result.output) + str(getattr(result, "stderr", ""))


def _tracing_on(proxy_url: str) -> None:
    config = load_config()
    config.explainability = ExplainabilitySettings(enabled=True, proxy_url=proxy_url)
    save_config(config)


def _launch(account: ClaudeAccount, *extra: str) -> Any:
    return CliRunner().invoke(app, ["launch", "coder", "--account", str(account.slot), *extra])


# --- tracing stands aside on a Kimi slot ------------------------------------------------


def test_tracing_on_a_kimi_launch_keeps_kimis_routing_and_says_so_in_one_dim_line(
    launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tracing on: a launch on a Kimi slot sets no proxy base URL, no header, no trace marker
    and no pinned session id, and says why in one line. The same config traces an Anthropic
    slot, so the stand-aside is the slot's, not a dead proxy's."""
    from tests.proxy_stub import healthy_proxy

    kimi = _kimi(_claude("kimi@example.com"))
    anthropic = _claude("anthropic@example.com")
    _usage(monkeypatch, {kimi.slot: 10.0, anthropic.slot: 10.0})
    with healthy_proxy() as proxy_url:
        _tracing_on(proxy_url)
        on_kimi = _launch(kimi)
        kimi_argv, kimi_env = launched.call_args.args[1], launched.call_args.args[2]
        on_anthropic = _launch(anthropic)
        anthropic_env = launched.call_args.args[2]

    assert on_kimi.exit_code == 0, _said(on_kimi)
    assert kimi_env["CLAUDE_CONFIG_DIR"] == str(kimi.config_dir)
    for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS", "AISQUARE_PIPELINE_ID"):
        assert name not in kimi_env, f"{name} on a Kimi launch"
    assert "--session-id" not in kimi_argv, "an untraced launch is not pinned"
    lines = [line for line in on_kimi.output.splitlines() if line.startswith("explainability:")]
    assert lines == [
        f"explainability: tracing is not on a Kimi Code account — account {kimi.slot} runs on "
        "Kimi Code (api.kimi.ai), not through the proxy; launching untraced"
    ]
    # The control: the same config traces the Anthropic slot through the proxy.
    assert on_anthropic.exit_code == 0, _said(on_anthropic)
    assert anthropic_env["ANTHROPIC_BASE_URL"] == proxy_url


def test_wire_session_refuses_a_kimi_slot_before_any_other_check() -> None:
    """The one seam every tracing launch asks (``launch``, ``team spawn --exec``,
    ``explainability env``): a base environment on a Kimi slot is untraced before the proxy
    is probed or a key judged."""
    kimi = _kimi(core.create_account())

    def never(url: str) -> Any:
        raise AssertionError("the proxy is not probed for a Kimi slot")

    wiring = explainability_service.wire_session(
        ExplainabilitySettings(enabled=True, proxy_url="http://127.0.0.1:9"),
        "coder",
        base_env={"CLAUDE_CONFIG_DIR": str(kimi.config_dir)},
        api_key="ws-test-secret",
        prober=never,
    )

    assert not wiring.traced and wiring.env == {}
    assert wiring.reason.startswith("tracing is not on a Kimi Code account")


def test_explainability_env_refuses_to_print_a_proxy_for_a_shell_on_a_kimi_slot(
    machine: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kimi = _kimi(core.create_account())
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(kimi.config_dir))
    save_config(
        AppConfig(
            explainability=ExplainabilitySettings(enabled=True, proxy_url="http://127.0.0.1:9")
        )
    )

    result = CliRunner().invoke(app, ["explainability", "env", "coder", "--session-id", "s1"])

    assert result.exit_code == 1
    assert "tracing is not on a Kimi Code account" in _said(result)
    assert "export ANTHROPIC_BASE_URL" not in result.stdout


# --- Remote Control stands aside on a Kimi slot -----------------------------------------


def test_remote_control_stands_aside_on_a_kimi_slot_and_says_so(
    launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slot's base URL is in its own settings, never in the launch's environment, so the
    existing base-URL check could not see it: the account says it."""
    kimi = _kimi(_claude("kimi@example.com"))
    anthropic = _claude("anthropic@example.com")
    _usage(monkeypatch, {kimi.slot: 10.0, anthropic.slot: 10.0})
    config = load_config()
    config.fleet.roles["coder"] = FleetRoleSettings.model_validate({"remote_control": True})
    save_config(config)

    on_kimi = _launch(kimi)
    kimi_argv = launched.call_args.args[1]
    on_anthropic = _launch(anthropic)
    anthropic_argv = launched.call_args.args[1]

    assert on_kimi.exit_code == 0 and on_anthropic.exit_code == 0, _said(on_kimi)
    assert "--remote-control" not in kimi_argv
    assert (
        f"remote control: account {kimi.slot} runs on Kimi Code (api.kimi.ai), and Claude Code "
        "refuses Remote Control behind any host but the Anthropic API — not turned on"
    ) in _said(on_kimi)
    assert "--remote-control" in anthropic_argv, "the control: Anthropic's slot takes it"


# --- auto mode stands aside on a Kimi slot -----------------------------------------------


def test_auto_mode_stands_aside_on_a_kimi_slot_for_accept_edits_and_says_so(
    launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every fleet role runs ``--permission-mode auto`` by default, and auto mode has each
    action checked by a classifier on Anthropic's server. Measured live on Kimi Code (Claude
    Code 2.1.335, 2026-12-03): the first action no rule allowed stopped the session on a
    dialog only a person could answer. A Kimi launch runs acceptEdits instead, and says so;
    an Anthropic launch keeps auto."""
    kimi = _kimi(_claude("kimi@example.com"))
    anthropic = _claude("anthropic@example.com")
    _usage(monkeypatch, {kimi.slot: 10.0, anthropic.slot: 10.0})

    on_kimi = _launch(kimi, "--permission-mode", "auto")
    kimi_argv = launched.call_args.args[1]
    on_anthropic = _launch(anthropic, "--permission-mode", "auto")
    anthropic_argv = launched.call_args.args[1]

    assert on_kimi.exit_code == 0 and on_anthropic.exit_code == 0, _said(on_kimi)
    at = kimi_argv.index("--permission-mode")
    assert kimi_argv[at + 1] == "acceptEdits" and "auto" not in kimi_argv
    assert (
        f"accounts: account {kimi.slot} runs on Kimi Code (api.kimi.ai), and Claude Code's auto "
        "mode has each action checked on Anthropic's own server — launching in acceptEdits mode "
        "instead"
    ) in _said(on_kimi)
    at = anthropic_argv.index("--permission-mode")
    assert anthropic_argv[at + 1] == "auto", "the control: Anthropic's slot keeps auto mode"
    assert "acceptEdits" not in _said(on_anthropic)


def test_a_kimi_launch_that_names_no_mode_is_given_accept_edits(
    launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code's own default is auto ("Auto mode is now Claude Code's default permission
    mode", 2.1.335): live, ``rlx launch coder --account <kimi>`` with no mode started in auto.
    The launch names acceptEdits; an Anthropic launch is given no mode."""
    kimi = _kimi(_claude("kimi@example.com"))
    anthropic = _claude("anthropic@example.com")
    _usage(monkeypatch, {kimi.slot: 10.0, anthropic.slot: 10.0})

    on_kimi = _launch(kimi)
    kimi_argv = launched.call_args.args[1]
    on_anthropic = _launch(anthropic)
    anthropic_argv = launched.call_args.args[1]

    assert on_kimi.exit_code == 0 and on_anthropic.exit_code == 0, _said(on_kimi)
    at = kimi_argv.index("--permission-mode")
    assert kimi_argv[at + 1] == "acceptEdits"
    assert "launching in acceptEdits mode instead" in _said(on_kimi)
    assert "--permission-mode" not in anthropic_argv


def test_auto_mode_off_a_kimi_slot_reads_only_the_agents_own_options(machine: Path) -> None:  # noqa: F811
    """Either spelling of the option, never a word after ``--`` (a prompt), never another
    mode, and nothing on an account of the agent's own provider."""
    routed = account_provider.of_account(_kimi(core.create_account()))
    argv = ["claude", "--permission-mode=auto", "--", "--permission-mode", "auto"]

    assert account_provider.off_server_checks(argv, routed) == (
        ["claude", "--permission-mode=acceptEdits", "--", "--permission-mode", "auto"],
        True,
    )
    plan = ["claude", "--permission-mode", "plan"]
    assert account_provider.off_server_checks(plan, routed) == (plan, False)
    plan_given = ["claude", "--permission-mode=plan"]
    assert account_provider.off_server_checks(plan_given, routed) == (plan_given, False)
    assert account_provider.off_server_checks(argv, None) == (argv, False)
    # No mode named: Claude Code's own default is auto, so the stand-in is passed, in front of
    # a prompt after `--`.
    bare = ["claude", "--name", "coder", "--", "--permission-mode", "auto"]
    given = ["claude", "--permission-mode", "acceptEdits", "--name", "coder", "--"]
    assert account_provider.off_server_checks(bare, routed) == (
        [*given, "--permission-mode", "auto"],
        True,
    )
    assert account_provider.off_server_checks(bare, None) == (bare, False)
    assert account_provider.off_server_checks([], routed) == ([], False)


def test_an_account_no_provider_backs_answers_none_everywhere(
    machine: Path,  # noqa: F811
) -> None:
    """The Anthropic-only machine's answers: no slot, no agent and no environment that is not
    a Kimi slot's is routed, and the api engine is refused nothing (review bar, item 2)."""
    anthropic = _claude("anthropic@example.com")
    assert account_provider.of_account(anthropic) is None
    assert account_provider.of_slot(core.AGENT, anthropic.slot) is None
    assert account_provider.of_slot(core.AGENT, 99) is None  # a slot that is not there
    assert account_provider.of_slot("codex", anthropic.slot) is None  # no provider backs it
    assert account_provider.in_env({core.CONFIG_DIR_VAR: str(anthropic.config_dir)}) is None
    assert account_provider.in_env({"CODEX_HOME": str(anthropic.config_dir)}, "codex") is None
    shell = {"ANTHROPIC_API_KEY": SHELL_ANTHROPIC_KEY, "ANTHROPIC_MODEL": "opus"}
    assert account_provider.inherited_routing(shell) == ()
    assert account_provider.anthropic_api_refusal(shell) is None
    assert account_provider.scrub(dict(shell), None) == []


def test_accounts_run_on_a_kimi_slot_passes_accept_edits_and_keeps_a_named_mode(
    machine: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``rlx accounts run <kimi>`` opens Claude Code in its own default, auto, which stalls on
    Kimi as a launch does (board #31254): it passes the same stand-in, after the binary, in
    front of a subcommand as of a session (Claude Code 2.1.335 takes ``--permission-mode``
    there). A mode named on the line is kept; an Anthropic slot's line is left as it is."""
    kimi = _kimi(_claude("kimi@example.com"))
    anthropic = _claude("anthropic@example.com")
    monkeypatch.setattr(
        service,
        "install",
        lambda agent: SimpleNamespace(installed=True, binary="/opt/bin/claude", too_old=None),
    )
    execs: list[list[str]] = []
    monkeypatch.setattr(
        import_module("aisquare.cli.accounts"), "_exec", lambda b, argv, env: execs.append(argv)
    )
    runner = CliRunner()

    on_kimi = runner.invoke(app, ["accounts", "run", str(kimi.slot)])
    subcommand = runner.invoke(app, ["accounts", "run", str(kimi.slot), "mcp", "list"])
    named = runner.invoke(app, ["accounts", "run", str(kimi.slot), "--permission-mode", "plan"])
    on_anthropic = runner.invoke(app, ["accounts", "run", str(anthropic.slot)])

    for result in (on_kimi, subcommand, named, on_anthropic):
        assert result.exit_code == 0, _said(result)
    # The one provider rewrite (R1's B4) names the slot's Kimi model too, as `rlx launch` does.
    assert execs == [
        ["/opt/bin/claude", "--model", "k3.1-pro", "--permission-mode", "acceptEdits"],
        [
            "/opt/bin/claude",
            "--model",
            "k3.1-pro",
            "--permission-mode",
            "acceptEdits",
            "mcp",
            "list",
        ],
        ["/opt/bin/claude", "--model", "k3.1-pro", "--permission-mode", "plan"],
        ["/opt/bin/claude"],
    ]
    assert (
        f"accounts: account {kimi.slot} runs on Kimi Code (api.kimi.ai), and Claude Code's auto "
        "mode has each action checked on Anthropic's own server — launching in acceptEdits mode "
        "instead"
    ) in _said(on_kimi)
    assert "acceptEdits" not in _said(named) and "acceptEdits" not in _said(on_anthropic)


def test_accounts_run_onto_an_anthropic_slot_from_a_kimi_pane_leaves_the_kimi_routing_behind(
    machine: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Typed in a Kimi agent's pane, ``rlx accounts run <anthropic slot>`` inherits that
    session's model pins: an Anthropic session would ask Anthropic for k3.1-pro (board #31271,
    minor 2). The launch's reverse scrub drops them, names them in one dim line, and leaves the
    rest of the environment as it was."""
    anthropic = _claude("anthropic@example.com")
    monkeypatch.setattr(
        service,
        "install",
        lambda agent: SimpleNamespace(installed=True, binary="/opt/bin/claude", too_old=None),
    )
    envs: list[dict[str, str]] = []
    monkeypatch.setattr(
        import_module("aisquare.cli.accounts"), "_exec", lambda b, argv, env: envs.append(env)
    )
    monkeypatch.setenv(claude_provider.BASE_URL_VAR, claude_provider.REGIONS["global"])
    for name in KIMI_PANE_MODEL_VARS:
        monkeypatch.setenv(name, claude_provider.DEFAULT_MODEL)
    monkeypatch.setenv(claude_provider.EFFORT_VAR, claude_provider.EFFORT)
    monkeypatch.setenv("AISQUARE_TEST_KEEP_ME", "kept")

    result = CliRunner().invoke(app, ["accounts", "run", str(anthropic.slot)])

    assert result.exit_code == 0, _said(result)
    (env,) = envs
    routing = (claude_provider.BASE_URL_VAR, *KIMI_PANE_MODEL_VARS, claude_provider.EFFORT_VAR)
    assert [name for name in routing if name in env] == []
    assert env["AISQUARE_TEST_KEEP_ME"] == "kept"
    assert (
        "accounts: this environment carries a Kimi Code session's routing — not passing "
        "ANTHROPIC_MODEL, ANTHROPIC_DEFAULT_OPUS_MODEL, CLAUDE_CODE_SUBAGENT_MODEL, "
        "CLAUDE_CODE_EFFORT_LEVEL to an Anthropic account"
    ) in _said(result)
    assert "--permission-mode" not in _said(result)


def test_accounts_run_keeps_an_operators_gateway_whose_model_alias_reads_as_kimis(
    machine: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#824's review, MINOR 5, at ``rlx accounts run <anthropic slot>``: a shell set up for an
    operator's own gateway, whose model alias reads as a Kimi id, lost the model, its logins and
    its cloud provider, taken for a Kimi pane's routing. A Kimi pane is told by its Kimi base
    URL (the test above); this shell has none, and keeps them all."""
    anthropic = _claude("anthropic@example.com")
    monkeypatch.setattr(
        service,
        "install",
        lambda agent: SimpleNamespace(installed=True, binary="/opt/bin/claude", too_old=None),
    )
    envs: list[dict[str, str]] = []
    monkeypatch.setattr(
        import_module("aisquare.cli.accounts"), "_exec", lambda b, argv, env: envs.append(env)
    )
    gateway = {
        "ANTHROPIC_MODEL": "kimi-k2",
        "ANTHROPIC_API_KEY": SHELL_ANTHROPIC_KEY,
        "ANTHROPIC_AUTH_TOKEN": "gateway-token",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "CLAUDE_CODE_USE_VERTEX": "1",
    }
    monkeypatch.setenv(claude_provider.BASE_URL_VAR, "https://llm-gateway.corp.example/anthropic")
    for name, value in gateway.items():
        monkeypatch.setenv(name, value)

    result = CliRunner().invoke(app, ["accounts", "run", str(anthropic.slot)])

    assert result.exit_code == 0, _said(result)
    (env,) = envs
    assert {name: env.get(name) for name in gateway} == gateway
    assert "not passing" not in _said(result)


def test_removing_a_kimi_slot_a_role_was_bound_to_names_it_by_its_key(
    machine: Path,  # noqa: F811
) -> None:
    """A Kimi slot has no email to stand in for it, so the binding is cleared, as for a slot
    that never signed in; the note names what it was, a Kimi Code key account, not a slot
    that "had no login" (board #31254)."""
    from aisquare.services import settings as settings_service

    kimi = _kimi(core.create_account())
    settings_service.bind_role("coder", account=str(kimi.slot))
    notes: list[str] = []

    service.remove(kimi, notes=notes)

    left = load_config().team.profiles.get("coder")
    assert left is None or left.account is None
    assert (
        f"role coder was bound to slot {kimi.slot}, a Kimi Code key account — the account "
        "binding is cleared"
    ) in notes
    assert not any("had no login" in note for note in notes)


# --- no credential crosses providers ----------------------------------------------------


def test_a_kimi_key_is_written_owner_only_on_every_os_or_not_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``write_key`` asks the one owner-only restriction every OS has here
    (``paths.restrict_to_owner``: the mode on POSIX, an owner-only DACL on Windows) before the
    key is in the file, and fails closed: when the restriction does not hold, no key file is
    left. Asserting POSIX's 0600 alone let ``owner_only`` go unnoticed (review R1, S9)."""
    from aisquare.core import paths

    restricted: list[Path] = []
    real = paths.restrict_to_owner

    def restrict(path: Path) -> bool:
        restricted.append(path)
        return real(path)

    monkeypatch.setattr(paths, "restrict_to_owner", restrict)
    key = tmp_path / "ok" / claude_provider.KEY_FILE
    key.parent.mkdir()

    claude_provider.write_key(key, FAKE_KIMI_KEY)

    assert key.read_text(encoding="utf-8") == FAKE_KIMI_KEY + "\n"
    assert restricted and all(path.parent == key.parent for path in restricted)

    monkeypatch.setattr(paths, "restrict_to_owner", lambda path: False)
    refused = tmp_path / "refused" / claude_provider.KEY_FILE
    refused.parent.mkdir()

    with pytest.raises(OSError, match="readable by its owner alone"):
        claude_provider.write_key(refused, FAKE_KIMI_KEY)

    assert list(refused.parent.iterdir()) == [], "a key, or its temp, left readable"


def test_a_kimi_launch_carries_no_shell_login_and_no_tracing_header(
    launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Measured on Claude Code 2.1.335: a shell's ANTHROPIC_API_KEY goes to the slot's host as
    x-api-key, and its ANTHROPIC_CUSTOM_HEADERS go there too. Neither reaches a Kimi launch,
    tracing off as on: the account's own launch environment drops the logins and the headers
    (``claude_accounts.apply_launch_env``), and the scrub what routing is left, naming it
    without its value."""
    kimi = _kimi(_claude("kimi@example.com"))
    _usage(monkeypatch, {kimi.slot: 10.0})
    monkeypatch.setenv("ANTHROPIC_API_KEY", SHELL_ANTHROPIC_KEY)
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", WORKSPACE_HEADER)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example/v1")

    result = _launch(kimi)

    assert result.exit_code == 0, _said(result)
    env = launched.call_args.args[2]
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_BASE_URL"):
        assert name not in env, f"{name} reached a Kimi launch"
    said = _said(result)
    assert (
        f"accounts: account {kimi.slot} runs on Kimi Code (api.kimi.ai) — not passing "
        "ANTHROPIC_BASE_URL from this environment to it"
    ) in said
    assert SHELL_ANTHROPIC_KEY not in said and "ws-test-secret" not in said
    assert "gateway.example" not in said


def test_a_launch_in_a_kimi_pane_that_chooses_no_account_still_carries_no_shell_login(
    launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When nothing chooses an account (``AccountChoice.account is None``), the launch leaves
    its environment as it found it. In a Kimi pane, that runs Claude Code on the slot the
    pane's home variable names, and the chosen account's own drop
    (``apply_launch_env``) never runs: the scrub is the one thing between this shell's
    Anthropic login and Kimi, so it is tested on this path, not on its own."""
    kimi = _kimi(_claude("kimi@example.com"))
    monkeypatch.setattr(
        service, "choose", lambda *a, **k: service.AccountChoice(account=None, source=None)
    )
    monkeypatch.setenv(core.CONFIG_DIR_VAR, str(kimi.config_dir))
    monkeypatch.setenv("ANTHROPIC_API_KEY", SHELL_ANTHROPIC_KEY)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "sk-ant-oat01-shell-test-token")

    result = CliRunner().invoke(app, ["launch", "coder"])

    assert result.exit_code == 0, _said(result)
    env = launched.call_args.args[2]
    assert env[core.CONFIG_DIR_VAR] == str(kimi.config_dir)  # the premise: it runs on Kimi
    assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    said = _said(result)
    assert (
        f"accounts: account {kimi.slot} runs on Kimi Code (api.kimi.ai) — not passing "
        "ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN from this environment to it"
    ) in said
    assert SHELL_ANTHROPIC_KEY not in said and "shell-test-token" not in said


def test_a_launch_from_a_kimi_pane_onto_an_anthropic_account_drops_kimis_routing(
    launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Measured on Claude Code 2.1.335: a Kimi session hands its settings' env (base URL, model
    pins, effort, window) to every process it starts. ``rlx launch`` typed in such a pane, or
    a window of a tmux server one started, onto an Anthropic account must not keep them: the
    Anthropic login would go to Kimi, and a Kimi id to Anthropic."""
    anthropic = _claude("anthropic@example.com")
    _usage(monkeypatch, {anthropic.slot: 10.0})
    inherited = {
        "ANTHROPIC_BASE_URL": "https://api.kimi.ai/coding/",
        "ANTHROPIC_MODEL": "k3.1-pro",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "k3.1-pro",
        "CLAUDE_CODE_SUBAGENT_MODEL": "k3.1-pro",
        "CLAUDE_CODE_EFFORT_LEVEL": "high",
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "262144",
    }
    for name, value in inherited.items():
        monkeypatch.setenv(name, value)

    result = _launch(anthropic)

    assert result.exit_code == 0, _said(result)
    env = launched.call_args.args[2]
    assert not {name for name in inherited if name in env}, "a Kimi pane's routing went along"
    assert "carries a Kimi Code session's routing — not passing ANTHROPIC_BASE_URL" in _said(result)


def test_a_window_of_a_tmux_server_a_kimi_pane_started_drops_kimis_routing(
    launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#824's re-review, A: a tmux server first started from a Kimi pane keeps that pane's
    environment as its global one less the tracing variables (``spawn.tmux_client_env``), so
    every window it opens has Kimi's model pins, effort and window, and a key exported for Kimi,
    with no base URL. Told by a base URL alone, none of it was routing, and an Anthropic launch
    there kept it all: Kimi's pins on an Anthropic session, the Kimi key sent to Anthropic. With
    no base URL at all, a Kimi-id model pin still marks the routing."""
    anthropic = _claude("anthropic@example.com")
    _usage(monkeypatch, {anthropic.slot: 10.0})
    kimi_pane = {
        claude_provider.BASE_URL_VAR: "https://api.kimi.ai/coding/",
        "ANTHROPIC_MODEL": "k3.1-pro",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "k3.1-pro",
        "CLAUDE_CODE_SUBAGENT_MODEL": "k3.1-pro",
        "CLAUDE_CODE_EFFORT_LEVEL": "high",
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "262144",
        "ANTHROPIC_API_KEY": FAKE_KIMI_KEY,  # exported by hand, as Kimi's own guide has it
    }
    window = spawn.tmux_client_env(kimi_pane)
    kept = {name: value for name, value in kimi_pane.items() if name in window}
    assert set(kimi_pane) - set(kept) == {claude_provider.BASE_URL_VAR}, "the premise"

    env = dict(window)
    assert set(account_provider.scrub(env, None)) == set(kept)
    assert not set(kept) & set(env)
    assert account_provider.anthropic_api_refusal(window) is not None

    monkeypatch.delenv(claude_provider.BASE_URL_VAR, raising=False)
    for name, value in kept.items():
        monkeypatch.setenv(name, value)
    result = _launch(anthropic)

    assert result.exit_code == 0, _said(result)
    launched_env = launched.call_args.args[2]
    assert not set(kept) & set(launched_env), "the Kimi pane's routing reached an Anthropic launch"
    assert FAKE_KIMI_KEY not in launched_env.values()
    assert "carries a Kimi Code session's routing — not passing ANTHROPIC_MODEL" in _said(result)


def test_an_operators_own_gateway_on_an_anthropic_launch_is_left_alone(
    launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scrub is Kimi's routing only: a base URL that is not Kimi's, beside no Kimi id, is
    the operator's own and stays, as before."""
    anthropic = _claude("anthropic@example.com")
    _usage(monkeypatch, {anthropic.slot: 10.0})
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example/v1")
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-opus-5-5")

    result = _launch(anthropic)

    assert result.exit_code == 0, _said(result)
    env = launched.call_args.args[2]
    assert env["ANTHROPIC_BASE_URL"] == "https://gateway.example/v1"
    assert env["ANTHROPIC_MODEL"] == "claude-opus-5-5"
    assert "not passing" not in _said(result)


# --- no session crosses providers: fleet switch, restart, fork ---------------------------


def _kimi_and_anthropic(monkeypatch: pytest.MonkeyPatch) -> tuple[ClaudeAccount, ClaudeAccount]:
    """Slot 2 Kimi-backed, slot 3 Anthropic's, both with room (`_two_slots_with_usage`)."""
    _two_slots_with_usage(monkeypatch, work=10, personal=10)
    two, three = (a for a in core.managed_accounts() if a.slot in (2, 3))
    return _kimi(two), three


def _running(project: ProjectInfo, slot: int, tmp_path: Path) -> tuple[FleetAgent, Path]:  # noqa: F811
    agent = fleet.spawn(project, "coder", worktree=False, account=str(slot)).agent
    transcript = tmp_path / f"{agent.session_id}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(agent, transcript)
    return agent, transcript


def test_fleet_switch_from_a_kimi_slot_to_an_anthropic_one_is_refused_before_anything_stops(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    agent, _transcript = _running(project, kimi.slot, tmp_path)
    spawned = len(tmux.spawned)

    for fresh in (False, True):
        with pytest.raises(FleetError) as refused:
            fleet.switch(project, agent.label, to=str(anthropic.slot), fresh=fresh)
        said = str(refused.value)
        assert said.startswith(
            f"cannot switch {agent.label!r}: it runs on Kimi Code (account {kimi.slot}) and "
            f"account {anthropic.slot} is an Anthropic account: a session cannot move between "
            "model providers"
        ), said
        assert "Switch it to another Kimi Code account" in said
        assert said.endswith("— nothing was changed")

    assert tmux.killed == [] and len(tmux.spawned) == spawned, "nothing stopped, nothing started"


def test_a_spawn_records_the_provider_its_session_runs_on(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The fleet row's launch spec keeps what wrote the session (review R1, S4): Kimi's name
    on a Kimi slot, Anthropic's key on an Anthropic one; a replay records it again."""
    kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    on_kimi, _ = _running(project, kimi.slot, tmp_path)
    on_anthropic, _ = _running(project, anthropic.slot, tmp_path)

    assert on_kimi.launch_spec is not None and on_anthropic.launch_spec is not None
    assert on_kimi.launch_spec.provider == claude_provider.KIMI
    assert on_anthropic.launch_spec.provider == account_provider.OWN_KEY


def test_an_agents_json_names_its_provider_only_when_it_is_not_its_agents_own(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The tester's B1 on #827: an agent's JSON (``fleet ls --json``, which Remote gets as it
    is, and every receipt) is 0.10.3's for an agent on its own provider, with no
    ``launch_spec.provider``; a Kimi agent's says ``kimi``. The store keeps ``anthropic``:
    that record is what a hand-over reads (``account_provider.ran_on``), so only the output
    leaves it out."""
    from aisquare.cli import fleet as fleet_cli

    kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    on_kimi, _ = _running(project, kimi.slot, tmp_path)
    on_anthropic, _ = _running(project, anthropic.slot, tmp_path)

    with store_session() as store:
        stored = {row.id: row.launch_spec for row in store.fleet_agents(project.id)}
    kept = stored[on_anthropic.id]
    assert kept is not None and kept.provider == account_provider.OWN_KEY
    assert account_provider.ran_on(kept) == account_provider.OWN_KEY

    listed = fleet_cli.agents_json(project, fleet.list_agents(project, live_only=False))
    agents = listed["agents"]
    assert isinstance(agents, list)
    rows = {row["agent"]["id"]: row["agent"]["launch_spec"] for row in agents}
    assert "provider" not in rows[on_anthropic.id], rows[on_anthropic.id]
    assert rows[on_kimi.id]["provider"] == claude_provider.KIMI
    # A receipt dumps the row as fleet ls does; a spec with no record (a row from before it,
    # or an agent no provider backs) shows none either, as 0.10.3 printed it.
    assert "provider" not in on_anthropic.model_dump(mode="json")["launch_spec"]
    assert on_kimi.model_dump(mode="json")["launch_spec"]["provider"] == claude_provider.KIMI
    assert on_anthropic.launch_spec is not None
    unrecorded = on_anthropic.model_copy(
        update={"launch_spec": on_anthropic.launch_spec.model_copy(update={"provider": None})}
    )
    assert "provider" not in json.loads(unrecorded.model_dump_json())["launch_spec"]


def test_a_session_whose_kimi_slot_was_removed_still_reads_as_kimis(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Its Kimi slot removed (forced, with the agent still on it), and its number then taken
    by an Anthropic account: the session is still Kimi's, so a switch to Anthropic is
    refused, naming the slot as gone, and nothing stops (review R1, S4; its repro test_r4
    read it as Anthropic's and let the move through)."""
    kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    agent, _transcript = _running(project, kimi.slot, tmp_path)
    notes: list[str] = []
    service.remove(kimi, notes=notes, force=True)
    assert f"removed while the fleet's agent {agent.label} ran on it" in " ".join(notes)
    retaken = core.create_account()
    assert retaken.slot == kimi.slot and not claude_provider.is_kimi(retaken)
    spawned = len(tmux.spawned)

    with pytest.raises(FleetError) as refused:
        fleet.switch(project, agent.label, to=str(anthropic.slot))

    said = str(refused.value)
    assert said.startswith(
        f"cannot switch {agent.label!r}: it runs on Kimi Code (slot {kimi.slot}, since removed) "
        f"and account {anthropic.slot} is an Anthropic account: a session cannot move between "
        "model providers"
    ), said
    assert tmux.killed == [] and len(tmux.spawned) == spawned
    assert account_provider.crosses(core.AGENT, kimi.slot, retaken, ran_on=claude_provider.KIMI)
    assert not account_provider.crosses(core.AGENT, kimi.slot, retaken)  # the slot alone: wrong


def test_removing_a_kimi_slot_a_fleet_agent_runs_on_is_refused_unless_forced(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The removal deletes the key the agent's next request reads, so ``accounts remove``
    refuses while a live row runs on the slot, saying what to do, and keeps the slot and its
    key; ``--force`` removes it and names the agents left without it. The rows are from every
    project, so each stop and reap it advises names its own: a bare fleet command acts on the
    active project, where it would stop another project's agent of the same label (tester on
    #97, B1). An Anthropic slot is refused the same way, for its sign-in."""
    kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    agent, _ = _running(project, kimi.slot, tmp_path)
    on_anthropic, _ = _running(project, anthropic.slot, tmp_path)
    other_root = tmp_path / "other"
    other_root.mkdir()
    subprocess.run(["git", "init", "-q", str(other_root)], check=True)
    other = team_project(other_root)
    with store_session() as store:
        store.onboard_project(other)
    elsewhere, _ = _running(other, kimi.slot, tmp_path)
    key = kimi.config_dir / claude_provider.KEY_FILE
    runner = CliRunner()

    refused = runner.invoke(app, ["accounts", "remove", str(kimi.slot)])
    as_json = runner.invoke(app, ["--json", "accounts", "remove", str(kimi.slot)])

    assert refused.exit_code != 0
    said = " ".join(_said(refused).split())
    assert (
        f"account {kimi.slot} (slot {kimi.slot}) runs on Kimi Code and the fleet's agents "
        f"{agent.label}, {elsewhere.label} still run on it: removing it deletes its key, so "
        "their next request fails — stop them first, or reap them if their window is gone"
    ) in said, said  # several agents are "they" (one is "it": the next test)
    word = program.word()
    for row in (agent, elsewhere):
        with store_session() as store:
            its = store.get_project(row.project_id)
        assert its is not None and its.codename
        ref = its.codename
        assert f"`{word} fleet stop --project {ref} {row.label}`" in said, said
        assert f"`{word} fleet reap --project {ref}`" in said, said
    assert f"`{word} fleet reap`" not in said and "<label>" not in said
    assert "or remove it anyway with --force" in said
    assert '"agents_on_slot"' in as_json.output
    assert key.is_file() and kimi.config_dir.is_dir()

    forced = runner.invoke(app, ["accounts", "remove", str(kimi.slot), "--force"])

    assert forced.exit_code == 0, _said(forced)
    assert (
        f"removed while the fleet's agents {agent.label}, {elsewhere.label} ran on it"
        in " ".join(_said(forced).split())
    )
    assert not key.exists() and not kimi.config_dir.exists()
    plain = runner.invoke(app, ["accounts", "remove", str(anthropic.slot)])
    assert plain.exit_code != 0 and anthropic.config_dir.is_dir()
    said = " ".join(_said(plain).split())
    assert (
        f"account {anthropic.slot} (slot {anthropic.slot}) is in use: the fleet's agent "
        f"{on_anthropic.label} still runs on it: removing it takes its sign-in and its sessions "
        "away — stop it first, or reap it if its window is gone"
    ) in said, said
    with store_session() as store:
        store.end_fleet_agent(on_anthropic.id, ended_by="stopped")
    gone = runner.invoke(app, ["accounts", "remove", str(anthropic.slot)])
    assert gone.exit_code == 0 and "ran on it" not in _said(gone), _said(gone)


def test_the_removal_refusal_gives_its_fleet_commands_at_a_shell_and_none_in_the_app(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The H2 tester's nit on #771, folded into N1 (manager, board seq 31354): the refusal's
    ``fleet stop``/``fleet reap`` commands and its ``--force`` are a shell's
    (``program.shell_advice``). In asq, whose Remove button has no flag to add and whose user
    types no command, the same refusal says what is wrong and what to do, and no command:
    nothing of the shell's tail is left behind."""
    kimi, _anthropic = _kimi_and_anthropic(monkeypatch)
    agent, _ = _running(project, kimi.slot, tmp_path)
    word = program.word()

    with pytest.raises(service.LiveOnSlot) as shell:
        service.remove(kimi)
    program.enter_app()
    try:
        with pytest.raises(service.LiveOnSlot) as in_app:
            service.remove(kimi)
    finally:
        program.leave_app()

    shell_said, app_said = str(shell.value), str(in_app.value)
    refusal = (
        f"the fleet's agent {agent.label} still runs on it: removing it deletes its key, so "
        "its next request fails — stop it first, or reap it if its window is gone"
    )  # one agent is "it" (the #785 pre-review's nit; "their … them" for several)
    assert refusal in shell_said and refusal in app_said
    assert f"`{word} fleet stop --project " in shell_said, shell_said
    assert f"`{word} fleet reap --project " in shell_said, shell_said
    assert shell_said.endswith(", or remove it anyway with --force"), shell_said
    assert app_said.endswith(refusal), app_said
    for shell_only in ("fleet stop", "fleet reap", "--force", "--project", "`"):
        assert shell_only not in app_said, (shell_only, app_said)
    assert (kimi.config_dir / claude_provider.KEY_FILE).is_file()  # refused both times


def test_fleet_switch_from_an_anthropic_slot_to_a_kimi_one_is_refused(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    agent, _transcript = _running(project, anthropic.slot, tmp_path)

    with pytest.raises(FleetError, match="is a Kimi Code account: a session cannot move"):
        fleet.switch(project, agent.label, to=str(kimi.slot))

    assert tmux.killed == []


def test_fleet_switch_between_two_kimi_slots_resumes_the_session(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    kimi, _anthropic = _kimi_and_anthropic(monkeypatch)
    other = _kimi(_slot("kimi-two@example.com", "tok-kimi-two"))
    agent, transcript = _running(project, kimi.slot, tmp_path)

    receipt = fleet.switch(project, agent.label, to=str(other.slot))

    assert (receipt.from_slot, receipt.to_slot, receipt.resumed) == (kimi.slot, other.slot, True)
    command = _command(tmux)
    assert _flag(command, "--account") == str(other.slot)
    assert _flag(command, "--resume") == str(transcript)
    assert receipt.started.session_id == agent.session_id


@pytest.mark.parametrize("retaken", [False, True], ids=["slot-removed", "number-retaken"])
def test_a_switch_with_no_to_off_a_removed_kimi_slot_goes_to_the_other_kimi_slot(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    retaken: bool,
) -> None:
    """The hard reviewer's SF1 on #744: the chooser asked the crossing rule by the leaving
    slot's number alone. Kimi slot 2 removed (forced) with its agent on it, and the number
    then taken by a new Anthropic account: the chooser read the session as Anthropic's,
    offered Anthropic account 3, and the switch, which reads the spawn's record, refused it,
    with Kimi slot 4 free. Now the chooser reads the record as the switch does (``ran_on``):
    it moves to slot 4, and the hook's question agrees there is somewhere to go only while
    a Kimi slot is."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    other = _kimi(_slot("kimi-two@example.com", "tok-kimi-two"))
    assert claude_kimi.set_auto(other, True)
    usage = service.http_get

    def kimi_reports_nothing(url: str, headers: Any, timeout: float) -> Any:
        # Kimi's own endpoint answers no figures (a 404): an opted-in Kimi slot with no
        # limit mark then has room. Anthropic's accounts read as scripted (both with room).
        return (404, b"", {}) if "kimi" in url else usage(url, headers, timeout)

    monkeypatch.setattr(service, "http_get", kimi_reports_nothing)
    agent, transcript = _running(project, kimi.slot, tmp_path)
    if retaken:
        _gone_and_retaken(kimi)
    else:
        service.remove(kimi, force=True)
    with store_session() as store:
        row = store.fleet_agent_by_label(project.id, agent.label)
    assert row is not None
    ran_on = account_provider.ran_on(row.launch_spec)  # what the hook reads off the row
    assert ran_on == claude_provider.KIMI

    def the_hook_hands_over() -> bool:
        # The StopFailure hook's own question, which reads `ran_on` off the fleet row.
        plan = hooks._plan_hand_over(agent.session_id or "", error="rate_limit", message=None)
        return plan is not None and plan.go

    assert service.somewhere_to_hand_over(kimi.slot, agent=core.AGENT, ran_on=ran_on)
    assert the_hook_hands_over()
    # asq's *Move* offer is the switch's pick too, read off the same row.
    from aisquare.cli.ui.views.agent import move_offer

    offer = move_offer(FleetAgentStatus(agent=row, state="limited"))
    assert offer is not None and offer.ref.endswith(f":{other.slot}"), offer
    service.set_disabled(str(other.slot), True)  # no Kimi slot left: nowhere to go
    assert not service.somewhere_to_hand_over(kimi.slot, agent=core.AGENT, ran_on=ran_on)
    assert not the_hook_hands_over()  # though Anthropic's account 3 has room
    service.set_disabled(str(other.slot), False)

    receipt = fleet.switch(project, agent.label)

    assert (receipt.from_slot, receipt.to_slot, receipt.resumed) == (kimi.slot, other.slot, True)
    assert _flag(_command(tmux), "--resume") == str(transcript)
    assert anthropic.slot != receipt.to_slot
    # The ladder's fallback (no reading at all) is judged by the same record: Kimi slot 4 is
    # no crossing, Anthropic's account 3 is one, named as the switch names it.
    gone = service._leaving_account(core.managed_accounts(), (kimi.slot,), core.AGENT)
    kept = service.AccountChoice(other, "preferred", [])
    assert (
        service._not_crossing(kept, gone, core.AGENT, leaving=(kimi.slot,), ran_on=ran_on) == kept
    )
    crossed = service._not_crossing(
        service.AccountChoice(anthropic, "preferred", []),
        gone,
        core.AGENT,
        leaving=(kimi.slot,),
        ran_on=ran_on,
    )
    assert crossed.account is None and crossed.notes, crossed
    assert f"it runs on Kimi Code (slot {kimi.slot}, since removed)" in crossed.notes[-1]
    # A limit mark on the only other Kimi slot leaves nowhere to go, as the chooser reads it.
    service.remember_limit(other.slot, "five_hour", datetime.now(tz=UTC) + timedelta(hours=3))
    assert not service.somewhere_to_hand_over(kimi.slot, agent=core.AGENT, ran_on=ran_on)


@pytest.mark.parametrize(
    "asked",
    [
        {"model": "claude-opus-5-5"},
        {"agent_args": ["--model", "claude-opus-5-5"]},
        {"agent_args": ["--fallback-model", "sonnet,claude-opus-5-5"]},
    ],
    ids=["--model", "the-agents-own-args", "a-fallback-model"],
)
def test_a_spawn_onto_a_kimi_slot_refuses_an_anthropic_model_before_its_window_opens(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    asked: dict[str, Any],
) -> None:
    """SF3 of the hard review of #744 (``fleet.spawn``'s early refusal had no test): an
    Anthropic id asked of a Kimi slot, as the spawn's model or in the agent's own arguments,
    is refused with ``claude_kimi.refusal``'s words before a window opens or a row is written;
    without the refusal the window opened and its launch said so in its first line."""
    kimi, _anthropic = _kimi_and_anthropic(monkeypatch)
    spawned = len(tmux.spawned)

    with pytest.raises(FleetError) as refused:
        fleet.spawn(project, "coder", worktree=False, account=str(kimi.slot), **asked)

    assert str(refused.value).startswith(
        f"slot {kimi.slot} runs on Kimi Code (k3.1-pro): 'claude-opus-5-5' is not a Kimi model"
    ), refused.value
    assert len(tmux.spawned) == spawned
    with store_session() as store:
        assert store.live_fleet_agents() == []


def test_a_kimi_rows_own_accounts_are_full_when_its_only_other_kimi_slot_is_marked(
    claude_on_path: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SF3 of the hard review of #744 (``handoff.own_accounts_full``'s narrowing had no test):
    the question that lets a hand-over cross to another agent asks the leaving session's own
    provider's accounts alone. A Kimi row whose only other Kimi slot is marked has nowhere on
    its own agent to go, so its own accounts are full, though Anthropic's account 3 has room:
    a Kimi session cannot resume there. An Anthropic row is not full while account 3 is."""
    kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    other = _kimi(_slot("kimi-two@example.com", "tok-kimi-two"))
    assert claude_kimi.set_auto(other, True)
    assert not claude_provider.is_kimi(anthropic) and anthropic.slot not in (kimi.slot, other.slot)
    service.remember_limit(other.slot, "five_hour", datetime.now(tz=UTC) + timedelta(hours=3))

    assert handoff.own_accounts_full(core.AGENT, kimi.slot)
    assert handoff.own_accounts_full(core.AGENT, kimi.slot, ran_on=claude_provider.KIMI)
    second = _slot("third@example.com", "tok-third", expires_in=timedelta(days=3650))
    assert not claude_provider.is_kimi(second)
    assert not handoff.own_accounts_full(core.AGENT, second.slot)  # account 3 has room
    # Its Kimi slot removed and the number retaken by an Anthropic account: the slot alone
    # would read the row as Anthropic's (account 3 has room); its record keeps it Kimi's.
    service.remove(kimi, force=True)
    retaken = core.create_account()
    assert retaken.slot == kimi.slot and not claude_provider.is_kimi(retaken)
    assert not handoff.own_accounts_full(core.AGENT, kimi.slot)
    assert handoff.own_accounts_full(core.AGENT, kimi.slot, ran_on=claude_provider.KIMI)


def test_a_kimi_row_whose_number_anthropic_retook_crosses_agents_once_its_kimi_slots_are_full(
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SF1 at the switch's gate to another agent (``[accounts] cross_agent_handover``): Kimi
    slot 2 removed and its number retaken by an Anthropic account, the only other Kimi slot
    marked, Anthropic's account 3 and a Codex account with room. The session's own accounts
    are its provider's, as its record says: all full, so it crosses to Codex. Read by the
    number alone, account 3 had room, nothing crossed, and the switch refused account 3 as a
    crossing of providers. The control: a row with no Kimi record takes account 3."""
    from tests.test_hand_off_across_agents import _codex_slot

    kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    other = _kimi(_slot("kimi-two@example.com", "tok-kimi-two"))
    assert claude_kimi.set_auto(other, True)
    service.remember_limit(other.slot, "five_hour", datetime.now(tz=UTC) + timedelta(hours=3))
    usage = service.http_get
    monkeypatch.setattr(
        service,
        "http_get",
        lambda url, headers, timeout: (
            (404, b"", {}) if "kimi" in url else usage(url, headers, timeout)
        ),
    )
    codex = _codex_slot(10)
    config = load_config()
    config.accounts.cross_agent_handover = True
    save_config(config)
    _gone_and_retaken(kimi)

    def target(ran_on: str | None) -> tuple[service.AccountChoice, str]:
        return fleet._handover_target(
            None,
            None,
            kind=core.AGENT,
            role="coder",
            project=project,
            current=kimi.slot,
            automatic=True,
            ran_on=ran_on,
        )

    crossed, whose = target(claude_provider.KIMI)
    assert whose == "codex" and crossed.account is not None, crossed
    assert crossed.account.slot == codex.slot
    kept, whose = target(None)
    assert whose == core.AGENT and kept.account is not None, kept
    assert kept.account.slot == anthropic.slot


def _kimi_reports_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kimi's own endpoint answers no figures (a 404); Anthropic's read as already scripted."""
    usage = service.http_get
    monkeypatch.setattr(
        service,
        "http_get",
        lambda url, headers, timeout: (
            (404, b"", {}) if "kimi" in url else usage(url, headers, timeout)
        ),
    )


def _nothing_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    """No account read under the line: ``choose_for_handover`` goes on to the ladder."""
    real = service.headroom_decision
    monkeypatch.setattr(
        service,
        "headroom_decision",
        lambda *a, **k: dataclasses.replace(real(*a, **k), account=None),
    )


def test_the_ladder_with_the_number_retaken_goes_to_the_other_kimi_slot(
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tester's KO-2 on #784: SF1's rule on the ladder's branch of ``choose_for_handover``.
    Kimi slot 2's number retaken by an Anthropic account and nothing measured, the session's
    record (``ran_on``) says where it runs, read before the slot (``account_provider.runs_on``):
    the ladder takes Kimi slot 4. Read by the slot, it refused "switch it to another Kimi Code
    account" with slot 4 free, the very chooser-versus-switch disagreement SF1 was about."""
    kimi, _anthropic = _kimi_and_anthropic(monkeypatch)
    other = _kimi(_slot("kimi-two@example.com", "tok-kimi-two"))
    assert claude_kimi.set_auto(other, True)
    _kimi_reports_nothing(monkeypatch)
    _gone_and_retaken(kimi)
    _nothing_measured(monkeypatch)

    choice = service.choose_for_handover(
        None,
        role="coder",
        project=project,
        exclude=(kimi.slot,),
        agent=core.AGENT,
        ran_on=claude_provider.KIMI,
    )

    assert choice.account is not None and choice.account.slot == other.slot, choice


def test_the_ladder_never_takes_a_kimi_slot_this_rounds_reading_found_its_key_refused(
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tester's S2 on #827: the ladder's Kimi branch of ``choose_for_handover`` leaves out
    a Kimi slot whose key this round's reading found refused, before any process has put the
    refusal in the store (``auto_pickable`` reads it from there). 0.10.3 keys the readings by
    agent and number (``account_key``); read by the bare number, as on 0.10.2, the reading
    was never found and the ladder took the slot whose key Kimi had just refused."""
    kimi, _anthropic = _kimi_and_anthropic(monkeypatch)
    other = _kimi(_slot("kimi-two@example.com", "tok-kimi-two"))
    assert claude_kimi.set_auto(other, True)
    _kimi_reports_nothing(monkeypatch)
    real = service.headroom_decision
    readings: dict[Any, ClaudeUsage] = {}
    monkeypatch.setattr(
        service,
        "headroom_decision",
        lambda *a, **k: dataclasses.replace(
            real(*a, **k), account=None, readings={**real(*a, **k).readings, **readings}
        ),
    )

    def handed_over() -> int | None:
        choice = service.choose_for_handover(
            None,
            role="coder",
            project=project,
            exclude=(kimi.slot,),
            agent=core.AGENT,
            ran_on=claude_provider.KIMI,
        )
        return choice.account.slot if choice.account is not None else None

    assert handed_over() == other.slot  # the control: nothing refused, the ladder takes it

    readings[service.account_key(other)] = ClaudeUsage(
        available=False, cause=UsageCause.key_refused
    )
    assert service.auto_pickable([other]) == [other]  # the store has no refusal yet
    assert handed_over() is None


def test_a_switch_of_a_kimi_row_with_agent_codex_finds_the_codex_account(
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tester's KO-4 on #784: ``fleet switch <kimi agent> --agent codex``. The row's record
    (``ran_on``) is its own agent's session's, so ``_handover_target`` weighs Claude Code's
    accounts with it and Codex's without: given to Codex's chooser, "kimi" kept every Codex
    account out ("headroom: no enabled, signed-in account to pick from")."""
    from tests.test_hand_off_across_agents import _codex_slot

    kimi, _anthropic = _kimi_and_anthropic(monkeypatch)
    _kimi_reports_nothing(monkeypatch)
    codex = _codex_slot(10)

    choice, whose = fleet._handover_target(
        None,
        "codex",
        kind=core.AGENT,
        role="coder",
        project=project,
        current=kimi.slot,
        automatic=False,
        ran_on=claude_provider.KIMI,
    )

    assert whose == "codex" and choice.account is not None, choice
    assert choice.account.slot == codex.slot


@pytest.mark.parametrize("case", ["room", "other-marked", "ladder"])
def test_an_anthropic_only_machine_hands_over_as_before_with_the_record(
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    """The contract's "Anthropic-only behaviour unchanged" for the chooser SF1 changed (tester's
    S2 and KO-15 on #784). Every Claude Code row now passes its record, ``"anthropic"`` for an
    Anthropic one, where it passed none: on a machine with no Kimi slot, the hook's question
    and the switch's pick answer the same with it as without it. With account 3 under a limit
    mark, ``_runs_elsewhere`` read as Kimi's would filter the mark and say nowhere to go."""
    _two_slots_with_usage(monkeypatch, work=10, personal=10)
    assert not any(claude_provider.is_kimi(a) for a in core.managed_accounts())
    if case == "other-marked":
        service.remember_limit(3, "five_hour", datetime.now(tz=UTC) + timedelta(hours=3))
    if case == "ladder":
        _nothing_measured(monkeypatch)

    def asked(ran_on: str | None) -> tuple[Any, ...]:
        where = service.somewhere_to_hand_over(2, agent=core.AGENT, ran_on=ran_on)
        choice = service.choose_for_handover(
            None, role="coder", project=project, exclude=(2,), agent=core.AGENT, ran_on=ran_on
        )
        slot = choice.account.slot if choice.account is not None else None
        return where, slot, choice.source, tuple(choice.notes)

    before, recorded = asked(None), asked(account_provider.OWN_KEY)

    assert recorded == before
    assert (
        before[:3]
        == {
            "room": (True, 3, "headroom"),
            "other-marked": (True, None, None),
            "ladder": (True, 3, "preferred"),
        }[case]
    )


def _gone_and_retaken(kimi: ClaudeAccount) -> None:
    """``kimi`` removed with its agent still on it, and its number taken by an Anthropic
    account: only the spawn's record still says the session is Kimi's (review R1, S4)."""
    service.remove(kimi, force=True)
    assert not claude_provider.is_kimi(core.create_account())


@pytest.mark.parametrize("slot_gone", [False, True], ids=["slot-kept", "slot-removed"])
def test_a_restart_onto_another_providers_account_starts_fresh_and_says_why(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    slot_gone: bool,
) -> None:
    """The Spawn dialog's take-over names an account: onto another provider's it does not
    resume, as a Codex thread onto another home does not; its Kimi slot removed since, too."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    agent, transcript = _running(project, kimi.slot, tmp_path)
    if slot_gone:
        _gone_and_retaken(kimi)

    receipt = fleet.restart(project, agent.label, account=str(anthropic.slot))

    assert not receipt.resumed
    command = _command(tmux)
    assert "--resume" not in command and str(transcript) not in command
    assert _flag(command, "--account") == str(anthropic.slot)
    assert (
        "the session ran on Kimi Code and the account it moves to is Anthropic's: a session does "
        "not move between model providers — the replacement starts fresh with a hand-off prompt"
    ) in receipt.notes


def test_a_restart_on_its_own_kimi_slot_resumes_the_same_session(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    kimi, _anthropic = _kimi_and_anthropic(monkeypatch)
    agent, transcript = _running(project, kimi.slot, tmp_path)

    receipt = fleet.restart(project, agent.label)

    assert receipt.resumed
    command = _command(tmux)
    assert _flag(command, "--account") == str(kimi.slot)
    assert _flag(command, "--resume") == str(transcript)
    assert receipt.started.session_id == agent.session_id


@pytest.mark.parametrize("slot_gone", [False, True], ids=["slot-kept", "slot-removed"])
def test_a_fork_onto_another_providers_account_starts_fresh(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    slot_gone: bool,
) -> None:
    kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    agent, transcript = _running(project, kimi.slot, tmp_path)
    if slot_gone:
        _gone_and_retaken(kimi)

    receipt = fleet.hand_off(project, agent.label, account=str(anthropic.slot))

    command = _command(tmux)
    assert "--fork-session" not in command and str(transcript) not in command
    assert any("does not move between model providers — the new agent" in n for n in receipt.notes)


def test_a_fork_reads_usage_once_and_judges_the_account_it_spawns_on(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """#824's review, MINOR 6: a Claude Code fork asked of the ladder (the Spawn dialog's
    *(this shell's)*) ran the resolver for its crossing check and threw the pick away, and the
    spawn ran it again: a second usage read for every such fork, and a check of a pick that
    need not be the one the spawn made. One pick serves both, as a Codex fork's does."""
    _kimi, anthropic = _kimi_and_anthropic(monkeypatch)
    agent, transcript = _running(project, anthropic.slot, tmp_path)
    reads: list[int | None] = []
    real_decision = service.headroom_decision

    def counted(*args: Any, **kwargs: Any) -> Any:
        decision = real_decision(*args, **kwargs)
        reads.append(decision.account.slot if decision.account is not None else None)
        return decision

    judged: list[int | None] = []
    real_crosses = account_provider.crosses

    def judging(agent: str, leaving: int | None, target: ClaudeAccount | None, **kw: Any) -> bool:
        judged.append(target.slot if target is not None else None)
        return real_crosses(agent, leaving, target, **kw)

    monkeypatch.setattr(service, "headroom_decision", counted)
    monkeypatch.setattr(account_provider, "crosses", judging)

    receipt = fleet.hand_off(project, agent.label, account=fleet.THIS_SHELL_ACCOUNT)

    command = _command(tmux)
    spawned = _flag(command, "--account")
    assert reads == [anthropic.slot], "the ladder's usage is read once, and picks slot 3"
    assert judged and {str(slot) for slot in judged} == {spawned}, (judged, spawned)
    assert _flag(command, "--resume") == str(transcript) and "--fork-session" in command
    assert receipt.resumed


def test_a_fork_asked_of_the_ladder_weighs_the_family_its_source_runs(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """#824's re-review, B: the one pick of a fork asked of the ladder (the Spawn dialog's
    *(this shell's)*) was asked with no model family, and the spawn ran on it by name: the
    per-family weeks the spawn's own pick weighed (#277) went unread, so a fork of an Opus
    agent landed on the account first in order, whose Opus week is spent, and the ladder's
    notes never reached the receipt. Asked with the family the spawn runs, it lands on the
    account with Opus to spare and says why the first was passed over."""
    from tests.test_usage_aware_accounts import _payload, _Usage

    ahead = datetime.now(tz=UTC) + timedelta(days=3)  # the real clock runs here
    spent_slot = _slot("spent@example.com", "tok-spent", expires_in=timedelta(days=3650))
    room_slot = _slot("room@example.com", "tok-room", expires_in=timedelta(days=3650))
    spent = _payload(10, week=20, resets_at=ahead)
    spent["seven_day_opus"] = {"utilization": 100.0, "resets_at": ahead.isoformat()}
    room = _payload(40, week=30, resets_at=ahead)
    room["seven_day_opus"] = {"utilization": 10.0, "resets_at": ahead.isoformat()}
    monkeypatch.setattr(service, "http_get", _Usage({"tok-spent": spent, "tok-room": room}))
    opus = ["--model", "opus"]
    source = fleet.spawn(
        project, "coder", worktree=False, account=str(room_slot.slot), agent_args=opus
    ).agent
    transcript = tmp_path / f"{source.session_id}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(source, transcript)
    first, _ = service.headroom_choice(service.list_accounts(), switch_at=85)
    assert first is not None and first.slot == spent_slot.slot, "the premise: first in order"

    receipt = fleet.hand_off(project, source.label, account=fleet.THIS_SHELL_ACCOUNT)

    command = _command(tmux)
    assert _flag(command, "--account") == str(room_slot.slot)
    assert _flag(command, "--model") == "opus"  # the family the pick weighed is the one it runs
    skipped = f"headroom: account {spent_slot.slot} skipped — opus limit until"
    said = [note for note in receipt.notes if skipped in note]
    assert len(said) == 1 and said[0].startswith("accounts: "), receipt.notes
    assert receipt.resumed and "--fork-session" in command


def test_a_kimi_spelled_model_beside_an_operators_own_base_url_keeps_every_variable() -> None:
    """#824's review, MINOR 5: every Anthropic-account launch (``scrub(env, None)``) took a model
    variable that reads as a Kimi id for a Kimi session's routing, and dropped an operator's own
    gateway with it: its base URL, its logins and its cloud provider. Only a Kimi base URL is a
    Kimi session's routing; beside it, the whole block goes as before."""
    shell = {
        "ANTHROPIC_MODEL": "kimi-k2",  # the operator's gateway's alias
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "k2-turbo",
        claude_provider.BASE_URL_VAR: "https://llm-gateway.corp.example/anthropic",
        "ANTHROPIC_API_KEY": SHELL_ANTHROPIC_KEY,
        "ANTHROPIC_AUTH_TOKEN": "gateway-token",
        "ANTHROPIC_CUSTOM_HEADERS": WORKSPACE_HEADER,
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "CLAUDE_CODE_USE_VERTEX": "1",
    }
    assert claude_kimi.is_kimi_model(shell["ANTHROPIC_MODEL"]), "the premise: it reads as Kimi's"
    env = dict(shell)
    assert account_provider.inherited_routing(env) == ()
    rewritten = account_provider.on_provider(["claude"], env, None, agent=core.AGENT)
    assert env == shell, "every variable kept"
    assert rewritten.notes == () and rewritten.argv == ["claude"]
    assert account_provider.anthropic_api_refusal(shell) is None

    kimi_pane = {**shell, claude_provider.BASE_URL_VAR: claude_provider.REGIONS["global"]}
    env = dict(kimi_pane)
    dropped = account_provider.scrub(env, None)
    assert set(dropped) == set(kimi_pane) and env == {}, "a Kimi base URL: the block goes"


# --- the seams outside the pane -----------------------------------------------------------


def test_persona_imports_manager_engine_on_a_kimi_slot_runs_its_model_with_no_shell_login(
    machine: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The headless call runs through Kimi with the slot's settings: its home is the slot,
    its model the slot's own (never the ladder's Anthropic alias), and no login of the shell
    goes with it."""
    kimi = _kimi(_claude("kimi@example.com"))
    service.reorder([str(kimi.slot)])
    # Opted in: a Kimi slot never enabled is picked by nothing automatic, rank 1 included
    # (manager decision, board seq 31237); the import's engine takes no --account.
    service.set_disabled(str(kimi.slot), False)
    _usage(monkeypatch, {kimi.slot: 10.0})
    monkeypatch.setenv("ANTHROPIC_API_KEY", SHELL_ANTHROPIC_KEY)
    started: dict[str, Any] = {}
    draft = {"name": "skeptic", "description": "Doubts.", "body": "Ask why."}

    class Done:
        returncode = 0

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            started.update(argv=argv, env=kwargs["env"])

        def communicate(self, input: str | None = None, timeout: float | None = None) -> Any:
            return json.dumps({"structured_output": draft}), ""

    monkeypatch.setattr(subprocess, "Popen", Done)

    result = _REAL_MANAGER("a persona", condense=False)

    assert result.name == "skeptic"
    argv, env = started["argv"], started["env"]
    assert argv[argv.index("--model") + 1] == claude_provider.DEFAULT_MODEL
    assert env["CLAUDE_CONFIG_DIR"] == str(kimi.config_dir)
    assert "ANTHROPIC_API_KEY" not in env


def test_persona_imports_manager_engine_says_which_provider_failed(
    machine: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A headless call that fails on Kimi says plainly where it ran, so the ladder's next
    engine (the Anthropic API, on Anthropic credentials) is read as the fallback it is."""
    kimi = _kimi(_claude("kimi@example.com"))
    service.reorder([str(kimi.slot)])
    # Opted in: a Kimi slot never enabled is picked by nothing automatic, rank 1 included
    # (manager decision, board seq 31237); the import's engine takes no --account.
    service.set_disabled(str(kimi.slot), False)
    _usage(monkeypatch, {kimi.slot: 10.0})

    class Failed:
        returncode = 1

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            pass

        def communicate(self, input: str | None = None, timeout: float | None = None) -> Any:
            return "", "API Error: 400 invalid request"

    monkeypatch.setattr(subprocess, "Popen", Failed)

    with pytest.raises(persona_import.EngineUnavailable) as failed:
        _REAL_MANAGER("a persona", condense=False)

    assert f"on account {kimi.slot} runs on Kimi Code (api.kimi.ai)" in str(failed.value)


def test_persona_imports_api_engine_in_a_kimi_panes_environment_refuses_and_sends_kimi_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tester's repro (board #31271): in a Kimi pane's environment the SDK client follows
    the inherited base URL, so an Anthropic key in that shell would go to Kimi. Kimi's regions
    point at a loopback stub here; the api engine, named or reached by ``auto`` once the
    manager engine is out, refuses before any client is built, naming the routing and never
    a value, and the stub hears nothing."""
    heard: list[tuple[str, str | None, str | None]] = []

    class KimiStub(BaseHTTPRequestHandler):
        def answer(self) -> None:
            self.rfile.read(int(self.headers.get("content-length") or 0))
            heard.append(
                (self.path, self.headers.get("x-api-key"), self.headers.get("authorization"))
            )
            body = b'{"type":"error","error":{"type":"authentication_error","message":"stub"}}'
            self.send_response(401)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = answer

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), KimiStub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}/coding/"
    monkeypatch.setattr(
        claude_provider,
        "REGIONS",
        MappingProxyType({name: base_url for name in claude_provider.REGIONS}),
    )
    for proxy in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(proxy, raising=False)  # the stub is reached directly, if at all
    monkeypatch.setenv(claude_provider.BASE_URL_VAR, base_url)
    for name in KIMI_PANE_MODEL_VARS:
        monkeypatch.setenv(name, claude_provider.DEFAULT_MODEL)
    monkeypatch.setenv("ANTHROPIC_API_KEY", SHELL_ANTHROPIC_KEY)
    assert account_provider.inherited_routing(os.environ)  # the premise: a Kimi pane's routing
    monkeypatch.setattr(persona_import, "draft_with_api", _REAL_API)

    def no_manager() -> Any:
        raise persona_import.EngineUnavailable("manager engine: none is running")

    monkeypatch.setattr(persona_import, "manager", no_manager)
    refusals: list[persona_import.ImportRefused] = []
    try:
        for engine in ("api", "auto"):
            with pytest.raises(persona_import.ImportRefused) as refused:
                persona_import.draft(
                    "Be kind in reviews.",
                    engine=engine,
                    condense=False,
                    model=PersonaImportSettings().api_model,
                )
            refusals.append(refused.value)
    finally:
        server.shutdown()
        server.server_close()

    assert heard == []
    named = (
        "api engine: this environment carries a Kimi Code session's routing "
        f"({claude_provider.BASE_URL_VAR}, ANTHROPIC_MODEL, ANTHROPIC_DEFAULT_OPUS_MODEL, "
        "CLAUDE_CODE_SUBAGENT_MODEL, ANTHROPIC_API_KEY) — not calling the Anthropic API from it, "
        "which would send its Anthropic credentials to Kimi Code"
    )
    api_only, auto = refusals
    assert api_only.reasons == [named]
    assert auto.reasons == ["manager engine: none is running", named]
    for refusal in refusals:
        assert SHELL_ANTHROPIC_KEY not in refusal.message and base_url not in refusal.message


@pytest.mark.needs_captain
def test_the_captain_on_a_kimi_slot_launches_confined_in_accept_edits_with_no_anthropic_id(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    launched: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The captain spawned onto a Kimi slot its role is bound to, and its window's own
    ``aisquare launch`` run as the fleet wrote it, in the window's environment: on the slot's
    home, in acceptEdits (auto's check is Anthropic's server), confined to its one server as
    on any account, with no Anthropic model id and no shell login (review R1, S9)."""
    from aisquare.services import settings as settings_service
    from aisquare.services.captain import brain

    kimi = _kimi(_claude("kimi@example.com"))
    settings_service.bind_role("captain", account=str(kimi.slot))
    brain.start()
    window = tmux.spawned[-1]
    command, window_env = window["command"], window["env"]
    assert isinstance(command, list) and isinstance(window_env, dict)
    for name, value in window_env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ANTHROPIC_API_KEY", SHELL_ANTHROPIC_KEY)

    result = CliRunner().invoke(app, command[command.index("launch") :])

    assert result.exit_code == 0, _said(result)
    _binary, argv, env = launched.call_args.args
    modes = [argv[at + 1] for at, word in enumerate(argv) if word == "--permission-mode"]
    assert modes == ["acceptEdits"]
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--allowedTools") + 1] == "mcp__captain__*"
    assert "--strict-mcp-config" in argv
    # A guard, not a proof (tester on #97, N2): nothing puts a model on this line today, no
    # `--model` and no model variable, so it holds by construction until rlx maps a role's
    # model onto a Kimi launch (A2, #93); then a `claude-` id there fails it. A shell's own
    # ANTHROPIC_MODEL does pass through, and does no harm: the slot's settings.json pin wins,
    # measured on Claude Code 2.1.335 with the Kimi stub (a shell's `claude-opus-5-5`, every
    # turn sent as k3.1-pro), so this test gives the window none.
    named = [argv[at + 1] for at, word in enumerate(argv) if word == "--model"]
    named += [word.split("=", 1)[1] for word in argv if word.startswith("--model=")]
    named += [env[var] for var in claude_provider.MODEL_VARS if var in env]
    assert not [model for model in named if model.startswith("claude-")], named
    assert env[core.CONFIG_DIR_VAR] == str(kimi.config_dir)
    assert "ANTHROPIC_API_KEY" not in env
    assert "launching in acceptEdits mode instead" in _said(result)


@pytest.mark.parametrize("pane", ["kimi", "plain"])
def test_a_spawn_nothing_chose_an_account_for_records_the_provider_of_its_spawners_home(
    pane: str,
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no account chosen (no flag, no binding, the one slot disabled) a spawn leaves the
    window's home as it found it, and asks every question of this process's home: spawned
    from a Kimi pane, that is the Kimi slot the agent runs on, and its row records ``kimi``
    (``account_provider.of_home``), so a later move is judged as Kimi's; from a plain shell,
    ``anthropic`` (tester on #97, N1)."""
    kimi = _kimi(_claude("kimi@example.com"))
    service.set_disabled(str(kimi.slot), True)
    if pane == "kimi":
        monkeypatch.setenv(core.CONFIG_DIR_VAR, str(kimi.config_dir))
    else:
        monkeypatch.delenv(core.CONFIG_DIR_VAR, raising=False)

    row = fleet.spawn(project, "coder", worktree=False).agent

    assert row.launch_spec is not None and row.launch_spec.account_slot is None
    expected = claude_provider.KIMI if pane == "kimi" else account_provider.OWN_KEY
    assert row.launch_spec.provider == expected


def test_the_hand_off_brief_reads_a_kimi_sessions_transcript(
    machine: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The brief is read from the transcript, with no model call: a Kimi turn (its model
    ``k3.1-pro``, a thinking block before its text) renders like any Claude Code turn."""
    from aisquare.core import launch_seal

    transcript = tmp_path / "kimi.jsonl"
    records = [
        {
            "type": "user",
            "message": {"role": "user", "content": "add the retry"},
            "timestamp": "2026-12-02T20:00:00Z",
        },
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "model": "k3.1-pro",
                "content": [
                    {"type": "thinking", "thinking": "plan the retry", "signature": "kimi-sig"},
                    {"type": "text", "text": "Added the retry with backoff."},
                ],
            },
            "timestamp": "2026-12-02T20:00:05Z",
        },
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    now = datetime.now(tz=UTC)
    source = FleetAgent(
        id="flt_kimi",
        project_id="prj_kimi",
        label="coder-1",
        role="coder",
        pane_id="%1",
        cwd=tmp_path,
        created_at=now,
    )
    record = launch_seal.LaunchRecord(
        id=source.id,
        project_id=source.project_id,
        project_root=str(tmp_path),
        role="coder",
        agent=core.AGENT,
        binary="claude",
        cwd=str(tmp_path),
        spec=LaunchSpec(binary="claude"),
        session=launch_seal.SessionFacts(
            id="ses-kimi", agent=core.AGENT, transcript=str(transcript), started_at=now
        ),
    )

    brief = handoff.build(label="coder-1", source=source, record=record, target_agent=core.AGENT)

    lines = "\n".join(brief.conversation)
    assert "add the retry" in lines and "Added the retry with backoff." in lines
    assert "kimi-sig" not in brief.text()


# --- the module's own answers ------------------------------------------------------------


def test_the_provider_answers_from_the_marker_and_nothing_else(
    machine: Path,  # noqa: F811
) -> None:
    kimi = _kimi(core.create_account(), region="china")
    anthropic = core.create_account()

    routed = account_provider.of_account(kimi)
    assert routed is not None and (routed.label, routed.host) == ("Kimi Code", "api.kimi.com")
    assert account_provider.of_account(anthropic) is None
    assert account_provider.of_slot(core.AGENT, kimi.slot) == routed
    assert account_provider.of_slot(core.AGENT, None) is None  # the plain home
    assert account_provider.in_env({"CLAUDE_CONFIG_DIR": str(kimi.config_dir)}) == routed
    assert account_provider.in_env({"CLAUDE_CONFIG_DIR": str(anthropic.config_dir)}) is None
    assert account_provider.in_env({}) is None
    with store_session():
        pass
    assert account_provider.crosses(core.AGENT, kimi.slot, anthropic)
    assert account_provider.crosses(core.AGENT, anthropic.slot, kimi)
    assert not account_provider.crosses(core.AGENT, kimi.slot, kimi)
    assert not account_provider.crosses(core.AGENT, None, anthropic)
