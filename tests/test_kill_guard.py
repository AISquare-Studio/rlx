"""A fleet agent cannot kill by name or pattern (PK1).

An agent's ``pkill -f <its own path> -n`` once read ``-n`` as a second pattern and sent SIGTERM
to every process with ``-n`` in its command line: every agent on the machine. Two layers keep
that from any agent rlx starts, and a person's own shell is never touched:

- Claude Code's deny rules, in every fleet agent's ``--disallowedTools``
  (``kill_guard.DENY_RULES``): ``pkill``, ``killall``, ``kill … -1``, ``kill 0``. Claude Code
  matches them in each command of a ``&&``/``;``/``|`` chain and in ``$(…)``, past ``timeout``,
  ``nice``, ``nohup``, ``stdbuf`` and ``time``; not past ``env``, ``sudo``, ``xargs`` with flags,
  an absolute path, or inside an ``sh -c`` string.
- rlx's own ``PreToolUse`` hook (``core.kill_guard``), in the launch's ``--settings``: it reads
  the command as a shell does, through those wrappers and strings too, and refuses with the
  safe way in one line.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from aisquare.core import harness, kill_guard
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.claude_code import (
    KILL_GUARD_MATCHER,
    KILL_GUARD_WITHHELD,
    ClaudeCodeAdapter,
)
from aisquare.core.config import FleetRoleSettings, FleetSettings, split_tool_list
from aisquare.core.kill_guard import DENY_RULES, SAFE_WAY, decision, main, refusal
from tests.test_kimi_fleet import _kimi, _launch, launched
from tests.test_one_priority_order_across_agents import _claude, _usage, machine

__all__ = ["launched", "machine"]  # the fixtures, by name

# --- what the hook refuses, and what it lets run -----------------------------------------------

REFUSED = [
    # the contract's
    "pkill node",
    "killall python3",
    'pkill -f "/some/kit/path" -n',
    "pkill -f x -n",
    "timeout 5 pkill x",
    "sh -c 'pkill x'",
    'bash -lc "killall y"',
    "pgrep -f x | xargs pkill",
    "xargs pkill",
    "kill -9 -1",
    "kill 0",
    # the wrappers a prefix rule misses
    "/usr/bin/pkill x",
    "env FOO=1 pkill x",
    "env -i PATH=/bin killall x",
    "sudo -u root pkill x",
    "xargs -r -n1 pkill",
    'env -S "pkill x"',
    "nice -n 5 pkill x",
    "nohup killall x &",
    "command pkill x",
    "exec pkill x",
    "caffeinate -i pkill x",
    "watch -n 1 pkill x",
    "PKILL.EXE x",
    # chains, substitutions, scripts on stdin, other ways to run a command
    "ls && pkill x",
    "ls; killall x",
    "true || pkill x",
    "echo $(pkill x)",
    "echo `killall x`",
    "if true; then pkill x; fi",
    "for i in 1 2; do killall x; done",
    "(pkill x)",
    "{ pkill x; }",
    'eval "pkill x"',
    "find . -name '*.pid' -exec pkill {} \\;",
    "bash <<'EOF'\npkill x\nEOF",
    "sh <<< 'killall x'",
    "zsh -c 'sh -c \"pkill x\"'",
    "flock /tmp/l -c 'pkill x'",
    # kill by pid lists another program picked by name
    "kill $(pgrep -f x)",
    "kill `pidof node`",
    "pgrep node | xargs kill -9",
    "ps aux | grep x | awk '{print $2}' | xargs kill",
    # kill of every process, or of this shell's group
    "kill -s TERM -1",
    "kill -KILL -1",
    "kill -9 0",
    "kill -- -1",
    "kill -0 0",
    "/bin/kill -TERM -1",
]

ALLOWED = [
    "kill 1234",
    "kill -TERM 1234",
    "kill -9 1234 5678",
    "kill -s KILL 1234",
    "kill -0 1234",
    "kill -0",
    "kill -l",
    "kill %1",
    "ps",
    "ps aux | grep python",
    "pgrep -f pytest",
    "pgrep -fl my-scratch-dir",
    "echo skill",
    "grep -rn skill src",
    "cat pkill.txt",
    "rm notes/pkill.txt",
    "git commit -m 'never pkill or killall'",
    'git log --grep "killall"',
    "grep -rn killall docs/",
    "echo 'pkill x'",
    "printf '%s\\n' \"killall -9 x\"",
    "man pkill",
    "command -v pkill",
    "which killall",
    "python -m pytest -k kill_guard",
    "cat <<'EOF' > notes.md\npkill is never used here\nEOF",
    "ls # pkill x",
    "skill_tests=1 make check",
]


@pytest.mark.parametrize("command", REFUSED)
def test_the_hook_refuses_a_kill_by_name_pattern_or_group(command: str) -> None:
    why = refusal(command)
    assert why is not None, command
    assert why.endswith(SAFE_WAY), why


@pytest.mark.parametrize("command", ALLOWED)
def test_the_hook_lets_a_kill_by_pid_and_every_mention_run(command: str) -> None:
    assert refusal(command) is None, command


def test_the_refusal_says_the_safe_way_in_one_line() -> None:
    assert (
        SAFE_WAY == "Stop your own processes by PID: kill <pid>, after checking its command line."
    )
    why = refusal("pkill -f x -n")
    assert why is not None and "\n" not in why
    assert "pkill" in why


# --- a group: its own, or not --------------------------------------------------------------------


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[int, int, int]]]:
    """The process table the guard reads (pid, parent, group): the agent is 100, its pytest
    run 200 in a group of its own with a worker 201, and another agent's 300 in group 300."""
    rows = [(100, 1, 100), (200, 100, 200), (201, 200, 200), (300, 1, 300), (301, 300, 300)]
    monkeypatch.setattr(kill_guard, "_process_groups", lambda: rows)
    monkeypatch.setenv("TEST_AGENT_PID", "100")
    yield rows


