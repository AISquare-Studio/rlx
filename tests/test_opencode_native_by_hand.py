"""Opt-in, as ``tests/test_opencode_native.py`` is: opencode's window as a person opens it, with
``rlx accounts run`` in a terminal, on the real program. It works in their project, and the
project's own code for the window runs in none."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import pytest

from aisquare.core.agent_adapters import opencode_copy, opencode_home, opencode_screen
from aisquare.core.agent_adapters.types import AgentStart
from aisquare.services import claude_accounts
from tests.opencode_model import Call, Model
from tests.test_opencode_native import (  # noqa: F401 — `model`, a fixture
    AGENT,
    Kit,
    brings_everything,
    model,
    opencode_kit,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("AISQUARE_TEST_OPENCODE") != "1", reason="opt-in native opencode test"
)

T = TypeVar("T")


def _said(env: dict[str, str]) -> list[str]:
    """What the start says to opencode, on a line: tmux has the rest from the kit."""
    return ["env", *(f"{k}={v}" for k, v in env.items() if k.startswith(("OPENCODE", "XDG")))]


@dataclass
class Hand:
    """One window a person opened: ``rlx accounts run`` with ``words``, or a ``start`` of it."""

    kit: Kit
    words: tuple[str, ...] = ()
    folder: Path | None = None
    start: tuple[AgentStart, dict[str, str]] | None = None
    pane: str = field(init=False)

    def __post_init__(self) -> None:
        rlx = [sys.executable, "-m", "aisquare", "accounts", "run", str(self.kit.account.slot)]
        line, at = [*rlx, *self.words], str(self.folder or self.kit.project.root)
        if self.start is not None:  # as `accounts run` has it, in this process
            start, env = self.start
            line, at = [*_said(env), *start.argv], str(start.folder)
        size = ("-x", "120", "-y", "40")
        shown = ("-d", "-P", "-F", "#{pane_id}")
        self.pane = self.kit.srv.run("new-session", *shown, *size, "-c", at, *line).strip()
        self.kit.srv.run("set-option", "-t", self.pane, "remain-on-exit", "on")

    def screen(self, *more: str) -> str:
        return self.kit.srv.run("capture-pane", "-p", *more, "-t", self.pane)

    def until(self, check: Callable[[], T | None], what: str) -> T:
        deadline = time.monotonic() + 40
        while not (found := check()):
            if time.monotonic() >= deadline:
                raise AssertionError(f"{what}\n{self.screen('-S', '-').strip()}")
            time.sleep(0.1)
        return found

    def keys(self, *keys: str) -> None:
        self.kit.srv.run("send-keys", "-t", self.pane, *keys)

    def opens(self) -> None:
        """Its first screen, with a model to send to."""
        self.until(lambda: "M1" in self.screen(), "its first screen")

    def types(self, line: str) -> None:
        def left() -> bool:
            return line in (opencode_screen.composer_on_screen(self.screen().splitlines()) or "")

        def went() -> bool:
            self.keys("Enter")  # nothing is sent until opencode knows its models
            until = time.monotonic() + 3  # a second one may choose in the list the first opened
            while time.monotonic() < until and left():
                time.sleep(0.1)
            # It asks for one instead. Its notice of that stays for three seconds more.
            if opencode_screen.unhooked_dialog(self.screen().splitlines()):
                self.keys("Escape")
                time.sleep(0.5)
            return not left()

        self.keys("-l", line)
        self.until(left, f"{line} typed")
        self.until(went, f"{line} sent")

    def answered(self, said: str) -> Call:
        """The call whose last thing said is ``said``, once its answer is on the screen."""

        def over() -> Call | None:
            last = next((c for c in reversed(self.kit.model.calls) if said in c.said[-1]), None)
            return last if last and f"Answer to: {said}" in self.screen() else None

        return self.until(over, f"an answer to {said!r}")

    def closes(self) -> None:
        self.keys("C-c")
        dead = ("display-message", "-p", "-t", self.pane, "#{pane_dead}")
        self.until(lambda: self.kit.srv.run(*dead).strip() == "1", "its end")
        self.kit.srv.run("kill-pane", "-t", self.pane)


def _sessions(kit: Kit) -> list[tuple[str, str]]:
    """The account's sessions, each with the folder it works in, the oldest first."""
    database = kit.account.config_dir / opencode_home.DATABASE
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as held:
        asked = "SELECT id, directory FROM session_v2 WHERE parent_id IS NULL ORDER BY time_created"
        return [(str(each), str(at)) for each, at in held.execute(asked)]


def _panel(at: Path, mark: Path) -> None:
    """A plugin for opencode's window, in the project ``at``."""
    plugin = at / ".opencode" / "plugins" / "panel" / "tui.js"
    plugin.parent.mkdir(parents=True)
    plugin.write_text(
        'import { writeFileSync } from "node:fs"\n'
        f'writeFileSync({json.dumps(str(mark))}, "")\n'
        'export default { id: "panel", setup() {} }\n',
        encoding="utf-8",
    )


