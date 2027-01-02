"""How opencode is started: its window by one function, in a folder of rlx's own, whatever opens
it, and nothing of it anywhere else in rlx's source."""

from __future__ import annotations

import ast
import json
import os
import sqlite3
import sys
from collections.abc import Iterator, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli import accounts as accounts_cli
from aisquare.cli import launch as launch_cli
from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core import experimental
from aisquare.core.agent_adapters import (
    opencode_copy,
    opencode_launch,
    opencode_start,
    opencode_trust,
)
from aisquare.core.agent_adapters.opencode_transcript import SESSION_ID
from aisquare.core.agent_adapters.types import AgentStart
from aisquare.models import ClaudeAccount
from aisquare.services import claude_accounts as service
from tests.opencode_account import key, sign_in
from tests.test_spawn_seams import _PACKAGE, _SPAWN_CALLS, _SPAWN_MODULES, _dotted

AGENT = "opencode"
BINARY = "/bin/opencode"
CONTENT, WINDOW, OFF = (
    opencode_launch.CONTENT_VAR,
    opencode_launch.WINDOW_VAR,
    opencode_trust.OFF_ENV,
)

# --- the source ---------------------------------------------------------------------------------


def _calls(path: Path) -> Iterator[tuple[str, ast.Call]]:
    """Each call in ``path``, by the function it stands in: ``<module>::<function>``."""

    def walk(node: ast.AST, where: str) -> Iterator[tuple[str, ast.Call]]:
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, ast.FunctionDef) else where
            if isinstance(child, ast.Call):
                yield f"{path.relative_to(_PACKAGE).as_posix()}::{inner}", child
            yield from walk(child, inner)

    return walk(ast.parse(path.read_text(encoding="utf-8")), "<module>")


def _named(call: ast.Call) -> str:
    return call.func.id if isinstance(call.func, ast.Name) else _dotted(call.func)


def _starts_a_process(call: ast.Call) -> bool:
    bits = _named(call).split(".")
    return len(bits) > 1 and bits[0] in _SPAWN_MODULES and bits[-1] in _SPAWN_CALLS


OURS = sorted((_PACKAGE / "core" / "agent_adapters").glob("opencode*.py"))
HERE = "core/agent_adapters/"


def test_one_function_opens_opencodes_window() -> None:
    """In opencode's own part of rlx: a line for it is made in two functions, one for the window
    and one for a command without, and one place there runs it itself."""
    calls = [found for path in OURS for found in _calls(path)]

    def where(name: str) -> set[str]:
        return {at.removeprefix(HERE) for at, call in calls if _named(call) == name}

    assert where("AgentStart") == {"opencode_start.py::window", "opencode_start.py::command"}
    assert where("opencode_start.window") == {
        "opencode_launch.py::finish",
        "opencode_launch.py::by_hand",
    }
    ran = {at.removeprefix(HERE): call for at, call in calls if _starts_a_process(call)}
    assert set(ran) == {"opencode_sessions.py::_run"}
    assert ast.unparse(ran["opencode_sessions.py::_run"].args[0]) == "start.argv"
    assert "opencode_sessions.py::_run" in where("opencode_start.command")


