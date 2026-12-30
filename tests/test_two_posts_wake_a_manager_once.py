"""WK1: posts at the same moment wake a waiting manager once, and never leave it deaf.

Two writers each typed the wake line into the manager's box before either pressed Enter, each
then read the two lines as a person's draft, and neither was sent. The box held back every
later wake until a person cleared it. Now one writer takes the wake (``fleet._claim``), the
others' news is held until a prompt has read it, and a box holding nothing but the line, once
or several times over, is sent.

Driven as ``tests/test_delivery_guards.py`` drives a nudge, with real threads for the posts.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core import claude_screen, prompt_origin
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.fleet import NUDGE_TEXT
from tests import test_fleet_service as fleet_suite
from tests.test_delivery_guards import _box, _deferred, _waiting
from tests.test_fleet_service import FakeTmux

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project

OLD_TEXT = prompt_origin.LEGACY_WAKE_TEXT


class _Manager:
    """A waiting manager whose pane keeps what is typed and, at an Enter, takes the box as its
    prompt through the real hook: ``prompts`` holds each one, ``read`` what each handed it."""

    def __init__(
        self, tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.agent: FleetAgent = _waiting(tmux, project, news=False)
        self.tmux, self.project = tmux, project
        self.prompts: list[str] = []
        self.read: list[str] = []
        self.before_paste: Callable[[], None] = lambda: None
        self.takes_enter = True
        self._keys = threading.Lock()
        monkeypatch.setattr(tmux, "paste", self._paste)
        monkeypatch.setattr(tmux, "send_keys", self._send_keys)

    @property
    def session(self) -> str:
        assert self.agent.session_id is not None
        return self.agent.session_id

    @property
    def box(self) -> str:
        return claude_screen.composer_text(self.tmux.screens[self.agent.pane_id]) or ""

    @box.setter
    def box(self, text: str) -> None:
        self.tmux.screens[self.agent.pane_id] = _box(text)

    def _paste(self, pane_id: str, text: str) -> None:
        self.before_paste()
        with self._keys:
            self.tmux.typed.append((pane_id, "paste", text))
            self.box += text

    def _send_keys(self, pane_id: str, *keys: str) -> None:
        with self._keys:
            self.tmux.typed.append((pane_id, "key", " ".join(keys)))
            sent, self.box = (self.box, "") if self.takes_enter else ("", self.box)
        if sent:
            self.prompts.append(sent)
            self.read.append(team_service.hook_prompt_heartbeat(self.session, self.project.root))

    def pasted(self) -> int:
        return sum(kind == "paste" for _, kind, _ in self.tmux.typed)

    def turn_ends(self) -> None:
        assert team_service.hook_stop(self.session, self.project.root) is None

    def last_wake(self, ago: timedelta) -> None:
        """Put the last wake ``ago`` back: the five seconds between two are the wall clock's."""
        key = f"nudge:{self.session}"
        with store_session() as store:
            assert store.get_meta(key), "a wake was taken"
            store.set_meta(key, (datetime.now(tz=UTC) - ago).isoformat())