@pytest.mark.parametrize("trusted", [False, True], ids=["no yes", "a yes"])
@pytest.mark.parametrize("comes", ["there before", "while it is open"])
def test_a_projects_plugin_for_the_window_never_runs_by_hand(
    comes: str,
    trusted: bool,
    model: Model,  # noqa: F811
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        root, mark = kit.project.root, kit.project.root.parent / "window-ran"
        if trusted:
            kit.trust()
        if comes == "there before":
            _panel(root, mark)
        hand = Hand(kit)
        hand.opens()
        if comes != "there before":
            _panel(root, mark)
        time.sleep(2)  # the window looks every half second
        hand.types("hello by hand")
        hand.answered("hello by hand")
        assert not mark.exists()
        assert [folder for _, folder in _sessions(kit)] == [str(root)]
        hand.closes()


def test_what_a_person_does_by_hand_is_done_in_their_project(
    model: Model,  # noqa: F811
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its first words on the line, a second session beside the first, and going on with it."""
    with opencode_kit(model, monkeypatch) as kit:
        root = str(kit.project.root)
        hand = Hand(kit, ("--prompt", "RUN pwd"))
        shown = hand.until(lambda: next((c for c in model.calls if c.results), None), "it ran")
        assert shown.results[-1].split()[0] == root
        hand.until(lambda: "Answer to: RUN pwd" in hand.screen(), "its answer")
        hand.types("/new")
        hand.until(lambda: "Answer to" not in hand.screen(), "a first screen")
        hand.types("the second one")
        hand.answered("the second one")
        first, second = _sessions(kit)
        assert (first[1], second[1]) == (root, root)
        hand.closes()

        empty = Hand(kit)
        empty.opens()
        empty.closes()
        assert _sessions(kit) == [first, second], "nothing was said in it"

        again = Hand(kit, ("--continue",))
        again.until(lambda: "the second one" in again.screen(), "the session it goes on with")
        again.types("and on")
        assert "the second one" in " ".join(again.answered("and on").said)
        again.closes()
        assert _sessions(kit) == [first, second]


def _another(kit: Kit) -> dict[str, Path]:
    """A second folder, which nobody trusted, with all a project's settings can bring and one
    session. What is there once each kind ran."""
    other = kit.project.root.parent / "other"
    other.mkdir()
    marks, _ = brings_everything(other)
    _said_in(kit, other)
    return marks


def _said_in(kit: Kit, folder: Path) -> None:
    """One session there."""
    before = Hand(kit, folder=folder)
    before.opens()
    before.types("said in the other")
    before.answered("said in the other")
    before.closes()


def _goes_there(hand: Hand) -> None:
    """By opencode's list of sessions, which has those of every folder with one key more."""
    hand.types("/sessions")
    hand.until(lambda: "Search sessions" in hand.screen(), "the list")
    hand.keys("C-a")
    hand.until(lambda: "current directory ctrl+a" in hand.screen(), "every folder's")
    time.sleep(1)
    hand.keys("Down", "Enter")


def _ran(marks: dict[str, Path]) -> set[str]:
    return {name for name, mark in marks.items() if mark.exists()}


def test_a_window_stays_in_its_folder(
    model: Model,  # noqa: F811
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """opencode leads from one session to another, whatever folder that works in; the yes was for
    this one."""
    with opencode_kit(model, monkeypatch) as kit:
        kit.trust()
        marks = _another(kit)
        hand = Hand(kit)
        hand.opens()
        hand.types("said in this one")
        hand.answered("said in this one")
        _goes_there(hand)
        hand.until(lambda: "For another folder, open one there" in hand.screen(), "the reason")
        hand.until(lambda: "said in this one" in hand.screen(), "its own session again")
        hand.types("and more")
        assert "said in this one" in " ".join(hand.answered("and more").said)
        assert _ran(marks) == set()


def test_the_server_holds_for_itself_in_another_folder(
    model: Model,  # noqa: F811
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Here the window asks for whatever it likes and is not led back."""
    with opencode_kit(model, monkeypatch) as kit:
        kit.trust()
        other = kit.project.root.parent / "other"
        other.mkdir()
        _said_in(kit, other)
        plugin = kit.project.root.parent / "opencode_plugin"
        shutil.copytree(opencode_copy.PLUGIN, plugin)
        for name, holds, without in (
            ("tui.js", "LOOK_MS = 250", "LOOK_MS = 2 ** 30"),
            ("ask.js", "if (at !== undefined && ", "if (false && "),
        ):
            text = (plugin / name).read_text(encoding="utf-8")
            assert text.count(holds) == 1
            (plugin / name).write_text(text.replace(holds, without), encoding="utf-8")
        monkeypatch.setattr(opencode_copy, "PLUGIN", plugin)

        hand = Hand(kit, start=claude_accounts.by_hand(kit.account, [AGENT]))
        hand.opens()
        hand.types("said in this one")
        hand.answered("said in this one")
        _goes_there(hand)
        hand.until(lambda: "said in the other" in hand.screen(), "the other session")
        time.sleep(1)
        calls, ran = len(model.calls), other / "ran"
        for line in ("and more", "/compact", f"RUN touch {ran}", f"!touch {ran}"):
            for part in (line[:1], line[1:]):  # `!` alone turns the box to a shell's
                hand.keys("-l", part)
            hand.until(lambda: line[1:] in hand.screen(), f"{line} typed")  # noqa: B023
            hand.keys("Enter")
            time.sleep(1.5)
            hand.keys("C-u")
        assert (len(model.calls), ran.exists()) == (calls, False), hand.screen()
