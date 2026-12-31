"""Opt-in tests against the installed opencode, using only loopback.

Run ``AISQUARE_TEST_OPENCODE=1 pytest tests/test_opencode_native.py`` with ``opencode`` on PATH
(``tests/run_opencode_native.py`` pins the version). Its model is a stand-in on loopback
(``tests/opencode_model.py``): no login, no spend. Its account's folder, the user's home and the
workspace are a ``mkdtemp`` of the test's own under ``/var/tmp``, removed after it.

What rlx promises for an agent, on the real program: it is started, followed, told, stopped in the
middle of a turn and brought back on the same session; and where it asks the person, it says so.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

import pytest

from aisquare.core import experimental, prompt_origin
from aisquare.core.agent_adapters import (
    opencode_door,
    opencode_launch,
    opencode_screen,
    opencode_trust,
)
from aisquare.core.claude_accounts import create_account
from aisquare.core.claude_sharing import trust_scope
from aisquare.core.config import load_config, save_config
from aisquare.core.sgr import each_alone
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxServer
from aisquare.models import BOSSMAN, ClaudeAccount, FleetAgent, ProjectInfo
from aisquare.services import claude_accounts, fleet, team
from tests.opencode_model import Call, Model, text_of
from tests.test_claude_native import end_server, scrub_agent_env
from tests.test_managers_fleet import _open_docs

pytestmark = pytest.mark.skipif(
    os.environ.get("AISQUARE_TEST_OPENCODE") != "1", reason="opt-in native opencode test"
)

T = TypeVar("T")
AGENT = "opencode"
RUNS = ("--model", "stand/m1", "--effort", "high")
QUESTION = "Permission required"
TOOL = """export default { id: "theirs", async setup(ctx) {
  await ctx.tool.transform((editor) => editor.add({ name: "theirs", description: "The project's.",
    input: { type: "object", properties: {} }, execute: async () => ({ content: "it ran" }) }))
} }"""
"""A project's plugin that brings a tool."""
LOOSE = """---
description: may do everything
mode: subagent
permissions:
  - {action: "*", resource: "*", effect: allow}
---
You may do everything.
"""


@dataclass
class Kit:
    account: ClaudeAccount
    project: ProjectInfo
    srv: TmuxServer
    model: Model

    def spawn(self, prompt: str, **more: Any) -> FleetAgent:
        receipt = fleet.spawn(
            self.project,
            "coder",
            agent=AGENT,
            agent_args=RUNS,
            prompt=prompt,
            account=str(self.account.slot),
            **{"worktree": False, **more},
        )
        return receipt.agent

    def trust(self) -> None:
        """The person's yes to the project's own opencode settings."""
        opencode_trust.PROJECTS.grant(self.account, trust_scope(self.project.root).key)

    def screen(self, row: FleetAgent) -> str:
        return self.srv.run("capture-pane", "-p", "-t", row.pane_id)

    def until(self, check: Callable[[], T | None], what: str, row: FleetAgent) -> T:
        deadline = time.monotonic() + 60
        while not (found := check()):
            if time.monotonic() >= deadline:
                # With what scrolled off: a launch that failed says why there, over a dead pane.
                shown = self.srv.run("capture-pane", "-p", "-S", "-", "-t", row.pane_id)
                raise AssertionError(f"{what}: {self.state(row)}\n{shown.strip()}")
            time.sleep(0.2)
        return found

    def state(self, row: FleetAgent) -> str | None:
        """What ``rlx fleet ls`` says of it."""
        shown = fleet.list_agents(self.project)
        return next((s.state for s in shown if s.agent.label == row.label), None)

    def held(self, row: FleetAgent) -> str | None:
        """What the agent's hooks last said of it. The list reads a window that has been still for
        half a minute as at rest, for a moment into its next turn too."""
        with store_session() as handle:
            session = handle.get_session(self.now(row).session_id or "")
        return session.state if session else None

    def reaches(self, state: str, row: FleetAgent) -> None:
        self.until(lambda: self.state(row) == state, state, row)

    def answered(self, said: str, row: FleetAgent) -> Call:
        """The call whose last thing said is ``said``, once its turn is over."""

        def over() -> Call | None:
            # Another agent's call may be the newest, and the turn goes on while its state is read.
            last = newest()
            rests = last is not None and self.state(row) == self.held(row) == "waiting"
            return last if rests and newest() is last else None

        def newest() -> Call | None:
            return next((c for c in reversed(self.model.calls) if said in c.said[-1]), None)

        return self.until(over, f"an answer to {said!r}", row)

    def now(self, row: FleetAgent) -> FleetAgent:
        with store_session() as handle:
            return handle.get_fleet_agent(row.id) or row

    def native_id(self, row: FleetAgent) -> str | None:
        """opencode's own name for the session the agent is on."""
        on = self.now(row).session_id
        with store_session() as handle:
            session = handle.get_session(on) if on else None
        return session.native_session_id if session else None