@pytest.fixture
def manager(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> _Manager:
    return _Manager(tmux, project, monkeypatch)


def _post(project: ProjectInfo, text: str) -> None:
    team_service.add_note(text, kind="result", project_id=project.id)


@pytest.mark.parametrize("writers", [2, 3, 5])
def test_posts_at_the_same_moment_wake_the_manager_once_with_all_their_news(
    writers: int, manager: _Manager, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every post is on the board before any of them wakes, and one that types waits for the
    others to type too: before, each did, and the box kept the line once per writer. Now one
    line and one Enter, whose prompt reads all of it, and nothing wakes the manager again."""
    posted, typing = threading.Barrier(writers), threading.Barrier(writers)
    nudge = fleet_service.nudge_manager

    def together(project_id: str, *, reason: str, board: str | None = None) -> bool:
        posted.wait(20)
        return nudge(project_id, reason=reason, board=board)

    def beside_the_others() -> None:
        with contextlib.suppress(threading.BrokenBarrierError):
            typing.wait(1)

    monkeypatch.setattr(fleet_service, "nudge_manager", together)
    manager.before_paste = beside_the_others
    posts = [threading.Thread(target=_post, args=(project, f"result {n}")) for n in range(writers)]
    for post in posts:
        post.start()
    for post in posts:
        post.join(60)

    assert manager.box == "", "nothing is left in the box"
    assert manager.prompts == [NUDGE_TEXT] and manager.pasted() == 1
    assert all(f"result {n}" in manager.read[0] for n in range(writers))
    manager.turn_ends()
    manager.last_wake(timedelta(seconds=6))
    assert fleet_service.retry_deferred_nudges() == 0
    assert manager.pasted() == 1, "no second wake for news it has read"
    assert _deferred(manager.agent) is None


@pytest.mark.parametrize(
    "left",
    [
        pytest.param(NUDGE_TEXT * 2, id="twice"),
        pytest.param(NUDGE_TEXT * 5, id="five-times"),
        pytest.param(OLD_TEXT * 2, id="an-older-rlx"),
        pytest.param(OLD_TEXT + NUDGE_TEXT, id="both"),
    ],
)
def test_a_box_jammed_before_the_update_clears_at_the_next_try(
    left: str, manager: _Manager, project: ProjectInfo
) -> None:
    """The line more than once and nothing else is rlx's own: one Enter sends it, nothing is
    typed beside it, and the turn counts as a wake, not as a person's."""
    manager.box = left
    _post(project, "the news")
    assert manager.prompts == [left] and manager.pasted() == 0
    assert "the news" in manager.read[0]
    assert prompt_origin.origin_of_prompt(left) == "agent:wake"
    assert _deferred(manager.agent) is None


@pytest.mark.parametrize(
    "draft",
    [
        pytest.param(NUDGE_TEXT + "x", id="a-letter-after"),
        pytest.param("x" + NUDGE_TEXT * 2, id="a-letter-before"),
        pytest.param(NUDGE_TEXT + " " + NUDGE_TEXT, id="a-space-between"),
        pytest.param(NUDGE_TEXT.replace("board", "bo ard"), id="a-space-inside"),
        pytest.param((NUDGE_TEXT * 2)[:-1], id="a-letter-gone"),
        pytest.param(NUDGE_TEXT * 2 + " and look at auth", id="words-after"),
        pytest.param(NUDGE_TEXT + "[Pasted text #1 +5 lines]", id="a-paste-after"),
        pytest.param("[Pasted text #1 +5 lines]", id="a-paste"),
    ],
)
def test_one_character_of_a_persons_and_the_box_stays_untouched(
    draft: str, manager: _Manager, project: ProjectInfo
) -> None:
    manager.box = draft
    _post(project, "the news")
    assert manager.tmux.typed == [] and manager.box == draft
    assert _deferred(manager.agent) is not None, "the wake waits for the box to clear"
    with store_session() as store:
        assert store.get_meta(f"nudge:{manager.session}") is None, "and is not taken"

    manager.box = ""
    assert fleet_service.retry_deferred_nudges() == 1
    assert manager.prompts == [NUDGE_TEXT] and "the news" in manager.read[0]


class _Killed(BaseException):
    """The posting command ended there and then (a Ctrl-C, a kill)."""


@pytest.mark.parametrize("next_try", ["a ticker", "a post"])
@pytest.mark.parametrize("typed", [False, True])
def test_a_writer_that_dies_before_its_enter_does_not_keep_the_wake(
    typed: bool, next_try: str, manager: _Manager, project: ProjectInfo
) -> None:
    """The wake is free again five seconds after it was taken, and its mark was left first: the
    service or the app sends it, and with neither the next post does. Its line, if it got as far
    as the box, is sent and not typed again."""

    def die() -> None:
        if typed:
            manager.box = NUDGE_TEXT
        raise _Killed

    manager.before_paste = die
    with pytest.raises(_Killed):
        _post(project, "first")
    manager.before_paste = lambda: None
    assert manager.prompts == [] and _deferred(manager.agent) is not None

    manager.last_wake(timedelta(seconds=6))
    if next_try == "a post":
        _post(project, "second")
    else:
        assert fleet_service.retry_deferred_nudges() == 1
    assert manager.prompts == [NUDGE_TEXT] and manager.pasted() == (0 if typed else 1)
    assert "first" in manager.read[0] and _deferred(manager.agent) is None


def test_a_wake_a_draft_stopped_is_free_at_once(manager: _Manager, project: ProjectInfo) -> None:
    """A person types as the line goes in, and nothing is sent. The wake is given back: once the
    box is clear the next post sends it, with no five seconds to wait and no ticker needed."""

    def a_person_types() -> None:
        manager.box = "half a thought"

    manager.before_paste = a_person_types
    _post(project, "first")
    assert manager.prompts == [] and manager.box == "half a thought" + NUDGE_TEXT
    assert _deferred(manager.agent) is not None

    manager.before_paste = lambda: None
    manager.box = ""
    _post(project, "second")
    assert manager.prompts == [NUDGE_TEXT]
    assert "first" in manager.read[0] and "second" in manager.read[0]


def test_news_right_after_a_wake_is_read_by_its_turn_or_wakes_again(
    manager: _Manager, project: ProjectInfo
) -> None:
    """Inside the five seconds: while the woken turn runs, its Stop reads the news and nothing
    is typed; once that turn is over nothing else would read it, so it wakes the manager."""
    _post(project, "first")
    assert len(manager.prompts) == 1

    _post(project, "during the turn")
    assert len(manager.prompts) == 1 and _deferred(manager.agent) is None
    decision = team_service.hook_stop(manager.session, project.root)
    assert decision is not None and "during the turn" in decision.reason
    manager.turn_ends()

    _post(project, "after the turn")
    assert manager.prompts == [NUDGE_TEXT, NUDGE_TEXT]
    assert "after the turn" in manager.read[1] and "during the turn" not in manager.read[1]


def test_a_wake_whose_enter_was_dropped_stays_held(manager: _Manager, project: ProjectInfo) -> None:
    """The line sits in the box and no turn started: the news stays held, and the next try sends
    the line that is there."""
    manager.takes_enter = False
    _post(project, "the news")
    assert manager.prompts == [] and manager.box == NUDGE_TEXT
    assert _deferred(manager.agent) is not None

    manager.takes_enter = True
    manager.last_wake(timedelta(seconds=6))
    assert fleet_service.retry_deferred_nudges() == 1
    assert manager.prompts == [NUDGE_TEXT] and manager.pasted() == 1
    assert _deferred(manager.agent) is None
