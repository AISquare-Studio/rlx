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
        row, resumed = self.fleet.row(label), label in self.native
        self.count += 1
        if self.agent == "kimi":
            self._kimi(row, model, resumed)
        else:
            self._codex(row, model, resumed)
        return self.fleet.row(label)

    def _write(self, file: Path, *records: dict[str, Any]) -> None:
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a", encoding="utf-8") as handle:
            handle.writelines(json.dumps(record) + "\n" for record in records)

    def _kimi(self, row: FleetAgent, model: str, resumed: bool) -> None:
        native = self.native.setdefault(row.label, f"session_{uuid.uuid4()}")
        wire = self.home / "sessions" / "wd_w" / native / "agents" / "main" / "wire.jsonl"

        def said(event: str, **changes: Any) -> None:
            self._hook(row, event, {**EVENTS[event]["payload"], "session_id": native, **changes})

        def record(kind: str, **fields: Any) -> dict[str, Any]:
            at = int(datetime.now(tz=UTC).timestamp() * 1000)
            return {"type": kind, "agentId": "main", **fields, "time": at}

        said("SessionStart", source="resume" if resumed else "startup", model=self.default)
        said("UserPromptSubmit")
        spent = {"inputOther": 1200, "output": 30, "inputCacheRead": 0, "inputCacheCreation": 0}
        prompt = [{"type": "text", "text": "carry on"}]
        self._write(
            wire,
            record("turn.prompt", input=prompt, origin={"kind": "user"}),
            record("usage.record", model=model, usage=spent, usageScope="turn"),
        )
        said("Stop", turn_id=self.count, transcript_path=str(wire))
        reply = {"provider": "kimi", "model": model.rpartition("/")[2]}
        self._write(wire, record("turn.ended", turnId=0, reason="completed", replyModel=reply))

    def _codex(self, row: FleetAgent, model: str, resumed: bool) -> None:
        native = self.native.setdefault(row.label, str(uuid.uuid4()))
        rollout = self.home / "sessions" / "2026" / "12" / "30"
        rollout = rollout / f"rollout-2026-12-30T10-00-00-{native}.jsonl"
        asked = {"session_id": native, "transcript_path": str(rollout), "model": model}
        self._hook(row, "SessionStart", {**asked, "source": "resume" if resumed else "startup"})
        turn = f"turn-{self.count}"
        self._hook(row, "UserPromptSubmit", {**asked, "turn_id": turn, "prompt": "carry on"})
        stamp = datetime.now(tz=UTC).isoformat().replace("+00:00", "Z")
        context = {"turn_id": turn, "cwd": str(self.fleet.project.root), "model": model}
        said = {"type": "message", "role": "assistant", "content": []}
        self._write(
            rollout,
            {"timestamp": stamp, "type": "turn_context", "payload": context},
            {"timestamp": stamp, "type": "response_item", "payload": said},
        )
        ended = {"turn_id": turn, "stop_hook_active": False, "last_assistant_message": "Done."}
        self._hook(row, "Stop", {**asked, **ended})
