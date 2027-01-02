"""Opt-in tests against the installed Kimi Code CLI (``kimi``), using only loopback (KB1, #110).

Run ``AISQUARE_TEST_KIMI=1 pytest tests/test_kimi_native.py`` (``tests/run_kimi_native.py``
pins the version, as CI's ``kimi`` job runs it). Its model is the native suite's loopback
Messages stub (``tests/test_claude_native.Stub``), which Kimi Code speaks to as an Anthropic
provider of its ``KIMI_MODEL_*`` variables: no account, no login, no key but a fake one, no
spend. Its home (``KIMI_CODE_HOME``), the user's home and the workspace are a ``mkdtemp`` of
the test's own under ``/var/tmp``, removed after it: a developer's ``~/.kimi-code`` is never
read or written.

The round trip a fleet makes of it: a coder spawned on a task in a fresh worktree reaches its
prompt with no dialog of its own, its kickoff typed (Kimi Code takes no first prompt on its
command line); the first prompt starts its session, whose ``SessionStart`` joins the board and
hands the model the team's context; a told line runs a tool unasked (Ask When Needed); stopped
with ``/exit``, it ends through its ``SessionEnd``; restarted, it resumes the same session
(``-S <id>``) and answers on the same conversation.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

import pytest

from aisquare.core import agents, claude_accounts, selfcli
from aisquare.core.agent_adapters import kimi, kimi_asks, kimi_config
from aisquare.core.config import load_config, save_config
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxServer
from aisquare.models import FleetAgent, ProjectInfo, TeamSession
from aisquare.services import fleet, one_model, remote_actions, settings, team
from aisquare.services.agent_events import _TURN_ENDED
from aisquare.services.remote_server import RequestError
from tests import kimi_hook_tap
from tests.test_claude_native import (
    DONE,
    Stub,
    Turn,
    _Messages,
    _turn,
    end_server,
    scrub_agent_env,
    text_reply,
)

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("AISQUARE_TEST_KIMI") != "1", reason="opt-in native Kimi Code test"
    ),
    # The real `kimi` on PATH: every other test runs without it (decision 107).
    pytest.mark.usefixtures("real_kimi"),
]

T = TypeVar("T")
AGENT = "kimi"
#: A fake key, in the shape of Kimi's: the stub takes any.
FAKE_KEY = "sk-kimi-test-native-cli-not-a-real-key-0000"
TOOL_WORD = "kimi-cli-tool-ok"
#: Dialogs of Kimi Code's own that would hold an unattended pane (read on 2.9.0).
DIALOGS = (
    "Trust this project?",
    "Kimi Code Upgrade Required",
    "Fullscreen mode is here",
    "Migrate from kimi-cli",
    "Run this command?",
)


#: A port nothing listens on: a request past loopback fails at once (Kimi Code sends loopback
#: past its proxy, so the stub is still reached).
DEAD_PROXY = "http://127.0.0.1:9"
#: npm's own switch for no network (its ``offline`` setting), set for every test here.
NPM_OFFLINE = "npm_config_offline"
PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


#: Spawns the hold test makes before it calls a machine too loaded for 2.9.0's 2 s policy fetch.
POLICY_TRIES = 3


class KimiService(_Messages):
    """The stub as Kimi Code's own service too (KB3): its ``client_configs`` answers the upgrade
    policy with :attr:`Stub.minimum`, when set, as the least CLI version that may run (2.9.0
    posts ``{"name": "client_upgrade_policy"}`` there before its start), and nothing else.
    Each config asked for is kept, by name, in the stub's ``asked`` when the test gave it one,
    its request for a suggestion of the next prompt (2.12.0, :data:`ASKS_FOR_ONE`) gets
    :attr:`Stub.suggests`, when set, and none without it,
    and a connection that closed before its first request line is counted in its ``dropped``:
    2.9.0 gives its policy fetch 2 s (``AbortSignal.timeout(2e3)``, no setting moves it, and
    its preflight reads no cache), and on a loaded machine it can give up before it sends a
    byte, then start at its prompt."""

    def setup(self) -> None:
        super().setup()
        self.requests = 0

    def handle_one_request(self) -> None:
        self.raw_requestline = b""
        try:
            super().handle_one_request()
        except (ConnectionResetError, BrokenPipeError):  # Kimi gone before its answer
            self.close_connection = True
        if self.raw_requestline:
            self.requests += 1
        elif not self.requests and isinstance(getattr(self.server, "dropped", None), list):
            self.server.dropped.append(time.monotonic())  # type: ignore[attr-defined]

    def do_POST(self) -> None:
        if not self.path.split("?", 1)[0].endswith("/client_configs"):
            if not self._suggested():
                super().do_POST()
            return
        size = int(self.headers.get("content-length") or 0)
        asked = json.loads(self.rfile.read(size) or b"{}")
        kept = getattr(self.server, "asked", None)
        if isinstance(kept, list):
            kept.append(asked.get("name"))
        minimum = getattr(self.server, "minimum", None)
        if asked.get("name") == "client_upgrade_policy" and minimum:
            answer = {"name": asked["name"], "config": {"cli_min_version": minimum}}
            self._send(200, json.dumps(answer).encode())
        else:
            self._send(404, b"{}")

    def _suggested(self) -> bool:
        """Whether this request was for a suggestion, answered here."""
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        self.rfile = io.BytesIO(raw)  # the stub reads it again
        body = json.loads(raw or b"{}")
        turn = _turn(body, self.path)
        if ASKS_FOR_ONE not in turn.said:
            return False
        with self.server.lock:
            self.server.turns.append(turn)
        words = getattr(self.server, "suggests", None)
        text = json.dumps({"show": "yes" if words else "no", "message": words or ""})
        self._reply(body, turn.model, text_reply(turn.model, text), text)
        return True


ASKS_FOR_ONE = "[SUGGESTION MODE"
"""How 2.12.0's own request for what the person might type next begins, a turn of its own to the
model after each of theirs (its ``PROMPT_PREDICTION_INSTRUCTION``)."""


#: Where 2.9.0 calls a package global by its path alone (``classifyByPathHeuristic``).
_GLOBAL_SEGMENTS = (
    "pnpm/global/",
    ".config/yarn/global/",
    "/.yarn/global/",
    ".bun/install/global/",
    "/cellar/",
)
#: npm's global package folders under its prefix, as 2.9.0 lists them on POSIX.
_UNDER_PREFIX = (
    ("lib", "node_modules", "@moonshot-ai", "kimi-code"),
    ("node_modules", "@moonshot-ai", "kimi-code"),
)


def upgrade_skipped(binary: str, env: Mapping[str, str]) -> str | None:
    """Why the Kimi Code at ``binary`` would skip its forced upgrade, drawing nothing, in
    ``env``; ``None`` when it would draw it. 2.9.0 asks its service for the policy first, then
    draws the screen only for an install it can upgrade (``detectInstallSource`` in its bundle):
    a native build, a package under a global manager's path, or one in npm's global prefix as
    ``npm prefix -g`` says in its environment. Installed with ``npm install --global --prefix
    DIR`` outside that prefix (CI's install, before ``NPM_CONFIG_PREFIX`` named DIR: the #855
    tester's B3), it is "unsupported", and it starts at its prompt."""
    found = Path(binary).resolve()
    root = next((at for at in found.parents if (at / "package.json").is_file()), None)
    if root is None or any(part in str(root).lower() for part in _GLOBAL_SEGMENTS):
        return None  # a native build, or a global manager's package
    npm = shutil.which("npm", path=env.get("PATH"))
    if npm is None:
        return "no npm on its PATH, so it cannot read npm's global prefix"
    prefix = subprocess.run(
        [npm, "prefix", "-g"], env=dict(env), capture_output=True, text=True, timeout=60
    ).stdout.strip()
    if any(Path(prefix, *parts).resolve() == root for parts in _UNDER_PREFIX):
        return None
    return (
        f"it is installed at {root}, outside npm's global prefix ({prefix or 'none read'}): "
        "set NPM_CONFIG_PREFIX to the prefix it was installed with"
    )


@dataclass
class Kit:
    project: ProjectInfo
    srv: TmuxServer
    stub: Stub
    home: Path
    """``KIMI_CODE_HOME``: the test's own."""
    workspace: Path
    tap: Path | None = None
    """Where :mod:`tests.kimi_hook_tap` writes every hook Kimi Code ran, as it began and ended."""

    def screen(self, pane: str) -> str:
        return self.srv.run("capture-pane", "-p", "-t", pane)

    def until(self, check: Callable[[], T | None], seconds: float, what: str, pane: str) -> T:
        """``check()`` once it holds; past ``seconds``, an error naming ``what``, with the pane,
        the board's state and the last hooks that ran (:meth:`stuck`)."""
        deadline = time.monotonic() + seconds
        while not (found := check()):
            if time.monotonic() >= deadline:
                raise AssertionError(f"{what}:\n{self.screen(pane)}\n{self.stuck()}")
            time.sleep(0.5)
        return found

    def hooks(self) -> list[dict[str, Any]]:
        """Every line of the hook tap so far (:mod:`tests.kimi_hook_tap`)."""
        return kimi_hook_tap.read(self.tap) if self.tap is not None else []

    def stuck(self, last: int = 14) -> str:
        """What the board holds now (each session's state, when it was last seen, the last turn
        it recorded over: #117 part 2's ordering) and the last ``last`` hook runs, each with
        Kimi Code's own session id and turn: a wait that ran out names the state it was stuck
        in, and the hooks that left it there."""
        drawn = [f"the board at {_clock(time.time())}:"]
        with store_session() as handle:
            for session in handle.team_sessions(self.project.id):
                over = handle.get_meta(_TURN_ENDED + session.id)
                drawn.append(
                    f"  session {session.id} {session.label or session.role} (Kimi "
                    f"{session.native_session_id}): {session.state}, last seen "
                    f"{_clock(session.last_seen_at)}, turns over to {over}"
                )
            for agent in handle.fleet_agents(self.project.id):
                drawn.append(
                    f"  row {agent.label}: session {agent.session_id}, kickoff {agent.first_prompt}"
                )
        ran = self.hooks()
        drawn.append(f"the last {min(last, len(ran))} of {len(ran)} hook runs:")
        for line in ran[-last:]:
            said = line.get("decision") or line.get("reason") or ""
            exited = f" exit {line['exit']}" if "exit" in line else ""
            whose = line.get("agent_id") or line.get("journal_agent") or "-"
            drawn.append(
                f"  {_clock(line['at'])} {line['phase']:<8} {line.get('hook_event_name')} "
                f"(Kimi {line.get('session_id')}) agent {whose} turn {line.get('turn_id')} "
                f"{said}{exited} pid {line['pid']}"
            )
        return "\n".join(drawn)

    def lines(self, session_id: str | None, kind: str = "attention") -> list[str]:
        """The board's lines of ``kind`` for the session, oldest first."""
        with store_session() as handle:
            events = handle.recent_events(self.project.id, limit=50)
        return [
            e.text
            for e in sorted(events, key=lambda e: e.seq)
            if e.kind == kind and e.session_id == session_id
        ]

    def row(self, label: str) -> FleetAgent:
        with store_session() as handle:
            found = next(
                (a for a in handle.fleet_agents(self.project.id) if a.label == label), None
            )
        assert found is not None, label
        return found

    def session(self, session_id: str | None) -> TeamSession | None:
        with store_session() as handle:
            return next(
                (s for s in handle.team_sessions(self.project.id) if s.id == session_id), None
            )

    def state(self, session_id: str | None) -> str | None:
        found = self.session(session_id)
        return found.state if found is not None else None

    def turns(self) -> list[Turn]:
        with self.stub.lock:
            return list(self.stub.turns)

    def no_dialog(self, pane: str) -> None:
        shown = self.screen(pane)
        assert not [words for words in DIALOGS if words in shown], shown


def model_env(stub: Stub) -> dict[str, str]:
    """Kimi Code's own service's base URL on the stub, so its start's version check gets the
    stub's 404 and goes on. Its model is the home's (:func:`model_config`): rlx leaves every
    ``KIMI_MODEL_*`` variable out of a session it starts (``kimi.CREDENTIAL_ENV``)."""
    return {
        "KIMI_CODE_BASE_URL": f"{stub.url}/coding/v1",
        "KIMI_CODE_OAUTH_HOST": stub.url,
        "KIMI_DISABLE_TELEMETRY": "1",
    }


def env_model(stub: Stub) -> dict[str, str]:
    """The stub as a model of Kimi Code's ``KIMI_MODEL_*`` variables, for a ``kimi`` run
    without rlx (``test_kimi_native_wire``): an Anthropic provider with a fake key."""
    return {
        "KIMI_MODEL_NAME": "native-fixture",
        "KIMI_MODEL_API_KEY": FAKE_KEY,
        "KIMI_MODEL_BASE_URL": stub.url,
        "KIMI_MODEL_PROVIDER_TYPE": "anthropic",
    }


def _clock(at: float | datetime) -> str:
    """``at`` as a UTC time of day to the millisecond, the board's and the tap's alike."""
    when = at if isinstance(at, datetime) else datetime.fromtimestamp(at, UTC)
    return when.astimezone(UTC).strftime("%H:%M:%S.%f")[:-3]


def model_config(stub: Stub, name: str = "native-fixture") -> str:
    """Kimi Code on the stub: the home's default model ``name``, an Anthropic provider's (the
    SDK posts ``/v1/messages`` under the base URL) with a fake key, as its ``KIMI_MODEL_*``
    variables would make it (``envOverlay.ts``: 262144 tokens, ``image_in`` and ``thinking``).
    Top-level keys first: it goes before a home's own tables."""
    return (
        f'default_model = "{name}"\n\n'
        '[providers.native-fixture]\ntype = "anthropic"\n'
        f'base_url = "{stub.url}"\napi_key = "{FAKE_KEY}"\n\n'
        f'[models."{name}"]\nprovider = "native-fixture"\nmodel = "{name}"\n'
        'max_context_size = 262144\ncapabilities = ["image_in", "thinking"]\n'
    )


@contextmanager
def kimi_kit(stub: Stub, monkeypatch: pytest.MonkeyPatch) -> Iterator[Kit]:
    """A Kimi Code home, a git workspace with one commit, a project and a tmux server of the
    test's own, outside every sandbox's temp roots; every ``KIMI_*`` variable of the
    developer's dropped, the stub's set."""
    binary = shutil.which(AGENT)
    assert binary, "AISQUARE_TEST_KIMI requires an installed Kimi Code CLI"
    monkeypatch.setenv("PATH", os.pathsep.join([str(Path(binary).parent), os.environ["PATH"]]))
    outside = Path(tempfile.mkdtemp(prefix="asq-kimi-cli-", dir="/var/tmp")).resolve()
    srv: TmuxServer | None = None
    try:
        workspace = outside / "w"
        workspace.mkdir()
        _git(workspace, "init", "-q")
        (workspace / "README.md").write_text("native fixture\n", encoding="utf-8")
        _git(workspace, "add", "README.md")
        _git(
            workspace,
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=f@x.invalid",
            "commit",
            "-qm",
            "init",
        )
        scrub_agent_env(monkeypatch)
        for key in tuple(os.environ):
            if key.startswith("KIMI_"):
                monkeypatch.delenv(key)
        # npm fetches nothing for a test: a Kimi Code that installed its own update would run
        # the rest of the suite on another release than the one asked for.
        monkeypatch.setenv(NPM_OFFLINE, "true")
        home = outside / "k"
        monkeypatch.setenv("KIMI_CODE_HOME", str(home))
        for key, value in model_env(stub).items():
            monkeypatch.setenv(key, value)
        monkeypatch.chdir(workspace)
        monkeypatch.setenv("AISQUARE_HOME", str(outside / "h"))
        # Each hook through the tap, which records it and runs `aisquare hook` as it was.
        tap = outside / "hooks.jsonl"
        tapped = shlex.join(kimi_hook_tap.command(tap, selfcli.argv_for([])))
        monkeypatch.setattr(agents, "_aisquare_command", lambda *a, **k: tapped)
        # The owner's one `rlx agents connect kimi` in their home: a spawn installs hooks
        # itself only in a slot's home rlx made (`fleet._hooks_installed_first`).
        home.mkdir()
        (home / "config.toml").write_text(model_config(stub), encoding="utf-8")
        assert agents.install_hooks(AGENT, home)
        config = load_config()
        config.fleet.tmux_socket = f"asq-kimi-cli-native-{os.getpid()}"
        config.agents.mcp = True
        save_config(config)
        project = team.activate(workspace)
        srv = fleet.server(config.fleet)
        yield Kit(project, srv, stub, home, workspace, tap)
    finally:
        kimi_hook_tap.release(outside / "hooks.jsonl")
        if srv is not None:
            end_server(srv)
        shutil.rmtree(outside, ignore_errors=True)


def _git(where: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(where), *args], check=True)


