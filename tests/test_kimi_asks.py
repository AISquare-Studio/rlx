"""A native Kimi Code agent asks a person before a force push, a remote branch or tag deleted
and a PR merged, or is refused where nobody answers (``core.kimi_asks``), in every mode rlx
runs it in; and no Kimi credential reaches the commands it runs (``tool_child_secrets``).

Kimi Code's own halves, read on its source: its ``PreToolUse`` hook may deny or replace a
call's input, never ask; its ``[[permission.rules]]`` ask on a picomatch glob of the whole
command, and under Never Ask it approves every ask itself.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import agents, kimi_asks
from aisquare.core.agent_adapters import get_adapter, kimi, kimi_config
from aisquare.services import agent_launch

KIMI = get_adapter("kimi")
SESSION = "session-1"

FORCE, DELETE, MERGE = kimi_asks.FORCE, kimi_asks.DELETE, kimi_asks.MERGE

#: A1's commands, plain and in the spellings that hide them (A2).
ASKED = {
    "git push --force": FORCE,
    "git push -f origin main": FORCE,
    "git push --force-with-lease": FORCE,
    "git push origin --force-with-lease=main:abc123": FORCE,
    "git push origin +main": FORCE,
    "git push origin +HEAD:refs/heads/main": FORCE,
    "git push -uf origin topic": FORCE,
    "git push origin main --force": FORCE,
    "git push --delete origin feature": DELETE,
    "git push -d origin feature": DELETE,
    "git push origin :feature": DELETE,
    "git push origin --delete tag v1.0": DELETE,
    "git push origin :refs/tags/v1.0": DELETE,
    "git push --prune origin": DELETE,
    "gh api -X DELETE repos/o/r/git/refs/tags/v1.0": DELETE,
    "gh release delete v1.0 --cleanup-tag": DELETE,
    "gh pr merge 12 --squash": MERGE,
    "gh pr merge": MERGE,
    "gh -R o/r pr merge 12": MERGE,
    "gh api repos/o/r/pulls/12/merge -X PUT": MERGE,
    # hidden: chains, subshells, new lines, background
    "cd /repo && git push -f": FORCE,
    "make test || git push --force origin x": FORCE,
    "true; git push origin :feature": DELETE,
    "git status | cat && gh pr merge 3": MERGE,
    "git push\ngit push -f": FORCE,
    "x=1 && (git push -d origin y)": DELETE,
    "nohup git push -f origin x >/dev/null 2>&1 &": FORCE,
    # hidden: another shell, eval, substitution
    "sh -c 'git push --force'": FORCE,
    'bash -lc "cd /x && git push -f"': FORCE,
    "bash -o pipefail -c 'gh pr merge 4'": MERGE,
    "zsh -c 'sh -c \"git push origin :old\"'": DELETE,
    "eval git push -f": FORCE,
    "eval 'gh pr merge 5'": MERGE,
    "echo $(git push -f)": FORCE,
    "echo `gh pr merge 6`": MERGE,
    # hidden: env prefixes, wrappers, git's own options, a path to the program
    "GIT_SSH_COMMAND=ssh git push -f": FORCE,
    "env A=1 git -C /repo push --force": FORCE,
    "command git -c user.name=x push origin +main": FORCE,
    "sudo -u bob git push -f": FORCE,
    "timeout 30 git push --delete origin x": DELETE,
    "/usr/bin/git push --mirror": FORCE,
    "GH_TOKEN=x gh pr merge 7": MERGE,
    "2>/dev/null git push -f": FORCE,
    ">log gh pr merge 8": MERGE,
    "bash <<< 'git push origin :old'": DELETE,
}

#: Look-alikes that must still run as they are (A2).
LET_THROUGH = [
    "git push",
    "git push origin feature",
    "git push -u origin feature",
    "git push origin fix-foo",
    "git push origin HEAD:refs/heads/topic",
    "git push -o ci.skip origin main",
    "git push origin feature 2>&1 | tail -1",
    "gh pr view",
    "gh pr view 3 --json mergeable",
    "gh pr create --title x --body y",
    "gh api repos/o/r/pulls/3/merge",
    "git commit -m 'git push --force later'",
    "echo git push -f",
    "git fetch --force",
    "git branch -D old",
    "git merge --ff-only origin/main",
]


@pytest.mark.parametrize("command", sorted(ASKED))
def test_each_command_and_its_hidden_spellings_is_found(command: str) -> None:
    assert ASKED[command] in kimi_asks.findings(command)


@pytest.mark.parametrize("command", LET_THROUGH)
def test_its_look_alikes_are_not(command: str) -> None:
    assert kimi_asks.findings(command) == ()


def test_what_it_cannot_read_is_asked_about() -> None:
    assert kimi_asks.findings("git push -f 'unclosed") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("echo \"it's git push") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("git -c alias.p=push p -f") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("$GIT push -f") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("echo 'git push -f' | sh") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("echo -f | xargs git push") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("echo hi | sh") == ()


# ---- the hook's answer in each mode -----------------------------------------------------


def _home(tmp_path: Path, *modes: str, rule: bool = True) -> Path:
    """A Kimi Code home whose ``config.toml`` holds rlx's ask rule (or not) and whose session
    journals ``modes`` in order, as its wire journal records each one it commits."""
    home = tmp_path / "kimi-home"
    wire = home / "sessions" / "wd-1" / SESSION / "agents" / "main" / "wire.jsonl"
    wire.parent.mkdir(parents=True)
    records = [{"type": "turn.begin", "agentId": "main"}] + [
        {"type": "permission.set_mode", "agentId": "main", "mode": mode} for mode in modes
    ]
    wire.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    text = 'theme = "dark"\n'
    (home / "config.toml").write_text(
        kimi_config.with_ask_rule(text, True) if rule else text, encoding="utf-8"
    )
    return home


def _payload(command: str, tool: str = "Bash") -> dict[str, Any]:
    return {
        "hook_event_name": "PreToolUse",
        "session_id": SESSION,
        "cwd": "/repo",
        "tool_name": tool,
        "tool_input": {"command": command, "timeout": 120, "run_in_background": False},
        "tool_call_id": "call-1",
    }


def _marked(reply: dict[str, Any] | None) -> dict[str, Any]:
    assert reply is not None
    output = reply["hookSpecificOutput"]
    assert "permissionDecision" not in output, output
    return dict(output["updatedInput"])


def _refused(reply: dict[str, Any] | None) -> str:
    assert reply is not None
    output = reply["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny" and "updatedInput" not in output, output
    return str(output["permissionDecisionReason"])


@pytest.mark.parametrize("modes", [(), ("manual",), ("yolo",), ("auto", "yolo")])
def test_where_a_person_answers_kimi_code_is_made_to_ask(
    tmp_path: Path, modes: tuple[str, ...]
) -> None:
    """Always Ask (none recorded, or ``manual``) and Ask When Needed (``--yolo``): the command
    gets the mark the home's ask rule matches, and runs as it was once the person says yes."""
    home = _home(tmp_path, *modes)
    command = "cd /repo && git push --force origin HEAD:main"
    asked = _marked(kimi_asks.decide(_payload(command), home))
    assert asked["command"] == f"{kimi_asks.MARK}, {FORCE} &&\n{command}"
    assert {k: v for k, v in asked.items() if k != "command"} == {
        "timeout": 120,
        "run_in_background": False,
    }
    assert kimi_config.has_ask_rule((home / "config.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("modes", [("auto",), ("yolo", "auto"), ("manual", "auto")])
def test_where_nobody_answers_it_is_refused_and_says_so(
    tmp_path: Path, modes: tuple[str, ...]
) -> None:
    """Never Ask (``--auto``, from the start or switched to mid-session): Kimi Code would
    approve the ask itself, so the hook refuses, saying nobody answers there."""
    home = _home(tmp_path, *modes)
    for command, what in (
        ("git push -f", FORCE),
        ("git push origin :old", DELETE),
        ("gh pr merge 3", MERGE),
    ):
        reason = _refused(kimi_asks.decide(_payload(command), home))
        assert reason.startswith(f"Not run. rlx asks a person before {what}")
        assert "Never Ask (--auto)" in reason and "nobody answers" in reason


def test_a_mark_the_agent_wrote_itself_is_no_way_past(tmp_path: Path) -> None:
    command = f"{kimi_asks.MARK} && git push -f"
    _refused(kimi_asks.decide(_payload(command), _home(tmp_path, "auto")))
    assert kimi_asks.decide(_payload(command), _home(tmp_path / "y", "yolo")) is None


def test_a_mode_it_cannot_read_or_a_rule_that_is_not_there_is_refused(tmp_path: Path) -> None:
    home = _home(tmp_path, "yolo", rule=False)
    assert "Kimi Code would not ask" in _refused(kimi_asks.decide(_payload("git push -f"), home))
    other = _home(tmp_path / "o", "yolo")
    lost = {**_payload("git push -f"), "session_id": "no-such-session"}
    assert "could not find session" in _refused(kimi_asks.decide(lost, other))
    assert "was not told" in _refused(kimi_asks.decide(_payload("git push -f"), None))


def test_a_permission_section_kimi_code_would_ignore_is_no_rule(tmp_path: Path) -> None:
    home = _home(tmp_path, "yolo")
    path = home / "config.toml"
    path.write_text(
        path.read_text(encoding="utf-8")
        + '\n[[permission.rules]]\ndecision = "maybe"\npattern = "Read"\n',
        encoding="utf-8",
    )
    assert "ignores" in _refused(kimi_asks.decide(_payload("gh pr merge 1"), home))


def test_what_it_does_not_ask_about_runs_as_it_is(tmp_path: Path) -> None:
    home = _home(tmp_path, "auto")
    for command in LET_THROUGH:
        assert kimi_asks.decide(_payload(command), home) is None, command
    assert kimi_asks.decide(_payload("git push -f", tool="Read"), home) is None


def test_the_mark_is_a_no_op_the_command_runs_as_it_was(tmp_path: Path) -> None:
    """The marked command, as Kimi Code's Bash tool runs it (``cd <cwd> && <command>``):
    the same output and exit status as the command alone."""
    command = "echo one\necho two; exit 3"
    marked = f"{kimi_asks.MARK}, {FORCE} &&\n{command}"
    for script in (command, marked):
        ran = subprocess.run(
            ["sh", "-c", f"cd {tmp_path} && {script}"], capture_output=True, text=True
        )
        assert (ran.stdout, ran.returncode) == ("one\ntwo\n", 3)
    assert f"Bash({kimi_asks.MARK}*([\\s\\S]))" == kimi_asks.ASK_PATTERN


def test_the_hook_runs_lean_before_the_cli(tmp_path: Path) -> None:
    """``python -E -P -m aisquare hook kimi-asks``, as installed: its reply on stdout, and none
    of the CLI's imports (it runs before every Bash call)."""
    home = _home(tmp_path, "auto")
    probe = (
        "import runpy, sys\n"
        "sys.argv = ['aisquare', 'hook', 'kimi-asks', '--config-dir', sys.argv[1]]\n"
        "try:\n"
        "    runpy.run_module('aisquare', run_name='__main__')\n"
        "except SystemExit:\n"
        "    pass\n"
        "heavy = {'typer', 'rich', 'pydantic', 'sqlite3', 'aisquare.cli', 'textual'}\n"
        "sys.stderr.write(json.dumps(sorted(heavy & set(sys.modules))))\n"
    )
    ran = subprocess.run(
        [sys.executable, "-E", "-P", "-c", "import json\n" + probe, str(home)],
        input=json.dumps(_payload("git push -f")),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert json.loads(ran.stderr) == [], ran.stderr
    reply = json.loads(ran.stdout)
    assert reply["hookSpecificOutput"]["permissionDecision"] == "deny"
    quiet = subprocess.run(
        [sys.executable, "-E", "-P", "-m", "aisquare", "hook", "kimi-asks"],
        input=json.dumps(_payload("git push origin feature")),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert (quiet.returncode, quiet.stdout) == (0, "")


def test_its_reply_reaches_a_cp1252_pipe_whole(tmp_path: Path) -> None:
    """A Windows hook's pipes speak the ANSI code page, and the lean path never reconfigures
    them: the reply is ASCII, its ``東京`` escaped, so writing it cannot fail (and let the
    command through)."""
    home = _home(tmp_path, "auto")
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONUTF8", "PYTHONIOENCODING"}}
    env["PYTHONIOENCODING"] = "cp1252"
    ran = subprocess.run(
        [
            sys.executable,
            "-E",
            "-P",
            "-m",
            "aisquare",
            "hook",
            "kimi-asks",
            "--config-dir",
            str(home),
        ],
        input=json.dumps(_payload("git push -f origin 東京"), ensure_ascii=False).encode(),
        capture_output=True,
        env=env,
        timeout=120,
    )
    assert (ran.returncode, ran.stderr) == (0, b"")
    assert ran.stdout.isascii()
    assert json.loads(ran.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


# ---- installed beside rlx's hooks -------------------------------------------------------


def test_connect_installs_the_hook_and_its_rule_and_disconnect_takes_both(
    tmp_path: Path,
) -> None:
    home = tmp_path / "k"
    home.mkdir()
    theirs = '# mine\ntheme = "dark"\n\n[permission]\ndangerous_command_guard = true\n'
    (home / "config.toml").write_text(theirs, encoding="utf-8")
    assert agents.install_hooks("kimi", home)
    assert agents.install_hooks("kimi", home)  # twice: still one of each
    text = (home / "config.toml").read_text(encoding="utf-8")
    data = tomllib.loads(text)
    guards = [t for t in data["hooks"] if t["event"] == "PreToolUse"]
    assert len(guards) == 1, guards
    guard = guards[0]
    assert guard["matcher"] == "^Bash$" and guard["timeout"] == kimi_asks.TIMEOUT
    words = guard["command"].split()
    assert words[1:7] == ["-E", "-P", "-m", "aisquare", "hook", "kimi-asks"], words
    assert words[7:] == ["--config-dir", str(home)]
    assert agents._is_aisquare_hook_command(guard["command"])
    assert [kimi_asks.is_ask_rule(rule) for rule in data["permission"]["rules"]] == [True]
    assert data["permission"]["dangerous_command_guard"] is True
    assert kimi_asks.rule_missing(home) is None
    assert agents.remove_hooks("kimi", home)
    assert (home / "config.toml").read_text(encoding="utf-8") == theirs


def test_a_rule_the_file_cannot_take_leaves_it_and_the_hook_refuses(tmp_path: Path) -> None:
    inline = '[permission]\nrules = [{ decision = "allow", pattern = "Read" }]\n'
    assert kimi_config.with_ask_rule(inline, True) == inline
    crlf = 'theme = "dark"\r\n'
    added = kimi_config.with_ask_rule(crlf, True)
    assert "\r\n" in added and "\n" not in added.replace("\r\n", "")
    assert kimi_config.with_ask_rule(added, False) == crlf


# ---- no Kimi credential reaches its tool children (A4) ----------------------------------


def test_kimi_codes_credentials_are_left_out_of_its_environment() -> None:
    env = {
        "KIMI_MODEL_API_KEY": "sk-not-real",
        "KIMI_WEB_SEARCH_API_KEY": "sk-not-real",
        "KIMI_MODEL_NAME": "k3",
        "PATH": "/bin",
    }
    notes = agent_launch.drop_tool_child_secrets(KIMI, env)
    assert env == {"KIMI_MODEL_NAME": "k3", "PATH": "/bin"}
    assert len(notes) == 1 and "KIMI_MODEL_API_KEY" in notes[0] and "sk-" not in notes[0]
    assert agent_launch.drop_tool_child_secrets(KIMI, env) == []
    assert set(kimi.CREDENTIAL_ENV) == set(KIMI.capabilities.tool_child_secrets)
    assert get_adapter("codex").capabilities.tool_child_secrets == ()


def test_a_native_kimi_launch_execs_without_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """``aisquare launch --agent kimi`` with a Kimi key in the shell (and one bound): the
    agent's environment, which Kimi Code hands to every Bash command and MCP server, has
    neither."""
    for name in kimi.CREDENTIAL_ENV:
        monkeypatch.setenv(name, "sk-shell-not-real")
    execute = Mock()
    monkeypatch.setattr(import_module("aisquare.cli.launch"), "_exec", execute)
    monkeypatch.setattr(agent_launch, "executable", lambda selected: "/fixture/kimi")
    result = CliRunner().invoke(app, ["launch", "coder", "--agent", "kimi"])
    assert result.exit_code == 0, result.output
    _, _argv, env = execute.call_args.args
    assert not set(kimi.CREDENTIAL_ENV) & set(env), sorted(set(env) & set(kimi.CREDENTIAL_ENV))
    assert "left out of Kimi Code's environment" in result.output
    assert os.environ["KIMI_MODEL_API_KEY"] == "sk-shell-not-real"  # the launch's copy alone
