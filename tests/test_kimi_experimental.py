"""Native Kimi Code ships behind ``experimental.kimi``, off by default."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from aisquare.cli import hook as hook_cli
from aisquare.cli.app import app
from aisquare.cli.ui import attach
from aisquare.cli.ui.views import settings_hub
from aisquare.cli.ui.views.accounts import account_kinds
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts, experimental, kimi_accounts, paths, program
from aisquare.core.agent_adapters import (
    adapters,
    every_agent,
    get_adapter,
    kimi_routing,
    mark_of,
    model_owner,
    offered,
    recorded_adapter,
    registered,
    requested_adapter,
    switch_environment,
)
from aisquare.core.config import RoleLaunchProfile, load_config
from aisquare.models import ClaudeAccount, ProjectInfo
from aisquare.services import agent_launch, delivery, diagnostics, lifecycle
from aisquare.services import fleet as fleet_service
from tests import fakebin, rendered
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)

ENV = "AISQUARE_EXPERIMENTAL_KIMI"
HINT = "rlx config set experimental.kimi true"


@pytest.fixture
def off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV, raising=False)


def test_native_kimi_is_off_by_default(off: None) -> None:
    assert load_config().experimental.kimi is False
    assert experimental.kimi_enabled() is False
    assert experimental.kimi_forced() is None
    assert "kimi" not in {adapter.id for adapter in adapters()}
    assert "kimi" not in claude_accounts.account_agents()
    with pytest.raises(ValueError, match=r"experimental\.kimi"):
        requested_adapter("kimi")


def test_config_turns_native_kimi_on_and_off(off: None, runner: CliRunner) -> None:
    turned = runner.invoke(app, ["config", "set", "experimental.kimi", "true"])
    assert turned.exit_code == 0, turned.output
    assert experimental.kimi_enabled() is True
    assert requested_adapter("kimi").id == "kimi"

    turned = runner.invoke(app, ["config", "set", "experimental.kimi", "false"])
    assert turned.exit_code == 0, turned.output
    assert experimental.kimi_enabled() is False


@pytest.mark.parametrize(
    ("configured", "variable", "on"),
    [(False, "1", True), (True, "0", False), (True, "typo", False), (True, "", True)],
)
def test_the_environment_wins_over_the_config(
    off: None,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    configured: bool,
    variable: str,
    on: bool,
) -> None:
    written = runner.invoke(app, ["config", "set", "experimental.kimi", str(configured)])
    assert written.exit_code == 0, written.output
    monkeypatch.setenv(ENV, variable)
    assert experimental.kimi_enabled() is on
    assert experimental.kimi_forced() is (on if variable else None)


def test_an_unreadable_config_does_not_opt_in(off: None, isolated_home: Path) -> None:
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text("[experimental\nkimi = true\n")
    assert experimental.kimi_enabled() is False


def test_explicit_agent_requests_refuse_off_with_the_hint(off: None, runner: CliRunner) -> None:
    with pytest.raises(ValueError) as refused:
        agent_launch.resolve(agent="kimi")
    assert HINT in str(refused.value)
    assert experimental.kimi_off() in str(refused.value)

    launched = runner.invoke(app, ["launch", "coder", "--agent", "kimi"])
    assert launched.exit_code != 0
    assert "experimental.kimi" in "".join(launched.output.split())

    added = runner.invoke(app, ["accounts", "add", "--agent", "kimi"])
    assert added.exit_code != 0
    assert "experimental.kimi" in "".join(added.output.split())


@pytest.mark.parametrize(
    "words",
    [
        ["--region", "global", "--model", "x"],
        ["--model", "x", "--region", "global"],
        ["--agent", "codex", "--region", "china", "--new"],
        ["--agent", "no-such-agent", "--region", "global"],  # the flags first, as 0.10.5
        ["--agent", "kimi", "--key-file", "k", "--region", "global"],
    ],
)
def test_off_flags_that_go_with_a_key_are_named_as_0_10_5_names_them(
    off: None, runner: CliRunner, words: list[str]
) -> None:
    """n2 of the review of #993: off, ``accounts add`` names stray key flags in 0.10.5's order
    (``--region`` before ``--model``), before it reads ``--agent``, with no word of the agent
    that takes ``--region`` of its own. On, Kimi Code's slots take it, and the line says so."""
    flags = [word for word in ("--key-file", "--region", "--model", "--new") if word in words]
    added = runner.invoke(app, ["accounts", "add", *words])
    assert added.exit_code != 0
    said = " ".join(added.output.split())
    assert f"{', '.join(flags)} go with --kimi only, or with --ergo" in said, said
    assert "--agent kimi" not in said and "experimental" not in said


