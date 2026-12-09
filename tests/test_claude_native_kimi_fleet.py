"""The fleet on a Kimi Code-backed Claude Code slot, end to end, on the real Claude Code (task
#94, KIMI A3).

Run ``AISQUARE_TEST_CLAUDE=1 pytest tests/test_claude_native_kimi_fleet.py``; every Claude leg
of CI runs it (``tests/run_claude_native.py``). Kimi Code's Anthropic-compatible endpoint is
played by the native suite's loopback stub (:class:`KimiStub`), which answers ``GET
/coding/v1/models`` as Kimi does for a key it takes, and records what each request was signed
with. No account, network or quota is spent. The same round trip against Kimi itself is
``tests/test_kimi_live_e2e.py``, opt-in, on the owner's dev key.

What :func:`round_trip` does, through the fleet path a user takes (a home, a project and a tmux
server of their own, all removed after, :func:`fleet_kit`):

1. A Kimi-backed slot is made as ``rlx accounts add --kimi --key-file`` makes it
   (``services.kimi_slots.add``: the key checked with Kimi, the 0600 key file, Kimi's settings
   and ``apiKeyHelper``, the first-run answers, rlx's hooks), the workspace trusted.
2. ``fleet spawn coder --account <slot>`` with a first message that asks for one Bash call:
   the session joins the board, the first message is taken, the tool runs, the answer comes
   from the slot's model.
3. ``fleet stop``: the session ends through its own ``SessionEnd``.
4. ``fleet restart``: the same session id resumes on the Kimi slot; ``/status`` names the
   slot's base URL; ``fleet tell`` reaches it and it answers.
5. The slot is removed as ``rlx accounts remove`` removes it, its key file with it.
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
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, TypeVar
from urllib.parse import urlparse

import pytest

from aisquare.core import agents, selfcli
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_provider, get_adapter
from aisquare.core.agent_adapters.types import screen_of
from aisquare.core.config import load_config, save_config
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxServer
from aisquare.models import ClaudeAccount, FleetAgent, ProjectInfo, TeamSession
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet, kimi_slots, team
from tests.test_claude_native import (  # noqa: F401 - `pytestmark`: the native suite's opt-in
    AGENT,
    QUIET_ENV,
    Stub,
    _Messages,
    end_server,
    installed_claude,
    pytestmark,
    scrub_agent_env,
)

T = TypeVar("T")

FAKE_KEY = "sk-kimi-test-native-not-a-real-key-0000"
"""The key the stub plays Kimi for: the slot's ``apiKeyHelper`` reads it from the slot's file."""
TOOL_WORD = "kimi-e2e-tool-ok"
LIVE_FIRST = (
    f"Use the Bash tool to run exactly `echo {TOOL_WORD}`. Then reply with the single word: done"
)
LIVE_TOLD = "Reply with the single word: back"
BOARD_TOLD = "[[bash aisquare board]]"
"""The stub's told line: a board command, run as the restarted agent's Bash call. On a Kimi slot
the agent runs in acceptEdits (auto mode's check is Anthropic's), where a command no rule allows
waits for a person: it runs on the rule ``accounts add --kimi`` wrote (R1 B1), and on nothing
the test allowed by hand."""


# --- the stub as Kimi Code's endpoint ------------------------------------------------------


class _KimiMessages(_Messages):
    """The native stub's Messages endpoint, under Kimi's ``/coding/`` prefix, that also answers
    the key check (``GET /coding/v1/models``: 200 for :data:`FAKE_KEY`, 401 for anything
    else) and records every request's credentials (:attr:`KimiStub.signed`)."""

    server: KimiStub

    def _signed(self) -> None:
        with self.server.lock:
            self.server.signed.append(
                (
                    self.path.split("?", 1)[0],
                    self.headers.get("x-api-key"),
                    self.headers.get("authorization"),
                )
            )

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] == "/coding/v1/models":
            self._signed()
            known = self.headers.get("x-api-key") == FAKE_KEY
            body = {"data": [{"id": claude_provider.DEFAULT_MODEL}]} if known else {}
            self._send(200 if known else 401, json.dumps(body).encode())
            return
        super().do_GET()

    def do_POST(self) -> None:
        self._signed()
        super().do_POST()


class KimiStub(Stub):
    """:class:`tests.test_claude_native.Stub` as Kimi Code's endpoint (:class:`_KimiMessages`)."""

    def __init__(self) -> None:
        super().__init__()
        self.RequestHandlerClass = _KimiMessages
        self.signed: list[tuple[str, str | None, str | None]] = []
        """``(path, x-api-key, authorization)`` of every request, in order."""

    @property
    def base_url(self) -> str:
        return f"{self.url}/coding/"


