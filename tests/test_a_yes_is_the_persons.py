"""A yes to a project's own code: the command that asks for it at a terminal of the person's own,
and the app that tells them of each one there is, with the way to take it back
(``services.project_trust``, ``cli.ui.trust_notice``)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from textual.app import App
from textual.pilot import Pilot
from typer.testing import CliRunner, Result

from aisquare.cli import accounts as accounts_cli
from aisquare.cli.app import app
from aisquare.cli.ui import toasts, trust_notice
from aisquare.cli.ui.clipboard import ClipboardApp
from aisquare.cli.ui.project_code import ProjectCodeScreen
from aisquare.cli.ui.trust_notice import ProjectTrusted, TrustNotice, yes_said
from aisquare.core import launch_seal, paths
from aisquare.core import tmux as tmux_core
from aisquare.core.agent_adapters import opencode_trust
from aisquare.core.agent_adapters.types import ProjectPart
from aisquare.core.tmux import Completed
from aisquare.models import ClaudeAccount
from aisquare.services import project_trust
from tests.project_asks import WORK
from tests.test_project_trust import AGENT, brings_code, person, slots  # noqa: F401 — fixtures
from tests.ui_workers import settle_page

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")

APP = "rlx asks them in its app"


def _answers(slot: ClaudeAccount) -> dict[str, bool]:
    return opencode_trust.PROJECTS.read(slot)


@pytest.fixture
def theirs(tmp_path: Path) -> Path:
    """A project that brings code of its own."""
    root = tmp_path / "theirs"
    root.mkdir()
    brings_code(root)
    return root


# --- the command ----------------------------------------------------------------------------------


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A terminal to ask at, which is none of rlx's windows."""
    monkeypatch.setattr(accounts_cli, "not_interactive_reason", lambda: None)
    monkeypatch.setattr(project_trust, "in_a_window_of_rlx", lambda: False)


def _trust(folder: Path, said: str = "", *before: str) -> Result:
    return CliRunner().invoke(app, [*before, "accounts", "trust", str(folder)], input=said)


def test_the_command_names_what_runs_and_asks(
    person: None,  # noqa: F811
    slots: list[ClaudeAccount],  # noqa: F811
    terminal: None,
    theirs: Path,
) -> None:
    refused = _trust(theirs, "\n")
    assert "an MCP server: npx db-mcp" in refused.output and "deploy.js" in refused.output
    assert "you did not say yes" in " ".join(refused.output.split())
    assert [_answers(slot) for slot in slots] == [{}, {}]

    given = _trust(theirs, "y\n")
    assert given.exit_code == 0 and given.output.count("[y/N]") == 1, "one question, not one each"
    assert [_answers(slot) for slot in slots] == [{str(theirs.resolve()): True}] * 2
    assert "[y/N]" not in _trust(theirs, "").output, "what is trusted is not asked again"


