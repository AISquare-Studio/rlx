"""An agent behind an experimental switch: what off takes away, and what it never does.

opencode is the one that ships so (``experimental.OPENCODE``), off by default. What only an agent
with hooks of its own can show (a hook of a session still running, an uninstall, a pane's command
lines) is asked of Kimi Code's adapter put behind a made-up switch (:func:`behind`): Kimi Code
itself has none since 0.10.8 (``tests/test_kimi_code_is_always_there.py``)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from aisquare.cli import hook as hook_cli
from aisquare.cli.app import app
from aisquare.cli.ui import attach
from aisquare.cli.ui.views import settings_hub
from aisquare.cli.ui.views.app_settings import launch_line
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts, experimental, kimi_accounts, paths, program
from aisquare.core.agent_adapters import (
    adapters,
    every_agent,
    get_adapter,
    mark_of,
    offered,
    recorded_adapter,
    registered,
    requested_adapter,
    switch_environment,
)
from aisquare.core.config import FleetRoleSettings, RoleLaunchProfile, load_config
from aisquare.models import ProjectInfo
from aisquare.services import agent_launch, delivery, diagnostics, lifecycle
from aisquare.services import fleet as fleet_service
from tests import fakebin
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)

OPENCODE = experimental.OPENCODE
ENV = OPENCODE.env
HINT = "rlx config set experimental.opencode true"
ON = "[experimental]\nopencode = true\n"

MADE_UP = experimental.AgentSwitch("AISQUARE_EXPERIMENTAL_MADE_UP", "the made-up agent")


def enabled() -> bool:
    return experimental.agent_enabled(OPENCODE)


@pytest.fixture
def off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV, raising=False)


@pytest.fixture
def behind(monkeypatch: pytest.MonkeyPatch) -> experimental.AgentSwitch:
    """Kimi Code's adapter behind :data:`MADE_UP`, off: an agent with hooks of its own."""
    kimi = type(get_adapter("kimi"))
    switched = replace(kimi.capabilities, experimental=MADE_UP)
    monkeypatch.setattr(kimi, "capabilities", switched)
    monkeypatch.delenv(MADE_UP.env, raising=False)
    return MADE_UP


def test_it_is_off_by_default(off: None) -> None:
    assert load_config().experimental.opencode is False
    assert enabled() is False
    assert experimental.agent_forced(OPENCODE) is None
    assert "opencode" not in {adapter.id for adapter in adapters()}
    assert "opencode" not in claude_accounts.account_agents()
    with pytest.raises(ValueError, match=r"experimental\.opencode"):
        requested_adapter("opencode")


def test_the_config_turns_it_on_and_off(off: None, runner: CliRunner) -> None:
    turned = runner.invoke(app, ["config", "set", "experimental.opencode", "true"])
    assert turned.exit_code == 0, turned.output
    assert enabled() is True
    assert requested_adapter("opencode").id == "opencode"

    turned = runner.invoke(app, ["config", "set", "experimental.opencode", "false"])
    assert turned.exit_code == 0, turned.output
    assert enabled() is False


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
    written = runner.invoke(app, ["config", "set", "experimental.opencode", str(configured)])
    assert written.exit_code == 0, written.output
    monkeypatch.setenv(ENV, variable)
    assert enabled() is on
    assert experimental.agent_forced(OPENCODE) is (on if variable else None)


def test_an_unreadable_config_does_not_opt_in(off: None, isolated_home: Path) -> None:
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text("[experimental\nopencode = true\n")
    assert enabled() is False


def test_explicit_agent_requests_refuse_off_with_the_hint(off: None, runner: CliRunner) -> None:
    with pytest.raises(ValueError) as refused:
        agent_launch.resolve(agent="opencode")
    assert HINT in str(refused.value)
    assert experimental.agent_off(OPENCODE) in str(refused.value)

    launched = runner.invoke(app, ["launch", "coder", "--agent", "opencode"])
    assert launched.exit_code != 0
    assert "experimental.opencode" in "".join(launched.output.split())

    added = runner.invoke(app, ["accounts", "add", "--agent", "opencode"])
    assert added.exit_code != 0
    assert "experimental.opencode" in "".join(added.output.split())