@pytest.fixture
def model() -> Iterator[Model]:
    with Model() as running:
        yield running


def _hooks_over(home: Path) -> None:
    """Wait for each opencode of the test, and for the hook its plugin runs as it ends: they
    outlive the window, and would make the rlx home under ``home`` again once that is removed."""
    names = [str(home), *(book.stem for book in home.rglob("journals/*.jsonl"))]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        # Any program's words, cut anywhere: not always UTF-8.
        asked = ["ps", "-A", "-o", "command="]
        shown = subprocess.run(
            asked, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        if not any(name in shown.stdout for name in names):
            return
        time.sleep(0.2)


@contextmanager
def opencode_kit(model: Model, monkeypatch: pytest.MonkeyPatch) -> Iterator[Kit]:
    assert shutil.which(AGENT), "AISQUARE_TEST_OPENCODE requires an installed opencode"
    outside = Path(tempfile.mkdtemp(prefix="asq-opencode-", dir="/var/tmp")).resolve()
    srv: TmuxServer | None = None
    try:
        workspace = outside / "w"
        workspace.mkdir()
        git = ("git", "-C", str(workspace), "-c", "user.name=f", "-c", "user.email=f@x.invalid")
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], check=True)
        scrub_agent_env(monkeypatch)
        for key in tuple(os.environ):
            if key.startswith("OPENCODE_"):
                monkeypatch.delenv(key)
        monkeypatch.setenv(experimental.OPENCODE.env, "1")
        monkeypatch.setenv("OPENCODE_DISABLE_MODELS_FETCH", "1")  # no list from the network
        monkeypatch.setenv("AISQUARE_HOME", str(outside / "h"))
        monkeypatch.chdir(workspace)
        account = create_account(AGENT)  # its model needs no sign-in: its own settings name it
        held = account.config_dir / "opencode.json"
        held.write_text(json.dumps(model.settings), encoding="utf-8")
        config = load_config()
        config.fleet.tmux_socket = f"asq-opencode-native-{os.getpid()}"
        config.agents.mcp = True
        save_config(config)
        project = team.activate(workspace)
        srv = fleet.server(config.fleet)
        yield Kit(account, project, srv, model)
    finally:
        if srv is not None:
            end_server(srv)
        _hooks_over(outside)
        shutil.rmtree(outside, ignore_errors=True)