# --- the fleet's kit and its round trip ---------------------------------------------------


def kimi_slot(
    workspace: Path, key: str, region: str | None = None, *, new: bool = False
) -> ClaudeAccount:
    """A throwaway Kimi-backed slot under the test's own home, made the way ``rlx accounts add
    --kimi --key-file`` makes it (``services.kimi_slots.add``), then ``workspace`` trusted and
    Claude Code's own side traffic off, as the native suites' config dirs have it. Its
    permissions are what the add wrote, nothing more (R1 B1: the round trip passed on rules the
    test seeded by hand, which no slot had). ``key`` is held in memory only to hand to the
    slot's creation."""
    added = kimi_slots.add(key, region=region, new=new)
    account = next(a for a in core.managed_accounts() if a.slot == added.status.account.slot)
    settings = account.config_dir / "settings.json"
    written = json.loads(settings.read_text(encoding="utf-8")).get("permissions", {})
    assert written.get("allow") == claude_provider.board_rules(), written
    _merge(settings, env=dict(QUIET_ENV))
    _merge(
        core.claude_json_path(account),
        projects={str(workspace): {"hasTrustDialogAccepted": True, "allowedTools": []}},
    )
    assert claude_provider.is_kimi(account) and core.hooks_in(account)
    return account


def _merge(path: Path, **fields: Any) -> None:
    """``fields`` into the JSON object in ``path``, a mapping merged into its own."""
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for name, value in fields.items():
        data[name] = {**data.get(name, {}), **value} if isinstance(value, dict) else value
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


@dataclass
class Live:
    project: ProjectInfo
    srv: TmuxServer
    account: ClaudeAccount
    workspace: Path

    def screen(self, pane: str) -> str:
        return self.srv.run("capture-pane", "-p", "-t", pane)

    def until(self, check: Callable[[], T | None], seconds: float, what: str, pane: str) -> T:
        deadline = time.monotonic() + seconds
        while not (found := check()):
            if time.monotonic() >= deadline:
                raise AssertionError(f"{what}:\n{self.screen(pane)}")
            time.sleep(0.5)
        return found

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

    def ready(self, pane: str, seconds: float = 90) -> None:
        ready_on_screen = screen_of(get_adapter(AGENT)).ready_on_screen
        assert ready_on_screen is not None
        self.until(lambda: ready_on_screen(self.screen(pane).splitlines()), seconds, "ready", pane)

    def transcript(self, session_id: str | None) -> list[dict[str, Any]]:
        found = self.session(session_id)
        if found is None or not found.transcript_path:
            return []
        path = Path(found.transcript_path)
        if not path.is_file():
            return []
        records = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
        return records


def _assistant_texts(records: list[dict[str, Any]]) -> list[tuple[str | None, str]]:
    """``(model, text)`` of every assistant text block, oldest first."""
    found = []
    for record in records:
        message = record.get("message") or {}
        if record.get("type") != "assistant" or not isinstance(message.get("content"), list):
            continue
        for block in message["content"]:
            if isinstance(block, dict) and block.get("type") == "text":
                found.append((message.get("model"), str(block.get("text", ""))))
    return found