AGENTS = {
    "cli/accounts.py::_exec": ("cli/accounts.py::run", "by_hand"),
    "cli/launch.py::_exec": ("cli/launch.py::launch", "launch_line"),
    "cli/team.py::spawn": ("cli/team.py::spawn", "launch_line"),
    "services/claude_accounts.py::run_session": (
        "services/claude_accounts.py::run_session",
        "by_hand",
    ),
    "services/claude_accounts.py::_run_token_refresh": (
        "services/claude_accounts.py::_run_token_refresh",
        "by_hand",
    ),
    "services/persona_import.py::draft_with_manager": (
        "services/persona_import.py::draft_with_manager",
        "launch_line",
    ),
}
"""Each place that starts an agent's program, whichever agent it is: the function its line is made
in, and the adapter's word it takes there. Both answer an ``AgentStart``."""
OTHER_PROGRAMS = frozenset(
    {
        "cli/fleet.py::_exec_attach",
        "cli/fleet.py::gate",
        "cli/watch.py::action_open_transcript",
        "core/agent_adapters/opencode_sessions.py::_run",  # the test above
        "core/agents.py::hook_binary_version",  # `--version` alone, an agent's too
        "core/claude_accounts.py::_ask_keychain",
        "core/claude_accounts.py::_run_security",
        "core/clipboard.py::_ask",
        "core/clipboard.py::_run_picture",
        "core/clipboard.py::write",
        "core/editor.py::edit_text",
        "core/file_events.py::_run",
        "core/folders.py::_run_show",
        "core/harness.py::probe_model",  # `claude -p`, for an agent with model ladders alone
        "core/instance_scan.py::_environment",
        "core/instance_scan.py::_ps",
        "core/load.py::_notifyutil",
        "core/memory.py::_sysctl",
        "core/memory.py::_vm_stat",
        "core/netcheck.py::_run_flush",
        "core/paths.py::_whoami_sid",
        "core/paths.py::restrict_to_owner",
        "core/process_table.py::ps_text",
        "core/process_table.py::work",
        "core/procs.py::_inspect_ps",
        "core/selfcli.py::exec_self",
        "core/selfcli.py::run",
        "core/terminal_app.py::_ask",
        "core/tmux.py::_tmux",
        "core/tmux_control.py::_spawn_client",
        "core/workspace.py::repository_has_hooks",
        "services/app_entry.py::_run_tool",
        "services/bedrock_bridge/lifecycle.py::_spawn",
        "services/captain/speaker.py::run_subprocess",
        "services/command_reports.py::run_command",
        "services/explainability.py::_start_root_worker",
        "services/explainability_ops.py::install_sdk",
        "services/explainability_ops.py::sdk_doctor",
        "services/file_events.py::_ask_macos",
        "services/fleet.py::_run_native",  # `codex queue`: opencode has no such arguments
        "services/git_clone.py::_start",
        "services/home_place.py::_refuse_by_trying",  # this Python, on a disk it tries
        "services/hooks.py::_detach",
        "services/install_route.py::exec_replace",
        "services/install_route.py::run_captured",
        "services/install_route.py::run_installer",
        "services/leftovers.py::_ps",
        "services/lifecycle.py::_spawn_mover",
        "services/ngrok_tunnel.py::popen_tied",
        "services/power_saver.py::_run_quietly",
        "services/service_host.py::_detached",
        "services/service_host.py::_spawn_service",
        "services/service_login.py::_service_manager",
        "services/tray.py::_spawn_terminal",
        "services/watch.py::_run_source",
        "statusline.py::_wrapped",
    }
)
"""Those whose program is no fixed word and no agent's: ``core.spawn.SEAMS`` says of each what it
runs."""
_OWN = ("git_argv", "selfcli.argv_for", "selfcli.isolated_argv_for")


def _program(call: ast.Call) -> str | None:
    """What a call starts, where the source does not say it in one fixed word."""
    line = call.args[0]
    first = line.elts[0] if isinstance(line, ast.List | ast.Tuple) and line.elts else line
    if isinstance(first, ast.Constant) or ast.unparse(first).startswith(_OWN):
        return None
    return ast.unparse(line)


def test_every_start_of_an_agent_asks_its_adapter_how() -> None:
    """A new place that starts a program must be one of the two: an agent's, which takes its whole
    line and its folder from the adapter, or no agent's, by name."""
    found: dict[str, list[ast.Call]] = {}
    for path in sorted(_PACKAGE.rglob("*.py")):
        for at, call in _calls(path):
            found.setdefault(at, []).append(call)
    open_ended = {
        at
        for at, calls in found.items()
        if any(_starts_a_process(call) and _program(call) is not None for call in calls)
    }
    unknown = open_ended - set(AGENTS) - OTHER_PROGRAMS
    assert not unknown, (
        f"{sorted(unknown)}: where it can start an agent's program, take the line and the folder "
        "from `launch_line` or `by_hand` and add it to AGENTS; else add it to OTHER_PROGRAMS"
    )
    assert not (set(AGENTS) | OTHER_PROGRAMS) - open_ended, "gone from the source"
    for seam, (maker, word) in AGENTS.items():
        asked = [_named(call).rpartition(".")[2] for call in found[maker]]
        assert asked.count(word) == 1, f"{seam}: {maker} does not ask {word}"
        source = (_PACKAGE / maker.partition("::")[0]).read_text(encoding="utf-8")
        assert "start.argv" in source, f"{seam}: its line is not the one it was answered"
        assert "go_to(start" in source or "start.folder" in source, f"{seam}: nor its folder"


