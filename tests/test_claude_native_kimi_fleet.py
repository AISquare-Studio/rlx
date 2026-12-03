"""The fleet on a real Kimi Code-backed Claude Code slot, end to end (task #94, KIMI A3).

Opt-in and live: run ``AISQUARE_TEST_KIMI=1 pytest tests/test_claude_native_kimi_fleet.py`` on a
machine whose owner wrote a Kimi Code Console key to ``~/.config/rlx-dev/kimi-code.key``
(:data:`KEY_FILE`, mode 0600). Skipped without either. It spends Kimi Code membership quota:
two tiny prompts, a tool call and a ``/status``, no more.

What it does, through the fleet path a user takes (the ``native`` kit of
``tests/test_claude_native.py``: a home, a project and a tmux server of their own, all
removed after):

1. Makes a throwaway Kimi-backed slot from the key file (read by path, copied into the slot's
   own 0600 key file, never printed): the marker's ``provider`` object, Kimi's settings and an
   ``apiKeyHelper``, rlx's hooks, the workspace trusted.
2. ``fleet spawn coder --account <slot>`` with a first message that asks for one Bash call.
   The pane reaches the prompt with no dialog; the session joins the board; the tool runs;
   the answer comes from ``k3.1-pro``.
3. ``fleet stop``: the session ends through its own ``SessionEnd``.
4. ``fleet restart``: the same session id resumes, on the Kimi slot; ``/status`` names Kimi's
   base URL; ``fleet tell`` reaches it and it answers.
5. The slot is removed with the home.

The key never reaches an assertion message, a log or the board: what is checked is read from
the screen, the transcript and the store, and none of them holds it (``apiKeyHelper``).
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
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
from aisquare.services import fleet, team
from tests.test_claude_native import (
    AGENT,
    QUIET_ENV,
    end_server,
    installed_claude,
    scrub_agent_env,
)

KEY_FILE = Path("~/.config/rlx-dev/kimi-code.key").expanduser()
"""The owner's dev key, read by path only."""
OPT_IN = "AISQUARE_TEST_KIMI"
T = TypeVar("T")

pytestmark = pytest.mark.skipif(
    os.environ.get(OPT_IN) != "1" or not KEY_FILE.is_file(),
    reason=f"opt-in live Kimi Code test: {OPT_IN}=1 and {KEY_FILE} (spends Kimi quota)",
)

TOOL_WORD = "kimi-e2e-tool-ok"
FIRST = (
    f"Use the Bash tool to run exactly `echo {TOOL_WORD}`. Then reply with the single word: done"
)
TOLD = "Reply with the single word: back"


def _key() -> str:
    """The dev key, stripped. Held in memory for the region probe and the slot's file only."""
    return KEY_FILE.read_text(encoding="utf-8").strip()


