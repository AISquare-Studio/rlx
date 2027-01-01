"""The Kimi release smoke: the owner's journey on the owner's own key, one command before a
release is tagged (task #108, [KIMI][RR]).

    scripts/kimi_release_smoke.sh

That is ``AISQUARE_TEST_KIMI_SMOKE=1 pytest -n 0 -s tests/test_kimi_release_smoke.py`` with the
checkout's own ``aisquare`` first on ``PATH``. It is skipped without the opt-in or the owner's key
file (:data:`KEY_FILE`, 0600), which is read by path and never printed.

It spends Kimi Code quota: six short prompts, one file edit, one commit and the board commands.
It is not one of the native modules CI runs; like ``tests/test_kimi_live_e2e.py`` it sits beside
them, may reach Kimi by name (``tests/conftest.py``'s ``LIVE_PROVIDER_FILES``), and runs the
real ``claude``.

The journey runs in an rlx home, a git repository and a tmux server of its own, under one
``/var/tmp`` directory that is removed after, with nothing installed:

1. The slot is made by the service, as 0.10.7's ``accounts add --kimi`` made one (rlx offers no
   new one since 0.10.8), and ``rlx accounts add --kimi --slot <slot> --key-file <key>`` replaces
   its key, checked with Kimi.
2. ``rlx accounts enable <slot>``: the slot is in automatic selection.
3. ``rlx accounts settings --sync`` brings in the owner's ``git add``/``git commit`` rules, and
   ``rlx accounts trust`` trusts the repository.
4. ``fleet spawn coder --account <slot>``: the Kimi coder adds one line to a file and commits it.
5. ``fleet tell``: it claims the board's task, leaves a note and puts the task up for review.
6. ``fleet stop``, then ``fleet restart``: the same session resumes on the slot and remembers
   the line.
7. A second Kimi slot is added and enabled.
8. Kimi's 5-hour limit reaches the agent's ``StopFailure`` hook, as Claude Code hands it Kimi's
   429. The limit is stubbed; the slots and the hand-over are real. rlx's own worker moves the
   agent to the second slot, where the same session answers.
9. ``fleet stop``, then ``rlx accounts remove`` of both slots, their key files with them.
10. Nothing is left: the directory and the tmux server are gone.

A PASS/FAIL table of the steps is printed at the end. A failed step fails the run, and the
steps after it read "not run".
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import agents, paths, selfcli
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_provider
from aisquare.core.config import load_config, save_config
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxServer
from aisquare.models import ClaudeAccount, FleetAgent, ProjectInfo, TeamTask
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet, kimi_slots, team
from tests.test_claude_native import AGENT, QUIET_ENV, end_server, installed_claude, scrub_agent_env
from tests.test_claude_native_kimi_fleet import DIALOG, Live, _assistant_texts, _merge
from tests.test_kimi_accounts_usage import KIMI_5H, STOP_FAILURE

T = TypeVar("T")

KEY_FILE = Path("~/.config/rlx-dev/kimi-code.key").expanduser()
"""The owner's dev key, read by path only."""
OPT_IN = "AISQUARE_TEST_KIMI_SMOKE"

pytestmark = pytest.mark.skipif(
    os.environ.get(OPT_IN) != "1" or not KEY_FILE.is_file(),
    reason=f"opt-in Kimi release smoke: {OPT_IN}=1 and {KEY_FILE} (spends Kimi quota)",
)