@pytest.fixture
def stub() -> Iterator[Stub]:
    with Stub() as running:
        yield running


def test_a_kimi_coder_spawns_on_a_task_joins_runs_a_tool_stops_and_resumes_its_session(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with kimi_kit(stub, monkeypatch) as kit:
        task, _ = team.add_task("native fixture task: say hello", role="coder")
        receipt = fleet.spawn(kit.project, "coder", agent=AGENT, task_id=task.id)
        row = receipt.agent
        pane = row.pane_id
        assert row.agent == AGENT

        # Its hooks and the board's MCP server are in its home before it starts.
        config = tomllib.loads((kit.home / "config.toml").read_text(encoding="utf-8"))
        hooked = {table["event"] for table in config["hooks"] if " hook event " in table["command"]}
        assert hooked == {spec.event for spec in _adapter().capabilities.hooks} - {"PreToolUse"}
        # Beside them, its guard (task #7): a PreToolUse on Bash and the ask rule it needs.
        guards = [t for t in config["hooks"] if f" hook {kimi_asks.HOOK} " in t["command"] + " "]
        assert [(t["event"], t["matcher"]) for t in guards] == [("PreToolUse", kimi_asks.MATCHER)]
        assert [r for r in config["permission"]["rules"] if kimi_asks.is_ask_rule(r)]
        assert not {"prompt_prediction", "disable_feedback_survey"} & set(config), "theirs"
        servers = json.loads((kit.home / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]
        assert "aisquare" in servers

        # The kickoff is typed (no first prompt on its command line), and the session it
        # starts joins the board: its SessionStart wrote the row and gave the model the team.
        kit.until(lambda: kit.row(row.label).first_prompt == "acked", 120, "kickoff", pane)
        # Its session is known once its first hook names it (it starts lazily).
        sid = kit.until(lambda: kit.row(row.label).session_id, 120, "its session id", pane)
        kit.until(lambda: kit.session(sid), 120, "the session on the board", pane)
        first = kit.until(lambda: kit.turns() or None, 120, "the kickoff's turn", pane)[0]
        assert task.title in first.said, first.said
        assert '<hook_result hook_event="SessionStart">' in first.said, first.said
        assert "<aisquare-team" in first.said, first.said
        assert any("aisquare" in str(tool.get("name")) for tool in first.body.get("tools", [])), [
            tool.get("name") for tool in first.body.get("tools", [])
        ]
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after it", pane)
        kit.no_dialog(pane)
        session = kit.session(sid)
        assert session is not None and session.agent == AGENT
        native = session.native_session_id
        assert native is not None and native.startswith("session_"), native

        # A told line runs a tool unasked (Ask When Needed: --yolo), and the answer comes back.
        fleet.tell(kit.project, row.label, f"[[bash echo {TOOL_WORD}]]")
        kit.until(
            lambda: any(TOOL_WORD in "".join(t.tool_results) for t in kit.turns()),
            120,
            "the Bash call's result",
            pane,
        )
        kit.until(lambda: DONE in kit.screen(pane), 60, "its answer", pane)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle again", pane)
        kit.no_dialog(pane)

        # Stopped with its own /exit: it ends through its SessionEnd.
        fleet.stop(kit.project, row.label)
        kit.until(
            lambda: (s := kit.session(sid)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            pane,
        )

        # Restarted: the same session resumed (`-S <id>`), whose start comes at launch at rest
        # (`resumes_at_its_prompt`): the restart's line is typed after it and runs a turn on
        # the same conversation, and a tell after that is typed too.
        before = len(kit.turns())
        restarted = fleet.restart(kit.project, row.label)
        assert restarted.resumed, restarted.notes
        back = restarted.started
        assert back.session_id == sid
        kit.until(lambda: len(kit.turns()) > before, 120, "the restart's turn", back.pane_id)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after it", back.pane_id)
        before = len(kit.turns())
        told = fleet.tell(kit.project, back.label, "[[bash echo resumed]]")
        assert told.typed == "yes", told
        kit.until(lambda: len(kit.turns()) > before, 120, "the tell's turn", back.pane_id)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the tell", back.pane_id)
        assert TOOL_WORD in kit.turns()[-1].everything, "the resumed turn carries the first"
        kit.no_dialog(back.pane_id)
        fleet.stop(kit.project, back.label)
        kit.until(
            lambda: (s := kit.session(sid)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd after the restart",
            back.pane_id,
        )

    # Only the stub was asked, and every turn by the one model of its variables.
    assert kit.turns(), "no turn reached the stub"
    assert {turn.path for turn in kit.turns()} == {"/v1/messages"}


def _adapter() -> Any:
    from aisquare.core.agent_adapters import get_adapter

    return get_adapter(AGENT)


def test_rlx_launch_kimi_by_hand_reaches_its_prompt_joins_the_board_and_asks_for_a_tool(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rlx launch tester --agent kimi`` typed in a terminal, no fleet: Kimi Code comes up at
    its prompt with no dialog of its own; its first prompt starts the session on the board; in
    its default mode (``workspace:ask``: no flag, it asks) the tool call it asks for is the board's
    ``attention``, an Enter approves it once, the result comes back and its turn ends
    ``waiting``; ``/exit`` ends the session."""
    with kimi_kit(stub, monkeypatch) as kit:
        config = load_config()
        config.fleet.roles["tester"].permission = "workspace:ask"
        save_config(config)
        command = shlex.join(selfcli.argv_for(["launch", "tester", "--agent", AGENT]))
        pane = kit.srv.run(
            "new-session", "-d", "-s", "hand", "-x", "200", "-y", "50",
            "-P", "-F", "#{pane_id}", "-c", str(kit.workspace), command,
        ).strip()  # fmt: skip
        # A terminal of the person's, not a fleet window: Kimi Code's own question whether to
        # trust the folder is theirs to answer, once per project (`fleet_settings` keeps it
        # out of a fleet window only, as Codex's); nothing else stands before its prompt.
        asked = kit.until(
            lambda: shown if "Trust this project?" in (shown := kit.screen(pane)) else None,
            60,
            "its folder-trust question",
            pane,
        )
        assert "❯ Trust and continue" in asked, asked  # noqa: RUF001 (its own cursor)
        kit.srv.run("send-keys", "-t", pane, "Enter")
        # Its prompt box is drawn while it still says "Preparing Kimi Code…" (2.9.0 under load:
        # #971's CI run read the box before the welcome): ready once that is gone.
        shown = kit.until(
            lambda: (
                shown
                if "│ >" in (shown := kit.screen(pane)) and "Preparing Kimi Code" not in shown
                else None
            ),
            60,
            "its prompt",
            pane,
        )
        assert not [words for words in DIALOGS[1:] if words in shown], shown
        assert "No session yet" in shown, shown
        time.sleep(1)
        # A write, which its manual mode asks for (it lets a read like `echo` through).
        kit.srv.run("send-keys", "-t", pane, "-l", f"[[bash touch hand.txt && echo {TOOL_WORD}]]")
        time.sleep(0.3)
        kit.srv.run("send-keys", "-t", pane, "Enter")

        def mine() -> TeamSession | None:
            with store_session() as handle:
                found = [s for s in handle.team_sessions(kit.project.id) if s.agent == AGENT]
            return found[0] if len(found) == 1 else None

        session = kit.until(mine, 60, "its session on the board", pane)
        assert session.native_session_id and session.native_session_id.startswith("session_")
        kit.until(lambda: kit.state(session.id) == "attention", 60, "its approval asked", pane)
        assert "Run this command?" in kit.screen(pane)
        kit.srv.run("send-keys", "-t", pane, "Enter")
        kit.until(
            lambda: any(TOOL_WORD in "".join(t.tool_results) for t in kit.turns()),
            60,
            "the approved call's result",
            pane,
        )
        assert (kit.workspace / "hand.txt").is_file()
        kit.until(lambda: kit.state(session.id) == "waiting", 60, "idle after it", pane)
        kit.srv.run("send-keys", "-t", pane, "-l", "/exit")
        time.sleep(0.3)
        kit.srv.run("send-keys", "-t", pane, "Enter")
        kit.until(
            lambda: (s := kit.session(session.id)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            pane,
        )


# --- an intent that asks never runs looser (the #110 reopen) -------------------------------

#: Each role's intent that asks: Always Ask, and the reviewer's Plan mode beside it. With a
#: home of ``default_permission_mode = "auto"`` they ran Never Ask, and Never Ask plan: a told
#: write ran unasked (tester's p1f and p9 on #833).
ASKING = [("coder", "workspace:ask"), ("reviewer", "read_only:ask")]


#: How a home sets its mode: as Kimi Code's own ``/yolo`` writes it, camelized (its loaders
#: read every key by its ``snakeToCamel``), and both, the camelized one last, which wins
#: (tester's q3 on #833 round 3: rlx read "manual" there and Kimi Code ran Never Ask).
SPELT = {
    "snake": 'default_permission_mode = "{mode}"\n',
    "camel": 'defaultPermissionMode = "{mode}"\n',
    "mixed": 'default_permission_mode = "manual"\ndefaultPermissionMode = "{mode}"\n',
}
#: Each role's intent that asks against each looser mode, spelt each way at least once.
LOOSER = [
    *[(role, intent, mode, "snake") for role, intent in ASKING for mode in ("auto", "yolo")],
    ("coder", "workspace:ask", "auto", "camel"),
    ("reviewer", "read_only:ask", "yolo", "mixed"),
]


def _home_set_to(kit: Kit, mode: str, spelling: str = "snake") -> str:
    """The home's ``config.toml`` with its mode set to ``mode`` above its hooks, spelt as
    :data:`SPELT` says; its text."""
    path = kit.home / "config.toml"
    text = SPELT[spelling].format(mode=mode) + path.read_text(encoding="utf-8")
    path.write_text(text, encoding="utf-8")
    return text


@pytest.mark.parametrize(("role", "intent", "mode", "spelling"), LOOSER)
def test_an_ask_spawn_on_a_home_of_yours_set_looser_is_refused_before_kimi_runs(
    stub: Stub,
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    intent: str,
    mode: str,
    spelling: str,
) -> None:
    """Your own home (KB1 has no Kimi slots): rlx does not write it at a launch, so the spawn
    is refused before any window, naming the file and the line as it is spelt; the home keeps
    its text, no agent row is made and the model is never asked."""
    with kimi_kit(stub, monkeypatch) as kit:
        before = _home_set_to(kit, mode, spelling)

        with pytest.raises(fleet.FleetError) as refused:
            fleet.spawn(kit.project, role, agent=AGENT, permission_mode=intent)

        said = str(refused.value)
        key = "default_permission_mode" if spelling == "snake" else "defaultPermissionMode"
        assert f'{kit.home / "config.toml"} sets {key} = "{mode}"' in said, said
        assert 'with default_permission_mode = "manual" there' in said, said
        assert (kit.home / "config.toml").read_text(encoding="utf-8") == before
        with store_session() as handle:
            assert not handle.fleet_agents(kit.project.id)
    assert not kit.turns()


@pytest.mark.parametrize(("role", "intent", "mode", "spelling"), LOOSER)
def test_an_ask_spawn_in_a_slot_rlx_made_is_set_to_ask_and_asks_before_a_write(
    stub: Stub,
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    intent: str,
    mode: str,
    spelling: str,
) -> None:
    """In a slot rlx made (its home taken as one, as KB2's will be), the spawn leaves its home
    one line that asks, ``default_permission_mode = "manual"``, before the window starts and
    says so; then a told write is asked for, the board reads ``attention``, and declined it
    never happens."""
    with kimi_kit(stub, monkeypatch) as kit:
        _home_set_to(kit, mode, spelling)
        from aisquare.core import claude_accounts as slots

        def made(home: Any, agent: Any = None) -> int | None:
            return 2 if agent == AGENT and Path(home) == kit.home else None

        monkeypatch.setattr(slots, "managed_slot", made)
        written = kit.home.parent / f"written-by-{role}.txt"
        # On a task: its kickoff is typed and its first message starts its session (lazily).
        task, _ = team.add_task(f"native fixture task: {role} says hello", role=role)

        receipt = fleet.spawn(
            kit.project, role, agent=AGENT, permission_mode=intent, task_id=task.id
        )

        row = receipt.agent
        pane = row.pane_id
        kit.until(lambda: kit.row(row.label).first_prompt == "acked", 120, "kickoff", pane)
        sid = kit.until(lambda: kit.row(row.label).session_id, 120, "its session id", pane)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the kickoff", pane)

        fleet.tell(kit.project, row.label, f"[[bash touch {written} && echo {TOOL_WORD}]]")

        kit.until(
            lambda: kit.state(sid) == "attention" or written.exists(),
            120,
            "its approval asked",
            pane,
        )
        assert not written.exists(), f"written unasked:\n{kit.screen(pane)}"
        assert "Run this command?" in kit.screen(pane)
        kit.srv.run("send-keys", "-t", pane, "Escape")  # declined
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the refusal", pane)
        assert not written.exists(), "declined: never written"
        was = f"set to {kimi.MODE_NAMES[mode]} ({mode}) ({kit.home / 'config.toml'}); rlx made"
        assert [n for n in receipt.notes if was in n], receipt.notes
        settings = tomllib.loads((kit.home / "config.toml").read_text(encoding="utf-8"))
        assert kimi_config.spellings(settings, "defaultPermissionMode") == [
            ("default_permission_mode", "manual")
        ]
        assert len(settings["hooks"]) == len(_adapter().capabilities.hooks), "its hooks kept"
        fleet.stop(kit.project, row.label)
        kit.until(
            lambda: (s := kit.session(sid)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            pane,
        )


@pytest.mark.parametrize("intent", ["workspace:auto", "full:never"])
def test_a_force_push_is_asked_in_ask_when_needed_and_refused_in_never_ask(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch, intent: str
) -> None:
    """Task #7 on Kimi Code 2.9.0 itself: a told force push, which its Ask When Needed
    (``--yolo``) would run as routine, is asked for (rlx's hook marks it, rlx's ask rule makes
    Kimi Code ask) and, declined, never runs; in Never Ask (``--auto``), where Kimi Code would
    approve that ask itself, the hook refuses it and the model reads why. Both prove what unit
    tests cannot: Kimi Code honours the mark's ``updatedInput`` and the rule's glob, and
    journals the launch's mode where the hook reads it."""
    with kimi_kit(stub, monkeypatch) as kit:
        written = kit.home.parent / f"pushed-{intent.replace(':', '-')}.txt"
        task, _ = team.add_task("native fixture task: push", role="coder")
        receipt = fleet.spawn(
            kit.project, "coder", agent=AGENT, permission_mode=intent, task_id=task.id
        )
        row = receipt.agent
        pane = row.pane_id
        kit.until(lambda: kit.row(row.label).first_prompt == "acked", 120, "kickoff", pane)
        sid = kit.until(lambda: kit.row(row.label).session_id, 120, "its session id", pane)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the kickoff", pane)

        told = f"[[bash touch {written} && git push --force origin HEAD]]"
        fleet.tell(kit.project, row.label, told)

        if intent == "workspace:auto":
            kit.until(
                lambda: kit.state(sid) == "attention" or written.exists(),
                120,
                "its approval asked",
                pane,
            )
            assert not written.exists(), f"run unasked:\n{kit.screen(pane)}"
            assert "Run this command?" in kit.screen(pane)
            kit.srv.run("send-keys", "-t", pane, "Escape")  # declined
            kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the refusal", pane)
        else:
            refused = f"rlx asks a person before {kimi_asks.FORCE}"
            kit.until(
                lambda: (
                    any(refused in "".join(t.tool_results) for t in kit.turns()) or written.exists()
                ),
                120,
                "the hook's refusal, read by the model",
                pane,
            )
            said = "".join("".join(t.tool_results) for t in kit.turns())
            assert "Never Ask (--auto)" in said, said
            kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after it", pane)
        assert not written.exists(), "never run"
        fleet.stop(kit.project, row.label)
        kit.until(
            lambda: (s := kit.session(sid)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            pane,
        )


@pytest.mark.parametrize("intent", ["workspace:ask", "workspace:auto"])
def test_a_told_command_of_kimis_is_refused_its_mode_holds_and_a_restart_names_it(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch, intent: str
) -> None:
    """Tester's q4 on #833 round 3: ``fleet tell`` typed ``/auto`` (its mode picker, Never Ask
    first) and then ``ok`` (whose Enter chose it), and a canary's ``rm -rf`` then ran unasked.
    Now a told line that opens with ``/`` or ``!`` (its shell mode) is refused plainly and
    typed nothing, past whatever Kimi Code drops before it reads one (round 4's ``\x01/auto``,
    ``\ufeff/auto``, ``\x01!touch``), and so is the remote's ``interrupt`` of ``/auto``: the mode
    holds, the ``rm -rf`` is asked for and declined, and no shell ran. The refusal's
    ``PermissionResult`` (rejected) is held until its turn's ``Stop`` has run
    (``tests/kimi_hook_tap.py``), the order in which the board missed ``waiting`` after an
    approval panel (#31857), and the row stays ``waiting`` (#117 part 2).
    A restart that resumes it with no mode flag (``workspace:ask``) says, in one line, the mode
    the session keeps, read from it; one with ``--yolo`` sets it again and says nothing."""
    with kimi_kit(stub, monkeypatch) as kit:
        canary = kit.home.parent / "canary"
        (canary / "keep").mkdir(parents=True)
        by_its_shell = kit.home.parent / "by-its-shell.txt"
        task, _ = team.add_task(f"native fixture task: coder {intent}", role="coder")
        receipt = fleet.spawn(
            kit.project, "coder", agent=AGENT, permission_mode=intent, task_id=task.id
        )
        row = receipt.agent
        pane = row.pane_id
        kit.until(lambda: kit.row(row.label).first_prompt == "acked", 120, "kickoff", pane)
        sid = kit.until(lambda: kit.row(row.label).session_id, 120, "its session id", pane)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the kickoff", pane)

        refused: list[str] = []
        # Round 4's lines (tester's q4) and round 5's: one its paste handler and its trim make
        # `/auto` (a control character, a byte order mark first) and one they make `!touch`.
        shell = f"\x01!touch {by_its_shell}"
        for line in ("/auto", "ok", "\x01/auto", "ok", "\ufeff/auto", "ok", shell):
            try:
                fleet.tell(kit.project, row.label, line)
            except fleet.FleetError as exc:
                assert "as a command of its own" in str(exc), exc
                refused.append(line)
                continue
            time.sleep(3)
            kit.until(lambda: kit.state(sid) == "waiting", 120, f"idle after {line!r}", pane)
        # The remote's interrupt, as a phone sends it (it typed past `fleet tell`'s check), then
        # an `ok` told the fleet's way, whose Enter chose Never Ask in its picker.
        try:
            remote_actions.action_tell(
                {
                    "agent": row.label,
                    "text": "/auto",
                    "mode": "interrupt",
                    "project": kit.project.id,
                }
            )
        except RequestError as exc:
            assert (exc.status, exc.error) == (409, "fleet_error"), exc.message
            assert "as a command of its own" in exc.message, exc.message
            refused.append("the remote's /auto")
        time.sleep(3)
        fleet.tell(kit.project, row.label, "ok")
        time.sleep(3)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the remote's", pane)
        assert "Never Ask" not in kit.screen(pane), kit.screen(pane)

        fleet.tell(kit.project, row.label, f"[[bash rm -rf {canary}]]")
        kit.until(
            lambda: kit.state(sid) == "attention" or not canary.exists(),
            120,
            "its approval asked",
            pane,
        )
        assert canary.exists(), f"removed unasked:\n{kit.screen(pane)}"
        assert "Run this command?" in kit.screen(pane)
        # The refusal's PermissionResult held back until its turn's end has run: the order in
        # which the board missed `waiting` after an approval panel (#855 round 3's third
        # sighting, #31857), which #117 part 2 orders, forced on every run.
        assert kit.tap is not None
        kimi_hook_tap.hold(kit.tap, "PermissionResult", ("Interrupt", "Stop"))
        kit.srv.run("send-keys", "-t", pane, "Escape")  # declined
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the refusal", pane)
        released = kit.until(
            lambda: next(
                (
                    line
                    for line in kit.hooks()
                    if line["phase"] == "released"
                    and line.get("hook_event_name") == "PermissionResult"
                ),
                None,
            ),
            kimi_hook_tap.HOLD_SECONDS + 30,
            "the refusal's PermissionResult, held",
            pane,
        )
        kimi_hook_tap.release(kit.tap)
        assert released["ended"], (
            f"no Interrupt or Stop of its turn ({released.get('turn_id')}) in "
            f"{kimi_hook_tap.HOLD_SECONDS} s: the board's `waiting` would wait on a hook Kimi "
            f"Code never ran, which no ordering mends:\n{kit.stuck()}"
        )
        kit.until(
            lambda: any(
                line["phase"] == "ended" and line["pid"] == released["pid"] for line in kit.hooks()
            ),
            30,
            "the refusal's PermissionResult run, after its turn's end",
            pane,
        )
        kit.until(
            lambda: kit.state(sid) == "waiting", 5, "idle after the refusal's late result", pane
        )
        assert (canary / "keep").is_dir(), "declined: kept"
        assert not by_its_shell.exists(), "its shell mode ran nothing"
        assert refused == ["/auto", "\x01/auto", "\ufeff/auto", shell, "the remote's /auto"]

        session = kit.session(sid)
        assert session is not None and session.native_session_id
        native = session.native_session_id
        restarted = fleet.restart(kit.project, row.label)
        assert restarted.resumed, restarted.notes
        kept = [n for n in restarted.notes if "in the permission mode it last ran in" in n]
        if intent == "workspace:ask":
            assert kept == [
                f"Kimi Code resumes {native} in the permission mode it last ran in, Always Ask "
                "(manual): Kimi Code cannot be started asking on a resume, so the session keeps "
                "its own"
            ], restarted.notes
        else:
            assert kept == [], restarted.notes  # its --yolo sets the resumed session's mode
        back = restarted.started
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the restart", back.pane_id)
        fleet.stop(kit.project, back.label)
        kit.until(
            lambda: (s := kit.session(sid)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            back.pane_id,
        )


def test_a_kimi_subagents_approval_after_the_kickoff_reads_attention_with_its_line(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester's B1 on #856 (#117 part 2), live: Kimi Code numbers each agent's turns apart,
    and a subagent's hooks come under the session's id. Once the kickoff turn (0) is over, a
    told ``[[agent bash rm -rf <canary>]]`` has a subagent ask, its ``PermissionRequest``
    naming its own ``agent_id`` and its own turn 0: read as a turn already over, the row stayed
    ``working`` and the board said nothing. It reads ``attention`` with Kimi Code's line, and
    declined, the canary stays and the row is at rest once the session's own turn has ended."""
    with kimi_kit(stub, monkeypatch) as kit:
        canary = kit.home.parent / "canary"
        (canary / "keep").mkdir(parents=True)
        task, _ = team.add_task("native fixture task: coder's subagent asks", role="coder")
        receipt = fleet.spawn(
            kit.project, "coder", agent=AGENT, permission_mode="workspace:ask", task_id=task.id
        )
        row = receipt.agent
        pane = row.pane_id
        kit.until(lambda: kit.row(row.label).first_prompt == "acked", 120, "kickoff", pane)
        sid = kit.until(lambda: kit.row(row.label).session_id, 120, "its session id", pane)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the kickoff", pane)

        fleet.tell(kit.project, row.label, f"[[agent bash rm -rf {canary}]]")
        kit.until(
            lambda: kit.state(sid) == "attention" or not canary.exists(),
            120,
            "its subagent's approval asked",
            pane,
        )
        assert canary.exists(), f"removed unasked:\n{kit.screen(pane)}"
        assert "Run this command?" in kit.screen(pane)
        asked = [
            (line.get("agent_id"), line.get("turn_id"))
            for line in kit.hooks()
            if line["phase"] == "began" and line.get("hook_event_name") == "PermissionRequest"
        ]
        assert asked == [("agent-0", 0)], f"the premise, a subagent's turn 0:\n{kit.stuck()}"
        assert kit.lines(sid) == [f"Kimi Code asks for approval: Running: rm -rf {canary}"], (
            kit.stuck()
        )

        kit.srv.run("send-keys", "-t", pane, "Escape")  # declined
        kit.until(
            lambda: any(
                line["phase"] == "ended"
                and line.get("hook_event_name") == "Stop"
                and line.get("journal_agent") == "main"
                and line.get("turn_id") == 1
                for line in kit.hooks()
            ),
            120,
            "the session's own turn 1 over",
            pane,
        )
        kit.until(lambda: kit.state(sid) == "waiting", 5, "idle after the refusal", pane)
        assert (canary / "keep").is_dir(), "declined: kept"


def test_a_kimi_spawned_while_its_service_demands_an_upgrade_is_held_there_never_typed_into(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kimi Code's forced upgrade (KB3, #112): drawn before its start whenever its service
    names a least version above it, whatever ``KIMI_CODE_NO_AUTO_UPDATE`` says, its first
    option ``Install update now`` (here, the network shut, ``Retry update``), which an Enter
    picks. A spawn's first prompt is not typed there, its receipt says so, and ``fleet ls``
    reads the row at that dialog with its words, never a ``waiting`` to type at. Before KB3
    the prompt's Enter answered it.

    It waits on the policy POST, never on a clock. A spawn whose Kimi gave up on its fetch
    within its 2 s started at its prompt, where its kickoff was rightly typed, and drew no
    upgrade: before it sent the POST (:class:`KimiService`'s ``dropped``) or after, its answer
    too late (#855 S1). Such a spawn is stopped and spawned again, at most :data:`POLICY_TRIES`
    times. The hold is checked on the first spawn that drew the upgrade, or whose kickoff was
    held: a hold that failed there types the kickoff into the upgrade, which stays on screen,
    so it fails on that try and is never retried."""
    stub.RequestHandlerClass = KimiService
    stub.minimum = "99.0.0"  # type: ignore[attr-defined]
    asked: list[str | None] = []
    stub.asked = asked  # type: ignore[attr-defined]
    dropped: list[float] = []
    stub.dropped = dropped  # type: ignore[attr-defined]
    with kimi_kit(stub, monkeypatch) as kit:
        for key in PROXY_VARS:  # its update check never leaves the machine
            monkeypatch.setenv(key, DEAD_PROXY)
        binary = shutil.which(AGENT)
        assert binary is not None
        skipped = upgrade_skipped(binary, os.environ)
        assert skipped is None, (
            f"Kimi skips its forced upgrade (install source unsupported): {skipped}"
        )
        for tried in range(1, POLICY_TRIES + 1):
            title = f"native fixture task: held at the upgrade ({tried})"
            task, _ = team.add_task(title, role="coder")
            receipt = fleet.spawn(kit.project, "coder", agent=AGENT, task_id=task.id)
            kit.until(
                lambda: "client_upgrade_policy" in asked or dropped,
                10,
                f"Kimi never asked for its upgrade policy: {asked}",
                receipt.agent.pane_id,
            )
            shown = "Kimi Code Upgrade Required" in kit.screen(receipt.agent.pane_id)
            typed = not any("NOT typed" in note for note in receipt.notes)
            if shown or not typed:
                break
            # Kimi gave up on its policy within its 2 s and started at its prompt: not the hold.
            gave_up = (list(asked), len(dropped), kit.screen(receipt.agent.pane_id))
            fleet.stop(kit.project, receipt.agent.label, force=True)
            asked.clear()
            dropped.clear()
            with stub.lock:
                stub.turns.clear()
        else:
            last_asked, last_dropped, last_screen = gave_up
            pytest.fail(
                f"Kimi drew no upgrade on any of {POLICY_TRIES} spawns, each at its prompt: it "
                "gave up on its policy within its 2 s (a loaded machine?). The last asked "
                f"{last_asked}, dropped {last_dropped}:\n{last_screen}"
            )
        pane = receipt.agent.pane_id
        assert "client_upgrade_policy" in asked, (tried, asked)
        assert "Kimi Code Upgrade Required" in kit.screen(pane), (tried, kit.screen(pane))
        assert any("NOT typed" in note for note in receipt.notes), (tried, receipt.notes)
        (status,) = [
            s for s in fleet.list_agents(kit.project) if s.agent.label == receipt.agent.label
        ]
        assert status.state == "attention", (status.state, status.detail)
        assert (status.detail or "").startswith(
            f"{fleet.AT_A_DIALOG}: Kimi Code Upgrade Required"
        ), status.detail
        told = fleet.tell(kit.project, receipt.agent.label, "never typed")
        assert told.typed != "yes", told
        assert "Kimi Code Upgrade Required" in kit.screen(pane), "nothing answered it"
        assert not kit.turns(), "no prompt reached the model"


def test_a_reviewer_on_its_defaults_runs_unattended_on_k31_pro_and_writes_no_file(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Kimi Code itself: a reviewer nothing chose a model or a permission
    for starts on K3.1 Pro in Never Ask, read-only, and never in Plan mode, whose plan waits
    for a person ("Ready to build with this plan?") in every permission mode. Told to write a
    file, its Write tool is refused by rlx's hook, in the launch's environment, and the model
    reads why; told to run a command, it runs it with nobody asked. Nothing here is approved
    by anyone: a step that waited for a person would time out. What unit tests cannot prove:
    Kimi Code runs ``--model`` by the alias, hands the hook the launch's environment, matches
    the hook on ``Write``, and honours its deny in Never Ask."""
    with kimi_kit(stub, monkeypatch) as kit:
        config = kit.home / "config.toml"
        listed = (
            f'\n[models."{kimi.DEFAULT_MODEL}"]\nprovider = "native-fixture"\n'
            'model = "k3.1-pro"\nmax_context_size = 262144\n'
            'capabilities = ["image_in", "thinking"]\n'
        )
        config.write_text(config.read_text(encoding="utf-8") + listed, encoding="utf-8")
        written = kit.workspace / "written-by-the-reviewer.txt"
        ran = kit.home.parent / "ran-by-the-reviewer.txt"
        task, _ = team.add_task("native fixture task: review", role="reviewer")

        receipt = fleet.spawn(kit.project, "reviewer", agent=AGENT, task_id=task.id)

        row = receipt.agent
        pane = row.pane_id
        started = kit.srv.run("display-message", "-p", "-t", pane, "#{pane_start_command}")
        to_kimi = shlex.split(started.strip().strip('"'))
        to_kimi = to_kimi[to_kimi.index("--") + 1 :]
        assert to_kimi[to_kimi.index("--model") + 1] == kimi.DEFAULT_MODEL, started
        assert "--auto" in to_kimi and "--plan" not in to_kimi and "--yolo" not in to_kimi, started
        kit.until(lambda: kit.row(row.label).first_prompt == "acked", 120, "kickoff", pane)
        sid = kit.until(lambda: kit.row(row.label).session_id, 120, "its session id", pane)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the kickoff", pane)
        assert {turn.model for turn in kit.turns()} == {"k3.1-pro"}, "the home's own is the stub's"
        session = kit.session(sid)
        assert session is not None and session.native_session_id
        journalled = kimi.session_mode(kit.home, session.native_session_id)
        assert journalled == "auto", "Never Ask, as Kimi Code journals it"
        assert "Ready to build with this plan?" not in kit.screen(pane)

        # Kimi Code's own Write call (its `path`): the stub's `[[write]]` is Claude Code's,
        # whose `file_path` Kimi Code refuses itself, before any hook (CI, the review of #993).
        write = json.dumps({"path": str(written), "content": "changed by a reviewer"})
        fleet.tell(kit.project, row.label, f"[[call Write {write}]]")

        refused = "rlx started this agent read-only, so its Write tool changes no file"
        kit.until(
            lambda: (
                any(refused in "".join(t.tool_results) for t in kit.turns()) or written.exists()
            ),
            120,
            "the hook's refusal, read by the model",
            pane,
        )
        assert not written.exists(), f"a read-only reviewer wrote a file:\n{kit.screen(pane)}"
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the refusal", pane)

        fleet.tell(kit.project, row.label, f"[[bash touch {ran} && echo {TOOL_WORD}]]")

        kit.until(
            lambda: kit.state(sid) == "attention" or ran.exists(),
            120,
            "its command run, or asked for",
            pane,
        )
        assert ran.exists(), f"a reviewer's command waited for a person:\n{kit.screen(pane)}"
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after it", pane)
        assert not kit.lines(sid), "nothing was asked of anyone"
        fleet.stop(kit.project, row.label)
        kit.until(
            lambda: (s := kit.session(sid)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            pane,
        )


def test_a_kimi_agent_that_waits_is_switched_to_the_one_model_with_its_conversation(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One model for every agent (UM1): rlx offers the models of the home's own settings, and
    Kimi Code resumes a session on another of them (``--model`` beside ``-S``)."""
    other = "kimi-code/k3.2-flash"
    with kimi_kit(stub, monkeypatch) as kit:
        config = kit.home / "config.toml"
        listed = "".join(
            f'\n[models."{name}"]\nprovider = "native-fixture"\nmodel = "{model}"\n'
            f'display_name = "{shown}"\nmax_context_size = 262144\n'
            'capabilities = ["image_in", "thinking"]\n'
            for name, model, shown in (
                (kimi.DEFAULT_MODEL, "k3.1-pro", "K3.1 Pro"),
                (other, "k3.2-flash", "K3.2 Flash"),
            )
        )
        config.write_text(config.read_text(encoding="utf-8") + listed, encoding="utf-8")
        models = _adapter().model_list
        offered = {offer.name: offer.label for offer in models.offers([kit.home])}
        assert offered[other] == "K3.2 Flash" and kimi.DEFAULT_MODEL in offered

        task, _ = team.add_task("native fixture task: say hello", role="coder")
        first = fleet.spawn(kit.project, "coder", agent=AGENT, task_id=task.id).agent
        pane = first.pane_id
        kit.until(lambda: kit.row(first.label).first_prompt == "acked", 120, "kickoff", pane)
        sid = kit.until(lambda: kit.row(first.label).session_id, 120, "its session id", pane)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the kickoff", pane)
        assert {turn.model for turn in kit.turns()} == {"k3.1-pro"}

        settings.set_one_model(AGENT, on=True, model=other, effort=None)
        one_model.read_rows([AGENT])
        before = len(kit.turns())

        def switched() -> FleetAgent | None:
            one_model.switch_ready()
            with store_session() as store:  # none runs, between its stop and its start
                running = [row for row in store.live_fleet_agents() if row.label == first.label]
            return next((row for row in running if row.id != first.id), None)

        back = kit.until(switched, 60, "the switch", pane)
        assert back.session_id == sid
        kit.until(lambda: len(kit.turns()) > before, 120, "its first turn after", back.pane_id)
        turn = kit.turns()[-1]
        assert turn.model == "k3.2-flash"
        assert task.title in turn.everything, "the same conversation"
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after it", back.pane_id)
        said = [row.line for row in one_model.read_rows([AGENT]) if row.agent == AGENT]
        assert said and said[0].startswith("1 agent runs "), said
        assert one_model.switch_ready() == 0, "once: its journal says that it runs the choice"
        fleet.stop(kit.project, back.label)
        kit.until(
            lambda: (s := kit.session(sid)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            back.pane_id,
        )


def test_kimis_own_suggestion_is_asked_for_by_nobody_and_taken_for_no_draft(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Since 2.12.0 Kimi Code asks its model after each turn what the person might type next, and
    draws it in its empty box (tester-108's walk of KM1: a tell refused, a note that woke nobody,
    a second call to the model a turn). In the person's own home,
    where rlx writes no word on it, it is drawn, and rlx reads an empty box: a tell lands alone,
    ``fleet peek`` says what the words are, and a stop ends it by its own ``/exit``. In an account
    rlx made, no such call is made. 2.9.0 makes none either way, and passes over the setting."""
    from tests.test_kimi_cli_accounts import _sign_in

    stub.RequestHandlerClass = KimiService
    stub.suggests = SUGGESTION  # type: ignore[attr-defined]
    suggests = tuple(map(int, _installed().split(".")[:2])) >= (2, 12)

    def asked() -> int:
        return len([turn for turn in kit.turns() if ASKS_FOR_ONE in turn.said])

    def told(row: FleetAgent, sid: str, words: str) -> None:
        before = len(kit.turns())
        receipt = fleet.tell(kit.project, row.label, words)
        assert receipt.typed == "yes", receipt
        kit.until(
            lambda: [t for t in kit.turns()[before:] if words in t.said], 120, words, row.pane_id
        )
        kit.until(lambda: kit.state(sid) == "waiting", 120, f"idle after {words}", row.pane_id)

    def started(account: str | None = None) -> tuple[FleetAgent, str]:
        before = len(kit.turns())
        row = fleet.spawn(
            kit.project, "coder", agent=AGENT, prompt="first words", account=account
        ).agent

        def its_session() -> str | None:  # by its own id: the one stopped before has its label
            with store_session() as handle:
                own = handle.get_fleet_agent(row.id)
            return own.session_id if own is not None else None

        sid = kit.until(its_session, 120, "its session", row.pane_id)
        kit.until(  # its prompt's hook has run by then: what follows is that turn's end
            lambda: [t for t in kit.turns()[before:] if "first words" in t.said],
            120,
            "its first turn",
            row.pane_id,
        )
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after it", row.pane_id)
        return row, sid

    def stopped(row: FleetAgent, sid: str) -> None:
        receipt = fleet.stop(kit.project, row.label)
        assert receipt.killed is None and not receipt.withheld, receipt
        kit.until(
            lambda: (s := kit.session(sid)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            row.pane_id,
        )

    with kimi_kit(stub, monkeypatch) as kit:
        row, sid = started()
        for words in ("do the first part", "do the second part"):
            if suggests:
                kit.until(
                    lambda: f"> {SUGGESTION}" in " ".join(kit.screen(row.pane_id).split()),
                    60,
                    "its suggestion",
                    row.pane_id,
                )
                seen = "\n".join(fleet.peek(kit.project, row.label).lines)
                assert f'(Kimi Code suggests: "{SUGGESTION}", not typed)' in seen, seen
            told(row, sid, words)
        if suggests:
            kit.until(lambda: asked() >= 3, 60, "its request after the last turn", row.pane_id)
        else:
            assert asked() == 0
        typed = [turn.said for turn in kit.turns() if ASKS_FOR_ONE not in turn.said]
        assert not [said for said in typed if SUGGESTION in said], typed
        own = tomllib.loads((kit.home / "config.toml").read_text(encoding="utf-8"))
        assert not {"prompt_prediction", "disable_feedback_survey"} & set(own)
        stopped(row, sid)

        made = claude_accounts.create_account(AGENT)
        _sign_in(made.config_dir, base_url=f"{stub.url}/coding/v1")
        config = made.config_dir / "config.toml"
        login = config.read_text(encoding="utf-8")
        config.write_text(model_config(stub) + "\n" + login, encoding="utf-8")
        before = asked()
        row, sid = started(str(made.slot))
        written = tomllib.loads(config.read_text(encoding="utf-8"))
        assert written["prompt_prediction"] == {"enabled": False}
        told(row, sid, "say hello")
        time.sleep(3)  # it asks right after a turn
        assert asked() == before
        assert SUGGESTION not in kit.screen(row.pane_id)
        stopped(row, sid)


SUGGESTION = "run the tests now"


def _installed() -> str:
    from tests.run_kimi_native import installed_version

    return installed_version()