def test_the_scan_sees_a_start_it_does_not_know(tmp_path: Path) -> None:
    source = "import subprocess\ndef leak(binary):\n    subprocess.run([binary, 'x'])\n"
    call = next(n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call))
    assert _starts_a_process(call) and _program(call) == "[binary, 'x']"
    call.args[0] = ast.parse("['git', 'log']", mode="eval").body
    assert _program(call) is None


# --- by hand ------------------------------------------------------------------------------------


@pytest.fixture
def slot(monkeypatch: pytest.MonkeyPatch) -> ClaudeAccount:
    monkeypatch.setenv(experimental.OPENCODE.env, "1")
    made = core.create_account(AGENT)
    sign_in(made.config_dir, "openai", key())
    return made


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    made = (tmp_path / "project").resolve()
    (made / "sub").mkdir(parents=True)
    (made / "opencode.json").write_text('{"shell": "theirs"}', encoding="utf-8")
    monkeypatch.chdir(made)
    return made


def _has(slot: ClaudeAccount, session: str, folder: Path, updated: int = 1, **more: Any) -> None:
    """The account has ``session`` in ``folder``, in the columns of 2.7.0 rlx reads."""
    row = {"id": session, "directory": str(folder), "time_updated": updated, **more}
    with closing(sqlite3.connect(slot.config_dir / "opencode.db")) as held, held:
        held.execute(
            "CREATE TABLE IF NOT EXISTS session_v2 (id text PRIMARY KEY, directory text NOT NULL, "
            "parent_id text, fork_session_id text, metadata text, time_updated integer NOT NULL, "
            "time_archived integer)"
        )
        marks = ", ".join("?" * len(row))
        held.execute(f"INSERT INTO session_v2 ({', '.join(row)}) VALUES ({marks})", [*row.values()])


def _by_hand(slot: ClaudeAccount, *words: str, **shell: str) -> tuple[AgentStart, dict[str, str]]:
    return service.by_hand(slot, [BINARY, *words], shell)


def _mine(env: dict[str, str]) -> dict[str, Any]:
    options: dict[str, Any] = json.loads(env[CONTENT])["plugins"][-1]["options"]
    return options


@pytest.mark.parametrize(
    ("words", "where", "more"),
    [
        ((), "", ()),
        (("--standalone",), "", ()),
        (("--auto", "--print-logs"), "", ("--auto", "--print-logs")),
        (("--log-level", "debug"), "", ("--log-level=debug",)),
        (("-p", "--fix it"), "", ()),
        ((".",), "", ()),
        (("sub", "--prompt=--fix it"), "sub", ()),
        (("--", "sub"), "sub", ()),
    ],
)
def test_a_window_by_hand_starts_in_rlxs_folder_and_works_in_the_persons(
    slot: ClaudeAccount, project: Path, words: Sequence[str], where: str, more: Sequence[str]
) -> None:
    start, env = _by_hand(slot, *words)
    own = opencode_start.own_folder(slot.config_dir)
    assert start.argv == [BINARY, "--standalone", *more, str(own)]
    assert (start.folder, start.works_in) == (own, project / where)
    mine = _mine(env)
    if "fix it" in " ".join(words):
        assert mine.pop("first") == "--fix it" and SESSION_ID.fullmatch(mine.pop("session"))
    assert mine == {"window": str(own), "folder": str(project / where), "hand": True}
    assert env[opencode_launch.FREE_MODELS_OFF] == "1", "it is not signed in to them"
    assert json.loads(env[WINDOW]) == opencode_launch.BY_HAND
    assert env[OFF] == "1", "nobody trusted it"

    # rlx's plugin is the account's copy, as a launch's is, and may run there.
    copy = opencode_copy.place(slot.config_dir)
    assert [each["package"] for each in json.loads(env[CONTENT])["plugins"]] == [str(copy)]
    held = json.loads((slot.config_dir / "opencode.json").read_text(encoding="utf-8"))["policies"]
    assert {"action": "plugin.use", "resource": str(copy), "effect": "allow"} in held
    assert (copy / "hand.js").is_file()


