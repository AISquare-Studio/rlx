"""rlx closes Claude Code's question "Teach auto mode about your environment?" by itself (TA1).

Four agents stood at it for hours in one night, their tells unread, until the owner closed it. Its
least answer is Esc, and an Esc that lands anywhere else stops a turn, refuses a permission or
clears what a person was typing: most of what follows is where no key may go.

Both pages are real captures (``tests/captain_screens``: ``TEACH_AUTO_MODE_ASKED``, the question
over the input box, and ``TEACH_AUTO_MODE``, the form in its place). tmux is the suite's fake,
answering the one command that asks and presses as tmux does (:class:`Panes`); the last test asks
a real one.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.ui import app as ui_app
from aisquare.core import claude_screen, harness
from aisquare.core.agent_adapters import registered
from aisquare.core.config import FleetSettings
from aisquare.core.store import store_session
from aisquare.core.tmux import PaneFacts, TmuxServer
from aisquare.models import BOSSMAN, FleetAgent, FleetAgentStatus, ProjectInfo
from aisquare.services import delivery, needs
from aisquare.services import fleet as fleet_service
from aisquare.services import teach_auto_mode as closing
from aisquare.services import team as team_service
from tests import captain_screens as shots
from tests import test_fleet_service as fleet_suite
from tests import test_managers_fleet as managers_suite
from tests import test_tmux as tmux_suite
from tests.captain_screens import MARK
from tests.test_fleet_service import FakeTmux, _board_session, _coder, _events
from tests.test_managers_fleet import Pair

tmux = fleet_suite.tmux
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
live = tmux_suite.live
claude_box = fleet_suite.claude_box
pair = managers_suite.pair

PAGES = {
    "the-question": shots.TEACH_AUTO_MODE_ASKED,
    "the-question-in-40-columns": shots.teach_question(40),
    "the-form": shots.TEACH_AUTO_MODE,
    "the-form-in-60-columns": shots.TEACH_AUTO_MODE_60,
    "the-form-in-30-columns": shots.TEACH_AUTO_MODE_30,
    "the-form-without-its-keys": shots.TEACH_AUTO_MODE_FOOTLESS,
}
BOTH = ("the-question", "the-form")


def _permission(shown: Sequence[str], *, indent: str = "   ") -> list[str]:
    """A permission prompt whose command prints ``shown``: no input box, and Esc is its No."""
    return [
        "─" * 120,
        " Bash command",
        "",
        *(indent + row for row in shown),
        "",
        " Do you want to proceed?",
        f" {MARK} 1. Yes",
        "   2. No",
        "",
        " Esc to cancel · Tab to amend",
    ]


NOT_IT = {
    "a-reply-shows-it": shots.QUESTION_SHOWN_IN_A_REPLY,
    "a-message-shows-it": shots.QUESTION_IN_THE_PERSONS_MESSAGE,
    "a-reply-fills-a-short-pane": shots.REPLY_FILLING_A_SHORT_PANE,
    "a-reply-names-the-form": shots.TEACH_AUTO_MODE_QUOTED,
    "a-reply-ends-on-the-form-with-no-box-in-sight": [
        "● coder-2 stands at this:",
        *shots.TEACH_AUTO_MODE[4:],
    ],
    "a-diff-shows-the-form": [
        "● Update(tests/captain_screens.py)",
        *(f"  {at:>3} + {row}" for at, row in enumerate(shots.TEACH_AUTO_MODE, 1)),
        "",
        *shots.INPUT_BOX,
    ],
    "a-permission-for-a-command-with-the-form": _permission(shots.TEACH_AUTO_MODE[3:]),
    "a-permission-for-a-command-with-the-question": _permission(shots.TEACH_AUTO_MODE_ASKED),
    "a-permission-right-under-the-form": _permission(shots.TEACH_AUTO_MODE[3:], indent=""),
    "a-persons-words-in-the-box": shots.teach_question(typed="wait, first the"),
    "a-persons-shell-command-in-the-box": [
        row.replace(f"{MARK}\xa0", "!\xa0ls") for row in shots.TEACH_AUTO_MODE_ASKED
    ],
    "a-persons-paste-in-the-box": shots.teach_question(typed="[Pasted text #1 +40 lines]"),
    "another-question-over-the-box": shots.QUESTION_IN_OTHER_WORDS,
    "another-question-with-its-title": [
        row.replace("2. Not now", "2. Always") for row in shots.TEACH_AUTO_MODE_ASKED
    ],
    "the-question-without-its-title": shots.TEACH_AUTO_MODE_ASKED[4:],
    "an-unknown-chooser": shots.BOXED_CHOOSER,
    "a-dialog-nobody-knows": shots.A_DIALOG_NOBODY_KNOWS,
    "a-permission": shots.REAL_CHOOSER,
    "all-edits": shots.ALLOW_ALL_EDITS,
    "folder-trust": shots.REAL_TRUST,
    "its-account-prompt": shots.REAL_ACCOUNT_PROMPT,
    "a-model-picker": shots.MODEL_PICKER,
    "the-survey": shots.RATING_ABOVE_BOX,
    "at-work": shots.REAL_WORKING,
    "at-its-prompt": shots.REAL_IDLE,
    "nothing": [],
}
"""Every screen that is not this question, whole, over an empty box."""

ASKS = re.compile(
    r"#\{&&:#\{&&:#\{==:#\{window_activity\},(\d+)\},#\{==:#\{pane_in_mode\},0\}\},"
    r"#\{C:([A-Za-z ]+)\}\}"
)


class Panes:
    """The fake tmux, with the two commands the closing adds: the one that asks and presses, held
    to the pane's own last output and screen as tmux holds it, and the list of its clients."""

    def __init__(self, tmux: FakeTmux) -> None:
        self.tmux = tmux
        self.pressed: list[tuple[str, str]] = []
        self.clients: list[str] = []
        self.before: Callable[[str], None] = lambda pane: None
        """What happens in the pane between rlx's last read and its key."""
        self.after: dict[str, Sequence[str]] = {}
        """What a pane shows once Esc came; without one, the question stays."""
        self.scrolled: set[str] = set()
        """The panes in tmux's copy mode, which takes every key itself."""
        self.lock = threading.Lock()
        self._run = tmux.run
        self._facts = tmux.pane_facts

    def pane_facts(self, pane_id: str) -> PaneFacts | None:
        facts = self._facts(pane_id)
        return facts and replace(facts, in_mode=pane_id in self.scrolled)

    def run(self, *args: str, stdin: bytes | None = None) -> str:
        if args[0] == "list-clients":
            return "".join(f"{client}\n" for client in self.clients)
        if args[0] != "if-shell":
            return self._run(*args, stdin=stdin)
        _, flag, at, pane, cond, then, other = args
        assert (flag, at) == ("-F", "-t") and other == "display-message -p held"
        asks = ASKS.fullmatch(cond)
        assert asks is not None, cond
        keys = re.fullmatch(rf"send-keys -t {pane} (\S+) ; display-message -p sent", then)
        assert keys is not None, then
        with self.lock:
            self.before(pane)
            printed, rows = self.tmux.output_at[pane], self.tmux.screens[pane]
            if int(printed.timestamp()) != int(asks[1]) or not any(asks[2] in r for r in rows):
                return "held\n"
            if pane in self.scrolled:
                return "held\n"
            self.pressed.append((pane, keys[1]))
            if pane in self.after:
                self.draw(pane, self.after[pane])
            return "sent\n"

    def draw(self, pane: str, rows: Sequence[str], *, ago: float = 0) -> None:
        self.tmux.screens[pane] = list(rows)
        self.tmux.printed(pane, ago=timedelta(seconds=ago))