STEPS: tuple[tuple[str, str], ...] = (
    ("add", "rlx accounts add --kimi --slot --key-file: the key checked with Kimi and replaced"),
    ("enable", "rlx accounts enable: the slot in automatic selection"),
    ("settings", "rlx accounts settings --sync and accounts trust: the owner's rules"),
    ("spawn", "fleet spawn: the Kimi coder adds one line and commits it"),
    ("board", "fleet tell: claim, note and review on the board"),
    ("restart", "fleet stop and restart: the same session, which remembers the line"),
    ("second", "a second Kimi slot added and enabled"),
    ("handover", "a 5-hour limit (stubbed) hands the agent over to the second slot"),
    ("remove", "fleet stop; rlx accounts remove of both slots and their keys"),
    ("clean", "nothing left: the home, the repository and the tmux server gone"),
)
LINE = "kimi release smoke ok"
"""The line the agent adds and is asked for after its restart."""
GIT_RULES = ["Bash(git add:*)", "Bash(git commit:*)"]
"""The owner's own rules for the commit, in the plain claude's settings: a Kimi agent runs in
acceptEdits, where a command no rule allows waits for a person."""
FIRST = (
    f"Append one line that reads exactly `{LINE}` to the end of NOTES.md in this folder, using "
    'your file edit tool. Then run exactly: git add NOTES.md && git commit -q -m "smoke: one '
    'line". Then reply with the single word: done'
)
REMEMBER = (
    "Without running any command: what exact line did you add to NOTES.md? Reply with that "
    "line only."
)
MOVED = "Reply with the single word: moved"
WAIT = 300.0
"""Seconds for one turn of a thinking model on the real endpoint."""
SOCKET = f"asq-kimi-smoke-{os.getpid()}"
"""The run's own tmux server."""


# --- the key ------------------------------------------------------------------------------


class Hidden(str):
    """The key, said as ``<key>`` wherever a repr would show it: a traceback shows the failing
    frame's arguments, and a dataclass's repr its fields. Compared as the key it is."""

    def __repr__(self) -> str:
        return "<key>"

    __str__ = __repr__


def _not_said(key: Hidden, said: str, where: str) -> None:
    """Fail when ``said`` holds the key, saying so and nothing of it (no assertion's
    introspection, which would print ``said``)."""
    if str.__contains__(said, key):
        raise AssertionError(f"the key is in {where}")


# --- the table ----------------------------------------------------------------------------


@dataclass
class Journey:
    """Each step's result, said with the key never in it."""

    key: Hidden = field(repr=False)
    done: dict[str, tuple[str, str, float]] = field(default_factory=dict)

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        started = time.monotonic()
        try:
            yield
        except BaseException as exc:
            self.done[name] = ("FAIL", self._said(exc), time.monotonic() - started)
            raise
        self.done[name] = ("PASS", "", time.monotonic() - started)

    def _said(self, exc: BaseException) -> str:
        lines = str(exc).strip().splitlines() or [type(exc).__name__]
        return str.replace(lines[0], self.key, "<key>")[:160]

    @property
    def passed(self) -> bool:
        return all(self.done.get(name, ("not run",))[0] == "PASS" for name, _ in STEPS)

    def table(self) -> str:
        rows = ["", "Kimi release smoke", f"{'step':<9} {'result':<8} {'secs':>5}  what"]
        for name, what in STEPS:
            result, said, took = self.done.get(name, ("not run", "", 0.0))
            rows.append(f"{name:<9} {result:<8} {took:5.0f}  {what}")
            if said:
                rows.append(f"{'':<25}{said}")
        rows.append(f"overall: {'PASS' if self.passed else 'FAIL'}")
        return str.replace("\n".join(rows), self.key, "<key>")


# --- the kit ------------------------------------------------------------------------------


@dataclass
class Kit:
    outside: Path
    workspace: Path
    project: ProjectInfo
    srv: TmuxServer


@contextmanager
def smoke_home(monkeypatch: pytest.MonkeyPatch, made: list[Path]) -> Iterator[Kit]:
    """An rlx home, a git repository with one committed file, a project and a tmux server of
    the run's own, under one ``/var/tmp`` directory (``made``), removed after with the server
    ended, whatever happened."""
    binary = installed_claude()
    monkeypatch.setenv("PATH", os.pathsep.join([str(Path(binary).parent), os.environ["PATH"]]))
    outside = Path(tempfile.mkdtemp(prefix="asq-kimi-smoke-", dir="/var/tmp")).resolve()
    made.append(outside)
    srv: TmuxServer | None = None
    try:
        workspace = outside / "w"
        workspace.mkdir()
        _git(workspace, "init", "-q")
        _git(workspace, "config", "user.email", "smoke@example.invalid")
        _git(workspace, "config", "user.name", "rlx kimi smoke")
        (workspace / "NOTES.md").write_text("# Smoke notes\n", encoding="utf-8")
        _git(workspace, "add", "NOTES.md")
        _git(workspace, "commit", "-q", "-m", "smoke: the start")
        scrub_agent_env(monkeypatch)
        monkeypatch.chdir(workspace)
        monkeypatch.setenv("AISQUARE_HOME", str(outside / "h"))
        monkeypatch.setattr(
            agents, "_aisquare_command", lambda *a, **k: shlex.join(selfcli.argv_for([]))
        )
        config = load_config()
        config.fleet.tmux_socket = SOCKET
        save_config(config)
        project = team.activate(workspace)
        srv = fleet.server(config.fleet)
        yield Kit(outside, workspace, project, srv)
    finally:
        if srv is not None:
            end_server(srv)
        shutil.rmtree(outside, ignore_errors=True)


