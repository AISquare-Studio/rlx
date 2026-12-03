"""The fleet on a real Kimi Code-backed Claude Code slot, end to end (task #94, KIMI A3).

Opt-in and live: run ``AISQUARE_TEST_KIMI=1 pytest tests/test_claude_native_kimi_fleet.py`` on a
machine whose owner wrote a Kimi Code Console key to ``~/.config/rlx-dev/kimi-code.key``
(:data:`KEY_FILE`, mode 0600). Skipped without either. It spends Kimi Code membership quota:
two tiny prompts, a tool call and a ``/status``, no more.

What it does, through the fleet path a user takes (the ``native`` kit of
``tests/test_claude_native.py``: a home, a project and a tmux server of their own, all
removed after):

1. Makes a throwaway Kimi-backed slot from the key file (read by path, never printed) as
   ``rlx accounts add --kimi --key-file`` does (``services.kimi_slots.add``), the workspace
   trusted.
2. ``fleet spawn coder --account <slot>`` with a first message that asks for one Bash call.
   The pane reaches the prompt with no dialog; the session joins the board; the tool runs;
   the answer comes from ``k3.1-pro``.
3. ``fleet stop``: the session ends through its own ``SessionEnd``.
4. ``fleet restart``: the same session id resumes, on the Kimi slot; ``/status`` names Kimi's
   base URL; ``fleet tell`` reaches it and it answers.
5. The slot is removed as ``rlx accounts remove`` removes it, its key file with it.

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
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet, kimi_slots, team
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
    """The dev key, stripped. Held in memory only to hand to the slot's creation."""
    return KEY_FILE.read_text(encoding="utf-8").strip()


def kimi_slot(workspace: Path) -> ClaudeAccount:
    """A throwaway Kimi-backed slot under the test's own home, made the way ``rlx accounts add
    --kimi --key-file`` makes it (``services.kimi_slots.add``: the key checked with Kimi, the
    region found, the 0600 key file, Kimi's settings, the first-run answers, rlx's hooks),
    then ``workspace`` trusted, the one Bash call allowed and Claude Code's own side traffic
    off, as the native suites' config dirs have it."""
    added = kimi_slots.add(_key(), region=os.environ.get("AISQUARE_TEST_KIMI_REGION"))
    account = next(a for a in core.managed_accounts() if a.slot == added.status.account.slot)
    _merge(
        account.config_dir / "settings.json",
        env=dict(QUIET_ENV),
        permissions={"allow": [f"Bash(echo {TOOL_WORD})"]},
    )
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
        accounts_service.remove(account)  # `rlx accounts remove <slot>`: the slot and its key
        assert not (account.config_dir / claude_provider.KEY_FILE).exists()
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