def test_explicit_agent_requests_work_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "1")
    assert agent_launch.resolve(agent="opencode").adapter.id == "opencode"


def test_the_doctor_says_it_is_on_and_names_it_never_while_it_is_off(
    off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person who never turned it on reads of the captain and Remote alone."""
    row = diagnostics._experimental_check()
    assert "opencode" not in row.detail.lower()
    assert row.detail.startswith("captain ") and ", remote " in row.detail

    monkeypatch.setenv(ENV, "1")
    row = diagnostics._experimental_check()
    assert "opencode on" in row.detail
    assert HINT not in row.detail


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
    assert [enabled() for _ in range(200)] == [False] * 200
    assert len(reads) == 1, "no config file: asked once"

    assert runner.invoke(app, ["config", "set", "experimental.opencode", "true"]).exit_code == 0
    reads.clear()
    assert [len(adapters()) for _ in range(200)] == [len(registered())] * 200
    assert len(reads) == 1, "the save replaced the file: read again, once"

    assert runner.invoke(app, ["config", "set", "experimental.opencode", "false"]).exit_code == 0
    assert enabled() is False, "an off is read as soon as it is saved"


def test_an_edit_that_moves_no_stat_is_read_within_the_bound(
    off: None, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    isolated_home.mkdir(parents=True, exist_ok=True)
    config = isolated_home / "config.toml"
    config.write_text("[experimental]\nopencode = false\n", encoding="utf-8")
    before = config.stat()
    assert enabled() is False

    config.write_text("[experimental]\nopencode = true \n", encoding="utf-8")  # in place, same size
    os.utime(config, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = config.stat()
    assert (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns, before.st_size)
    assert enabled() is False, "no stat moved: what was read is kept"

    later = time.monotonic() + experimental.AGENT_READ_AGAIN_AFTER
    monkeypatch.setattr(time, "monotonic", lambda: later)
    assert enabled() is True, "and read again after the bound"


def test_an_ask_while_the_config_stands_finds_no_home_and_costs_one_stat(
    off: None, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding the home is eight stats, half a millisecond measured: kept with the answer."""
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text(ON, encoding="utf-8")
    at = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: at)
    assert enabled() is True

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
    assert [enabled() for _ in range(50)] == [True] * 50
    assert found == [] and len(stats) == 50