@pytest.mark.parametrize("why", ["script", "window", "json", "agent"])
def test_without_a_terminal_of_their_own_the_command_gives_nothing(
    why: str,
    person: None,  # noqa: F811
    slots: list[ClaudeAccount],  # noqa: F811
    terminal: None,
    theirs: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if why == "script":
        monkeypatch.setattr(accounts_cli, "not_interactive_reason", lambda: "stdin is not a TTY")
    elif why == "window":
        monkeypatch.setattr(project_trust, "in_a_window_of_rlx", lambda: True)
    elif why == "agent":
        monkeypatch.setattr(project_trust, "_above", lambda: iter(({"CLAUDECODE": "1"},)))
    said = _trust(theirs, "y\n", *(["--json"] if why == "json" else []))
    assert APP in " ".join(said.output.split()) and "[y/N]" not in said.output
    if why != "json":
        assert "✓" not in said.output and "nothing was trusted" in said.output
    assert [_answers(slot) for slot in slots] == [{}, {}]


def test_sync_copies_no_yes_without_a_terminal_of_their_own(
    person: None,  # noqa: F811
    slots: list[ClaudeAccount],  # noqa: F811
    terminal: None,
    theirs: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = str(theirs.resolve())
    opencode_trust.PROJECTS.grant(slots[0], key)
    monkeypatch.setattr(accounts_cli, "not_interactive_reason", lambda: "stdin is not a TTY")
    CliRunner().invoke(app, ["accounts", "trust", "--sync"])
    assert _answers(slots[1]) == {}
    monkeypatch.setattr(accounts_cli, "not_interactive_reason", lambda: None)
    CliRunner().invoke(app, ["accounts", "trust", "--sync"])
    assert _answers(slots[1]) == {key: True}


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (Completed(0, "/dev/ttys001\n/dev/ttys009\n", ""), True),
        (Completed(0, "/dev/ttys001\n", ""), False),
        (Completed(1, "", "no server running on /tmp/x\n"), False),
        (Completed(1, "", "lost server\n"), True),
    ],
    ids=["its-window", "another", "no-server", "no-answer"],
)
def test_a_window_of_rlxs_is_told_by_its_terminal(
    answer: Completed, expected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """By the terminal itself: a command can drop every variable that would say so."""
    monkeypatch.setattr(os, "ttyname", lambda _fd: "/dev/ttys009")
    monkeypatch.setattr(launch_seal, "recorded_windows", list)
    monkeypatch.setattr(shutil, "which", lambda *_, **__: "/usr/bin/tmux")
    monkeypatch.setattr(tmux_core, "_tmux", lambda *_, **__: answer)
    assert project_trust.in_a_window_of_rlx() is expected


# --- the person is told ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(trust_notice, "SOON", 0.01)
    yield


class Told(App[None]):
    """An app with the notice alone."""

    def __init__(self) -> None:
        super().__init__()
        self.trust = TrustNotice(self)

    def on_mount(self) -> None:
        self.trust.trust_opened()

    def on_project_trusted(self, event: ProjectTrusted) -> None:
        self.trust.yes_given(event.yes)


def _told(app: App[Any]) -> list[str]:
    return [one.message for one in app._notifications]


def _asks(app: App[Any]) -> list[toasts.Ask]:
    return list(toasts.offered_asks(app).values())


async def _look(pilot: Pilot[Any]) -> None:
    assert isinstance(pilot.app, Told)
    pilot.app.trust.look_for_yeses()
    await settle_page(pilot.app)


def _in_the_app(go: Callable[[Pilot[Any]], Awaitable[None]]) -> None:
    async def run() -> None:
        async with Told().run_test() as pilot:
            await go(pilot)

    asyncio.run(run())


def test_a_yes_from_elsewhere_is_told_until_it_is_answered_and_then_never_again(
    slots: list[ClaudeAccount],  # noqa: F811
    theirs: Path,
) -> None:
    key = str(theirs.resolve())
    opencode_trust.PROJECTS.grant(slots[1], key)  # as a process that writes the record itself

    async def leaves(pilot: Pilot[Any]) -> None:
        await settle_page(pilot.app)
        assert _told(pilot.app) == [yes_said((AGENT, key), here=False)]
        assert "If you did not say so, take it back." in _told(pilot.app)[0]
        await _look(pilot)
        assert len(_told(pilot.app)) == 1, "told once, however often rlx looks"

    async def closes(pilot: Pilot[Any]) -> None:
        await settle_page(pilot.app)
        (ask,) = _asks(pilot.app)
        ask.closed()
        pilot.app.clear_notifications()
        await settle_page(pilot.app)
        await _look(pilot)
        assert _told(pilot.app) == []

    async def nothing(pilot: Pilot[Any]) -> None:
        await settle_page(pilot.app)
        assert _told(pilot.app) == []

    _in_the_app(leaves)
    _in_the_app(closes)  # the app was closed over it: it is told again
    _in_the_app(nothing)
    assert _answers(slots[1]) == {key: True}


def test_a_notice_with_a_button_waits_while_the_question_is_up() -> None:
    """It would lie over what each part runs."""
    question = project_trust.Question(AGENT, WORK, (ProjectPart("db", "an MCP server", runs=True),))

    async def go() -> None:
        app = ClipboardApp[None]()

        def in_sight() -> list[bool]:
            return [toast.display for toast in app.screen.query(toasts.AskToast)]

        async with app.run_test(size=(120, 40), notifications=True) as pilot:
            never: list[str] = []
            toasts.show_ask(
                app,
                "a yes from elsewhere",
                button=trust_notice.TAKE_BACK,
                pressed=lambda: never.append("pressed"),
                closed=lambda: never.append("closed"),
                timeout=trust_notice.STAYS_FOR,
            )
            await settle_page(app)
            assert in_sight() == [True]
            await app.push_screen(ProjectCodeScreen(question))
            await settle_page(app)
            assert isinstance(app.screen, ProjectCodeScreen) and in_sight() == [False]
            await pilot.press("escape")
            await settle_page(app)
            assert in_sight() == [True] and never == []

    asyncio.run(go())


def test_take_back_ends_the_yes_on_every_account(
    slots: list[ClaudeAccount],  # noqa: F811
    theirs: Path,
) -> None:
    key = str(theirs.resolve())
    for slot in slots:
        opencode_trust.PROJECTS.grant(slot, key)

    async def go(pilot: Pilot[Any]) -> None:
        await settle_page(pilot.app)
        (ask,) = _asks(pilot.app)
        assert ask.button == "Take back"
        ask.pressed()
        await settle_page(pilot.app)
        assert any(said.startswith("Taken back.") for said in _told(pilot.app))

    _in_the_app(go)
    assert [_answers(slot) for slot in slots] == [{}, {}]


def test_a_yes_given_in_the_app_is_told_as_theirs_and_once(
    person: None,  # noqa: F811
    slots: list[ClaudeAccount],  # noqa: F811
    theirs: Path,
) -> None:
    asked = project_trust.question(AGENT, theirs, slots[0])
    assert asked is not None
    yes = (AGENT, asked.key)

    async def go(pilot: Pilot[Any]) -> None:
        await settle_page(pilot.app)
        project_trust.answer(asked, True)
        pilot.app.post_message(ProjectTrusted(*yes))
        for _ in range(100):
            await pilot.pause(0.02)
            if _told(pilot.app):
                break
        assert _told(pilot.app) == [yes_said(yes, here=True)]
        await _look(pilot)
        assert len(_told(pilot.app)) == 1

    _in_the_app(go)
    assert project_trust.yeses_not_shown() == []


def test_a_new_yes_is_told_again(
    person: None,  # noqa: F811
    slots: list[ClaudeAccount],  # noqa: F811
    theirs: Path,
) -> None:
    asked = project_trust.question(AGENT, theirs, slots[0])
    assert asked is not None
    project_trust.answer(asked, True)
    assert project_trust.yeses_not_shown() == [(AGENT, asked.key)]
    project_trust.yes_shown(AGENT, asked.key)
    assert project_trust.yeses_not_shown() == []
    project_trust.answer(asked, True)
    assert project_trust.yeses_not_shown() == [(AGENT, asked.key)], "given again"
    project_trust.yes_shown(AGENT, asked.key)
    project_trust.take_back(AGENT, asked.key)
    assert project_trust.yeses_not_shown() == []
    for slot in slots:
        opencode_trust.PROJECTS.grant(slot, asked.key)
    assert project_trust.yeses_not_shown() == [(AGENT, asked.key)], "taken back, then there again"


def test_a_file_that_says_nothing_readable_tells_again(
    slots: list[ClaudeAccount],  # noqa: F811
    theirs: Path,
) -> None:
    key = str(theirs.resolve())
    opencode_trust.PROJECTS.grant(slots[0], key)
    paths.trust_shown_path().write_text("[", encoding="utf-8")
    assert project_trust.yeses_not_shown() == [(AGENT, key)]
    paths.trust_shown_path().write_text(json.dumps({AGENT: "x"}), encoding="utf-8")
    assert project_trust.yeses_not_shown() == [(AGENT, key)]