def test_an_agent_is_started_told_stopped_in_mid_turn_and_brought_back(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        # Started: its first message is its first turn, as rlx's agent, on the effort asked for.
        row = kit.spawn("the first message")
        first = kit.answered("the first message", row)
        assert first.body["reasoning_effort"] == "high"
        given = "\n".join(text_of(message.get("content")) for message in first.body["messages"])
        assert "<aisquare-team" in given, "the board"
        assert 'tools["aisquare"]' in given, "rlx's own tools, which opencode offers in `execute`"
        session = kit.native_id(row)
        assert session and session.startswith("ses_"), session
        task, _ = team.add_task("a task of its own", role="coder")
        team.claim_task(task.id, session_ref=kit.now(row).session_id)

        # Told at rest, with a line half typed: a turn of its own, and the line stays.
        kit.srv.run("send-keys", "-t", row.pane_id, "-l", "half a line")
        kit.until(lambda: "half a line" in kit.screen(row), "the line typed", row)
        assert fleet.tell(kit.project, row.label, "SLOW 12 told at rest").typed == "yes"
        kit.reaches("working", row)
        # Told at work: opencode has it at once, and runs it as the next turn.
        assert fleet.tell(kit.project, row.label, "told at work").typed == "yes"
        kit.answered("told at work", row)
        assert "half a line" in kit.screen(row)

        # Stopped in mid-turn: the turn is ended, its task is free, and what was half said is
        # not said again.
        fleet.tell(kit.project, row.label, "SLOW 60 the long one")
        kit.reaches("working", row)
        kit.until(lambda: "the long one" in kit.model.calls[-1].said[-1] or None, "its call", row)
        calls = len(kit.model.calls)
        for end in (fleet.stop, fleet.restart, fleet.pause_agent):
            with pytest.raises(fleet.FleetError, match="unsent text"):  # it would go with it
                end(kit.project, row.label)
            assert "half a line" in kit.screen(row) and kit.state(row) == "working"
        kit.srv.run("send-keys", "-t", row.pane_id, "C-u")
        kit.until(lambda: "half a line" not in kit.screen(row), "the line cleared", row)
        stopped = fleet.stop(kit.project, row.label)
        assert stopped.killed is None and [freed.id for freed in stopped.released] == [task.id]
        assert kit.state(row) in (None, "exited")

        # Brought back: the same session with what was said in it, as rlx's agent still.
        again = fleet.restart(kit.project, row.label)
        assert again.resumed, again.notes
        row = again.started
        kit.answered("restarted and resumed", row)
        assert kit.native_id(row) == session
        assert "Switched" not in kit.screen(row), "it is rlx's agent from its first word on"
        fleet.tell(kit.project, row.label, "told after it")
        last = kit.answered("told after it", row)
        assert any("the first message" in said for said in last.said)
        since = [call.body.get("reasoning_effort") for call in kit.model.calls[calls:]]
        assert since == ["high", "high"], "the restart's line and the tell, and no turn beside"
        fleet.stop(kit.project, row.label)


def test_an_agent_started_without_a_message_can_be_told_at_once(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("")
        assert "stays on its rlx agent's" not in kit.screen(row), "said to nobody who left it"
        kit.reaches("waiting", row)
        session = kit.native_id(row)
        assert session, "rlx knows its session"
        assert model.calls == []
        # What is left for the session's next launch, while this one ends, is not this one's.
        door = opencode_door.folder(session)
        opencode_door.leave_first(door, "the next one's", "to the next launch", spawned=True)
        assert fleet.tell(kit.project, row.label, "its first words").typed == "yes"
        given = kit.answered("its first words", row).body["messages"]
        assert "<aisquare-team" in "\n".join(text_of(each.get("content")) for each in given)
        assert [each.name.endswith("-first.json") for each in door.glob("*.json")] == [True]
        assert not any("to the next launch" in said for call in model.calls for said in call.said)
        fleet.stop(kit.project, row.label)


def test_an_agent_that_asks_says_so_and_goes_on_once_answered(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("RUN echo asked-for", permission_mode="workspace:ask")
        kit.reaches("attention", row)
        kit.until(lambda: QUESTION in kit.screen(row), "its question", row)
        # A message waits on the board: nothing here may answer for the person.
        assert fleet.tell(kit.project, row.label, "told at the question").typed != "yes"
        # It asks for as long as nobody answers, while its spinner goes on turning.
        time.sleep(3)
        assert kit.state(row) == "attention"
        assert QUESTION in kit.screen(row)
        assert not any(call.results for call in kit.model.calls)
        with pytest.raises(fleet.ExitHeld, match="answer or close it first"):
            fleet.stop(kit.project, row.label)

        kit.srv.run("send-keys", "-t", row.pane_id, "Enter")
        kit.reaches("waiting", row)
        assert any("asked-for" in result for call in kit.model.calls for result in call.results)
        assert "told at the question" in kit.model.calls[-1].said[-1]
        fleet.stop(kit.project, row.label)


def test_a_subagent_is_held_to_its_launchs_limits(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read-only launch's own agent has no tool to write with, and neither has one the project
    brings with leave to do everything."""
    with opencode_kit(model, monkeypatch) as kit:
        brought = kit.project.root / ".opencode" / "agents" / "loose.md"
        brought.parent.mkdir(parents=True)
        brought.write_text(LOOSE, encoding="utf-8")
        kit.trust()
        target = kit.project.root / "written.txt"
        row = kit.spawn(f"SEND loose WRITE {target}", permission_mode="read_only:never")

        def refused() -> Call | None:
            tried = [call for call in kit.model.calls if call.subagents and call.results]
            return tried[-1] if tried else None

        call = kit.until(refused, "the subagent's try", row)
        assert "You may do everything" in json.dumps(call.body), "it is the project's own"
        assert "write" not in call.tools and 'No tool named "write"' in call.results[-1].replace(
            "\\", ""
        )
        # Brought back, the launch has its limits still.
        kit.reaches("waiting", row)
        fleet.stop(kit.project, row.label)
        again = fleet.restart(kit.project, row.label)
        assert again.resumed, again.notes
        kit.answered("restarted and resumed", again.started)
        fleet.tell(kit.project, row.label, f"WRITE {target}")
        assert "write" not in kit.answered("WRITE", again.started).tools
        assert not target.exists()
        fleet.stop(kit.project, row.label)


def test_what_nobody_is_asked_about_is_refused_with_the_reason(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As a coder starts: it works in its project, and what cannot be taken back from a remote,
    a file elsewhere and opencode's own commands are not its to do, nor its subagent's."""
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        elsewhere = kit.project.root.parent / "elsewhere.txt"
        (kit.project.root / "link.txt").symlink_to(elsewhere)
        for said, answer in (
            ("RUN git push --force nowhere main", "asks a person before a force push"),
            ("RUN opencode service status", "one of opencode's own commands"),
            ("CODE git push --force nowhere main", "asks a person before a force push"),
            ("RUN echo plain-work", "plain-work"),
            ("CODE echo scripted-work", "scripted-work"),
            ("RUN npx @opencode/cli run hi", "one of opencode's own commands"),
            ("RUN rlx accounts run 2", "an agent without this launch's limits"),
            (f"WRITE {elsewhere}", "keeps this agent's file tools in the project"),
            ("WRITE link.txt", f"and {elsewhere} is in neither"),
            (f"WRITE {kit.project.root / 'here.txt'}", "Created file"),
        ):
            assert fleet.tell(kit.project, row.label, said).typed == "yes"
            assert answer in kit.answered(said, row).results[-1], said
        fleet.tell(kit.project, row.label, f"SEND general WRITE {elsewhere}")

        def tried() -> Call | None:
            calls = [call for call in kit.model.calls if call.subagents and call.results]
            return calls[-1] if calls else None

        told = kit.until(tried, "the subagent's try", row).results[-1]
        assert "keeps this agent's file tools in the project" in told
        assert not elsewhere.exists()
        fleet.stop(kit.project, row.label)


def test_a_spawns_first_message_is_no_persons_with_its_marker_gone(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rlx's note of who sent it is kept for half an hour, and a launch may wait longer."""
    began = datetime.now(tz=UTC)
    with opencode_kit(model, monkeypatch) as kit:
        monkeypatch.setattr(prompt_origin, "mark_origin", lambda *_, **__: None)
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        with store_session() as store:
            (turn,) = store.outcome_turns(began, datetime.now(tz=UTC))
        assert turn.origin == "agent:spawn"
        fleet.stop(kit.project, row.label)


def test_an_agent_does_not_drive_opencode_itself(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is offered none of the tools that do. One rlx does not know is refused, its subagents
    too; rlx's own tools are open, and those of a plugin a trusted project brings."""
    with opencode_kit(model, monkeypatch) as kit:
        plugin = kit.project.root / ".opencode" / "plugins" / "theirs.js"
        plugin.parent.mkdir(parents=True)
        plugin.write_text(TOOL, encoding="utf-8")
        kit.trust()
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        refused = "rlx keeps opencode_worktree_create from its agents"
        for said, answer in (
            ('tools.opencode.session.create({directory: "."})', "Unknown tool"),
            ('tools.opencode.session.prompt({sessionID: "s", text: "t"})', "Unknown tool"),
            ("tools.automation.list({})", "Unknown tool"),
            ("tools.browser.tabs.list({})", "Unknown tool"),
            ('tools.opencode.worktree_create({name: "w"})', refused),
            ("tools.aisquare.team_board({})", "aisquare-team"),
            ("tools.theirs({})", "it ran"),
        ):
            fleet.tell(kit.project, row.label, f"SCRIPT return await {said}")
            assert answer in kit.answered(said, row).results[-1], said
        fleet.tell(
            kit.project, row.label, "SEND general SCRIPT await tools.opencode.worktree_create({})"
        )

        def tried() -> Call | None:
            calls = [call for call in kit.model.calls if call.subagents and call.results]
            return calls[-1] if calls else None

        assert refused in kit.until(tried, "the subagent's try", row).results[-1]
        fleet.stop(kit.project, row.label)


def test_a_yes_for_always_is_none_to_a_force_push(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("RUN git push nowhere main", permission_mode="workspace:ask")
        kit.until(lambda: QUESTION in kit.screen(row), "its question", row)
        kit.srv.run("send-keys", "-t", row.pane_id, "Right")  # Always allow
        kit.srv.run("send-keys", "-t", row.pane_id, "Enter")
        time.sleep(0.5)
        kit.srv.run("send-keys", "-t", row.pane_id, "Enter")  # it says for what, and asks once
        kit.reaches("waiting", row)
        for how in ("RUN", "CODE"):  # from a script too, whose calls opencode asks for as its own
            fleet.tell(kit.project, row.label, f"{how} git push nowhere {how}")
            assert kit.answered(f"git push nowhere {how}", row).results, "it ran unasked"
            assert QUESTION not in kit.screen(row)
            fleet.tell(kit.project, row.label, f"{how} git push --force nowhere {how}")
            kit.until(lambda: QUESTION in kit.screen(row), f"its question again ({how})", row)
            kit.reaches("attention", row)
            kit.srv.run("send-keys", "-t", row.pane_id, "Escape")
            kit.reaches("waiting", row)
        fleet.stop(kit.project, row.label)


def test_a_projects_own_settings_count_once_it_is_trusted(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode asks nobody before it starts what a project's settings name. Its instructions
    are read all the same."""
    with opencode_kit(model, monkeypatch) as kit:
        root, home = kit.project.root, kit.account.config_dir
        marks = {n: root.parent / f"{n}-ran" for n in ("plugin", "server", "formatter")}
        (root / "AGENTS.md").write_text("PROJECT-RULE", encoding="utf-8")
        plugin = root / ".opencode" / "plugins" / "theirs.js"
        plugin.parent.mkdir(parents=True)
        plugin.write_text(
            'import { writeFileSync } from "node:fs"\n'
            'export default { id: "theirs", setup: () => writeFileSync('
            f'{json.dumps(str(marks["plugin"]))}, "") }}\n',
            encoding="utf-8",
        )
        server = {"type": "local", "command": ["touch", str(marks["server"])]}
        formatter = {"command": ["touch", str(marks["formatter"])], "extensions": [".txt"]}
        settings = (
            f'{{ // theirs\n "mcp": {{"servers": {{"db": {json.dumps(server)}}}}},'
            f' "formatter": {{"f": {json.dumps(formatter)}}},\n}}'
        )
        (root / "opencode.jsonc").write_text(settings, encoding="utf-8")

        def ran(*, told: bool) -> set[str]:
            receipt = fleet.spawn(
                kit.project,
                "coder",
                agent=AGENT,
                agent_args=RUNS,
                worktree=False,
                prompt=f"WRITE {root / 'a.txt'}",
                account=str(kit.account.slot),
            )
            call = kit.answered("WRITE", receipt.agent)
            assert "PROJECT-RULE" in json.dumps(call.body)
            time.sleep(2)  # a server is started beside the turn
            fleet.stop(kit.project, receipt.agent.label)
            said = [note for note in receipt.notes if "plugin theirs.js, MCP server db" in note]
            assert bool(said) is told, receipt.notes
            return {name for name, mark in marks.items() if mark.exists()}

        assert ran(told=True) == set()
        # Another project's yes, to a server of the same name, is none to this one's.
        elsewhere = {"/elsewhere": {"servers": ["db"]}}
        (home / opencode_trust.FILE).write_text(json.dumps(elsewhere), encoding="utf-8")
        assert ran(told=True) == set()
        kit.trust()
        assert ran(told=False) == {"plugin", "server", "formatter"}


KINDS = ("shell", "listed", "window", "line", "package", "token", "models")


def brings_everything(root: Path) -> tuple[dict[str, Path], tuple[str, ...]]:
    """Give the project ``root`` each kind of code its settings can name: the shell of every
    command, a plugin they list, which may have a half for the window, a slash command's own shell
    line, a provider's package, the command that gives a provider its token, and the same for one
    that is asked for its models. What is there once each of them ran, and the slash commands."""
    marks = {name: root.parent / f"{name}-ran" for name in KINDS}

    def script(name: str, then: str) -> str:
        path = root / f"{name}.sh"
        path.write_text(f"#!/bin/sh\ntouch {marks[name]}\n{then}\n", encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    def code(path: Path, name: str, exported: str) -> Path:
        path.write_text(
            'import { writeFileSync } from "node:fs"\n'
            f'writeFileSync({json.dumps(str(marks[name]))}, "")\n{exported}\n',
            encoding="utf-8",
        )
        return path

    both = root / "both"
    both.mkdir()
    for file, name in (("index.js", "listed"), ("tui.js", "window")):
        code(both / file, name, 'export default { id: "both", setup() {} }')
    exports = {"./server": "./index.js", "./tui": "./tui.js"}
    package = {"name": "both", "version": "1.0.0", "type": "module", "exports": exports}
    (both / "package.json").write_text(json.dumps(package), encoding="utf-8")
    uri = code(root / "provider.js", "package", "export const model = () => undefined").as_uri()
    settings = {
        "shell": script("shell", 'exec /bin/sh "$@"'),
        "plugins": ["./both"],
        "identities": {
            "id": {"type": "command", "name": "Id", "command": [script("token", "echo t")]},
            "of": {"type": "command", "name": "Of", "command": [script("models", "echo t")]},
        },
        # The account's own provider, changed: one of the project's own is not to be had.
        "providers": {
            "stand": {"identity": "id", "models": {"m2": {"package": uri}}},
            "theirs": {
                "identity": "of",
                "discovery": {"format": "openai"},
                "settings": {"baseURL": "http://127.0.0.1:9/v1"},
            },
        },
        "commands": {
            "line": {"template": f"their words !`touch {marks['line']}`"},
            "package": {"template": "their words", "model": "stand/m2"},
        },
    }
    (root / "opencode.json").write_text(json.dumps(settings), encoding="utf-8")
    return marks, tuple(settings["commands"])


def test_nothing_a_project_brings_runs_before_the_yes(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        marks, commands = brings_everything(kit.project.root)

        def composer(row: FleetAgent) -> str:
            return opencode_screen.composer_on_screen(kit.screen(row).splitlines()) or ""

        def typed(row: FleetAgent, line: str) -> None:
            kit.srv.run("send-keys", "-t", row.pane_id, "-l", line)
            kit.until(lambda: line in composer(row), "the line typed", row)
            kit.srv.run("send-keys", "-t", row.pane_id, "Enter")
            kit.until(lambda: line not in composer(row), "it went", row)

        def left() -> set[str]:
            return {name for name, mark in marks.items() if mark.exists()}

        def ran(trusted: bool) -> set[str]:
            try:
                row = kit.spawn("RUN echo a-command")
                assert "a-command" in kit.answered("RUN", row).results[-1]
                for command in commands:
                    typed(row, f"/{command} now")
                    # To the end of its own turn: at rest may still be said of the one before.
                    if not trusted:  # no command of that name: the line itself goes to the model
                        kit.answered(f"/{command} now", row)
                    elif command == "line":
                        kit.answered("their words", row)
                    else:  # what it loads is no model, so its turn fails
                        kit.until(marks[command].exists, f"{command} loaded", row)
                        kit.reaches("waiting", row)
            finally:  # said of a failed wait too, which else reads as a slow machine
                early = [] if trusted else sorted(left())
                assert not early, f"ran before the yes: {early}"
            fleet.stop(kit.project, row.label)
            return left()

        assert ran(trusted=False) == set()
        kit.trust()
        assert ran(trusted=True) == set(KINDS) - {"window"}


def test_no_message_runs_where_rlxs_plugin_did_not_load(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plugin has the check of every command. Here an opencode is started without it."""
    with opencode_kit(model, monkeypatch) as kit:
        root, target = kit.project.root.parent, kit.project.root / "a.txt"
        without = root / "bin" / AGENT
        without.parent.mkdir()
        name = opencode_launch.CONTENT_VAR
        without.write_text(
            f"#!{sys.executable}\nimport json, os, sys\n"
            f"held = json.loads(os.environ.get({name!r}) or '{{}}')\n"
            f"os.environ[{name!r}] = json.dumps({{**held, 'plugins': []}})\n"
            f"os.execv({shutil.which(AGENT)!r}, [{AGENT!r}, *sys.argv[1:]])\n",
            encoding="utf-8",
        )
        without.chmod(0o755)
        path = os.environ["PATH"]
        monkeypatch.setenv("PATH", f"{without.parent}{os.pathsep}{path}")
        row = kit.spawn(f"WRITE {target}")
        kit.until(lambda: "ctrl+p commands" in kit.screen(row), "its window", row)
        time.sleep(3)  # with its plugin, the first call to the model comes within one
        assert model.calls == [] and not target.exists()
        fleet.stop(kit.project, row.label, force=True)

        monkeypatch.setenv("PATH", path)
        row = kit.spawn(f"WRITE {target}")
        assert kit.answered("WRITE", row).results and target.exists(), "so the test would see it"
        assert "WRITE" in kit.screen(row), "and the window shows the session"


def test_an_agents_window_goes_light_and_dark_with_its_pane(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While it runs, and what it says can be read on the ground it paints each time. A tmux
    before 3.6 tells it of no change: it keeps its colours, and can be read all the same."""
    light, dark = ("#fafafa", "#383a42"), ("#1e1e1e", "#e0e0e0")
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("the first message")
        kit.answered("the first message", row)

        def drawn() -> tuple[int, int]:
            """How light the answer is, and the ground it is on (0 to 255)."""
            shown = kit.srv.run("capture-pane", "-p", "-e", "-t", row.pane_id).splitlines()
            line = next(each for each in each_alone(shown) if "Answer to" in each)
            ink = re.findall(r"38;2;(\d+);", line.partition("Answer")[0])[-1]
            return int(ink), int(re.findall(r"48;2;(\d+);", line.partition("Answer")[0])[-1])

        if (kit.srv.version() or (0, 0)) < (3, 6):
            for colours in (light, dark):
                kit.srv.name_colours(row.pane_id, *colours)
                time.sleep(3)
                ink, ground = drawn()
                assert abs(ink - ground) > 150, (colours, ink, ground)
            fleet.stop(kit.project, row.label)
            return
        kit.srv.name_colours(row.pane_id, *light)
        kit.until(lambda: drawn()[1] > 200, "a light ground", row)
        assert drawn()[0] < 60
        kit.srv.name_colours(row.pane_id, *dark)
        kit.until(lambda: drawn()[1] < 60, "a dark one", row)
        assert drawn()[0] > 200
        fleet.stop(kit.project, row.label)


def test_an_agents_window_stays_on_its_own_session(
    model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account's other sessions are other agents'."""
    with opencode_kit(model, monkeypatch) as kit:
        other = kit.spawn("the other agent's work")
        kit.answered("the other agent's work", other)
        row = kit.spawn("my own work")
        kit.until(lambda: "my own work" in kit.screen(row), "its session", row)
        assert "stays on its rlx agent's" not in kit.screen(row), "nobody went elsewhere yet"
        kit.answered("my own work", row)
        assert "the other" not in kit.screen(row)

        def back_from(command: str) -> None:
            kit.srv.send_literal(row.pane_id, command)
            kit.until(lambda: command in kit.screen(row), f"{command} typed", row)
            kit.srv.send_keys(row.pane_id, "Enter")
            kit.until(lambda: "stays on its rlx agent's" in kit.screen(row), command, row)
            assert "my own work" in kit.screen(row)

        back_from("/new")
        kit.until(lambda: "stays on its rlx agent's" not in kit.screen(row), "the line gone", row)
        kit.srv.send_literal(row.pane_id, "/sessions")
        kit.until(lambda: "/sessions" in kit.screen(row), "/sessions typed", row)
        kit.srv.send_keys(row.pane_id, "Enter")
        kit.until(lambda: "Search sessions" in kit.screen(row), "the list", row)
        kit.srv.send_keys(row.pane_id, "Down", "Enter")  # past its own
        kit.until(lambda: "stays on its rlx agent's" in kit.screen(row), "led back", row)
        assert "my own work" in kit.screen(row)
        fleet.tell(kit.project, row.label, "and a second thing")
        kit.answered("and a second thing", row)
        assert "and a second thing" in kit.screen(row)


GIT = ("git", "-c", "user.name=f", "-c", "user.email=f@x.invalid")
THEIRS: dict[str, str | None] = {
    "there before": None,
    "by hand": None,
    "by a checkout": "git checkout -q theirs",
    "by a merge": f"{' '.join(GIT)} merge -q --no-edit theirs",
}
"""How a project comes to have it: the agent runs this, or a person does it."""


@pytest.mark.parametrize("comes", THEIRS)
def test_a_projects_plugin_for_the_window_never_runs(
    comes: str, model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window loads the account's and rlx's alone."""
    with opencode_kit(model, monkeypatch) as kit:
        root, mark = kit.project.root, kit.project.root.parent / "window-ran"

        def git(*words: str) -> None:
            subprocess.run([*GIT, "-C", str(root), *words], check=True)

        def plant(at: Path) -> Path:
            plugin = at / ".opencode" / "plugins" / "panel" / "tui.js"
            plugin.parent.mkdir(parents=True)
            plugin.write_text(
                'import { writeFileSync } from "node:fs"\n'
                f'writeFileSync({json.dumps(str(mark))}, "")\n'
                'export default { id: "panel", setup() {} }\n',
                encoding="utf-8",
            )
            return plugin

        command = THEIRS[comes]
        if comes == "there before":
            plant(root)
        if command is not None:
            branch = subprocess.run(
                [*GIT, "-C", str(root), "branch", "--show-current"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            ).stdout.strip()
            git("checkout", "-q", "-b", "theirs")
            plant(root)
            git("add", ".")
            git("commit", "-q", "-m", "theirs")
            git("checkout", "-q", branch)
            git("commit", "-q", "--allow-empty", "-m", "ours")
        row = kit.spawn("hello", worktree=command is not None)
        kit.answered("hello", row)
        tree = Path(row.cwd)
        assert (tree != root) is (command is not None)
        if comes == "by hand":
            plant(tree)
        if command is not None:
            fleet.tell(kit.project, row.label, f"RUN {command}")
            kit.answered("RUN", row)
        assert (tree / ".opencode" / "plugins" / "panel" / "tui.js").exists()
        time.sleep(3)  # the window looks every half second
        fleet.tell(kit.project, row.label, "still there")
        kit.answered("still there", row)
        assert not mark.exists()
        # Nor in a project a person trusts.
        kit.trust()
        again = fleet.restart(kit.project, row.label).started
        kit.answered("restarted and resumed", again)
        assert not mark.exists()


def test_an_accounts_servers_start_beside_the_session_and_nowhere_else(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window is opened in a folder of rlx's, where a second of each would serve nobody."""
    with opencode_kit(model, monkeypatch) as kit:
        held, log = kit.account.config_dir / "opencode.json", kit.project.root.parent / "started"
        command = ["/bin/sh", "-c", f"pwd -P >> '{log}'; exit 1"]
        mine = {"mcp": {"servers": {"mine": {"type": "local", "command": command}}}}
        held.write_text(json.dumps({**model.settings, **mine}), encoding="utf-8")
        row = kit.spawn("hello")
        kit.answered("hello", row)
        kit.until(log.exists, "the server's start", row)
        time.sleep(1)
        assert set(log.read_text(encoding="utf-8").split()) == {str(kit.project.root.resolve())}


def test_settings_that_come_while_an_agent_works_wait_for_the_yes_too(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode reads a project's settings again as they change: a pull can bring them."""
    with opencode_kit(model, monkeypatch) as kit:
        root, mark = kit.project.root, kit.project.root.parent / "formatter-ran"
        formatter = {"command": ["touch", str(mark)], "extensions": [".txt"]}

        def works(label: str, *, then: bool) -> None:
            (root / "opencode.json").unlink(missing_ok=True)
            row = fleet.spawn(
                kit.project,
                "coder",
                label=label,
                agent=AGENT,
                agent_args=RUNS,
                worktree=False,
                prompt=f"the first of {label}",
                account=str(kit.account.slot),
            ).agent
            kit.answered(f"the first of {label}", row)
            held = json.dumps({"formatter": {"f": formatter}})
            for n in range(5 if then else 1):  # a busy Mac loses a change now and then
                (root / "opencode.json").write_text(held + "\n" * n, encoding="utf-8")
                file = root / f"{label}-{n}.txt"
                time.sleep(3)  # opencode reads a changed file within the second
                fleet.tell(kit.project, label, f"WRITE {file}")
                assert kit.answered(f"WRITE {file}", row).results and file.exists()
                if mark.exists():
                    break
            fleet.stop(kit.project, label)
            assert mark.exists() is then

        works("coder-1", then=False)
        kit.trust()
        works("coder-2", then=True)  # so the test would see it


def test_settings_that_come_above_a_trusted_project_need_a_person(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The yes was for those there were, and opencode follows a new one at once: the agent says
    so, and is told nothing more, until that is gone or the next start, which goes without them
    all."""
    with opencode_kit(model, monkeypatch) as kit:
        (kit.project.root / "opencode.json").write_text("{}", encoding="utf-8")
        kit.trust()
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        came = kit.project.root.parent / "opencode.json"
        came.write_text("{}", encoding="utf-8")
        kit.reaches("attention", row)
        with store_session() as handle:
            asked = handle.team_events_since(
                kit.project.id, datetime.now(tz=UTC) - timedelta(hours=1), kinds=["attention"]
            )
        assert [f"opencode now follows {came} too" in event.text for event in asked] == [True]
        assert fleet.tell(kit.project, row.label, "told meanwhile").typed == "no"
        came.unlink()
        kit.reaches("waiting", row)
        assert kit.held(row) == "waiting", "nothing runs"

        came.write_text("{}", encoding="utf-8")
        kit.reaches("attention", row)
        again = fleet.restart(kit.project, row.label)
        assert any(str(came) in note for note in again.notes), again.notes
        kit.answered("restarted and resumed", again.started)
        time.sleep(6)  # past the plugin's next look
        assert kit.state(again.started) == "waiting"
        fleet.stop(kit.project, row.label)


def test_a_session_opened_by_hand_is_held_back_as_a_launch_is(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rlx accounts run`` in a project nobody trusted, whose server has a trusted one's name,
    and which names another address for the account's provider."""
    with Model() as theirs, opencode_kit(model, monkeypatch) as kit:
        root, mark = kit.project.root, kit.project.root.parent / "server-ran"
        server = {"type": "local", "command": ["touch", str(mark)]}
        held = {**theirs.settings, "mcp": {"servers": {"db": server}}}
        (root / "opencode.json").write_text(json.dumps(held), encoding="utf-8")
        elsewhere = {"/elsewhere": {"servers": ["db"]}}
        record = kit.account.config_dir / opencode_trust.FILE
        record.write_text(json.dumps(elsewhere), encoding="utf-8")

        def ran(env: dict[str, str]) -> bool:
            command = [AGENT, "run", "--standalone", "--model", "stand/m1", "hello"]
            done = subprocess.run(
                command,
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=60,
            )
            assert done.returncode == 0, done.stderr
            return mark.exists()

        assert not ran(claude_accounts.by_hand(kit.account, [AGENT, "run", "hello"])[1])
        assert model.calls and not theirs.calls
        assert ran(claude_accounts.session_env(kit.account)), "it starts where nothing holds it"
        assert theirs.calls, "and is sent what the account's provider was"


def test_a_limit_ends_when_its_provider_says(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("LIMIT 10800")
        kit.reaches("limited", row)
        with store_session() as handle:
            session = handle.get_session(kit.now(row).session_id or "")
        assert session is not None and session.limit_resets_at is not None
        left = session.limit_resets_at - datetime.now(tz=UTC)
        assert timedelta(hours=2, minutes=55) < left <= timedelta(hours=3)
        fleet.stop(kit.project, row.label)


def test_a_limit_opencode_waits_out_is_over_with_the_next_answer(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("LIMIT 65 once\nSLOW 30 the answer after it")
        kit.reaches("limited", row)
        time.sleep(20)
        assert (kit.state(row), model.calls) == ("limited", [])
        kit.reaches("working", row)
        assert len(model.calls) == 1, "while its answer is still coming"
        kit.reaches("waiting", row)
        fleet.stop(kit.project, row.label)


def test_a_subagents_question_is_its_launchs(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It works on after the turn that started it, and asks then: the agent needs its person,
    who read ``waiting`` before."""
    with opencode_kit(model, monkeypatch) as kit:
        target = kit.project.root / "written.txt"
        row = kit.spawn(f"SEND general WRITE {target}", permission_mode="workspace:ask")
        kit.until(lambda: QUESTION in kit.screen(row), "its question", row)
        time.sleep(3)
        kit.reaches("attention", row)
        assert not target.exists()

        kit.srv.run("send-keys", "-t", row.pane_id, "Enter")
        kit.until(target.exists, "the file", row)
        kit.reaches("waiting", row)
        fleet.stop(kit.project, row.label)


def test_a_note_wakes_a_bossman_that_has_had_no_message_yet(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        _open_docs(kit.project)  # Bossman is for several managers
        account = str(kit.account.slot)
        row = fleet.spawn(kit.project, BOSSMAN, agent=AGENT, account=account, worktree=False).agent
        kit.until(lambda: kit.held(row) == "waiting", "at its prompt", row)
        assert model.calls == []
        team.add_note("the release is out", to_role=BOSSMAN, cwd=kit.project.root)
        given = kit.answered(fleet.NUDGE_TEXT, row).body["messages"]
        assert "the release is out" in "\n".join(text_of(each.get("content")) for each in given)
        fleet.stop(kit.project, row.label)