def _git(workspace: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(workspace), *args], capture_output=True, text=True, check=True
    )
    return done.stdout


def _commits(workspace: Path) -> int:
    return int(_git(workspace, "rev-list", "--count", "HEAD").strip())


def _said(result: Any) -> str:
    return str(result.output) + str(getattr(result, "stderr", ""))


def _invoke(*args: str) -> Any:
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == 0, f"rlx {' '.join(args)}: {_said(result)}"
    return result


def _allow(account: ClaudeAccount) -> list[str]:
    settings = json.loads((account.config_dir / "settings.json").read_text(encoding="utf-8"))
    allow: list[str] = settings.get("permissions", {}).get("allow", [])
    return allow


def _watched(live: Live, pane: str, check: Callable[[], T | None]) -> Callable[[], T | None]:
    """``check``, failing at once on a permission dialog: no one answers it here."""

    def watched() -> T | None:
        screen = live.screen(pane)
        if any(word in screen for word in DIALOG):
            raise AssertionError(f"a permission dialog in {pane}:\n{screen}")
        return check()

    return watched


def _answered_since(live: Live, session_id: str | None, before: int) -> list[str]:
    return [text for _model, text in _assistant_texts(live.transcript(session_id))[before:]]


def _ended(live: Live, row: FleetAgent) -> None:
    live.until(
        lambda: (s := live.session(row.session_id)) is not None and s.ended_at is not None,
        90,
        "its SessionEnd",
        row.pane_id,
    )


def _told(live: Live, row: FleetAgent, text: str, what: str) -> None:
    live.until(
        lambda: live.state(row.session_id) == "waiting", WAIT, f"idle before {what}", row.pane_id
    )
    live.until(
        lambda: fleet.tell(live.project, row.label, text, note=False).delivered,
        60,
        f"{what}: the line typed",
        row.pane_id,
    )