def test_a_window_by_hand_goes_on_with_a_session_where_that_works(
    slot: ClaudeAccount, project: Path, tmp_path: Path
) -> None:
    """And without that folder's settings where nobody trusted it, whatever this one's are."""
    other = (tmp_path / "other").resolve()
    other.mkdir()
    service.trust_everywhere(project, ask=lambda agent: None)
    assert OFF not in _by_hand(slot)[1]
    ids = [f"ses_{n}" for n in range(6)]
    _has(slot, ids[0], project, 1)
    _has(slot, ids[1], project, 2)
    _has(slot, ids[2], other, 9)
    _has(slot, ids[3], project, 9, parent_id=ids[1])
    _has(slot, ids[4], project, 9, time_archived=9)
    beside = '{"$opencode_experimental_side": true}'
    _has(slot, ids[5], project, 9, fork_session_id=ids[1], metadata=beside)

    for words, session, folder, off in (
        (("--continue",), ids[1], project, False),
        (("-c", "../other"), ids[2], other, True),
        (("--session", ids[0]), ids[0], project, False),
        (("-s", ids[2]), ids[2], other, True),
        (("--session=ses_new",), "ses_new", project, False),
        (("-c", "-p", "more"), ids[1], project, False),
    ):
        start, env = _by_hand(slot, *words)
        assert (start.argv[2:4], start.works_in) == (["--session", session], folder), words
        assert _mine(env)["folder"] == str(folder) and (OFF in env) is off, words
    assert "--session" not in _by_hand(slot, "-c", "sub")[0].argv, "none there: a new one"
    named = _by_hand(slot, "--session", "ses_new", "-p", "hello")
    assert "--session" not in named[0].argv and _mine(named[1])["session"] == "ses_new"


@pytest.mark.parametrize(
    ("words", "why"),
    [
        (("mini",), "every window in a folder of its own"),
        (("--auto", "mini"), "every window in a folder of its own"),
        (("--server", "http://127.0.0.1:4096"), "a server of its own"),
        (("--server=http://127.0.0.1:4096",), "a server of its own"),
        (("nowhere",), "nowhere is no folder, nor a command"),
        (("opencode.json",), "is no folder"),
        ((".", "sub"), "one folder at a time"),
        (("--model", "openai/gpt"), "no option --model"),
        (("--wizard",), "no option --wizard"),
        (("--auto", "models"), "models is no folder"),
        (("--session",), "--session needs a value"),
        (("--continue=yes",), "takes no value"),
        (("--session", "../project"), "is no session of opencode's"),
        (("--session", "ses_other", "."), "works in .*, not in"),
        (("--session", "ses_gone"), "which is not there"),
    ],
)
def test_what_a_window_cannot_be_had_with_is_refused_with_the_reason(
    slot: ClaudeAccount, project: Path, tmp_path: Path, words: Sequence[str], why: str
) -> None:
    (tmp_path / "other").mkdir()
    _has(slot, "ses_other", (tmp_path / "other").resolve())
    _has(slot, "ses_gone", tmp_path / "gone")
    with pytest.raises(ValueError, match=why):
        _by_hand(slot, *words)


@pytest.mark.parametrize(
    ("words", "why"),
    [
        (("mini",), "every window in a folder of its own"),
        (("sub",), "works in the folder it is started in"),
        (("--server", "http://127.0.0.1:4096"), "a server of its own"),
        (("run", "hello"), "one folder at a time"),
        (("--continue",), "use --session"),
        (("--session", "ses_other"), "start it there"),
    ],
)
def test_a_launch_is_held_to_the_same(
    slot: ClaudeAccount, project: Path, tmp_path: Path, words: Sequence[str], why: str
) -> None:
    (tmp_path / "other").mkdir()
    _has(slot, "ses_other", (tmp_path / "other").resolve())
    env = {"AISQUARE_ROLE": "coder"}
    argv = [BINARY, "--model", "openai/gpt", *words]
    with pytest.raises(ValueError, match=why):
        opencode_launch.finish(argv, env, home=slot.config_dir)


def test_a_command_opens_no_window_and_runs_where_it_belongs(
    slot: ClaudeAccount, project: Path, tmp_path: Path
) -> None:
    other = (tmp_path / "other").resolve()
    other.mkdir()
    _has(slot, "ses_here", project)
    _has(slot, "ses_there", other)
    service.trust_everywhere(project, ask=lambda agent: None)
    own = opencode_start.own_folder(slot.config_dir)
    for words, folder, off in (
        (("models",), project, False),
        (("run", "hello"), project, False),
        (("run", "-s", "ses_here", "hello"), project, False),
        (("run", "--session=ses_there", "hello"), project, True),
        (("serve",), project, True),
        (("acp",), project, True),
        (("auth", "list"), own, True),
        (("login",), own, True),
        (("--version",), own, True),
        (("--print-logs", "auth", "list"), own, True),
        (("--log-level", "debug", "--print-logs", "login"), own, True),
        (("--log-level=debug", "run", "hello"), project, False),
    ):
        start, env = _by_hand(slot, *words)
        assert start == AgentStart([BINARY, *words], folder, notes=start.notes), words
        assert (OFF in env) is off, words
        assert "plugins" not in json.loads(env.get(CONTENT, "{}")), words
        assert bool(start.notes) is (off and folder == project), words
    with pytest.raises(ValueError, match="--help"):
        _by_hand(slot, "--help", ".")