def test_a_group_the_agent_started_is_its_to_kill(table: list[tuple[int, int, int]]) -> None:
    """The heavy-run rule's own form: ``kill -TERM -- -<pgid>`` of the run it started."""
    for command in ("kill -TERM -- -200", "kill -KILL -200", "kill -s TERM -- -200"):
        assert refusal(command, pid_env="TEST_AGENT_PID") is None, command


def test_another_agents_group_is_refused(table: list[tuple[int, int, int]]) -> None:
    for command in ("kill -TERM -- -300", "kill -9 -300", "kill -- -200 -300"):
        why = refusal(command, pid_env="TEST_AGENT_PID")
        assert why is not None and why.endswith(SAFE_WAY), command


def test_a_group_with_one_process_not_the_agents_is_refused(
    table: list[tuple[int, int, int]],
) -> None:
    table.append((400, 1, 200))  # in the agent's group, but not below the agent
    assert refusal("kill -TERM -- -200", pid_env="TEST_AGENT_PID") is not None


def test_a_group_with_no_process_left_harms_nobody(table: list[tuple[int, int, int]]) -> None:
    assert refusal("kill -TERM -- -999", pid_env="TEST_AGENT_PID") is None


def test_a_process_table_that_cannot_be_read_owns_no_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kill_guard, "_process_groups", lambda: None)
    assert refusal("kill -TERM -- -200", pid_env="TEST_AGENT_PID") is not None
    assert refusal("kill -TERM 200") is None, "a pid needs no table"


# --- the hook's reply ----------------------------------------------------------------------------


def _payload(command: object, tool: str = "Bash") -> dict[str, Any]:
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": command}}


def test_a_refused_command_is_denied_with_its_reason() -> None:
    reply = decision(_payload("timeout 5 pkill x"))
    assert reply is not None
    out = reply["hookSpecificOutput"]
    assert isinstance(out, dict)
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "deny"
    assert str(out["permissionDecisionReason"]).endswith(SAFE_WAY)