def bash_calls(records: list[dict[str, Any]]) -> list[str]:
    """Every Bash call of a transcript and the start of what it returned, oldest first: what a
    failed step says the agent ran."""
    results: dict[str, str] = {}
    calls: list[tuple[str, str]] = []
    for record in records:
        content = (record.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") == "Bash":
                calls.append((str(block.get("id")), str((block.get("input") or {}).get("command"))))
            elif block.get("type") == "tool_result":
                results[str(block.get("tool_use_id"))] = json.dumps(block.get("content"))[:160]
    return [f"$ {command}  ->  {results.get(use, '(no result)')}" for use, command in calls]


def _task(project: ProjectInfo, task_id: str) -> TeamTask:
    with store_session() as store:
        return next(t for t in store.team_tasks(project.id) if t.id == task_id)


# --- the steps ----------------------------------------------------------------------------


def add_kimi(key_file: Path, key: Hidden, *, new: bool) -> ClaudeAccount:
    """A slot on a Kimi key as an rlx before 0.10.8 left one, then ``rlx --json accounts add
    --kimi --slot <slot> --key-file <key>`` on it, which keeps the slot."""
    made = kimi_slots.add(key, new=new).status.account
    words = ["--json", "accounts", "add", "--kimi", "--slot", str(made.slot)]
    result = _invoke(*words, "--key-file", str(key_file))
    _not_said(key, _said(result), "rlx accounts add's output")
    assert json.loads(result.stdout)["refreshed"] == made.slot
    account = next(a for a in core.managed_accounts() if a.slot == made.slot)
    assert claude_provider.is_kimi(account) and core.hooks_in(account)
    # The board rules, and the owner's own merged in once the plain claude has some.
    allow = _allow(account)
    assert set(claude_provider.board_rules()) <= set(allow), allow
    assert not set(claude_provider.retired_board_rules()) & set(allow), allow
    # Claude Code's side traffic off, as every native config dir has it.
    _merge(account.config_dir / "settings.json", env=dict(QUIET_ENV))
    return account


def enable(account: ClaudeAccount) -> None:
    _invoke("accounts", "enable", str(account.slot))
    assert core.auto_selectable(account)


def owners_rules(workspace: Path, account: ClaudeAccount) -> None:
    """The owner's plain claude allows ``git add`` and ``git commit``; ``accounts settings
    --sync`` merges them into the Kimi slot's own settings, and ``accounts trust`` trusts the
    repository on every account."""
    plain = accounts_service.settings_source()
    # The account's real home, whatever HOME says; None on Windows, where the smoke never runs
    # (its fleet is tmux's).
    real_home = paths.account_home()
    assert real_home is None or real_home.resolve() not in plain.resolve().parents, (
        f"{plain} is the owner's real home's"
    )
    plain.parent.mkdir(parents=True, exist_ok=True)
    plain.write_text(json.dumps({"permissions": {"allow": GIT_RULES}}), encoding="utf-8")
    _invoke("accounts", "settings", "--sync")
    _invoke("accounts", "trust", str(workspace))
    allow = _allow(account)
    assert set(GIT_RULES) <= set(allow) and set(claude_provider.board_rules()) <= set(allow)


def spawn_and_commit(live: Live) -> FleetAgent:
    before = _commits(live.workspace)
    receipt = fleet.spawn(
        live.project,
        "coder",
        agent=AGENT,
        worktree=False,
        account=str(live.account.slot),
        prompt=FIRST,
    )
    row = receipt.agent
    assert row.launch_spec is not None and row.launch_spec.provider == claude_provider.KIMI
    pane = row.pane_id
    live.until(lambda: live.session(row.session_id), 120, "the session on the board", pane)
    notes = live.workspace / "NOTES.md"
    live.until(
        _watched(
            live,
            pane,
            lambda: _commits(live.workspace) > before and LINE in notes.read_text(encoding="utf-8"),
        ),
        WAIT,
        "the line added and committed",
        pane,
    )
    live.until(lambda: live.state(row.session_id) == "waiting", WAIT, "idle after its turn", pane)
    models = {model for model, _ in _assistant_texts(live.transcript(row.session_id))}
    assert models == {claude_provider.DEFAULT_MODEL}, models
    return row


def board_flow(live: Live, row: FleetAgent, task: TeamTask) -> None:
    sid = row.session_id
    since = task.created_at
    told = (
        "Run these three commands, one at a time, exactly as written: "
        f"`aisquare task claim {task.id} --as {sid}`, then "
        f'`aisquare note "smoke: one line added" --as {sid}`, then '
        f'`aisquare task review {task.id} --note "added one line" --as {sid}`. '
        "Then reply with the single word: done"
    )
    _told(live, row, told, "the board flow")

    def on_the_board() -> bool:
        if _task(live.project, task.id).status != "review":
            return False
        with store_session() as store:
            notes = store.team_events_since(live.project.id, since, kinds=["note"])
        return any(e.session_id == sid and "smoke: one line added" in e.text for e in notes)

    try:
        live.until(
            _watched(live, row.pane_id, on_the_board), WAIT, "claimed, noted, reviewed", row.pane_id
        )
    except AssertionError as exc:
        ran = "\n".join(bash_calls(live.transcript(sid))[-6:])
        raise AssertionError(f"{exc}\nits Bash calls, newest last:\n{ran}") from None
    done = _task(live.project, task.id)
    assert done.claimed_by == sid, done
    live.until(lambda: live.state(sid) == "waiting", WAIT, "idle after the board", row.pane_id)


def restart_and_remember(live: Live, row: FleetAgent) -> FleetAgent:
    fleet.stop(live.project, row.label)
    _ended(live, row)
    before = len(_assistant_texts(live.transcript(row.session_id)))
    restarted = fleet.restart(live.project, row.label)
    assert restarted.resumed, restarted.notes
    back = restarted.started
    assert back.session_id == row.session_id and back.account_slot == live.account.slot
    live.until(
        lambda: _answered_since(live, back.session_id, before),
        WAIT,
        "an answer to the restart's hand-off line",
        back.pane_id,
    )
    asked = len(_assistant_texts(live.transcript(back.session_id)))
    _told(live, back, REMEMBER, "the line asked for")
    live.until(
        lambda: any(LINE in text.lower() for text in _answered_since(live, back.session_id, asked)),
        WAIT,
        "the line it added, remembered",
        back.pane_id,
    )
    return back


def limit_hands_over(live: Live, row: FleetAgent, second: ClaudeAccount) -> FleetAgent:
    """Kimi's 5-hour 429, as Claude Code hands it to the session's ``StopFailure`` hook; rlx's
    own hand-over worker, started by the hook, moves the agent."""
    live.until(lambda: live.state(row.session_id) == "waiting", WAIT, "idle", row.pane_id)
    session = live.session(row.session_id)
    assert session is not None
    payload = {
        **STOP_FAILURE,
        "session_id": row.session_id,
        "cwd": str(live.workspace),
        "transcript_path": session.transcript_path,
        "last_assistant_message": KIMI_5H,
    }
    hooked = CliRunner().invoke(app, ["hook", "stop-failure"], input=json.dumps(payload))
    assert hooked.exit_code == 0, _said(hooked)

    def moved() -> FleetAgent | None:
        with store_session() as store:
            return next(
                (
                    a
                    for a in store.live_fleet_agents()
                    if a.session_id == row.session_id and a.account_slot == second.slot
                ),
                None,
            )

    there = live.until(moved, WAIT, f"the agent on slot {second.slot}", row.pane_id)
    assert there.launch_spec is not None and there.launch_spec.provider == claude_provider.KIMI
    live.ready(there.pane_id, WAIT)
    asked = len(_assistant_texts(live.transcript(there.session_id)))
    _told(live, there, MOVED, "a line on the second slot")
    live.until(
        lambda: any(
            "moved" in text.lower() for text in _answered_since(live, there.session_id, asked)
        ),
        WAIT,
        "its answer on the second slot",
        there.pane_id,
    )
    return there


def stop_and_remove(live: Live, row: FleetAgent, slots: list[ClaudeAccount]) -> None:
    fleet.stop(live.project, row.label)
    _ended(live, row)
    for account in slots:
        _invoke("accounts", "remove", str(account.slot))
        assert not (account.config_dir / claude_provider.KEY_FILE).exists()
    home = Path(os.environ["AISQUARE_HOME"])
    assert not list(home.rglob(claude_provider.KEY_FILE)), "a key file left behind"


# --- the run ------------------------------------------------------------------------------


def test_the_owners_kimi_journey_on_the_real_key(
    real_agent_binaries: None,
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = Hidden(KEY_FILE.read_text(encoding="utf-8").strip())
    journey = Journey(key)
    made: list[Path] = []
    try:
        with smoke_home(monkeypatch, made) as kit:
            walk(journey, kit, key)
    finally:
        try:
            with journey.step("clean"):
                assert made and not made[0].exists(), made
                assert not _server_answers(SOCKET), f"tmux server {SOCKET} still runs"
        except AssertionError:
            pass  # in the table, and failed below
        print(journey.table())
    assert journey.passed, journey.table()


def _server_answers(socket: str) -> bool:
    done = subprocess.run(["tmux", "-L", socket, "list-sessions"], capture_output=True)
    return done.returncode == 0


def walk(journey: Journey, kit: Kit, key: Hidden) -> None:
    slots: list[ClaudeAccount] = []
    with journey.step("add"):
        first = add_kimi(KEY_FILE, key, new=False)
        slots.append(first)
    with journey.step("enable"):
        enable(first)
    with journey.step("settings"):
        owners_rules(kit.workspace, first)
    live = Live(kit.project, kit.srv, first, kit.workspace)
    task, _ = team.add_task("Add one line to NOTES.md and commit it", cwd=kit.workspace)
    with journey.step("spawn"):
        row = spawn_and_commit(live)
    with journey.step("board"):
        board_flow(live, row, task)
    with journey.step("restart"):
        row = restart_and_remember(live, row)
    with journey.step("second"):
        second = add_kimi(KEY_FILE, key, new=True)
        slots.append(second)
        enable(second)
    with journey.step("handover"):
        row = limit_hands_over(live, row, second)
    with journey.step("remove"):
        stop_and_remove(live, row, slots)