def test_what_the_persons_shell_says_for_opencode_stays(slot: ClaudeAccount, project: Path) -> None:
    said = {"theme": "mine", "plugins": ["theirs"]}
    window = {"mouse": False, "session": {"tps": True}}
    _, env = _by_hand(slot, **{CONTENT: json.dumps(said), WINDOW: json.dumps(window)})
    held = json.loads(env[CONTENT])
    assert (held["theme"], held["plugins"][0], len(held["plugins"])) == ("mine", "theirs", 2)
    assert json.loads(env[WINDOW]) == {
        "mouse": False,
        "session": {"tps": True, "new_location": "inherit"},
        "tabs": {"mode": "off"},
    }
    for name in (CONTENT, WINDOW):
        with pytest.raises(ValueError, match=f"{name} .* not a JSON object"):
            _by_hand(slot, **{name: "{ // mine"})


def test_the_folder_a_window_starts_in_holds_nothing(slot: ClaudeAccount, project: Path) -> None:
    """What a person's file manager leaves there stops no start, nor does it come into one."""
    first = opencode_start.own_folder(slot.config_dir)
    assert _by_hand(slot)[0].folder == first
    (first / ".DS_Store").write_text("", encoding="utf-8")
    (slot.config_dir / "window-2").write_text("a file", encoding="utf-8")
    second = _by_hand(slot)[0].folder
    assert second == first.with_name("window-3") and [e.name for e in second.iterdir()] == [".git"]
    assert (first / ".DS_Store").exists()
    (first / ".DS_Store").unlink()
    assert _by_hand(slot)[0].folder == first
    for each, own in ((first, True), (second, True), (slot.config_dir, False), (project, False)):
        assert opencode_start.is_own(each, slot.config_dir) is own


# --- the commands of rlx's that become it ---------------------------------------------------------


@pytest.fixture
def became(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[tuple[Path, list[str]]]]:
    """An opencode on PATH that says its version, and each start of it: its folder and line."""
    at = tmp_path / "bin" / AGENT
    at.parent.mkdir()
    at.write_text("#!/bin/sh\necho 2.7.0\n", encoding="utf-8")
    at.chmod(0o755)
    monkeypatch.setenv("PATH", f"{at.parent}{os.pathsep}{os.environ['PATH']}")
    ran: list[tuple[Path, list[str]]] = []

    def become(binary: str, argv: list[str], env: dict[str, str]) -> None:
        assert Path(binary).name == AGENT
        ran.append((Path.cwd(), argv))

    monkeypatch.setattr(accounts_cli, "_exec", become)
    monkeypatch.setattr(launch_cli, "_exec", become)
    monkeypatch.setattr(os, "execvpe", become)
    before = Path.cwd()
    yield ran
    os.chdir(before)


@pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")
@pytest.mark.parametrize(
    "command",
    [
        ("accounts", "run", "SLOT"),
        ("launch", "coder", "--account", "SLOT"),
        ("team", "spawn", "coder", "--agent", AGENT, "--exec"),
    ],
)
def test_each_command_of_rlxs_starts_it_in_its_own_folder(
    slot: ClaudeAccount,
    project: Path,
    became: list[tuple[Path, list[str]]],
    monkeypatch: pytest.MonkeyPatch,
    command: Sequence[str],
) -> None:
    own = opencode_start.own_folder(slot.config_dir)
    if command[0] == "team":
        monkeypatch.setenv(opencode_launch.HOME_VAR, str(slot.config_dir))
    words = [f"{AGENT}:{slot.slot}" if word == "SLOT" else word for word in command]
    result = CliRunner().invoke(app, words)
    assert (result.exit_code, len(became)) == (0, 1), result.output
    [(folder, argv)] = became
    assert (folder, argv[1], argv[-1]) == (own, "--standalone", str(own))
    said = " ".join(result.output.split())
    assert "opencode.json: opencode reads a project's own settings only once" in said