def test_on_region_goes_with_kimi_code_s_slots_and_the_line_says_so(
    monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    monkeypatch.setenv(ENV, "1")
    added = runner.invoke(app, ["accounts", "add", "--region", "global", "--model", "x"])
    said = " ".join(added.output.split())
    assert added.exit_code != 0
    assert (
        "--region, --model go with --kimi only, or with --ergo (--region also with --agent kimi)"
        in said
    ), said


def test_explicit_agent_requests_work_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "1")
    assert agent_launch.resolve(agent="kimi").adapter.id == "kimi"


def test_claude_code_on_a_kimi_key_is_not_gated(off: None) -> None:
    kinds = account_kinds(None)
    assert "claude-code" in {kind.kind for kind in kinds}
    assert "kimi-key" in {kind.kind for kind in kinds}
    assert "kimi" not in {kind.kind for kind in kinds}


def test_doctor_says_whether_native_kimi_is_on(off: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """On, the row says so; off, it is 0.10.5's row word for word, naming no Kimi Code (KM1):
    a person who never turned it on reads what they read before this merge."""
    row = diagnostics._experimental_check()
    assert "kimi" not in row.detail.lower()
    assert HINT not in row.detail
    assert row.detail.startswith("captain ") and ", remote " in row.detail

    monkeypatch.setenv(ENV, "1")
    row = diagnostics._experimental_check()
    assert "kimi on" in row.detail
    assert HINT not in row.detail


def test_the_accounts_help_lists_workspace_only_while_it_is_on(
    off: None, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``accounts workspace`` is for Kimi Code CLI logins: off, the group's help is 0.10.5's
    and does not list it (KM1); named, it still runs, for a slot made while it was on. Read by
    the commands its panel lists, its escapes stripped: on GitHub Actions typer draws a
    terminal's colours, so a command's name had no plain space beside it (the review of #993,
    6a; ``GITHUB_ACTIONS=true`` reproduces it)."""

    def commands(output: str) -> list[str]:
        # `│ add         Add an account: …`: a command's name, one space in from the border;
        # its description's next lines start further in.
        return re.findall(r"^│ ([a-z][a-z-]*) ", rendered.ANSI.sub("", output), re.MULTILINE)

    listed = runner.invoke(app, ["accounts", "--help"], terminal_width=120)
    assert listed.exit_code == 0 and "workspace" not in commands(listed.output)
    assert {"list", "add", "remove"} <= set(commands(listed.output))
    assert "list, add, remove" in rendered.plain(listed.output)
    named = runner.invoke(app, ["accounts", "workspace", "--help"], terminal_width=120)
    assert named.exit_code == 0 and "Kimi Code CLI login" in rendered.plain(named.output)
    monkeypatch.setenv(ENV, "1")
    on = runner.invoke(app, ["accounts", "--help"], terminal_width=120)
    assert on.exit_code == 0 and "workspace" in commands(on.output)
    assert set(commands(on.output)) - set(commands(listed.output)) == {"workspace"}


def test_the_hidden_hook_help_lists_kimi_asks_only_while_it_is_on_in_plain_words(
    off: None, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NIT-4 of the test of #993: ``rlx hook --help`` (hidden) listed ``kimi-asks`` with the
    switch off, in its docstring's markup (````PreToolUse````). Off, it is not listed, and
    still runs when named: a Kimi Code session started while it was on still calls it. Its
    help is plain words, on or off."""

    def commands(output: str) -> list[str]:
        return re.findall(r"^│ ([a-z][a-z-]*) ", rendered.ANSI.sub("", output), re.MULTILINE)

    listed = runner.invoke(app, ["hook", "--help"], terminal_width=120)
    assert listed.exit_code == 0 and "kimi-asks" not in commands(listed.output)
    assert {"session-start", "stop", "event"} <= set(commands(listed.output))
    named = runner.invoke(app, ["hook", "kimi-asks", "--help"], terminal_width=120)
    said = rendered.plain(named.output)
    assert named.exit_code == 0 and "``" not in said, said
    assert "Kimi Code's check before a Bash command: a force push" in said
    monkeypatch.setenv(ENV, "1")
    on = runner.invoke(app, ["hook", "--help"], terminal_width=120)
    assert set(commands(on.output)) - set(commands(listed.output)) == {"kimi-asks"}
    assert "``" not in rendered.plain(on.output).split("kimi-asks", 1)[1].split("│ event")[0]


# --- what the registry's every ask costs ------------------------------------------------------


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Each time the switch loads the config, a ``1``."""
    seen: list[int] = []
    real = load_config  # what `experimental` imported, under its own name there

    def counted(*args: Any, **kwargs: Any) -> Any:
        seen.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(experimental, "load_config", counted)
    return seen


def test_the_config_is_read_once_while_it_stands_and_again_when_a_save_replaces_it(
    off: None, runner: CliRunner, reads: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registry asks at every walk. Each ask found the home (eight stats) and read the
    config, or with no file built the defaults whole: now once, until the file moves."""
    at = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: at)  # no second passes here
    assert [experimental.kimi_enabled() for _ in range(200)] == [False] * 200
    assert len(reads) == 1, "no config file: asked once"

    assert runner.invoke(app, ["config", "set", "experimental.kimi", "true"]).exit_code == 0
    reads.clear()
    others = [adapter for adapter in registered() if adapter.id not in {"kimi", "opencode"}]
    assert [len(adapters()) for _ in range(200)] == [len(others) + 1] * 200, "opencode's is off"
    assert len(reads) == 1, "the save replaced the file: read again, once"

    assert runner.invoke(app, ["config", "set", "experimental.kimi", "false"]).exit_code == 0
    assert experimental.kimi_enabled() is False, "an off is read as soon as it is saved"


def test_an_edit_that_moves_no_stat_is_read_within_the_bound(
    off: None, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    isolated_home.mkdir(parents=True, exist_ok=True)
    config = isolated_home / "config.toml"
    config.write_text("[experimental]\nkimi = false\n", encoding="utf-8")
    before = config.stat()
    assert experimental.kimi_enabled() is False

    config.write_text("[experimental]\nkimi = true \n", encoding="utf-8")  # in place, same size
    os.utime(config, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = config.stat()
    assert (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns, before.st_size)
    assert experimental.kimi_enabled() is False, "no stat moved: what was read is kept"

    later = time.monotonic() + experimental.AGENT_READ_AGAIN_AFTER
    monkeypatch.setattr(time, "monotonic", lambda: later)
    assert experimental.kimi_enabled() is True, "and read again after the bound"


def test_an_ask_while_the_config_stands_finds_no_home_and_costs_one_stat(
    off: None, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding the home is eight stats, half a millisecond measured: kept with the answer."""
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text("[experimental]\nkimi = true\n", encoding="utf-8")
    at = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: at)
    assert experimental.kimi_enabled() is True

    found: list[int] = []
    stats: list[Any] = []
    real_path, real_stat = paths.config_path, os.stat

    def find_the_home() -> Path:
        found.append(1)
        return real_path()

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        stats.append(path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(paths, "config_path", find_the_home)
    monkeypatch.setattr(os, "stat", stat)
    assert [experimental.kimi_enabled() for _ in range(50)] == [True] * 50
    assert found == [] and len(stats) == 50


def test_another_home_is_never_answered_with_this_ones(
    off: None, isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text("[experimental]\nkimi = true\n", encoding="utf-8")
    assert experimental.kimi_enabled() is True
    monkeypatch.setenv("AISQUARE_HOME", str(tmp_path / "another-home"))
    assert experimental.kimi_enabled() is False


# --- off is an install without it; only a removal looks past the switch ----------------------


def test_off_it_is_not_offered_and_what_names_it_is_still_its_own(off: None) -> None:
    """The switch decides what a person is offered and may ask for, never what a thing that
    exists is: a record, a pane, a hook or a binding that names Kimi Code is Kimi Code's."""
    assert "kimi" not in {adapter.id for adapter in adapters()}
    assert not offered("kimi") and offered("claude-code") and offered(None)
    with pytest.raises(experimental.ExperimentalAgentOff, match=r"experimental\.kimi true"):
        requested_adapter("kimi")
    assert get_adapter("kimi").id == "kimi"
    found = recorded_adapter("kimi")
    assert found is not None and found.id == "kimi"
    assert mark_of("kimi") is not None
    assert "kimi" in {adapter.id for adapter in registered()}
    with every_agent():
        assert "kimi" in {adapter.id for adapter in adapters()}
    assert "kimi" not in {adapter.id for adapter in adapters()}, "off again after a removal"


# --- a Kimi Code session that is running, with the switch off ---------------------------------


class _Pane:
    """A tmux server that keeps what it is asked to paste."""

    def __init__(self) -> None:
        self.pasted: list[tuple[str, str]] = []

    def paste(self, pane_id: str, text: str) -> None:
        self.pasted.append((pane_id, text))


@pytest.mark.parametrize("line", ["/auto", "!touch x", "  /model", "\ufeff/auto"])
def test_off_rlx_still_types_no_command_line_into_a_kimi_code_pane(off: None, line: str) -> None:
    """The typing guard found Kimi Code's command prefixes through the record's
    adapter, which the switch had made ``None``: "no guard". So with it off, the state of every
    machine between installing this build and turning the switch on, ``fleet tell``, a nudge,
    Remote and the captain could type ``/auto`` (its mode picker, whose next Enter picks Never
    Ask) or a ``!`` shell line into a Kimi Code session still running. The pane's launch record
    says what runs there, whatever the switch says now."""
    pane = _Pane()
    refused = delivery.typed_command("kimi", line)
    assert refused is not None and "Kimi Code takes a line that opens with" in refused
    with pytest.raises(delivery.TypedCommand):
        delivery.paste(cast(Any, pane), "%1", line, agent="kimi")
    assert pane.pasted == []
    delivery.paste(cast(Any, pane), "%1", "carry on", agent="kimi")
    assert pane.pasted == [("%1", "carry on")]


def test_off_a_kimi_code_pane_is_still_read_as_kimi_codes(off: None) -> None:
    """The same lookup picks the reader of the pane's input box: read as Claude Code's, Kimi
    Code's approval panel and its *Upgrade Required* screen went unseen before a message."""
    assert delivery._box_reader("kimi") is not delivery._CLAUDE_BOX
    assert delivery._box_reader("claude-code") is delivery._CLAUDE_BOX


def test_off_a_hook_of_a_session_still_running_is_handled_as_kimi_codes(
    off: None, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its hooks fire at every event of a session that is running, and the board goes on
    following it: silenced with the switch, nobody watched a session rlx still typed into."""
    handled: list[tuple[str, object]] = []

    def run(hook: str, adapter: Any, payload: dict[str, Any], **_: Any) -> None:
        handled.append((adapter.id, payload.get("hook_event_name")))

    monkeypatch.setattr(hook_cli, "_run", run)
    fired = runner.invoke(app, ["hook", "event", "--agent", "kimi", "--event", "Stop"], input="{}")
    assert fired.exit_code == 0, fired.output
    assert handled == [("kimi", "Stop")]


@pytest.mark.parametrize("switch", ["0", "1"], ids=["off", "on"])
def test_a_kimi_agent_still_running_names_its_plain_slot_whatever_the_switch(
    switch: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NIT-3 of the test of #993: with the switch off, ``fleet ls`` (and ``fleet top``, the
    board's chip, the usage table: ``slot_name``) named a Kimi Code agent still running on its
    plain slot "account -3", where on it reads "plain kimi". A slot is what it is."""
    from aisquare.cli import fleet as fleet_cli

    monkeypatch.setenv(ENV, switch)
    assert claude_accounts.slot_name(kimi_accounts.PLAIN_SLOT) == "plain kimi"
    assert fleet_cli.slot_label(kimi_accounts.PLAIN_SLOT, None) == "plain kimi"
    assert fleet_cli.slot_label(kimi_accounts.PLAIN_SLOT, {-3: "my kimi"}) == "my kimi"
    named = [claude_accounts.slot_name(slot) for slot in (1, 0, 7)]
    assert named == ["plain claude", "plain codex", "account 7"]


def test_off_a_role_bound_to_kimi_code_is_a_row_that_says_so(
    off: None,
    project: ProjectInfo,  # noqa: F811
) -> None:
    """``team bind reviewer --agent kimi`` stores the agent and no binary. With the switch off
    the target picker's bind rows raised ``ExperimentalAgentOff`` in its paint: the row is
    painted, and says the agent is off."""
    bound = RoleLaunchProfile(agent="kimi")
    assert attach.bind_binary(bound) == "kimi"
    assert attach.bind_text("reviewer", bound, None).endswith(" · Kimi Code is off (experimental)")
    picker = attach.AttachTargetScreen(project, persona=None, intent="new", accounts=None)
    picker.targets = attach.Targets(
        binds={"reviewer": bound, "coder": RoleLaunchProfile(agent="codex")}
    )
    rows = dict(picker.rows("binds"))
    assert rows["bind:reviewer"].startswith("reviewer · kimi · ")
    assert "is off (experimental)" in rows["bind:reviewer"]
    assert "is off" not in rows["bind:coder"]


def test_on_a_role_bound_to_kimi_code_reads_as_any_other(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "1")
    assert "is off" not in attach.bind_text("reviewer", RoleLaunchProfile(agent="kimi"), None)


def test_a_bind_to_an_agent_this_build_does_not_know_is_painted_by_its_name() -> None:
    assert attach.bind_binary(RoleLaunchProfile(agent="aider")) == "aider"
    assert attach.bind_binary(RoleLaunchProfile(agent="aider", bin="ai")) == "ai"


def test_off_binding_a_role_or_connecting_it_is_refused_with_the_hint(
    off: None, runner: CliRunner
) -> None:
    """Asked for by name, as ``--agent kimi`` on a launch is: refused, with how to turn it on."""
    for words in (["team", "bind", "coder", "--agent", "kimi"], ["agents", "connect", "kimi"]):
        refused = runner.invoke(app, words)
        assert refused.exit_code != 0, words
        assert "rlx config set experimental.kimi true" in refused.output, refused.output
    assert load_config().team.profiles.get("coder") is None


def test_an_agent_no_adapter_has_is_refused_in_one_line_on_or_off(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asking the registry first turned ``accounts add --agent <typo>``
    into a ``ValueError`` traceback, where it was a one-line refusal."""
    for switch in ("1", "0"):
        monkeypatch.setenv(ENV, switch)
        refused = runner.invoke(app, ["accounts", "add", "--agent", "nonsense"])
        assert refused.exit_code != 0
        assert isinstance(refused.exception, SystemExit), repr(refused.exception)
        assert "no accounts for agent 'nonsense'" in refused.output, refused.output


# --- the switch is read when it is asked, never as a module is imported -------------------------


_IMPORTS_THAT_DRAW = r"""
import json
from aisquare.core import experimental


def asked():
    raise AssertionError("the switch was asked as a module was imported")


experimental.agent_enabled = experimental.kimi_enabled = asked
from aisquare.cli import accounts
from aisquare.cli.ui.views import app_settings, settings_hub

drawn = {
    "whose": accounts.whose_account_help(),
    "share": accounts._share_help(),
    "called_out": list(app_settings.CALLED_OUT),
}
print(json.dumps(drawn))
"""


def test_what_is_drawn_at_import_asks_no_switch() -> None:
    """Two command helps and two Settings texts were built as their modules were imported.
    Walked by the offered agents, each asked the switch, which reads the config: at every
    start of rlx, and at the suite's collection before a test's home is its own
    (``test_importing_every_cli_module_reads_no_config_file``). The helps
    and the binding variables are drawn from the agents the build has, and say the same on
    and off; the hub's Accounts line is asked for when the hub is drawn (the next test)."""
    done = subprocess.run(
        [sys.executable, "-I", "-B", "-c", _IMPORTS_THAT_DRAW],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    drawn = json.loads(done.stdout.strip().splitlines()[-1])
    assert drawn["whose"].startswith("Whose account: claude-code") and "kimi" not in drawn["whose"]
    assert "Claude Code: " in drawn["share"] and "Kimi Code" not in drawn["share"]
    assert "KIMI_CODE_HOME" in drawn["called_out"], "a binding that names it is Kimi Code's"


def test_the_settings_hubs_accounts_line_follows_the_switch_when_it_is_drawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It names every agent with accounts here, so it was built at import and asked the switch
    there. Asked for as the hub is drawn, it follows a switch turned while the TUI is up."""

    def accounts_line() -> str:
        (about,) = [about for stem, _label, about in settings_hub.links() if stem == "accounts"]
        return about

    monkeypatch.setenv(ENV, "0")
    assert "Kimi Code" not in accounts_line() and "Codex" in accounts_line()
    monkeypatch.setenv(ENV, "1")
    assert "Kimi Code" in accounts_line()


# --- a Kimi model's refusals, with the switch off ----------------------------------------------


def test_whose_a_kimi_model_is_does_not_turn_on_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two agents claim a Kimi model, so no one agent owns it and ``kimi_routing``'s rung places
    it. Asked of the offered agents alone, it read as Claude Code's own with the switch off,
    and the rung that names the Kimi slot to enable was skipped."""
    for switch in ("1", "0"):
        monkeypatch.setenv(ENV, switch)
        assert model_owner("k3.1-pro") is None
        assert model_owner("opus") == "claude-code"


def test_off_a_kimi_models_refusals_offer_no_kimi_code_cli(off: None) -> None:
    said = [
        kimi_routing.no_account("k3.1-pro"),
        kimi_routing.agent_refusal("Codex", "k3.1-pro"),
        kimi_routing.account_refusal(
            ClaudeAccount(slot=3, agent="codex", config_dir=Path("/nonexistent/codex")), "k3.1-pro"
        ),
    ]
    for words in said:
        assert "Kimi Code CLI" not in words and "--agent kimi" not in words, words
        assert "Kimi-backed" in words, words
    assert "rlx accounts add --kimi" in said[0]


def test_on_a_kimi_models_refusals_offer_both_ways(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "1")
    assert "Kimi Code CLI (experimental)" in kimi_routing.no_account("k3.1-pro")
    assert "rlx accounts add --agent kimi" in kimi_routing.no_account("k3.1-pro")
    assert "Kimi Code CLI (experimental)" in kimi_routing.agent_refusal("Codex", "k3.1-pro")


def test_off_a_kimi_model_is_never_routed_to_kimi_code_cli_by_its_slots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rung 3 places a bare ``--model k3.1-pro`` on Kimi Code CLI where one of its slots is
    enabled: not while it is off, and the refusal then names none of its slots to enable."""
    monkeypatch.setattr(kimi_routing, "auto_selectable", lambda account: True)
    native = ClaudeAccount(slot=8, agent="kimi", config_dir=Path("/nonexistent/kimi"))
    monkeypatch.setenv(ENV, "1")
    assert kimi_routing.agent_for("k3.1-pro", default=None, accounts=[native]) == "kimi"
    monkeypatch.setenv(ENV, "0")
    with pytest.raises(ValueError, match="no enabled account here runs one") as refused:
        kimi_routing.agent_for("k3.1-pro", default=None, accounts=[native])
    assert "slot 8" not in str(refused.value) and "Kimi Code CLI" not in str(refused.value)


def test_the_refusal_names_the_command_at_a_shell_and_the_configs_line_in_rlx(off: None) -> None:
    assert "rlx config set experimental.kimi true" in experimental.kimi_off()
    program.enter_app()
    try:
        said = experimental.kimi_off()
    finally:
        program.leave_app()
    assert "config set" not in said and ENV not in said  # R13: never a command in rlx
    assert said.endswith(experimental.KIMI_IN_CONFIG)


@pytest.fixture
def connected_while_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Kimi Code home rlx connected while the switch was on, and the switch off since."""
    home = tmp_path / "kimi-code-home"
    home.mkdir()
    monkeypatch.setenv(kimi_accounts.HOME_VAR, str(home))
    monkeypatch.setenv(ENV, "1")
    assert agent_core.install_hooks("kimi", home)
    monkeypatch.delenv(ENV)
    assert "hook" in (home / "config.toml").read_text(encoding="utf-8")
    return home


def test_uninstall_takes_out_the_hooks_connected_while_it_was_on(
    connected_while_on: Path, runner: CliRunner
) -> None:
    """Left behind, each would call a program the uninstall removed."""
    planned = runner.invoke(app, ["--json", "uninstall", "--dry-run"])
    assert planned.exit_code == 0, planned.output
    sites = [site for site in json.loads(planned.output)["hooks"] if site["agent"] == "kimi"]
    assert [Path(site["config_dir"]) for site in sites] == [connected_while_on]
    assert not offered("kimi"), "the switch is off again after the command"


def test_disconnect_takes_out_the_hooks_connected_while_it_was_on(
    connected_while_on: Path, runner: CliRunner
) -> None:
    gone = runner.invoke(
        app, ["agents", "disconnect", "kimi", "--config-dir", str(connected_while_on)]
    )
    assert gone.exit_code == 0, gone.output
    # Connect made the file, and with its hooks and its ask rule out it holds nothing: gone.
    assert not (connected_while_on / "config.toml").exists()
    refused = runner.invoke(
        app, ["agents", "connect", "kimi", "--config-dir", str(connected_while_on)]
    )
    assert refused.exit_code != 0, "connecting is an offer: refused while it is off"


def test_uninstall_names_kimi_codes_folders_while_it_is_on_or_where_one_is_here(
    off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off, uninstall still looks in Kimi Code's folders (the test above), but its question
    names them only where one is here: on a machine that never had Kimi Code it reads as
    0.10.5's (m2 of the review of #993, rc/0.10.5's own uninstall tests with the switch off)."""
    kimi = get_adapter("kimi")
    named = f"~/{kimi.home_name}*, ${kimi.home_env}"
    with every_agent():  # as uninstall asks it
        assert named not in lifecycle.hooks_looked_for()
        assert "~/.claude*, $CLAUDE_CONFIG_DIR, ~/.codex*, $CODEX_HOME" in (
            lifecycle.hooks_looked_for()
        )
        (agent_core.home() / kimi.home_name).mkdir(parents=True)
        assert named in lifecycle.hooks_looked_for(), "a folder of its own is here"
        (agent_core.home() / kimi.home_name).rmdir()
        assert named not in lifecycle.hooks_looked_for()
        monkeypatch.setenv(ENV, "1")
        assert named in lifecycle.hooks_looked_for(), "on, it is named wherever it is"


@pytest.mark.parametrize("value", ["1", "0", "true"])
def test_a_kimi_code_window_is_started_with_the_switch_as_its_starter_has_it(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """Set for one shell, the switch is not in the tmux server's environment, which a window's
    own ``launch`` reads: it refused the agent its spawn had just allowed. So a Kimi Code
    window carries the variable as it is, and no other agent's window gains one."""
    monkeypatch.setenv(ENV, value)
    with every_agent():
        by_id = {adapter.id: adapter for adapter in adapters()}
    assert switch_environment(by_id["kimi"]) == {ENV: value}
    assert switch_environment(by_id["claude-code"]) == {}
    assert switch_environment(by_id["codex"]) == {}
    monkeypatch.delenv(ENV)
    assert switch_environment(by_id["kimi"]) == {}, "unset here: the window reads the config"


def test_a_spawn_hands_the_switch_to_a_kimi_code_window_and_to_no_other(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, "1")  # for this shell alone: the config says nothing
    fleet_service.spawn(project, "coder", worktree=False)
    env = cast(dict[str, str], tmux.spawned[-1]["env"])
    assert ENV not in env, "Claude Code's window is as it was"

    fakebin.executable_fake(
        claude_on_path.parent, "kimi", posix="read line", windows="set /p line="
    )
    fleet_service.spawn(project, "coder", worktree=False, agent="kimi")
    assert cast(dict[str, str], tmux.spawned[-1]["env"])[ENV] == "1"
