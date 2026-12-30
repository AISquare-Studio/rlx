"""A fleet on a fake tmux whose agents take turns through rlx's own hooks, for the tests of the
one model for every agent (UM1, ``services.one_model``).

An agent's turn is what its hooks and its transcript say of one (:meth:`Fleet.turn`): the
session's start, the prompt, a reply by a model, the turn's end. The worker the hooks start is
kept in ``workers`` and run where a test says (:meth:`Fleet.work`), as the detached
``rlx hook one-model`` would. Time passes only by :meth:`Fleet.later`.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import launch_seal
from aisquare.core.config import load_config
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamSession
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks as hooks_service
from aisquare.services import one_model
from aisquare.services import settings as settings_service
from tests.test_fleet_service import FakeTmux, _comes_up_as_claude, _command, _flag

CLAUDE = "claude-code"
OPUS, OLD_OPUS = "claude-opus-5-6", "claude-opus-5-5"
SONNET, FABLE = "claude-sonnet-5-6", "claude-fable-5-2"


@dataclass
class Fleet:
    """The stand-in fleet of one test."""

    project: ProjectInfo
    tmux: FakeTmux
    monkeypatch: pytest.MonkeyPatch
    workers: list[list[str]] = field(default_factory=list)
    ahead: timedelta = timedelta(0)
    mode: str = "acceptEdits"
    """The permission mode Claude Code records with a prompt: what :data:`INPUT_BOX` shows."""

    # --- the setting and the clock

    def tick(
        self, model: str = "opus", effort: str | None = "high", *, agent: str = CLAUDE
    ) -> None:
        settings_service.set_one_model(agent, on=True, model=model, effort=effort)
        self.look()

    def untick(self, agent: str = CLAUDE) -> None:
        held = load_config().agents.one_model[agent]
        settings_service.set_one_model(agent, on=False, model=held.model or "", effort=held.effort)
        self.look()

    def look(self) -> list[one_model.Row]:
        """The page's read, which is also when a change is first seen."""
        return list(one_model.read_rows([CLAUDE]))

    def line(self, agent: str = CLAUDE) -> str:
        return next(row.line for row in self.look() if row.agent == agent)

    def later(self, seconds: float = one_model.UNDO_SECONDS + 1) -> None:
        self.ahead += timedelta(seconds=seconds)

    def now(self) -> datetime:
        return datetime.now(tz=UTC) + self.ahead

    # --- agents

    def spawn(self, role: str = "coder", **kwargs: Any) -> FleetAgent:
        kwargs.setdefault("worktree", False)
        return fleet_service.spawn(self.project, role, **kwargs).agent

    def row(self, label: str) -> FleetAgent:
        """The agent that runs under ``label`` now."""
        with store_session() as store:
            found = [a for a in store.live_fleet_agents() if a.label == label]
        assert len(found) == 1, found
        return found[0]

    def session(self, label: str) -> TeamSession:
        with store_session() as store:
            session = store.get_session(self.row(label).session_id or "")
        assert session is not None
        return session

    def transcript(self, agent: FleetAgent) -> Path:
        return self.project.root / f"{agent.session_id}.jsonl"

    def write(self, agent: FleetAgent, *records: dict[str, Any]) -> None:
        with self.transcript(agent).open("a", encoding="utf-8") as handle:
            for record in records:
                stamp = datetime.now(tz=UTC).isoformat().replace("+00:00", "Z")
                handle.write(json.dumps({"timestamp": stamp, **record}) + "\n")

    def hook(self, event: str, agent: FleetAgent, **payload: Any) -> None:
        self.monkeypatch.setenv(FLEET_AGENT_ENV_VAR, agent.id)
        self.monkeypatch.setenv("AISQUARE_ROLE", agent.role)
        body = {
            "session_id": agent.session_id,
            "cwd": str(self.project.root),
            "transcript_path": str(self.transcript(agent)),
            **payload,
        }
        try:
            done = CliRunner().invoke(app, ["hook", event], input=json.dumps(body))
        finally:
            self.monkeypatch.delenv(FLEET_AGENT_ENV_VAR)
            self.monkeypatch.delenv("AISQUARE_ROLE")
        assert done.exit_code == 0, done.output

    def begin(self, agent: FleetAgent, prompt: str = "carry on") -> None:
        """A prompt taken: the agent is in a turn."""
        self.hook("session-start", agent, source="startup")
        self.asks(agent, prompt)

    def asks(self, agent: FleetAgent, prompt: str = "carry on") -> None:
        """A prompt taken by an agent whose session has started."""
        self.hook("user-prompt-submit", agent, prompt=prompt)
        self.write(
            agent,
            {
                "type": "user",
                "permissionMode": self.mode,
                "message": {"role": "user", "content": prompt},
            },
        )

    def reply(self, agent: FleetAgent, model: str, text: str = "Done.") -> None:
        content = [{"type": "text", "text": text}]
        self.write(
            agent,
            {
                "type": "assistant",
                "message": {"role": "assistant", "model": model, "content": content},
            },
        )

    def turn(self, label: str, model: str, text: str = "Done.") -> FleetAgent:
        """A whole turn of ``label``'s agent, answered by ``model``."""
        agent = self.row(label)
        self.begin(agent)
        self.reply(agent, model, text)
        self.hook("stop", agent, last_assistant_message=text)
        return agent

    def model_command(self, agent: FleetAgent, model: str, shown: str) -> None:
        """A person's ``/model`` in its window, as Claude Code records it."""
        said = f"Set model to `{shown}` and saved as your default for new sessions"
        self._command(agent, "model", model, said)

    def effort_command(self, agent: FleetAgent, effort: str) -> None:
        """A person's ``/effort`` there."""
        said = f"Set effort level to {effort} (saved as your default for new sessions): …"
        self._command(agent, "effort", effort, said)

    def _command(self, agent: FleetAgent, name: str, args: str, said: str) -> None:
        caveat, command, answer = (str(uuid.uuid4()) for _ in range(3))

        def record(at: str, content: str, **extra: Any) -> dict[str, Any]:
            message = {"role": "user", "content": content}
            stamp = self.now().isoformat().replace("+00:00", "Z")
            return {"type": "user", "uuid": at, "timestamp": stamp, "message": message, **extra}

        self.write(
            agent,
            record(caveat, "<local-command-caveat>The command below…", isMeta=True),
            record(
                command,
                f"<command-name>/{name}</command-name>\n<command-message>{name}</command-message>"
                f"\n<command-args>{args}</command-args>",
                parentUuid=caveat,
            ),
            record(
                answer,
                f"<local-command-stdout>{said}</local-command-stdout>",
                parentUuid=command,
            ),
        )

    # --- the worker

    def a_killed_worker_is_gone(self) -> None:
        """The process of a worker that a test kills is this one, which runs on: a start of it
        that has no row reads as cut off all the same, and by this fleet's clock."""
        since = launch_seal.written_since
        self.monkeypatch.setattr(launch_seal, "starter_gone", lambda record: True)
        self.monkeypatch.setattr(launch_seal, "written_since", lambda at: since(at - self.ahead))

    def strays(self) -> list[str]:
        """The windows with an agent in them that is on no list, so that no stop reaches it."""
        with store_session() as store:
            listed = {row.pane_id for row in store.fleet_agents(self.project.id, live_only=False)}
        return sorted(set(self.tmux.facts) - listed)

    def work(self) -> int:
        """Run the worker, as the hooks' detached one would."""
        self.workers.clear()
        return one_model.switch_ready()

    def launched(self, index: int = -1) -> tuple[str | None, str | None]:
        """The model and effort a window was started on."""
        command = _command(self.tmux, index)
        return _flag(command, "--model"), _flag(command, "--effort")


def fleet_of(tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch) -> Fleet:
    """A :class:`Fleet` of ``project``, its panes drawing an idle, empty input box."""
    tmux.draws_box = True
    _comes_up_as_claude(tmux, monkeypatch)
    comes_up = tmux.pane_facts
    monkeypatch.setattr(  # a pane that is gone has none, as tmux answers
        tmux, "pane_facts", lambda pane: comes_up(pane) if pane in tmux.facts else None
    )
    fleet = Fleet(project, tmux, monkeypatch)
    monkeypatch.setattr(hooks_service, "_detach", lambda argv: fleet.workers.append(list(argv)))
    monkeypatch.setattr(one_model, "_sleep", lambda seconds: None)
    monkeypatch.setattr(one_model, "_now", fleet.now)
    monkeypatch.setattr(one_model, "_ticked_at", None)
    return fleet