def test_monitor_s_command_is_read_as_bash_s_is() -> None:
    """Claude Code's Monitor runs a shell command too, which no ``Bash(…)`` rule matches."""
    assert decision(_payload("killall node", tool="Monitor")) is not None
    assert KILL_GUARD_MATCHER == "Bash|Monitor"


@pytest.mark.parametrize(
    "payload",
    [
        _payload("kill 1234"),
        _payload(["pkill", "x"]),
        {"tool_name": "Edit", "tool_input": {"file_path": "pkill.txt"}},
        {"tool_name": "Bash"},
        "pkill x",
        None,
    ],
)
def test_anything_else_is_let_through(payload: object) -> None:
    assert decision(payload) is None


def test_main_prints_the_deny_and_always_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([], stdin=json.dumps(_payload("pkill -f x -n"))) == 0
    reply = json.loads(capsys.readouterr().out)
    assert reply["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert main([], stdin=json.dumps(_payload("kill 1234"))) == 0
    assert capsys.readouterr().out == ""
    assert main([], stdin="not json") == 0, "a hook that cannot read lets the call run"
    assert capsys.readouterr().out == ""


def test_a_guard_that_fails_lets_the_command_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-open: a bug in the guard costs the guard, never every Bash call of every agent.
    The deny rules still stand on their own."""

    def broken(*args: object, **kwargs: object) -> str | None:
        raise RuntimeError("a parser bug")

    monkeypatch.setattr(kill_guard, "_verdict", broken)
    assert refusal("pkill x") is None


def test_the_hook_runs_as_the_launch_writes_it(tmp_path: Path) -> None:
    """The command in the launch's ``--settings``, run as Claude Code runs it: the payload on
    stdin, the deny on stdout, exit 0."""
    adapter = get_adapter("claude-code")
    assert isinstance(adapter, ClaudeCodeAdapter)
    (entry,) = adapter.kill_guard_settings()["hooks"]["PreToolUse"]
    (hook,) = entry["hooks"]
    assert hook["type"] == "command" and hook["timeout"] > 0
    assert hook["command"].endswith(
        f"-m aisquare.core.kill_guard --pid-env {adapter.capabilities.pid_env}"
    )
    argv = [sys.executable, "-P", "-m", "aisquare.core.kill_guard"]
    # The package under test, wherever it is imported from (an installed one, or a checkout's).
    env = {**os.environ, "PYTHONPATH": str(Path(kill_guard.__file__).resolve().parents[2])}
    for command, refused in (("sh -c 'pkill x'", True), ("kill 1234", False)):
        done = subprocess.run(
            argv,
            input=json.dumps(_payload(command)),
            capture_output=True,
            text=True,
            timeout=60,
            cwd=tmp_path,
            env=env,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        if refused:
            assert json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
        else:
            assert done.stdout == ""


# --- every fleet agent carries both layers -------------------------------------------------------

ROLES = sorted({*FleetSettings().roles, "captain", "reviewer2", "coder3"})


def _settings_of(flags: list[str]) -> dict[str, Any]:
    assert flags.count("--settings") == 1, flags
    settings: dict[str, Any] = json.loads(flags[flags.index("--settings") + 1])
    return settings


def _denied_in(flags: list[str]) -> list[str]:
    (token,) = [flag for flag in flags if flag.startswith("--disallowedTools=")]
    return split_tool_list(token.partition("=")[2])


@pytest.mark.parametrize("role", ROLES)
def test_every_roles_claude_launch_denies_pattern_kills_and_runs_the_guard(role: str) -> None:
    policy = harness.tool_policy(role, binary="claude", args=[], fleet=FleetSettings())
    assert set(DENY_RULES) <= set(_denied_in(policy.args)), role
    guard = ClaudeCodeAdapter().kill_guard_settings()
    assert _settings_of(policy.args)["hooks"] == guard["hooks"], role


def test_the_deny_rules_are_claude_codes_rule_syntax() -> None:
    assert DENY_RULES == (
        "Bash(pkill:*)",
        "Bash(killall:*)",
        "Bash(kill * -1)",
        "Bash(kill 0)",
        "Bash(kill * 0)",
    )


def test_a_saved_deny_list_of_its_own_keeps_the_rules() -> None:
    """Built in, not a ``[fleet] deny_tools`` default: a home that saved a list of its own
    before 0.10.6 (or one that names none) still denies them."""
    fleet = FleetSettings(deny_tools=["WebFetch"])
    fleet.roles["coder"] = FleetRoleSettings(deny_tools=[])
    policy = harness.tool_policy("coder", binary="claude", args=[], fleet=fleet)
    assert {"WebFetch", *DENY_RULES} <= set(policy.denied)


def test_a_rule_with_spaces_is_one_tool_in_a_list() -> None:
    """Claude Code splits its tool lists on spaces and commas outside parentheses
    (``"Bash(git *) Edit"``), and rlx reads them the same way."""
    assert split_tool_list("Edit,Write Bash(kill * -1)  Bash(pkill:*)") == [
        "Edit",
        "Write",
        "Bash(kill * -1)",
        "Bash(pkill:*)",
    ]
    policy = harness.tool_policy(
        "coder",
        binary="claude",
        args=["--disallowedTools=Bash(git push *),Read"],
        fleet=FleetSettings(),
    )
    assert {"Bash(git push *)", "Read", *DENY_RULES} <= set(policy.denied)


def test_an_operators_own_settings_keep_the_rules_and_say_the_hook_is_withheld() -> None:
    policy = harness.tool_policy(
        "coder", binary="claude", args=["--settings", "{}"], fleet=FleetSettings()
    )
    assert set(DENY_RULES) <= set(_denied_in(policy.args))
    assert "--settings" not in policy.args
    assert KILL_GUARD_WITHHELD in policy.notes


def test_codex_has_no_seam_for_either_and_says_its_list_is_withheld() -> None:
    """Codex has no deny flag and no command hook rlx can hand it: its policy carries none,
    and its note names the list it did not get. Its role prompt carries the PID line."""
    policy = harness.tool_policy("coder", binary="codex", args=[], fleet=FleetSettings())
    assert policy.args == []
    (note,) = policy.notes
    assert all(rule in note for rule in DENY_RULES), note


def test_every_role_with_a_cycle_and_a_shell_is_told_to_stop_processes_by_pid() -> None:
    """The plain ``agent`` is briefed with no standing cycle at all, by design (the Spawn
    dialog's *(none)*): it gets no line, and both layers above still hold for it."""

    def fleet(verb: str) -> str:
        return f"aisquare fleet {verb}"

    line = "Stop processes only by PID, never by name or pattern."
    for role in sorted(harness.ROLE_PROFILES):
        cycle = harness.role_cycle(role, "abcd1234", fleet=fleet)
        assert line in cycle, role
    assert line not in harness.role_cycle("captain", "abcd1234", fleet=fleet), "no shell"
    assert harness.role_cycle("agent", "abcd1234", fleet=fleet) == []


@pytest.mark.parametrize("provider", ["anthropic", "kimi"])
def test_a_fleet_launch_on_each_claude_provider_carries_both_layers(
    provider: str, launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rlx launch``, as a fleet pane runs it, on an Anthropic slot and on a Kimi Code one:
    the provider changes the agent's endpoint, never its tool policy."""
    account = _claude(f"{provider}@example.com")
    if provider == "kimi":
        account = _kimi(account)
    _usage(monkeypatch, {account.slot: 10.0})
    result = _launch(account)
    assert result.exit_code == 0, result.output
    argv = launched.call_args.args[1]
    assert set(DENY_RULES) <= set(_denied_in(argv))
    hooks = _settings_of(argv)["hooks"]["PreToolUse"]
    assert [entry["matcher"] for entry in hooks] == [KILL_GUARD_MATCHER]
    assert "aisquare.core.kill_guard" in hooks[0]["hooks"][0]["command"]
