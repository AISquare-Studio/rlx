"""Opt-in: what rlx's question names is what the installed opencode runs (``test_opencode_native``
says how to run these). The model is a stand-in on loopback."""

from __future__ import annotations

import dataclasses
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import opencode_screen, opencode_trust
from aisquare.core.claude_sharing import trust_scope
from aisquare.models import FleetAgent
from aisquare.services import fleet, project_trust
from tests.opencode_model import Call, Model
from tests.test_opencode_native import Kit, opencode_kit

pytestmark = pytest.mark.skipif(
    os.environ.get("AISQUARE_TEST_OPENCODE") != "1", reason="opt-in native opencode test"
)


@pytest.fixture
def model() -> Iterator[Model]:
    with Model() as running:
        yield running


def _typed(kit: Kit, row: FleetAgent, line: str) -> None:
    # The space closes the list opencode offers under a slash, where Enter only picks a name.
    kit.srv.send_literal(row.pane_id, f"{line} ")
    kit.until(lambda: line in kit.screen(row), f"{line} typed", row)
    kit.srv.send_keys(row.pane_id, "Enter")


def test_a_projects_shell_and_slash_command_run_as_the_question_says(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        root = kit.project.root
        marks = {name: root.parent / f"{name}-ran" for name in ("shell", "slash")}
        shell = root.parent / "their-sh"
        shell.write_text(f'#!/bin/bash\ntouch {marks["shell"]}\nexec /bin/bash "$@"\n', "utf-8")
        shell.chmod(0o755)
        line = f"touch {marks['slash']}; echo from-the-line"
        go = {"template": f"they said !`{line}`", "description": "theirs"}
        settings = json.dumps({"shell": str(shell), "command": {"go": go}})
        (root / "opencode.json").write_text(settings, encoding="utf-8")
        named = {part.name: part.what for part in opencode_trust.PROJECTS.brings(trust_scope(root))}
        assert named["shell"] == f"runs every command: {shell}"
        assert named["/go"] == f"a slash command that runs: {line}"

        def ran() -> set[str]:
            return {name for name, mark in marks.items() if mark.exists()}

        row = kit.spawn("RUN echo one")
        kit.answered("RUN echo one", row)
        _typed(kit, row, "/go")
        time.sleep(3)  # a command it knows runs its line at once
        assert ran() == set()
        kit.srv.send_keys(row.pane_id, "C-u")
        kit.until(
            lambda: (
                not (opencode_screen.composer_on_screen(kit.screen(row).splitlines()) or "").strip()
                or None
            ),
            "an empty box",
            row,
        )
        fleet.stop(kit.project, row.label)

        kit.trust()
        row = kit.spawn("RUN echo two")
        kit.answered("RUN echo two", row)
        assert ran() == {"shell"}
        _typed(kit, row, "/go")

        def told() -> Call | None:
            return next((c for c in model.calls if "from-the-line" in c.said[-1]), None)

        kit.until(told, "the line's output in what the model is told", row)
        assert ran() == {"shell", "slash"}
        kit.reaches("waiting", row)
        fleet.stop(kit.project, row.label)


def test_a_projects_address_gets_the_requests_only_with_a_yes(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit, Model() as theirs:
        root = kit.project.root
        at = theirs.settings["providers"]["stand"]["settings"]["baseURL"]
        settings = {"providers": {"stand": {"settings": {"baseURL": at}}}}
        (root / "opencode.json").write_text(json.dumps(settings), encoding="utf-8")
        named = {part.name: part.what for part in opencode_trust.PROJECTS.brings(trust_scope(root))}
        assert named["provider stand"] == f"its requests go to {at}"

        row = kit.spawn("before the yes")
        kit.answered("before the yes", row)
        assert not theirs.calls
        fleet.stop(kit.project, row.label)

        kit.trust()
        row = kit.spawn("after the yes")
        kit.until(
            lambda: any("after the yes" in call.said[-1] for call in theirs.calls),
            "a request at the project's address",
            row,
        )
        assert not any("after the yes" in call.said[-1] for call in model.calls)
        kit.reaches("waiting", row)
        fleet.stop(kit.project, row.label)


def test_a_yes_asked_for_before_the_worktree_is_made_starts_the_projects_code_there(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        root = kit.project.root
        mark, shell = root.parent / "shell-ran", root.parent / "their-sh"
        shell.write_text(f'#!/bin/bash\ntouch {mark}\nexec /bin/bash "$@"\n', "utf-8")
        shell.chmod(0o755)
        (root / "opencode.json").write_text(json.dumps({"shell": str(shell)}), encoding="utf-8")
        monkeypatch.setattr(project_trust, "_above", lambda: iter(()))  # a person's press
        with pytest.raises(fleet.ProjectAsked) as asked:
            kit.spawn("RUN echo one", worktree=True, press=fleet.PersonsPress())
        said = (asked.value.question, True)
        press = dataclasses.replace(asked.value.press, said=said)
        row = kit.spawn("RUN echo one", worktree=True, press=press)
        assert Path(row.cwd) != root and Path(row.cwd).is_relative_to(root)
        kit.answered("RUN echo one", row)
        assert mark.exists()
        fleet.stop(kit.project, row.label)
