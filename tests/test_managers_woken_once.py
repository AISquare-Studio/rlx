"""Posts at the same moment, among several managers (MM1 and WK1): each manager is woken once,
by whichever writer takes its wake, reads all that is for it, and keeps nothing in its box. Every
write asks every manager, so two agents of different managers can meet at one manager's box."""

from __future__ import annotations

import contextlib
import threading
from collections import defaultdict
from datetime import UTC, datetime, timedelta

import pytest

from aisquare.core import claude_screen
from aisquare.core.store import store_session
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.fleet import NUDGE_TEXT
from tests.test_delivery_guards import _box
from tests.test_managers_fleet import (
    Pair,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)

__all__ = ["claude_box", "claude_on_path", "pair", "project", "repo", "tmux"]

pytestmark = pytest.mark.usefixtures("claude_box")


class _Boxes:
    """Each pane keeps what is typed in its box, and at an Enter takes it as its agent's prompt
    through the real hook: ``prompts`` holds each one by the agent's label, ``read`` what they
    handed it."""

    def __init__(self, pair: Pair) -> None:
        self.pair = pair
        self.prompts: dict[str, list[str]] = defaultdict(list)
        self.read: dict[str, str] = defaultdict(str)
        self.together: dict[str, threading.Barrier] = {}
        self._keys = threading.Lock()
        pair.monkeypatch.setattr(pair.tmux, "paste", self._paste)
        pair.monkeypatch.setattr(pair.tmux, "send_keys", self._send_keys)

    def box(self, pane: str) -> str:
        return claude_screen.composer_text(self.pair.tmux.screens[pane]) or ""

    def _paste(self, pane: str, text: str) -> None:
        with contextlib.suppress(threading.BrokenBarrierError):
            self.together[pane].wait(1)  # for another writer at this box, if one types too
        with self._keys:
            self.pair.tmux.screens[pane] = _box(self.box(pane) + text)

    def _send_keys(self, pane: str, *keys: str) -> None:
        with self._keys:
            sent = self.box(pane)
            self.pair.tmux.screens[pane] = _box("")
        [row] = [one for one in self.pair.now().values() if one.pane_id == pane]
        if sent:
            self.prompts[row.label].append(sent)
            assert row.session_id is not None
            heard = team_service.hook_prompt_heartbeat(row.session_id, self.pair.project.root)
            self.read[row.label] += heard


def _at_once(pair: Pair, *posts: tuple[str, str | None, str | None]) -> None:
    """Each of ``posts`` (its text, its writer's session, whom it names), all written before any
    of them wakes."""
    posted, nudge = threading.Barrier(len(posts)), fleet_service.nudge_manager

    def together(project_id: str, *, reason: str, board: str | None = None) -> bool:
        with contextlib.suppress(threading.BrokenBarrierError):
            posted.wait(20)
        return nudge(project_id, reason=reason, board=board)

    def post(text: str, writer: str | None, to: str | None) -> None:
        team_service.add_note(text, kind="result", session_ref=writer, to_role=to)

    with pair.monkeypatch.context() as inside:
        inside.setattr(fleet_service, "nudge_manager", together)
        threads = [threading.Thread(target=post, args=each) for each in posts]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)


DEBOUNCE = fleet_service.NUDGE_DEBOUNCE
"""The real time between two wakes, which ``pair`` takes away for the tests that write twice."""


def test_two_agents_of_different_managers_wake_each_manager_once(pair: Pair) -> None:
    pair.monkeypatch.setattr(fleet_service, "NUDGE_DEBOUNCE", DEBOUNCE)
    with store_session() as store:
        for key in store.list_meta("nudge:"):
            store.delete_meta(key)
    boxes = _Boxes(pair)
    panes = {name: pair.now()[name].pane_id for name in ("manager", "docs")}
    boxes.together = {pane: threading.Barrier(2) for pane in panes.values()}
    _at_once(
        pair,
        ("the parser is done", pair.coder.session_id, None),
        ("the guide is done", pair.writer.session_id, None),
    )
    assert {name: boxes.box(pane) for name, pane in panes.items()} == {"manager": "", "docs": ""}
    assert dict(boxes.prompts) == {"manager": [NUDGE_TEXT], "docs": [NUDGE_TEXT]}
    assert "the parser is done" in boxes.read["manager"]
    assert "the guide is done" in boxes.read["docs"]
    fleet_service.tend_managers()
    assert fleet_service.retry_deferred_nudges() == 0
    assert dict(boxes.prompts) == {"manager": [NUDGE_TEXT], "docs": [NUDGE_TEXT]}


def test_a_wake_another_writer_took_and_lost_is_sent_by_the_net(pair: Pair) -> None:
    """The writer that took `docs`'s wake died before it typed. Its news is held, and whatever
    sends held wakes sends it once the wake is free again, to `docs` alone."""
    boxes = _Boxes(pair)
    boxes.together = defaultdict(lambda: threading.Barrier(1))
    key = f"nudge:{pair.docs.session_id}"
    pair.monkeypatch.setattr(fleet_service, "NUDGE_DEBOUNCE", DEBOUNCE)
    with store_session() as store:
        store.set_meta(key, datetime.now(tz=UTC).isoformat())  # taken just now, never typed
    team_service.add_note("the guide is done", kind="result", session_ref=pair.writer.session_id)
    assert dict(boxes.prompts) == {}
    with store_session() as store:
        store.set_meta(key, (datetime.now(tz=UTC) - DEBOUNCE - timedelta(seconds=1)).isoformat())
    assert fleet_service.retry_deferred_nudges() == 1
    assert dict(boxes.prompts) == {"docs": [NUDGE_TEXT]}
    assert "the guide is done" in boxes.read["docs"]