@pytest.fixture
def panes(tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch) -> Panes:
    found = Panes(tmux)
    monkeypatch.setattr(tmux, "run", found.run)
    monkeypatch.setattr(tmux, "pane_facts", found.pane_facts)
    monkeypatch.setattr(closing, "_next_look", 0.0)
    monkeypatch.setattr(closing, "_not_it", {})
    monkeypatch.setattr(closing, "_since", {})
    monkeypatch.setattr(closing, "SOON", 0.0)
    return found


@pytest.fixture
def agent(panes: Panes, claude_on_path: Path, project: ProjectInfo) -> FleetAgent:
    """A Claude Code agent whose turn has ended."""
    row = _coder(project)
    _board_session(row, "waiting")
    panes.tmux.set_command(row.pane_id, "claude")
    return row


def _look(monkeypatch: pytest.MonkeyPatch) -> int:
    """The pass's next look, whenever the last was."""
    monkeypatch.setattr(closing, "_next_look", 0.0)
    return closing.close_waiting()


def _switch_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(closing, "closing_is_on", lambda: False)


def _status(project: ProjectInfo) -> FleetAgentStatus:
    (status,) = fleet_service.list_agents(project)
    return status


def _marks() -> dict[str, str]:
    with store_session() as store:
        return store.list_meta(closing.MARK)