def _region(key: str) -> str:
    """The region whose ``/v1/models`` accepts the key: global first, then China, as A1's
    slot creation detects it. ``AISQUARE_TEST_KIMI_REGION`` names it outright."""
    named = os.environ.get("AISQUARE_TEST_KIMI_REGION")
    if named:
        return named
    for region, base in claude_provider.REGIONS.items():
        request = urllib.request.Request(
            base.rstrip("/") + "/v1/models", headers={"Authorization": f"Bearer {key}"}
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as answer:
                if answer.status == 200:
                    return region
        except (urllib.error.URLError, TimeoutError):
            continue
    pytest.fail("the dev key is accepted by neither Kimi region's /v1/models")


def kimi_slot(workspace: Path) -> ClaudeAccount:
    """A throwaway Kimi-backed slot under the test's own home, as A1's ``accounts add`` leaves
    one: marker, 0600 key file, Kimi's Claude Code settings, onboarding done, ``workspace``
    trusted, rlx's hooks installed."""
    key = _key()
    region = _region(key)
    account = core.create_account()
    marker = account.config_dir / core.MARKER
    data = json.loads(marker.read_text(encoding="utf-8"))
    data[claude_provider.MARKER_FIELD] = claude_provider.marker_record(
        region, claude_provider.DEFAULT_MODEL
    )
    marker.write_text(json.dumps(data, indent=2), encoding="utf-8")
    key_path = account.config_dir / claude_provider.KEY_FILE
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(key + "\n")
    del key
    model = claude_provider.DEFAULT_MODEL
    window = str(claude_provider.CONTEXT_WINDOWS[model])
    env = {
        claude_provider.BASE_URL_VAR: claude_provider.REGIONS[region],
        **dict.fromkeys(claude_provider.MODEL_VARS, model),
        claude_provider.EFFORT_VAR: "high",
        **dict.fromkeys(claude_provider.WINDOW_VARS, window),
        **QUIET_ENV,
    }
    settings = {
        "env": env,
        "apiKeyHelper": f"cat {shlex.quote(key_path.as_posix())}",
        "permissions": {"allow": [f"Bash(echo {TOOL_WORD})"]},
    }
    (account.config_dir / "settings.json").write_text(json.dumps(settings, indent=2))
    state = {
        "hasCompletedOnboarding": True,
        "lastOnboardingVersion": "2.1.335",
        "theme": "dark",
        "projects": {str(workspace): {"hasTrustDialogAccepted": True, "allowedTools": []}},
    }
    (account.config_dir / ".claude.json").write_text(json.dumps(state), encoding="utf-8")
    agents.install_hooks(AGENT, account.config_dir)
    assert claude_provider.is_kimi(account)
    return account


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


@pytest.fixture
def live(
    keychain_fake_for_children: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Live]:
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
        account = kimi_slot(workspace)
        config = load_config()
        config.fleet.tmux_socket = f"asq-kimi-native-{os.getpid()}"
        save_config(config)
        project = team.activate(workspace)
        srv = fleet.server(config.fleet)
        yield Live(project, srv, account, workspace)
    finally:
        if srv is not None:
            end_server(srv)
        shutil.rmtree(outside, ignore_errors=True)


def test_a_kimi_slot_spawns_joins_runs_a_tool_stops_and_resumes_its_session(live: Live) -> None:
    receipt = fleet.spawn(
        live.project,
        "coder",
        agent=AGENT,
        worktree=False,
        account=str(live.account.slot),
        prompt=FIRST,
    )
    row = receipt.agent
    assert row.account_slot == live.account.slot
    pane = row.pane_id

    # Board join: the session's SessionStart wrote its row; the first message was taken.
    live.until(lambda: live.session(row.session_id), 90, "the session on the board", pane)
    live.until(lambda: live.row(row.label).first_prompt == "acked", 90, "first prompt", pane)
    # One tool call, and the answer, from Kimi's model.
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

    # Restart: the same session, resumed on the Kimi slot.
    restarted = fleet.restart(live.project, row.label)
    assert restarted.resumed, restarted.notes
    back = restarted.started
    assert back.session_id == row.session_id and back.account_slot == live.account.slot
    live.ready(back.pane_id)

    # /status names Kimi's base URL (local, no model call).
    provider = claude_provider.provider_of(live.account)
    assert provider is not None
    host = urlparse(provider.base_url).hostname or provider.base_url
    live.srv.send_literal(back.pane_id, "/status")
    time.sleep(0.5)
    live.srv.send_keys(back.pane_id, "Enter")
    live.until(lambda: host in live.screen(back.pane_id), 30, f"/status: {host}", back.pane_id)
    live.srv.send_keys(back.pane_id, "Escape")
    live.ready(back.pane_id)

    # Tell reaches it, and it answers on the same conversation.
    before = len(_assistant_texts(live.transcript(row.session_id)))
    fleet.tell(live.project, back.label, TOLD)
    live.until(
        lambda: len(_assistant_texts(live.transcript(row.session_id))) > before,
        180,
        "an answer to the told line",
        back.pane_id,
    )
    live.until(lambda: live.state(row.session_id) == "waiting", 180, "idle again", back.pane_id)

    fleet.stop(live.project, back.label)