def _tool_results(records: list[dict[str, Any]]) -> str:
    texts = []
    for record in records:
        content = (record.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                texts.append(json.dumps(block.get("content")))
    return "\n".join(texts)


@contextmanager
def fleet_kit(
    key: str, monkeypatch: pytest.MonkeyPatch, region: str | None = None
) -> Iterator[Live]:
    """A home, a git workspace, a project and a tmux server of the test's own, outside every
    sandbox's temp roots, and a Kimi slot made from ``key`` in that home. The slot is removed
    as ``rlx accounts remove`` removes it, its key file with it; the rest after."""
    binary = installed_claude()
    monkeypatch.setenv("PATH", os.pathsep.join([str(Path(binary).parent), os.environ["PATH"]]))
    outside = Path(tempfile.mkdtemp(prefix="asq-kimi-", dir="/var/tmp")).resolve()
    srv: TmuxServer | None = None
    try:
        workspace = outside / "w"
        workspace.mkdir()
        subprocess.run(["git", "init", "-q", str(workspace)], check=True)
        scrub_agent_env(monkeypatch)
        monkeypatch.chdir(workspace)
        monkeypatch.setenv("AISQUARE_HOME", str(outside / "h"))
        monkeypatch.setattr(
            agents, "_aisquare_command", lambda *a, **k: shlex.join(selfcli.argv_for([]))
        )
        account = kimi_slot(workspace, key, region)
        config = load_config()
        config.fleet.tmux_socket = f"asq-kimi-native-{os.getpid()}"
        save_config(config)
        project = team.activate(workspace)
        srv = fleet.server(config.fleet)
        yield Live(project, srv, account, workspace)
        accounts_service.remove(account)  # `rlx accounts remove <slot>`: the slot and its key
        assert not (account.config_dir / claude_provider.KEY_FILE).exists()
    finally:
        if srv is not None:
            end_server(srv)
        shutil.rmtree(outside, ignore_errors=True)


def round_trip(live: Live, first: str, told: str) -> str | None:
    """Spawn, board join, one tool call, stop, restart on the same session, ``/status`` naming
    the slot's base URL, tell and its answer, stop. The session id."""
    receipt = fleet.spawn(
        live.project,
        "coder",
        agent=AGENT,
        worktree=False,
        account=str(live.account.slot),
        prompt=first,
    )
    row = receipt.agent
    assert row.account_slot == live.account.slot
    pane = row.pane_id

    # Board join: the session's SessionStart wrote its row; the first message was taken.
    live.until(lambda: live.session(row.session_id), 90, "the session on the board", pane)
    live.until(lambda: live.row(row.label).first_prompt == "acked", 90, "first prompt", pane)
    # One tool call, and the answer, from the slot's model.
    live.until(
        lambda: TOOL_WORD in _tool_results(live.transcript(row.session_id)),
        180,
        "the Bash call's result",
        pane,
    )
    live.until(lambda: live.state(row.session_id) == "waiting", 180, "idle after its turn", pane)
    answered = _assistant_texts(live.transcript(row.session_id))
    assert answered, "an answer in the transcript"
    assert {model for model, _ in answered} == {claude_provider.DEFAULT_MODEL}, answered

    # Stop: the agent exits through its own SessionEnd.
    fleet.stop(live.project, row.label)
    live.until(
        lambda: (s := live.session(row.session_id)) is not None and s.ended_at is not None,
        60,
        "its SessionEnd",
        pane,
    )

    # Restart: the same session, resumed on the Kimi slot, in acceptEdits (not auto: its
    # check is Anthropic's), and it answers the restart's hand-off line.
    answered_before = len(_assistant_texts(live.transcript(row.session_id)))
    restarted = fleet.restart(live.project, row.label)
    assert restarted.resumed, restarted.notes
    back = restarted.started
    assert back.session_id == row.session_id and back.account_slot == live.account.slot
    live.until(
        lambda: len(_assistant_texts(live.transcript(row.session_id))) > answered_before,
        240,
        "an answer to the restart's hand-off line",
        back.pane_id,
    )
    live.until(lambda: live.state(row.session_id) == "waiting", 240, "idle after it", back.pane_id)
    live.ready(back.pane_id)

    # /status names the slot's base URL (local, no model call).
    provider = claude_provider.provider_of(live.account)
    assert provider is not None
    where = urlparse(provider.base_url).netloc or provider.base_url
    live.srv.send_literal(back.pane_id, "/status")
    time.sleep(0.5)
    live.srv.send_keys(back.pane_id, "Enter")
    live.until(lambda: where in live.screen(back.pane_id), 30, f"/status: {where}", back.pane_id)
    live.srv.send_keys(back.pane_id, "Escape")
    live.ready(back.pane_id)

    # Tell reaches it, and it answers on the same conversation.
    before = len(_assistant_texts(live.transcript(row.session_id)))
    fleet.tell(live.project, back.label, told)
    live.until(
        lambda: len(_assistant_texts(live.transcript(row.session_id))) > before,
        180,
        "an answer to the told line",
        back.pane_id,
    )
    live.until(lambda: live.state(row.session_id) == "waiting", 180, "idle again", back.pane_id)

    fleet.stop(live.project, back.label)
    return row.session_id


# --- on the real Claude Code, the stub as Kimi --------------------------------------------


@pytest.fixture
def kimi(monkeypatch: pytest.MonkeyPatch) -> Iterator[KimiStub]:
    """The stub as both of Kimi's regions: a slot made now points its base URL at it."""
    stub = KimiStub()
    with stub:
        regions = MappingProxyType({name: stub.base_url for name in claude_provider.REGIONS})
        monkeypatch.setattr(claude_provider, "REGIONS", regions)
        yield stub


def test_a_kimi_slot_spawns_joins_runs_a_tool_stops_and_resumes_its_session(
    kimi: KimiStub,
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with fleet_kit(FAKE_KEY, monkeypatch) as live:
        round_trip(live, f"[[bash echo {TOOL_WORD}]]", BOARD_TOLD)

    # Every turn went to the slot's base URL, on the slot's model, whatever the fleet's window
    # asked for (the settings' model pins map Claude Code's aliases onto it).
    assert kimi.turns, "no turn reached the Kimi endpoint"
    assert {turn.path for turn in kimi.turns} == {"/coding/v1/messages"}
    assert {turn.model for turn in kimi.turns} == {claude_provider.DEFAULT_MODEL}
    # The restart resumed the conversation: the told turn carries the first one's tool result.
    assert TOOL_WORD in kimi.turns[-1].everything
    # The told board command ran with no dialog, on the rule the add wrote: its result came
    # back (a dialog no one answers sends none, and the wait above times out).
    assert kimi.turns[-1].tool_results, "the board command's result"
    # Signed by the slot's key helper alone: the key check and every turn carry the slot's
    # key, as x-api-key and, where sent, as a bearer token; nothing else.
    assert kimi.signed[0][0] == "/coding/v1/models"
    for path, api_key, bearer in kimi.signed:
        assert api_key == FAKE_KEY, path
        assert bearer in (None, f"Bearer {FAKE_KEY}"), path


# --- a slot made before the board rules: spawn, switch and restart onto it ------------------

DIALOG = ("requires approval", "Do you want to proceed")
"""What Claude Code's permission dialog says: a Kimi session waiting for a person."""


def _as_made_before_board_rules(account: ClaudeAccount) -> None:
    """``account`` as rlx wrote a Kimi slot before the board rules (rc/kimi 10c64569d, the
    owner's slot 8): no permissions block, no merge record."""
    from aisquare.core import claude_sharing

    path = account.config_dir / "settings.json"
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings.pop("permissions", None)
    path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    (account.config_dir / claude_sharing.MERGED_RECORD).unlink(missing_ok=True)


def _allow(account: ClaudeAccount) -> Any:
    settings = json.loads((account.config_dir / "settings.json").read_text(encoding="utf-8"))
    return settings.get("permissions", {}).get("allow")


def _result_count(records: list[dict[str, Any]]) -> int:
    return sum(
        1
        for record in records
        for block in ((record.get("message") or {}).get("content") or [])
        if isinstance(block, dict) and block.get("type") == "tool_result"
    )


def _ran_unasked(live: Live, pane: str, session_id: str | None, before: int, what: str) -> None:
    """The told Bash call ran: its result is in the transcript, and no permission dialog came
    first (one is a failure at once: no one answers it, and the agent waits for good)."""

    def ran() -> bool:
        screen = live.screen(pane)
        if any(word in screen for word in DIALOG):
            raise AssertionError(f"{what}: a permission dialog\n{screen}")
        return _result_count(live.transcript(session_id)) > before

    live.until(ran, 120, what, pane)
    live.until(lambda: live.state(session_id) == "waiting", 120, f"idle after {what}", pane)


def _told_board(
    live: Live, label: str, pane: str, session_id: str | None, what: str, told: str = BOARD_TOLD
) -> None:
    """``told`` (:data:`BOARD_TOLD`) typed into ``label`` once it waits at its prompt, and its
    Bash call run unasked."""
    live.ready(pane, 120)
    live.until(lambda: live.state(session_id) == "waiting", 120, f"waiting before {what}", pane)
    before = _result_count(live.transcript(session_id))
    live.until(
        lambda: fleet.tell(live.project, label, told, note=False).delivered,
        60,
        f"{what}: the told line typed",
        pane,
    )
    _ran_unasked(live, pane, session_id, before, what)


def test_a_kimi_slot_made_before_the_board_rules_runs_them_after_spawn_switch_and_restart(
    kimi: KimiStub,
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Board #31421: the board rules were written at the add alone, so a slot made before
    them (the owner's slot 8) never got them, and its agent waited at its first ``aisquare
    board`` after a spawn, a switch onto it and a restart alike. Every launch onto a Kimi slot
    now makes sure of them, with ``[accounts] share_settings`` off (its default)."""
    with fleet_kit(FAKE_KEY, monkeypatch) as live:
        first = live.account
        second = kimi_slot(live.workspace, FAKE_KEY, new=True)
        for account in (first, second):
            _as_made_before_board_rules(account)
            assert _allow(account) is None
        assert not load_config().accounts.share_settings

        # Spawn onto the first, its first message the board command.
        receipt = fleet.spawn(
            live.project,
            "coder",
            agent=AGENT,
            worktree=False,
            account=str(first.slot),
            prompt=BOARD_TOLD,
        )
        row = receipt.agent
        live.until(lambda: live.session(row.session_id), 90, "on the board", row.pane_id)
        _ran_unasked(live, row.pane_id, row.session_id, 0, "spawn: aisquare board")
        assert _allow(first) == claude_provider.board_rules()

        # A switch Kimi to Kimi onto the second, resumed, and the board command told.
        assert _allow(second) is None
        switched = fleet.switch(live.project, row.label, to=str(second.slot))
        assert switched.resumed and switched.to_slot == second.slot, switched.notes
        moved = switched.started
        _told_board(live, moved.label, moved.pane_id, row.session_id, "switch: aisquare board")
        assert _allow(second) == claude_provider.board_rules()
        # git status needs no rule in acceptEdits (read-only); one command line that joins it
        # to a board command runs too, now that the board command has its rule (#31396: a
        # resumed coder waited on 'aisquare board and git status').
        for told in ("[[bash git status]]", "[[bash git status && aisquare board]]"):
            _told_board(live, moved.label, moved.pane_id, row.session_id, f"switch: {told}", told)

        # A restart on the second, its rules taken out again first: the launch writes them.
        fleet.stop(live.project, moved.label)
        live.until(
            lambda: (s := live.session(row.session_id)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            moved.pane_id,
        )
        _as_made_before_board_rules(second)
        restarted = fleet.restart(live.project, moved.label)
        assert restarted.resumed, restarted.notes
        back = restarted.started
        _told_board(live, back.label, back.pane_id, row.session_id, "restart: aisquare board")
        assert _allow(second) == claude_provider.board_rules()
        fleet.stop(live.project, back.label)
        live.until(
            lambda: (s := live.session(row.session_id)) is not None and s.ended_at is not None,
            60,
            "its last SessionEnd",
            back.pane_id,
        )


def test_the_plain_claudes_deny_on_a_board_command_is_kept_and_claude_code_refuses_it(
    kimi: KimiStub,
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Board #31436 and #31441: the plain claude's deny of ``Bash(aisquare task done:*)``, and
    one equal to a board rule (``Bash(aisquare note:*)``), were dropped from the Kimi slot, and
    its agent ran them unprompted. A deny is merged whatever it catches: Claude Code refuses
    the command, with no dialog. An ask broader than the board rules (``Bash(aisquare:*)``) is
    not merged: ``aisquare board`` runs unasked."""
    plain = accounts_service.settings_source()  # the test's own home (isolated_agent_home)
    plain.parent.mkdir(parents=True, exist_ok=True)
    plain.write_text(
        json.dumps(
            {
                "permissions": {
                    "ask": ["Bash(aisquare:*)"],
                    "deny": ["Bash(aisquare task done:*)", "Bash(aisquare note:*)"],
                }
            }
        ),
        encoding="utf-8",
    )
    with fleet_kit(FAKE_KEY, monkeypatch) as live:
        written = json.loads((live.account.config_dir / "settings.json").read_text())
        assert written["permissions"]["deny"] == [
            "Bash(aisquare task done:*)",
            "Bash(aisquare note:*)",
        ]
        assert "ask" not in written["permissions"] or not written["permissions"]["ask"]

        receipt = fleet.spawn(
            live.project,
            "coder",
            agent=AGENT,
            worktree=False,
            account=str(live.account.slot),
            prompt=BOARD_TOLD,
        )
        row = receipt.agent
        live.until(lambda: live.session(row.session_id), 90, "on the board", row.pane_id)
        _ran_unasked(live, row.pane_id, row.session_id, 0, "spawn: aisquare board")

        for told in ("[[bash aisquare task done 1]]", "[[bash aisquare note hi]]"):
            before = _tool_results(live.transcript(row.session_id))
            _told_board(live, row.label, row.pane_id, row.session_id, f"told: {told}", told)
            refused = _tool_results(live.transcript(row.session_id))[len(before) :]
            assert "denied" in refused, (told, refused)
        fleet.stop(live.project, row.label)
        live.until(
            lambda: (s := live.session(row.session_id)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            row.pane_id,
        )