def test_another_home_is_never_answered_with_this_ones(
    off: None, isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text(ON, encoding="utf-8")
    assert enabled() is True
    monkeypatch.setenv("AISQUARE_HOME", str(tmp_path / "another-home"))
    assert enabled() is False


# --- off is an install without it; only a removal looks past the switch ----------------------


def test_off_it_is_not_offered_and_what_names_it_is_still_its_own(off: None) -> None:
    """The switch decides what a person is offered and may ask for, never what a thing that
    exists is: a record, a pane, a hook or a binding that names opencode is opencode's."""
    assert "opencode" not in {adapter.id for adapter in adapters()}
    assert not offered("opencode") and offered("claude-code") and offered(None)
    with pytest.raises(experimental.ExperimentalAgentOff, match=r"experimental\.opencode true"):
        requested_adapter("opencode")
    assert get_adapter("opencode").id == "opencode"
    found = recorded_adapter("opencode")
    assert found is not None and found.id == "opencode"
    assert mark_of("opencode") is not None
    assert "opencode" in {adapter.id for adapter in registered()}
    with every_agent():
        assert "opencode" in {adapter.id for adapter in adapters()}
    assert "opencode" not in {adapter.id for adapter in adapters()}, "off again after a removal"


# --- a session that is running, with its agent's switch off -----------------------------------


class _Pane:
    """A tmux server that keeps what it is asked to paste."""

    def __init__(self) -> None:
        self.pasted: list[tuple[str, str]] = []

    def paste(self, pane_id: str, text: str) -> None:
        self.pasted.append((pane_id, text))


@pytest.mark.parametrize("line", ["/auto", "!touch x", "  /model", "\ufeff/auto"])
def test_off_rlx_still_types_no_command_line_into_its_pane(
    behind: experimental.AgentSwitch, line: str
) -> None:
    """The typing guard found Kimi Code's command prefixes through the record's
    adapter, which the switch had made ``None``: "no guard". So with it off, the state of every
    machine between installing a build and turning the switch on, ``fleet tell``, a nudge,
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


def test_off_its_pane_is_still_read_as_its_own(behind: experimental.AgentSwitch) -> None:
    """The same lookup picks the reader of the pane's input box: read as Claude Code's, Kimi
    Code's approval panel and its *Upgrade Required* screen went unseen before a message."""
    assert delivery._box_reader("kimi") is not delivery._CLAUDE_BOX
    assert delivery._box_reader("claude-code") is delivery._CLAUDE_BOX


def test_off_a_hook_of_a_session_still_running_is_handled_as_its_own(
    behind: experimental.AgentSwitch, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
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
def test_an_agent_still_running_names_its_plain_slot_whatever_its_switch(
    switch: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NIT-3 of the test of #993: with its switch off, ``fleet ls`` (and ``fleet top``, the
    board's chip, the usage table: ``slot_name``) named an agent still running on its plain
    slot "account -3", where on it read "plain kimi". A slot is what it is."""
    from aisquare.cli import fleet as fleet_cli

    monkeypatch.setenv(ENV, switch)
    accounts = get_adapter("opencode").accounts
    assert accounts is not None
    plain, label = accounts.plain_slot, accounts.plain_label
    assert claude_accounts.slot_name(plain) == fleet_cli.slot_label(plain, None) == label
    assert fleet_cli.slot_label(plain, {plain: "mine"}) == "mine"
    assert claude_accounts.slot_name(kimi_accounts.PLAIN_SLOT) == "plain kimi"
    named = [claude_accounts.slot_name(slot) for slot in (1, 0, 7)]
    assert named == ["plain claude", "plain codex", "account 7"]


def test_off_a_role_bound_to_it_is_a_row_that_says_so(
    off: None,
    project: ProjectInfo,  # noqa: F811
) -> None:
    """``team bind reviewer --agent opencode`` stores the agent and no binary. With the switch off
    the target picker's bind rows raised ``ExperimentalAgentOff`` in its paint: the row is
    painted, and says the agent is off."""
    bound = RoleLaunchProfile(agent="opencode")
    assert attach.bind_binary(bound) == "opencode"
    assert attach.bind_text("reviewer", bound, None).endswith(" · opencode is off (experimental)")
    picker = attach.AttachTargetScreen(project, persona=None, intent="new", accounts=None)
    picker.targets = attach.Targets(
        binds={"reviewer": bound, "coder": RoleLaunchProfile(agent="codex")}
    )
    rows = dict(picker.rows("binds"))
    assert rows["bind:reviewer"].startswith("reviewer · opencode · ")
    assert "is off (experimental)" in rows["bind:reviewer"]
    assert "is off" not in rows["bind:coder"]


def test_on_a_role_bound_to_it_reads_as_any_other(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "1")
    assert "is off" not in attach.bind_text("reviewer", RoleLaunchProfile(agent="opencode"), None)


def test_a_bind_to_an_agent_this_build_does_not_know_is_painted_by_its_name() -> None:
    assert attach.bind_binary(RoleLaunchProfile(agent="aider")) == "aider"
    assert attach.bind_binary(RoleLaunchProfile(agent="aider", bin="ai")) == "ai"


def test_off_binding_a_role_or_connecting_it_is_refused_with_the_hint(
    off: None, runner: CliRunner
) -> None:
    """Asked for by name, as ``--agent opencode`` on a launch is: refused, with its hint."""
    for words in (
        ["team", "bind", "coder", "--agent", "opencode"],
        ["agents", "connect", "opencode"],
    ):
        refused = runner.invoke(app, words)
        assert refused.exit_code != 0, words
        assert "rlx config set experimental.opencode true" in refused.output, refused.output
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


experimental.agent_enabled = asked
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
    assert drawn["whose"] == "Whose account: claude-code (the default), codex or kimi."
    assert "Claude Code: " in drawn["share"] and "opencode" not in drawn["share"]
    assert "OPENCODE_CONFIG_DIR" in drawn["called_out"], "a binding that names it is opencode's"


def test_the_settings_hubs_accounts_line_follows_the_switch_when_it_is_drawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It names every agent with accounts here, so it was built at import and asked the switch
    there. Asked for as the hub is drawn, it follows a switch turned while the TUI is up."""

    def accounts_line() -> str:
        (about,) = [about for stem, _label, about in settings_hub.links() if stem == "accounts"]
        return about

    monkeypatch.setenv(ENV, "0")
    assert "opencode" not in accounts_line() and "Codex" in accounts_line()
    monkeypatch.setenv(ENV, "1")
    assert "opencode" in accounts_line()


def test_the_refusal_names_the_command_at_a_shell_and_its_box_in_rlx(off: None) -> None:
    assert HINT in experimental.agent_off(OPENCODE)
    for switch in (OPENCODE, MADE_UP):  # one with a box in Settings, one without
        program.enter_app()
        try:
            said = experimental.agent_off(switch)
        finally:
            program.leave_app()
        assert "config set" not in said and switch.env not in said  # R13: never a command in rlx
        assert said.endswith(switch.in_config)


@pytest.fixture
def connected_while_on(
    behind: experimental.AgentSwitch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """A home of the agent's that rlx connected while its switch was on, and off since."""
    home = tmp_path / "kimi-code-home"
    home.mkdir()
    monkeypatch.setenv(kimi_accounts.HOME_VAR, str(home))
    monkeypatch.setenv(behind.env, "1")
    assert agent_core.install_hooks("kimi", home)
    monkeypatch.delenv(behind.env)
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


def test_uninstall_names_its_folders_while_it_is_on_or_where_one_is_here(
    behind: experimental.AgentSwitch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off, uninstall still looks in its folders (the test above), but its question names them
    only where one is here: a machine that never had it is not asked about it (m2 of the
    review of #993)."""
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
        monkeypatch.setenv(behind.env, "1")
        assert named in lifecycle.hooks_looked_for(), "on, it is named wherever it is"


@pytest.mark.parametrize("value", ["1", "0", "true"])
def test_its_window_is_started_with_the_switch_as_its_starter_has_it(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """Set for one shell, the switch is not in the tmux server's environment, which a window's
    own ``launch`` reads: it refused the agent its spawn had just allowed. So its window
    carries the variable as it is, and no other agent's window gains one."""
    monkeypatch.setenv(ENV, value)
    by_id = {adapter.id: adapter for adapter in registered()}
    assert switch_environment(by_id["opencode"]) == {ENV: value}
    assert [switch_environment(by_id[name]) for name in ("claude-code", "codex", "kimi")] == [
        {}
    ] * 3
    monkeypatch.delenv(ENV)
    assert switch_environment(by_id["opencode"]) == {}, "unset here: the window reads the config"


def test_a_spawn_hands_the_switch_to_its_window_and_to_no_other(
    behind: experimental.AgentSwitch,
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(behind.env, "1")  # for this shell alone: the config says nothing
    fleet_service.spawn(project, "coder", worktree=False)
    env = cast(dict[str, str], tmux.spawned[-1]["env"])
    assert behind.env not in env, "Claude Code's window is as it was"

    fakebin.executable_fake(
        claude_on_path.parent, "kimi", posix="read line", windows="set /p line="
    )
    fleet_service.spawn(project, "coder", worktree=False, agent="kimi")
    assert cast(dict[str, str], tmux.spawned[-1]["env"])[behind.env] == "1"


def test_off_a_spawn_is_refused_with_the_hint_and_no_window_starts(
    behind: experimental.AgentSwitch,
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    with pytest.raises(fleet_service.FleetError) as refused:
        fleet_service.spawn(project, "coder", agent="kimi", worktree=False)
    assert experimental.agent_off(behind) in str(refused.value)
    assert tmux.spawned == []


def test_off_settings_says_what_the_spawn_would(behind: experimental.AgentSwitch) -> None:
    """Its refusal, with how to turn the agent on: never the flags of a spawn that will not
    happen, and never "not an agent this version knows"."""
    line = launch_line("reviewer", "kimi", FleetRoleSettings()).plain
    assert line == f"  reviewer → Kimi Code: refused at spawn — {experimental.agent_off(behind)}"
