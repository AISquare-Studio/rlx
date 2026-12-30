"""Whole turns of Codex and Kimi Code for the tests of the one model for every agent (UM1), as
their own hooks and records tell rlx of one: ``tests.one_model_fleet`` has Claude Code's.

Kimi Code's payloads are 2.9.0's own (``tests/fixtures/agent_events/kimi.json``). Its
``SessionStart`` names the home's *default* model, whatever the session runs (read in its source:
``sessionExternalHooksService.ts`` sends ``getDefaultModelId()``), and no other hook of it names
one. What a session really runs is in its journal alone: a ``usage.record`` for each request,
written out before the ``Stop`` hook is called (``agentExternalHooksService.runStop``).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
from aisquare.models import ClaudeAccount, FleetAgent
from tests.one_model_fleet import Fleet

EVENTS = json.loads(
    (Path(__file__).parent / "fixtures" / "agent_events" / "kimi.json").read_text("utf-8")
)["events"]


class Turns:
    """The turns of one account's agents, whichever of the two agents it is of."""

    def __init__(self, fleet: Fleet, account: ClaudeAccount, *, default: str) -> None:
        self.fleet, self.home, self.agent = fleet, account.config_dir, account.agent
        self.default = default
        """What its home starts a session on by itself: what Kimi Code's ``SessionStart`` names."""
        self.native: dict[str, str] = {}
        self.count = 0

    def spawn(self, **kwargs: Any) -> str:
        kwargs = {"agent": self.agent, **kwargs}
        return self.fleet.spawn(**kwargs).label

    def _hook(self, row: FleetAgent, event: str, payload: dict[str, Any]) -> None:
        patch = self.fleet.monkeypatch
        patch.setenv(FLEET_AGENT_ENV_VAR, row.id)
        patch.setenv("AISQUARE_ROLE", row.role)
        said = ["hook", "event", "--agent", self.agent, "--event", event]
        body = {**payload, "hook_event_name": event, "cwd": str(self.fleet.project.root)}
        try:
            done = CliRunner().invoke(
                app, [*said, "--config-dir", str(self.home)], input=json.dumps(body)
            )
        finally:
            patch.delenv(FLEET_AGENT_ENV_VAR)
            patch.delenv("AISQUARE_ROLE")
        assert done.exit_code == 0, done.output
        assert "rlx:" not in done.stderr, done.stderr

    def turn(self, label: str, model: str) -> FleetAgent:
        """A whole turn of ``label``'s agent, answered by ``model``."""
        self.starts(label, model)
        self.begins(label, model)
        self.says(label, model)
        self.ends(label, model)
        return self.fleet.row(label)

    # --- a turn in parts: what the agent's hooks and its own record say as each comes

    def starts(self, label: str, model: str | None = None) -> None:
        """Its session starts, or is resumed: Codex names the ``model`` it was started on, Kimi
        Code its home's default."""
        resumed = label in self.native
        self._said(label, "SessionStart", model, source="resume" if resumed else "startup")

    def begins(self, label: str, model: str | None = None) -> None:
        """A prompt is taken."""
        self.count += 1
        if self.agent == "kimi":
            self._said(label, "UserPromptSubmit", model)
            prompt = [{"type": "text", "text": "carry on"}]
            asked = self._record("turn.prompt", input=prompt, origin={"kind": "user"})
            self._write(self._file(label), asked)
            return
        turn = f"turn-{self.count}"
        self._said(label, "UserPromptSubmit", model, turn_id=turn, prompt="carry on")

    def says(self, label: str, model: str) -> None:
        """A reply by ``model`` is in its record, and the turn goes on."""
        if self.agent == "kimi":
            spent = {"inputOther": 1200, "output": 30, "inputCacheRead": 0, "inputCacheCreation": 0}
            used = self._record("usage.record", model=model, usage=spent, usageScope="turn")
            self._write(self._file(label), used)
            return
        stamp = datetime.now(tz=UTC).isoformat().replace("+00:00", "Z")
        cwd = str(self.fleet.project.root)
        context = {"turn_id": f"turn-{self.count}", "cwd": cwd, "model": model}
        said = {"type": "message", "role": "assistant", "content": []}
        self._write(
            self._file(label),
            {"timestamp": stamp, "type": "turn_context", "payload": context},
            {"timestamp": stamp, "type": "response_item", "payload": said},
        )

    def ends(self, label: str, model: str) -> None:
        """The turn ends, its last reply by ``model``."""
        if self.agent == "kimi":
            wire = self._file(label)
            self._said(label, "Stop", model, turn_id=self.count, transcript_path=str(wire))
            reply = {"provider": "kimi", "model": model.rpartition("/")[2]}
            ended = self._record("turn.ended", turnId=0, reason="completed", replyModel=reply)
            self._write(wire, ended)
            return
        ended = {"turn_id": f"turn-{self.count}", "last_assistant_message": "Done."}
        self._said(label, "Stop", model, stop_hook_active=False, **ended)

    def _native(self, label: str) -> str:
        """The agent's own id of the session."""
        fresh = f"session_{uuid.uuid4()}" if self.agent == "kimi" else str(uuid.uuid4())
        return self.native.setdefault(label, fresh)

    def _file(self, label: str) -> Path:
        native = self._native(label)
        if self.agent == "kimi":
            return self.home / "sessions" / "wd_w" / native / "agents" / "main" / "wire.jsonl"
        rollout = self.home / "sessions" / "2026" / "12" / "30"
        return rollout / f"rollout-2026-12-30T10-00-00-{native}.jsonl"

    def _said(self, label: str, event: str, model: str | None, **changes: Any) -> None:
        row = self.fleet.row(label)
        if self.agent == "kimi":
            names = {"model": self.default} if event == "SessionStart" else {}
            payload = {**EVENTS[event]["payload"], "session_id": self._native(label), **names}
        else:
            payload = {"session_id": self._native(label), "transcript_path": str(self._file(label))}
            payload["model"] = model or self.default
        self._hook(row, event, {**payload, **changes})

    def _record(self, kind: str, **fields: Any) -> dict[str, Any]:
        at = int(datetime.now(tz=UTC).timestamp() * 1000)
        return {"type": kind, "agentId": "main", **fields, "time": at}

    def _write(self, file: Path, *records: dict[str, Any]) -> None:
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a", encoding="utf-8") as handle:
            handle.writelines(json.dumps(record) + "\n" for record in records)