# --- it is closed ------------------------------------------------------------------------------


@pytest.mark.parametrize("page", sorted(PAGES))
def test_either_page_is_closed_with_one_key(
    page: str,
    panes: Panes,
    agent: FleetAgent,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One Esc, no person, no need meanwhile, one quiet line; and then nothing more."""
    panes.draw(agent.pane_id, PAGES[page], ago=10)
    panes.after[agent.pane_id] = shots.REAL_IDLE
    before = _status(project)
    assert (before.state, before.detail) == ("waiting", closing.CLOSING_DETAIL)
    assert needs.agent_need(before) is None, "nothing rings for it"

    assert _look(monkeypatch) == 0 and panes.pressed == [(agent.pane_id, "Escape")]
    assert _look(monkeypatch) == 1, "seen gone"

    assert needs.agent_need(_status(project)) is None
    assert _events(project, "notice") == [closing.SAID.format(label=agent.label)]
    assert _events(project, "attention") == []
    for _ in range(3):
        assert _look(monkeypatch) == 0
    assert len(panes.pressed) == 1 and len(_events(project, "notice")) == 1


def test_a_look_comes_every_20_seconds_and_one_soon_after_a_key(
    panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the pane still for 5 seconds first, a question is closed within half a minute."""
    now = 1000.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    monkeypatch.setattr(closing, "SOON", 3.0)
    panes.draw(agent.pane_id, shots.REAL_IDLE, ago=10)
    closing.close_waiting()
    panes.draw(agent.pane_id, PAGES["the-form"], ago=6)
    now = 1019.0
    closing.close_waiting()
    assert panes.pressed == []
    now = 1020.0
    closing.close_waiting()
    assert len(panes.pressed) == 1
    assert closing._next_look == 1023.0


def test_a_message_that_waited_reaches_the_agent(
    panes: Panes, agent: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tell into it was filed as a note, and no prompt was coming to hand it over."""
    panes.draw(agent.pane_id, PAGES["the-question"], ago=10)
    told = fleet_service.tell(project, agent.label, "please rebase")
    assert not told.delivered and panes.tmux.typed == [], told
    panes.after[agent.pane_id] = shots.REAL_IDLE
    _look(monkeypatch)
    panes.tmux.printed(agent.pane_id, ago=timedelta(seconds=10))

    assert _look(monkeypatch) == 1

    assert (agent.pane_id, "paste", fleet_service.NUDGE_TEXT) in panes.tmux.typed


@pytest.mark.parametrize("held_by", ["the person's switch", "the hourly limit"])
def test_what_holds_back_a_wake_for_a_note_holds_this_one_back(
    held_by: str,
    panes: Panes,
    agent: FleetAgent,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``team.wake_for_notes``: its next prompt hands the note over."""
    panes.draw(agent.pane_id, PAGES["the-question"], ago=10)
    assert not fleet_service.tell(project, agent.label, "please rebase").delivered
    if held_by == "the hourly limit":
        monkeypatch.setattr(team_service, "continuation_cap", lambda: 0)
    else:
        monkeypatch.setattr(team_service, "deliver_notes_at_turn_end", lambda: False)
    panes.after[agent.pane_id] = shots.REAL_IDLE
    _look(monkeypatch)
    panes.tmux.printed(agent.pane_id, ago=timedelta(seconds=10))

    assert _look(monkeypatch) == 1, "closed all the same"

    assert panes.tmux.typed == []


def test_an_agent_with_nothing_waiting_is_not_woken(
    panes: Panes, agent: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    team_service.add_note("for somebody else", to_role="coder-9", cwd=project.root)
    panes.draw(agent.pane_id, PAGES["the-form"], ago=10)
    panes.after[agent.pane_id] = shots.REAL_IDLE
    _look(monkeypatch)
    panes.tmux.printed(agent.pane_id, ago=timedelta(seconds=10))
    assert _look(monkeypatch) == 1
    assert panes.tmux.typed == []


def test_the_next_question_is_closed_too(
    panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    panes.draw(agent.pane_id, PAGES["the-question"], ago=10)
    panes.after[agent.pane_id] = shots.REAL_IDLE
    _look(monkeypatch), _look(monkeypatch)
    old = closing.Mark(closing.CLOSED, datetime.now(tz=UTC) - timedelta(minutes=5)).as_stored()
    with store_session() as store:
        store.set_meta(closing.MARK + agent.id, old)
    panes.draw(agent.pane_id, PAGES["the-form"], ago=10)
    _look(monkeypatch)
    assert len(panes.pressed) == 2


# --- where no key goes -------------------------------------------------------------------------


@pytest.mark.parametrize("screen", sorted(NOT_IT))
def test_no_key_goes_where_the_question_does_not_stand(
    screen: str, panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The words alone, another dialog, or this one over a person's unsent text. The permission
    prompts with the form in their command read as the form to the reader that says where not to
    type, and Esc is their No."""
    assert not claude_screen.teach_auto_mode_stands(NOT_IT[screen])
    panes.draw(agent.pane_id, NOT_IT[screen], ago=10)
    for _ in range(3):
        _look(monkeypatch)
    assert panes.pressed == [] and _marks() == {}


@pytest.mark.parametrize("page", BOTH)
def test_no_key_while_a_person_types_there_in_asq(
    page: str, panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    panes.draw(agent.pane_id, PAGES[page], ago=10)
    delivery.touch_typing_lease(panes.tmux, agent.pane_id)
    _look(monkeypatch)
    assert panes.pressed == [] and _marks() == {}
    monkeypatch.setattr(closing, "TYPED_WITHIN", 0.0)  # a minute later
    _look(monkeypatch)
    assert len(panes.pressed) == 1


def test_no_key_while_a_person_types_there_in_a_terminal(
    panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tmux says when a client last sent a key. rlx's own is in control mode, one that shows
    another pane is not at this one, and one idle for minutes is no one typing."""
    panes.draw(agent.pane_id, PAGES["the-question"], ago=10)
    now = int(time.time())
    panes.clients = [f"0 {now - 5} {agent.pane_id}"]
    _look(monkeypatch)
    assert panes.pressed == [] and _marks() == {}
    panes.clients = [f"1 {now} {agent.pane_id}", f"0 {now} %99", f"0 {now - 300} {agent.pane_id}"]
    _look(monkeypatch)
    assert len(panes.pressed) == 1


def test_no_key_into_a_window_that_was_left_scrolled_back(
    panes: Panes, agent: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tmux's copy mode would take it, and the question's one key be gone for nothing. So it waits,
    the need shows after 90 seconds, and the key goes once the window is back."""
    panes.scrolled.add(agent.pane_id)
    for ago, need in ((80, None), (100, needs.WAITING)):
        panes.draw(agent.pane_id, PAGES["the-form"], ago=ago)
        _look(monkeypatch)
        assert panes.pressed == [] and _marks() == {}
        assert needs.agent_need(_status(project)) == need
    panes.scrolled.clear()
    _look(monkeypatch)
    assert panes.pressed == [(agent.pane_id, "Escape")]


def test_no_key_when_the_window_is_scrolled_back_as_rlx_presses(
    panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    panes.draw(agent.pane_id, PAGES["the-question"], ago=10)
    panes.before = panes.scrolled.add
    _look(monkeypatch)
    assert panes.scrolled == {agent.pane_id}, "rlx had come to its key"
    assert panes.pressed == [] and _marks() == {}


@pytest.mark.parametrize("page", BOTH)
def test_no_key_when_it_goes_as_rlx_presses(
    page: str, panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one real danger: read, gone, pressed. tmux finds the pane to have printed since and
    holds the key back, and the question is not counted as tried."""
    panes.draw(agent.pane_id, PAGES[page], ago=10)
    panes.before = lambda pane: panes.draw(pane, shots.REAL_WORKING)
    _look(monkeypatch)
    assert panes.pressed == [] and _marks() == {}
    panes.before = lambda pane: None
    panes.draw(agent.pane_id, PAGES[page], ago=10)
    _look(monkeypatch)
    assert len(panes.pressed) == 1


def test_no_key_when_it_is_gone_in_the_second_it_was_read_in(
    panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tmux's times are whole seconds: the words are asked for as well."""
    panes.draw(agent.pane_id, PAGES["the-form"], ago=10)

    def gone(pane: str) -> None:
        panes.tmux.screens[pane] = list(shots.REAL_WORKING)

    panes.before = gone
    _look(monkeypatch)
    assert panes.pressed == [] and _marks() == {}


def test_a_pane_that_still_prints_is_left_alone(
    panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    panes.draw(agent.pane_id, PAGES["the-form"], ago=1)
    _look(monkeypatch)
    assert panes.pressed == [] and panes.tmux.captured == [], "and it is not even captured"


def test_a_pane_is_captured_once_for_each_change(
    panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    panes.draw(agent.pane_id, shots.REAL_IDLE, ago=10)
    for _ in range(4):
        _look(monkeypatch)
    assert panes.tmux.captured == [agent.pane_id]


def test_a_pane_that_a_listing_has_read_is_not_captured_again(
    panes: Panes, agent: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """asq lists its agents in every frame, and reads each quiet pane for a dialog."""
    panes.draw(agent.pane_id, shots.REAL_IDLE, ago=10)
    _status(project)
    assert panes.tmux.captured == [agent.pane_id]
    _look(monkeypatch)
    assert panes.tmux.captured == [agent.pane_id]
    panes.draw(agent.pane_id, PAGES["the-form"], ago=9)
    _look(monkeypatch)
    assert len(panes.pressed) == 1, "and what it has not read since is"


def test_no_key_where_the_agent_is_not_the_panes_program(
    panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shell with the words on its screen."""
    panes.draw(agent.pane_id, PAGES["the-form"], ago=10)
    panes.tmux.set_command(agent.pane_id, "zsh")
    _look(monkeypatch)
    assert panes.pressed == [] and _marks() == {}


@pytest.mark.parametrize("other", [a.id for a in registered() if a.id != "claude-code"] + [None])
def test_no_other_agents_pane_is_looked_at(
    other: str | None, panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex, Kimi Code, opencode, any other, its switch on or off, and one this install does not
    know."""
    resolve = fleet_service.resolve_place

    def as_other(row: FleetAgent, *args: object, **kwargs: object) -> object:
        placed = resolve(row, *args, **kwargs)  # type: ignore[arg-type]
        assert isinstance(placed, fleet_service.Placed)
        return replace(placed, agent=placed.agent.model_copy(update={"agent": other}))

    monkeypatch.setattr(fleet_service, "resolve_place", as_other)
    panes.draw(agent.pane_id, PAGES["the-question"], ago=10)
    _look(monkeypatch)
    assert panes.pressed == [] and panes.tmux.captured == []


# --- once --------------------------------------------------------------------------------------


@pytest.mark.parametrize("page", BOTH)
def test_one_that_stays_gets_no_second_key_and_needs_the_person(
    page: str,
    panes: Panes,
    agent: FleetAgent,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panes.draw(agent.pane_id, PAGES[page], ago=10)
    for _ in range(5):
        _look(monkeypatch)
        panes.tmux.printed(agent.pane_id, ago=timedelta(seconds=10))  # a repaint
    assert len(panes.pressed) == 1
    status = _status(project)
    assert needs.agent_need(status) == needs.WAITING
    said = needs.agent_said(status, needs.WAITING)
    assert said == f"{agent.label} asks to teach auto mode: open it"
    assert _events(project, "notice") == [], "nothing was closed"

    # Closed by the person, it is over; and the next one is a new one.
    panes.draw(agent.pane_id, shots.REAL_IDLE, ago=10)
    _look(monkeypatch)
    assert _marks() == {} and _events(project, "notice") == []


def test_one_that_comes_right_back_is_the_same_one(
    panes: Panes, agent: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    panes.draw(agent.pane_id, PAGES["the-form"], ago=10)
    panes.after[agent.pane_id] = shots.REAL_IDLE
    _look(monkeypatch), _look(monkeypatch)
    for _ in range(3):
        panes.draw(agent.pane_id, PAGES["the-form"], ago=10)
        _look(monkeypatch)
    assert len(panes.pressed) == 1
    assert needs.agent_need(_status(project)) == needs.WAITING


def test_two_lookers_press_one_key(panes: Panes, agent: FleetAgent) -> None:
    """The service and an asq, or two asqs, that read the same screen at once."""
    panes.draw(agent.pane_id, PAGES["the-form"], ago=10)
    placement = fleet_service.resolve_place(agent)
    assert isinstance(placement, fleet_service.Placed)
    last = fleet_service.last_printed([placement])[agent.id]
    ready = threading.Barrier(4)
    went: list[bool] = []

    def press() -> None:
        ready.wait(10)
        went.append(closing._press_once(placement, last, None))

    lookers = [threading.Thread(target=press) for _ in range(4)]
    for looker in lookers:
        looker.start()
    for looker in lookers:
        looker.join(20)
    assert sorted(went) == [False, False, False, True] and len(panes.pressed) == 1


def test_a_mark_of_an_agent_that_ended_goes(
    panes: Panes, agent: FleetAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    with store_session() as store:
        store.set_meta(closing.MARK + "agt_gone", "stands 2026-12-30T00:00:00+00:00")
    _look(monkeypatch)
    assert _marks() == {}


# --- what a listing shows ----------------------------------------------------------------------


def test_one_that_rlx_could_not_close_needs_the_person_after_90_seconds(
    panes: Panes, agent: FleetAgent, project: ProjectInfo
) -> None:
    """Whatever kept rlx from it: a person at the pane, or no rlx service and no asq to look."""
    panes.draw(agent.pane_id, PAGES["the-form"], ago=80)
    assert needs.agent_need(_status(project)) is None
    panes.draw(agent.pane_id, PAGES["the-form"], ago=100)
    assert needs.agent_need(_status(project)) == needs.WAITING
    panes.draw(agent.pane_id, PAGES["the-form"], ago=0)
    assert needs.agent_need(_status(project)) == needs.WAITING, "a repaint is not a new one"
    panes.draw(agent.pane_id, shots.REAL_IDLE, ago=10)
    assert needs.agent_need(_status(project)) is None
    panes.draw(agent.pane_id, PAGES["the-form"], ago=10)
    assert needs.agent_need(_status(project)) is None, "this one is"


@pytest.mark.parametrize("shown", ["a-boxed-chooser", "a-question-in-other-words"])
def test_any_other_question_needs_the_person_at_once(
    shown: str, panes: Panes, agent: FleetAgent, project: ProjectInfo
) -> None:
    rows = shots.BOXED_CHOOSER if shown == "a-boxed-chooser" else shots.QUESTION_IN_OTHER_WORDS
    panes.draw(agent.pane_id, rows, ago=10)
    assert needs.agent_need(_status(project)) == needs.WAITING


# --- the switch, and who looks -----------------------------------------------------------------


def test_switched_off_the_question_is_the_persons_as_before(
    panes: Panes, agent: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch_off(monkeypatch)
    panes.draw(agent.pane_id, PAGES["the-form"], ago=10)
    _look(monkeypatch)
    assert panes.pressed == [] and panes.tmux.captured == []
    status = _status(project)
    assert status.detail == fleet_service.unread_dialog_detail(claude_screen.TEACH_AUTO_MODE_SAID)
    assert needs.agent_need(status) == needs.WAITING


def test_the_setting_is_read_and_is_on_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    assert closing.closing_is_on() is True and FleetSettings().close_teach_auto_mode is True

    def unreadable() -> None:
        raise OSError("no config")

    monkeypatch.setattr(closing, "load_config", unreadable)
    assert closing.closing_is_on() is False, "no key where nobody can say it is wanted"


def test_the_service_and_an_asq_without_one_look_and_rlx_watch_does_not(
    panes: Panes, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked: list[str] = []

    def look() -> int:
        looked.append("looked")
        return 0

    monkeypatch.setattr(closing, "close_waiting", look)
    fleet_service.retry_deferred_nudges(scheduled_only=True)
    ui_app._read_fleet(False, nudges=False)
    assert looked == []
    fleet_service.retry_deferred_nudges()
    ui_app._read_fleet(False, nudges=True)
    assert looked == ["looked"] * 2


# --- `rlx fleet dismiss` -----------------------------------------------------------------------


def _dismiss(project: ProjectInfo, label: str, *more: str) -> tuple[int, dict[str, object]]:
    from aisquare.cli.app import app

    said = CliRunner().invoke(
        app, ["--json", "fleet", "dismiss", label, "--project", project.id, *more]
    )
    return said.exit_code, json.loads(said.stdout)


@pytest.mark.parametrize("page", BOTH)
def test_the_command_closes_it_and_waits_for_it_to_go(
    page: str,
    panes: Panes,
    agent: FleetAgent,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(closing, "SOON", 3.0)
    panes.draw(agent.pane_id, PAGES[page], ago=10)
    panes.after[agent.pane_id] = shots.REAL_IDLE
    code, told = _dismiss(project, agent.label)
    assert (code, told) == (
        0,
        {"label": agent.label, "question": "teach_auto_mode", "closed": True},
    )
    assert panes.pressed == [(agent.pane_id, "Escape")]
    assert _events(project, "notice") == [closing.SAID.format(label=agent.label)]


@pytest.mark.parametrize("screen", sorted(NOT_IT))
def test_the_command_presses_nothing_at_anything_else(
    screen: str, panes: Panes, agent: FleetAgent, project: ProjectInfo
) -> None:
    panes.draw(agent.pane_id, NOT_IT[screen], ago=10)
    code, told = _dismiss(project, agent.label)
    assert code == 1 and panes.pressed == []
    assert told["error"] in ("not_showing", "other_question"), told
    assert (told["showing"] is not None) == (told["error"] == "other_question"), told


def test_the_command_says_what_stands_there_instead(
    panes: Panes, agent: FleetAgent, project: ProjectInfo
) -> None:
    panes.draw(agent.pane_id, shots.REAL_CHOOSER, ago=10)
    _, told = _dismiss(project, agent.label)
    assert (told["error"], told["showing"]) == ("other_question", "a numbered choice")


def test_the_command_says_a_person_types_there_and_when_the_key_closed_nothing(
    panes: Panes, agent: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(closing, "SOON", 0.5)
    panes.draw(agent.pane_id, PAGES["the-form"], ago=10)
    delivery.touch_typing_lease(panes.tmux, agent.pane_id)
    code, told = _dismiss(project, agent.label)
    assert (code, told["error"]) == (1, "person_typing") and panes.pressed == []
    monkeypatch.setattr(closing, "TYPED_WITHIN", 0.0)
    code, told = _dismiss(project, agent.label)
    assert (code, told["error"]) == (1, "still_showing") and len(panes.pressed) == 1
    _look(monkeypatch)
    assert len(panes.pressed) == 1, "and rlx presses no other"
    assert needs.agent_need(_status(project)) == needs.WAITING


def test_the_command_says_that_the_window_is_scrolled_back(
    panes: Panes, agent: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(closing, "SOON", 3.0)
    panes.draw(agent.pane_id, PAGES["the-form"], ago=10)
    panes.after[agent.pane_id] = shots.REAL_IDLE
    panes.scrolled.add(agent.pane_id)
    code, told = _dismiss(project, agent.label)
    assert (code, told["error"]) == (1, "scrolled_back"), told
    assert "scrolled back" in str(told["detail"]) and "\n" not in str(told["detail"])
    assert panes.pressed == [] and _marks() == {}
    panes.scrolled.clear()
    code, told = _dismiss(project, agent.label)
    assert code == 0 and len(panes.pressed) == 1, told


def test_who_may_close_it(
    panes: Panes, agent: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its manager and a person: not the agent itself, nor another agent; and no agent at all
    while the person has it switched off."""
    manager = fleet_service.spawn(project, "manager", worktree=False).agent
    other = _coder(project)
    panes.draw(agent.pane_id, PAGES["the-form"], ago=10)
    panes.after[agent.pane_id] = shots.REAL_IDLE
    for row in (agent, other):
        monkeypatch.setenv("AISQUARE_FLEET_AGENT", row.id)
        code, told = _dismiss(project, agent.label)
        assert (code, told["error"]) == (1, "not_yours"), told
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", manager.id)
    code, told = _dismiss(project, manager.label)
    assert (code, told["error"]) == (1, "not_yours"), "its own window"
    with monkeypatch.context() as off:
        _switch_off(off)
        code, told = _dismiss(project, agent.label)
        assert (code, told["error"]) == (1, "off"), told
    assert panes.pressed == []
    monkeypatch.setattr(closing, "SOON", 3.0)
    code, told = _dismiss(project, agent.label)
    assert code == 0 and len(panes.pressed) == 1, told


def _told(role: str) -> str:
    """The standing cycle of ``role``, as its session start says it."""
    lines = harness.role_cycle(role, "abcd1234", fleet=lambda verb: f"rlx fleet {verb}")
    return " ".join(lines)


def test_with_several_managers_it_is_its_own_managers_or_bossmans(
    pair: Pair, panes: Panes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``coder-1`` is manager's, ``coder-2`` docs's. Bossman closes it for either, and at a
    manager's own window too; no manager closes it at another manager's."""
    pair.start(BOSSMAN)
    rows = pair.now()

    def asks(who: str, label: str) -> object:
        panes.draw(rows[label].pane_id, PAGES["the-question"], ago=10)
        monkeypatch.setenv("AISQUARE_FLEET_AGENT", rows[who].id)
        code, told = _dismiss(pair.project, label)
        return told["error"] if code else told["closed"]

    monkeypatch.setattr(closing, "SOON", 3.0)
    for row in rows.values():
        panes.after[row.pane_id] = shots.REAL_IDLE
    assert asks("manager", "coder-2") == asks("manager", "docs") == "not_yours"
    assert asks("manager", BOSSMAN) == asks(BOSSMAN, BOSSMAN) == "not_yours"
    assert asks("coder-1", "coder-2") == "not_yours"
    assert panes.pressed == []
    assert asks("docs", "coder-2") is True
    assert asks(BOSSMAN, "coder-1") is True and asks(BOSSMAN, "manager") is True
    assert len(panes.pressed) == 3


@pytest.mark.parametrize("role", ["manager", "bossman"])
def test_a_manager_and_bossman_are_told_of_it_while_it_is_on(
    role: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def said() -> str:
        return _told(role)

    from aisquare.core import config

    only = "permissions, plans, folder trust and any other are your person's"
    assert "`rlx fleet dismiss <label> --as abcd1234`" in said()
    assert "Teach auto mode about your environment?" in said()
    assert only not in said(), "they may say no to those (QM1)"
    off = config.load_config()
    off.fleet.manager_answers_minutes = 0
    monkeypatch.setattr(config, "load_config", lambda *a, **k: off)
    assert "does (Esc: nothing is read)" in said() and only in said()
    off.fleet.close_teach_auto_mode = False
    assert "dismiss" not in said()


@pytest.mark.parametrize("role", ["coder", "runner", "reviewer"])
def test_no_other_role_is_told_of_it(role: str) -> None:
    assert "dismiss" not in " ".join(_told(role))


# --- tmux's own word ---------------------------------------------------------------------------

DRAWS = """
import sys, termios, tty
tty.setraw(0)
print("\\r\\n  Teach auto mode about your environment?\\r", flush=True)
while True:
    key = sys.stdin.read(1)
    print(f"key {ord(key)}\\r", flush=True)
"""


@pytest.fixture
def placed(live: TmuxServer, monkeypatch: pytest.MonkeyPatch) -> Iterator[fleet_service.PlacedPane]:
    import sys

    window = live.spawn_window(
        "asq-test-teach", name="w", cwd=Path("/"), command=[sys.executable, "-c", DRAWS],
        width=80, height=24,
    )  # fmt: skip
    monkeypatch.setattr(fleet_service.PlacedPane, "server", lambda self: live)
    yield fleet_service.PlacedPane(
        fleet_service._Address(live.socket), window.pane_id, datetime.now(tz=UTC), FleetSettings()
    )


@tmux_suite.requires_tmux
def test_live_the_key_goes_only_while_the_pane_is_as_it_was_read(
    live: TmuxServer, placed: fleet_service.PlacedPane
) -> None:
    def shown() -> str:
        return "\n".join(placed.screen())

    def until(words: str) -> datetime:
        end = time.monotonic() + 15
        while words not in shown() and time.monotonic() < end:
            time.sleep(0.05)
        assert words in shown()
        facts = placed.facts()
        assert facts is not None and facts.last_output is not None
        return facts.last_output

    drawn = until("Teach auto mode")
    earlier = drawn - timedelta(seconds=1)
    assert not placed.press_if_still("Escape", since=earlier, showing="Teach auto mode")
    assert not placed.press_if_still("Escape", since=drawn, showing="Another question")
    assert "key" not in shown()
    assert placed.press_if_still("Escape", since=drawn, showing="Teach auto mode")
    until("key 27")
    assert not placed.typed_in_a_terminal(within=60), "rlx's keys are no person's"


@tmux_suite.requires_tmux
def test_live_no_key_goes_into_a_window_that_is_scrolled_back(
    live: TmuxServer, placed: fleet_service.PlacedPane
) -> None:
    """The review's case: tmux said that the key was sent, copy mode took it, and the person's
    place in the scrollback was lost."""

    def until(words: str) -> None:
        end = time.monotonic() + 15
        while words not in "\n".join(placed.screen()) and time.monotonic() < end:
            time.sleep(0.05)
        assert words in "\n".join(placed.screen())

    def facts() -> PaneFacts:
        found = placed.facts()
        assert found is not None and found.last_output is not None
        return found

    def press() -> bool:
        since = facts().last_output
        assert since is not None
        return placed.press_if_still("Escape", since=since, showing="Teach auto mode")

    until("Teach auto mode")
    live.run("copy-mode", "-t", placed.pane_id)
    assert facts().in_mode
    assert not press()
    assert facts().in_mode, "the person's place is kept"
    live.run("send-keys", "-t", placed.pane_id, "-X", "cancel")
    assert not facts().in_mode
    assert "key" not in "\n".join(placed.screen()), "nothing had reached the program"
    assert press()
    until("key 27")
