"""NW1: a note to one agent reaches it, whatever it is doing, and wakes it where it waits.

- At its prompt, an agent whose board context is ``none`` (a reviewer's default) is handed the
  notes addressed to it and nothing else. Its read mark moved past them unread before.
- Where it waits, a note to it alone wakes it, by the fleet's one wake line; so does one that
  its turn's end held back. Never a note to a role. Nothing is typed over a draft, a dialog or a
  turn: the pass that sends a manager's held-back nudges sends these too. They count against
  ``[fleet] max_continuations_per_hour``.

Driven as ``tests/test_delivery_guards.py`` drives the fleet, with its fake tmux and its boxes.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import harness
from aisquare.core import store as store_module
from aisquare.core.store import store_session
from aisquare.models import BOSSMAN, FleetAgent, ProjectInfo, TeamEvent, TeamSession
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.fleet import NUDGE_TEXT
from tests import test_codex_account_switch, test_kimi_cli_accounts
from tests import test_codex_fleet_parity as codex_fleet
from tests import test_delivery_guards as guards
from tests import test_kimi_agent_defaults as kimi_defaults
from tests.test_fleet_service import FakeTmux, _board_session

tmux = guards.tmux
clock = guards.clock
claude_on_path = guards.claude_on_path
repo = guards.repo
project = guards.project
typed_first_lines = guards.typed_first_lines
codex_on_path = test_codex_account_switch.codex_on_path
kimi_on_path = test_kimi_cli_accounts.kimi_on_path

THE_NOTE = "the new head is up, please read it again"


def _post(
    project: ProjectInfo, text: str, *, to: str | None, kind: str = "note", by: str | None = None
) -> TeamEvent:
    return team_service.add_note(text, kind=kind, to_role=to, session_ref=by, cwd=project.root)


def _session(agent: FleetAgent) -> TeamSession:
    assert agent.session_id is not None
    with store_session() as store:
        session = store.get_session(agent.session_id)
    assert session is not None
    return session


def _prompt(agent: FleetAgent, project: ProjectInfo) -> str:
    assert agent.session_id is not None
    return team_service.hook_prompt_heartbeat(agent.session_id, project.root)


# --- at its prompt --------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["note", "question", "decision", "result"])
def test_a_reader_of_no_board_is_handed_the_note_to_it_at_its_prompt(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """A reviewer reads no board (``none``). A note to its label showed at no prompt, and the
    prompt moved its read mark past it: it was never read at all."""
    reviewer = guards._waiting(tmux, project, "reviewer")
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "none")
    _post(project, "PASS: verified", to=None, kind="result")
    _post(project, THE_NOTE, to=reviewer.label, kind=kind)
    _post(project, "the API moved to v2", to=None, kind="decision")

    handed = _prompt(reviewer, project)

    assert THE_NOTE in handed
    assert "PASS: verified" not in handed and "moved to v2" not in handed, "nothing else"
    assert f"You are {reviewer.label}: what is addressed to {reviewer.label}" in handed
    assert THE_NOTE not in _prompt(reviewer, project), "once"


def test_it_is_found_behind_many_lines_for_its_role(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked for in the query: tasks added for its role name the role too, and a page of them
    would hide the note and take the read mark past it."""
    reviewer = guards._waiting(tmux, project, "reviewer")
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "none")
    with store_session() as store:
        for n in range(60):
            team_service._emit(store, project.id, "task_added", f"check {n}", to_role="reviewer")
    _post(project, THE_NOTE, to=reviewer.label)

    handed = _prompt(reviewer, project)

    assert THE_NOTE in handed and "check 5" not in handed


def test_more_notes_than_a_page_are_all_read_in_the_end(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read mark moves past a note only once it was shown."""
    reviewer = guards._waiting(tmux, project, "reviewer")
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "none")
    many = [f"finding number {n}." for n in range(team_service._DELTA_LIMIT * 2 + 1)]
    for text in many:
        _post(project, text, to=reviewer.label)

    handed = [_prompt(reviewer, project) for _ in range(3)]

    assert [text for text in many if not any(text in each for each in handed)] == []
    assert _prompt(reviewer, project) == ""


def test_with_nothing_for_it_the_prompt_is_silent_and_the_read_mark_moves(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    reviewer = guards._waiting(tmux, project, "reviewer")
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "none")
    _post(project, "for another", to="somebody-else")
    _post(project, "for everyone", to=None)

    assert _prompt(reviewer, project) == ""
    with store_session() as store:
        newest = store.latest_seq(project.id)
    assert _session(reviewer).cursor == newest


@pytest.mark.parametrize("context", ["relevant", "all"])
def test_a_reader_of_the_board_is_told_which_name_is_its_own(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    context: str,
) -> None:
    coder = guards._waiting(tmux, project, "coder")
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", context)
    _post(project, "the API moved to v2", to=None, kind="decision")
    assert "You are" not in _prompt(coder, project), "only with a note to it"
    _post(project, THE_NOTE, to=coder.label)

    handed = _prompt(coder, project)

    assert THE_NOTE in handed and f"You are {coder.label}: what is addressed to" in handed


# --- woken where it waits -------------------------------------------------------------------------

WAKES = team_service.NOTE_KINDS


def _pasted(tmux: FakeTmux, agent: FleetAgent) -> int:
    """How often the fleet's wake line was typed into the agent's window; nothing else ever is."""
    texts = [text for pane, how, text in tmux.typed if pane == agent.pane_id and how == "paste"]
    assert set(texts) <= {NUDGE_TEXT}, texts
    return len(texts)


@pytest.fixture
def awake(tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch) -> dict[str, FleetAgent]:
    """Agents whose Enter begins a turn, as a real one's does: its prompt hook runs. By pane."""
    agents: dict[str, FleetAgent] = {}
    keys = tmux.send_keys

    def send(pane_id: str, *pressed: str) -> None:
        keys(pane_id, *pressed)
        agent = agents.get(pane_id)
        if agent is not None and pressed == ("Enter",):
            assert agent.session_id is not None
            handed.append(team_service.hook_prompt_heartbeat(agent.session_id, None))

    handed: list[str] = []
    monkeypatch.setattr(tmux, "send_keys", send)
    return agents


def _stop(agent: FleetAgent, project: ProjectInfo, *, active: bool = False) -> bool:
    assert agent.session_id is not None
    kept = team_service.hook_stop(agent.session_id, project.root, stop_hook_active=active)
    return kept is not None


def _later(tmux: FakeTmux, agent: FleetAgent) -> None:
    """Past the moment in which a second wake waits for the first one's prompt."""
    with store_session() as store:
        key = f"nudge:{agent.session_id}"
        last = store.get_meta(key)
        if last:
            before = datetime.fromisoformat(last) - 2 * fleet_service.NUDGE_DEBOUNCE
            store.set_meta(key, before.isoformat())


@pytest.mark.parametrize("role", ["coder", "reviewer", "tester"])
@pytest.mark.parametrize("kind", sorted(WAKES))
def test_a_note_to_a_waiting_agent_wakes_it(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    role: str,
    kind: str,
) -> None:
    """A note to a waiting coder or reviewer typed nothing, and no tick did later: two agents sat
    idle for 12 and 24 minutes with a note waiting."""
    agent = guards._waiting(tmux, project, role)
    awake[agent.pane_id] = agent

    _post(project, THE_NOTE, to=agent.label, kind=kind)

    assert _pasted(tmux, agent) == 1
    session = _session(agent)
    assert session.state == "working"
    assert fleet_service.retry_deferred_nudges() == 0 and _pasted(tmux, agent) == 1, "once"


def test_a_note_to_its_session_wakes_it_too(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = guards._waiting(tmux, project, "coder")
    assert agent.session_id is not None

    _post(project, THE_NOTE, to=agent.session_id[:8])

    assert _pasted(tmux, agent) == 1


def test_a_note_held_at_the_end_of_a_turn_the_hook_began_wakes_it_then(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, awake: dict[str, FleetAgent]
) -> None:
    """The first note keeps it going at its turn's end. One that comes during that turn is held
    at its end (``stop_hook_active``), and only a manager was nudged for it then."""
    agent = guards._waiting(tmux, project, "coder")
    awake[agent.pane_id] = agent
    assert agent.session_id is not None
    with store_session() as store:
        store.touch_session(agent.session_id, state="working")
    _post(project, "the first", to=agent.label)
    assert _stop(agent, project), "handed over at the turn's end"
    _post(project, THE_NOTE, to=agent.label)
    assert _pasted(tmux, agent) == 0, "a working agent is not typed at"

    assert _stop(agent, project, active=True) is False

    assert _pasted(tmux, agent) == 1
    assert _session(agent).state == "working"


def test_a_turn_that_ends_with_nothing_for_it_types_nothing(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = guards._waiting(tmux, project, "coder")
    _post(project, "for everyone", to=None)
    _post(project, "for another", to="somebody-else")

    for active in (False, True):
        assert _stop(agent, project, active=active) is False
    assert tmux.typed == []


def test_a_note_to_a_role_wakes_nobody(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Also where one of them is labelled as the role is: "coder", beside "coder-2"."""
    first = guards._waiting(tmux, project, "coder")
    second = guards._waiting(tmux, project, "coder")
    fleet_service.relabel(project, first.label, "coder")
    with store_session() as store:
        renamed = store.get_fleet_agent(first.id)
    assert renamed is not None

    _post(project, "every coder: the API moved", to="coder")
    for agent in (renamed, second):
        _stop(agent, project, active=True)

    assert tmux.typed == []
    _post(project, THE_NOTE, to=second.label)
    assert (_pasted(tmux, first), _pasted(tmux, second)) == (0, 1)


def test_the_only_agent_labelled_as_its_role_is_woken_by_that_name(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The one coder that its person called "coder": the name is nobody else's."""
    agent = guards._waiting(tmux, project, "coder")
    fleet_service.relabel(project, agent.label, "coder")

    _post(project, THE_NOTE, to="coder")

    assert _pasted(tmux, agent) == 1


def test_a_manager_is_woken_its_own_way_alone(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    manager = guards._waiting(tmux, project, "manager", news=False)
    assert manager.session_id is not None
    with store_session() as store:
        store.touch_session(manager.session_id, state="working")
    _post(project, THE_NOTE, to=manager.label)
    with store_session() as store:
        store.touch_session(manager.session_id, state="waiting")

    assert team_service.wake_for_notes(manager) is False and tmux.typed == []
    assert fleet_service.nudge_manager(project.id, reason="note") is True


@pytest.mark.parametrize("kind", ["note", "result"])
def test_a_managers_held_wake_is_not_dropped_by_the_note_it_is_for(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, kind: str
) -> None:
    """A note by its name, while a draft was in its box: its wake was held, and the look for other
    agents' notes took the mark away again. Nothing woke it once the box was empty."""
    manager = guards._waiting(tmux, project, news=False)
    coder = guards._waiting(tmux, project, "coder")
    tmux.screens[manager.pane_id] = guards._box(guards.DRAFT)

    _post(project, "done, please look", to=manager.label, kind=kind, by=coder.session_id)
    assert guards._deferred(manager) is not None and tmux.typed == []

    tmux.screens[manager.pane_id] = guards._box()
    assert fleet_service.retry_deferred_nudges() == 1 and _pasted(tmux, manager) == 1


def test_its_own_note_wakes_nobody(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = guards._waiting(tmux, project, "coder")

    _post(project, "for myself, later", to=agent.label, by=agent.session_id)
    _stop(agent, project, active=True)

    assert tmux.typed == []


def test_several_notes_in_a_row_give_one_wake(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Until the woken agent's prompt comes, it reads as waiting: that prompt reads them all."""
    agent = guards._waiting(tmux, project, "coder")

    for n in range(4):
        _post(project, f"finding {n}", to=agent.label)

    assert _pasted(tmux, agent) == 1
    handed = _prompt(agent, project)
    assert all(f"finding {n}" in handed for n in range(4))
    assert fleet_service.retry_deferred_nudges() == 0 and _pasted(tmux, agent) == 1


def test_a_wake_whose_prompt_never_comes_does_not_lose_the_next_note(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = guards._waiting(tmux, project, "coder")
    _post(project, "the first", to=agent.label)
    _post(project, THE_NOTE, to=agent.label)
    assert _pasted(tmux, agent) == 1

    _later(tmux, agent)
    fleet_service.retry_deferred_nudges()

    assert _pasted(tmux, agent) == 2


# --- what stands in the way -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "in_the_way", [guards._box(guards.DRAFT), guards.NEW_PICKERS[sorted(guards.NEW_PICKERS)[0]]]
)
def test_a_draft_and_a_dialog_are_not_touched_and_the_wake_comes_after(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    in_the_way: list[str],
) -> None:
    agent = guards._waiting(tmux, project, "coder")
    awake[agent.pane_id] = agent
    tmux.screens[agent.pane_id] = in_the_way

    _post(project, THE_NOTE, to=agent.label)
    assert fleet_service.retry_deferred_nudges() == 0
    assert tmux.typed == [], "nothing typed, no key pressed"

    tmux.screens[agent.pane_id] = guards._box()
    assert fleet_service.retry_deferred_nudges() == 1
    assert _pasted(tmux, agent) == 1 and guards._deferred(agent) is None
    assert fleet_service.retry_deferred_nudges() == 0 and _pasted(tmux, agent) == 1, "sent once"


def test_a_held_wake_is_dropped_once_a_prompt_read_the_note(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = guards._waiting(tmux, project, "coder")
    tmux.screens[agent.pane_id] = guards._box(guards.DRAFT)
    _post(project, THE_NOTE, to=agent.label)
    assert guards._deferred(agent) is not None

    assert THE_NOTE in _prompt(agent, project)
    _stop(agent, project)
    tmux.screens[agent.pane_id] = guards._box()

    assert fleet_service.retry_deferred_nudges() == 0
    assert tmux.typed == [] and guards._deferred(agent) is None


@pytest.mark.parametrize("state", ["working", "limited", "attention"])
def test_an_agent_that_does_not_wait_is_not_typed_at(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, state: str
) -> None:
    agent = guards._waiting(tmux, project, "coder")
    assert agent.session_id is not None
    with store_session() as store:
        store.touch_session(agent.session_id, state=state)

    _post(project, THE_NOTE, to=agent.label)

    assert guards._deferred(agent) is None, "its turn's end has it, and no tick asks for it"
    assert fleet_service.retry_deferred_nudges() == 0 and tmux.typed == []


def test_an_ended_agent_and_a_paused_fleet_are_not_woken(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = guards._waiting(tmux, project, "coder")
    signal = harness.pause_signal(project.id, project.id)
    team_service.set_signal(signal, "on", cwd=project.root)
    _post(project, THE_NOTE, to=agent.label)
    assert tmux.typed == [], "paused"
    team_service.set_signal(signal, "off", cwd=project.root)

    with store_session() as store:
        store.end_fleet_agent_if_live(agent.id, exit_status=0, ended_by="stopped")
    _post(project, "one more", to=agent.label)
    assert tmux.typed == [], "ended"


def test_turned_off_with_the_turn_end_delivery(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``[fleet] deliver_notes_at_turn_end = false``: a person who wants no turn begun by a note
    wants no wake for one."""
    agent = guards._waiting(tmux, project, "coder")
    monkeypatch.setattr(team_service, "deliver_notes_at_turn_end", lambda: False)

    _post(project, THE_NOTE, to=agent.label)

    assert tmux.typed == []
    assert THE_NOTE in _prompt(agent, project)


def test_a_held_wake_that_may_not_be_made_any_more_is_forgotten(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Held back by a draft, then past the hourly limit: no tick asks again and again."""
    agent = guards._waiting(tmux, project, "coder")
    tmux.screens[agent.pane_id] = guards._box(guards.DRAFT)
    _post(project, THE_NOTE, to=agent.label)
    assert guards._deferred(agent) is not None
    monkeypatch.setattr(team_service, "continuation_cap", lambda: 0)

    assert fleet_service.retry_deferred_nudges() == 0

    assert guards._deferred(agent) is None and tmux.typed == []
    assert THE_NOTE in _prompt(agent, project)


# --- what passes, and must not lose the wake ------------------------------------------------------


def _used(agent: FleetAgent) -> list[str]:
    with store_session() as store:
        return list(store.list_meta(f"continuations:{agent.session_id}").values())


def test_a_paste_that_tmux_refuses_is_tried_again_and_costs_nothing(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, awake: dict[str, FleetAgent]
) -> None:
    """Nothing was typed. It was taken for a wake that was sent: counted, and never sent again."""
    agent = guards._waiting(tmux, project, "coder")
    awake[agent.pane_id] = agent
    tmux.fail_input = True
    _post(project, THE_NOTE, to=agent.label)
    assert _used(agent) == [] and guards._deferred(agent) is not None

    tmux.fail_input = False
    assert fleet_service.retry_deferred_nudges() == 1

    assert _session(agent).state == "working" and _used(agent) == ["1"]


def test_a_line_left_in_the_box_is_sent_once_a_picker_over_it_is_gone(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its Enter was dropped, and a picker was open at the next look: the wake was forgotten, and
    the line stood there unsent."""
    agent = guards._waiting(tmux, project, "coder")
    _post(project, "the first", to=agent.label)
    _post(project, THE_NOTE, to=agent.label)
    assert _pasted(tmux, agent) == 1 and guards._deferred(agent) is not None
    with store_session() as store:  # the wake is newer than both notes, as on a slower machine
        store.set_meta(f"nudge:{agent.session_id}", datetime.now(tz=UTC).isoformat())
    later = 2 * fleet_service.NUDGE_DEBOUNCE
    for module in (fleet_service, team_service):
        monkeypatch.setattr(module, "_now", lambda: datetime.now(tz=UTC) + later)
    tmux.screens[agent.pane_id] = guards.NEW_PICKERS[sorted(guards.NEW_PICKERS)[0]]
    assert fleet_service.retry_deferred_nudges() == 0
    assert guards._deferred(agent) is not None

    awake[agent.pane_id] = agent
    tmux.screens[agent.pane_id] = guards._box(NUDGE_TEXT)
    assert fleet_service.retry_deferred_nudges() == 1

    assert _pasted(tmux, agent) == 1 and _session(agent).state == "working"
    assert guards._deferred(agent) is None


@pytest.mark.parametrize("held_before", [False, True])
def test_a_pause_keeps_the_wake_for_when_it_is_over(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    held_before: bool,
) -> None:
    agent = guards._waiting(tmux, project, "coder")
    awake[agent.pane_id] = agent
    signal = harness.pause_signal(project.id, project.id)
    if held_before:
        tmux.screens[agent.pane_id] = guards._box(guards.DRAFT)
        _post(project, THE_NOTE, to=agent.label)
    team_service.set_signal(signal, "on", cwd=project.root)
    tmux.screens[agent.pane_id] = guards._box()
    if not held_before:
        _post(project, THE_NOTE, to=agent.label)
    assert fleet_service.retry_deferred_nudges() == 0 and tmux.typed == [], "paused"

    team_service.set_signal(signal, "off", cwd=project.root)

    assert fleet_service.retry_deferred_nudges() == 1 and _pasted(tmux, agent) == 1


def test_a_question_that_comes_up_keeps_the_held_wake(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, awake: dict[str, FleetAgent]
) -> None:
    """Closed with Esc, a question ends no turn that would hand the note over."""
    agent = guards._waiting(tmux, project, "coder")
    awake[agent.pane_id] = agent
    assert agent.session_id is not None
    tmux.screens[agent.pane_id] = guards._box(guards.DRAFT)
    _post(project, THE_NOTE, to=agent.label)
    with store_session() as store:
        store.touch_session(agent.session_id, state="attention")
    tmux.screens[agent.pane_id] = guards._box()
    assert fleet_service.retry_deferred_nudges() == 0 and tmux.typed == []

    with store_session() as store:
        store.touch_session(agent.session_id, state="waiting")

    assert fleet_service.retry_deferred_nudges() == 1 and _pasted(tmux, agent) == 1


@pytest.mark.parametrize("error", ["overloaded", "server_error"])
def test_a_turn_that_ends_on_an_error_leaves_a_wake_for_the_note(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    error: str,
) -> None:
    """No Stop runs then, so nothing handed the note over. Held, not typed from the hook: rlx may
    be about to start that agent again for its model."""
    agent = guards._waiting(tmux, project, "coder")
    awake[agent.pane_id] = agent
    assert agent.session_id is not None
    with store_session() as store:
        store.touch_session(agent.session_id, state="working")
    _post(project, THE_NOTE, to=agent.label)

    team_service.hook_stop_failure(agent.session_id, error=error, message=None, details=None)
    assert tmux.typed == [], "not from the hook"

    assert fleet_service.retry_deferred_nudges() == 1 and _pasted(tmux, agent) == 1


def test_an_error_with_nothing_for_it_or_of_the_network_leaves_none(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The network's is picked up by rlx's own continue, whose prompt has the note."""
    agent = guards._waiting(tmux, project, "coder")
    assert agent.session_id is not None
    team_service.hook_stop_failure(agent.session_id, error="overloaded", message=None, details=None)
    assert guards._deferred(agent) is None
    with store_session() as store:
        store.touch_session(agent.session_id, state="working")
    _post(project, THE_NOTE, to=agent.label)
    lost = "API Error: Can't reach the API server (ENOTFOUND)"

    team_service.hook_stop_failure(
        agent.session_id, error="server_error", message=lost, details=None
    )

    assert guards._deferred(agent) is None and tmux.typed == []


def _an_hour_on(monkeypatch: pytest.MonkeyPatch, hours: int) -> None:
    def now() -> datetime:
        return datetime.now(tz=UTC) + timedelta(hours=hours)

    monkeypatch.setattr(team_service, "_now", now)
    monkeypatch.setattr(fleet_service, "_now", now)
    monkeypatch.setattr(store_module, "_now_iso", lambda: now().isoformat())


def _has_had_its_wakes(agent: FleetAgent) -> None:
    with store_session() as store:
        key = team_service.continuation_key(agent.session_id or "", datetime.now(tz=UTC))
        store.set_meta(key, str(team_service.continuation_cap()))


def test_another_agents_note_past_the_hours_limit_waits_for_the_next_one(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its sender reads so. Not tried when the hour turns: two that thank one another would go on
    hour by hour. A note of a later hour wakes, and its prompt hands over both."""
    agent = guards._waiting(tmux, project, "coder")
    other = guards._waiting(tmux, project, "tester")
    _has_had_its_wakes(agent)
    monkeypatch.chdir(project.root)
    shared = CliRunner().invoke(
        app, ["note", THE_NOTE, "--to", agent.label, "--as", other.session_id or ""]
    )
    assert shared.exit_code == 0 and "✓ shared" in shared.output
    assert f"{agent.label} has had all its wakes of this hour" in shared.output
    for hours in (0, 1, 2):
        _an_hour_on(monkeypatch, hours)
        assert fleet_service.retry_deferred_nudges() == 0 and _pasted(tmux, agent) == 0

    after = _post(project, "and one more thing", to=agent.label, by=other.session_id)
    assert team_service.unheard(after) is None and _pasted(tmux, agent) == 1
    handed = _prompt(agent, project)
    assert THE_NOTE in handed and "and one more thing" in handed


@pytest.mark.parametrize("who", ["a person", "manager", "captain", BOSSMAN])
def test_a_note_that_speaks_for_a_person_wakes_it_past_the_hours_limit(
    who: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = guards._waiting(tmux, project, "coder")
    _has_had_its_wakes(agent)
    by = None
    if who != "a person":
        by = guards._waiting(tmux, project, "tester").session_id
        with store_session() as store:
            store._conn.execute(  # type: ignore[attr-defined]
                "UPDATE team_session SET role = ? WHERE id = ?", (who, by)
            )
            store._conn.commit()  # type: ignore[attr-defined]

    assert team_service.unheard(_post(project, THE_NOTE, to=agent.label, by=by)) is None
    assert _pasted(tmux, agent) == 1


def test_a_managers_work_gets_through_up_to_a_number_of_notes_in_three_hours(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Past the agent's own limit, which other agents used up. Then it waits as another agent's
    does, and the manager reads so each time. A person's never waits."""
    monkeypatch.setattr(team_service, "continuation_cap", lambda: 3)
    agent = guards._waiting(tmux, project, "coder")
    awake[agent.pane_id] = agent
    manager = guards._waiting(tmux, project, news=False).session_id
    other = guards._waiting(tmux, project, "tester").session_id
    _has_had_its_wakes(agent)

    assert team_service.unheard(_post(project, "thanks", to=agent.label, by=other)) is not None
    for n in range(1, 7):
        given = _post(project, f"task {n} is yours", to=agent.label, by=manager)
        assert team_service.unheard(given) is None and _pasted(tmux, agent) == n
        _stop(agent, project)
        _later(tmux, agent)

    for hours in (0, 1, 2):
        _an_hour_on(monkeypatch, hours)
        past = team_service.unheard(_post(project, "task 7", to=agent.label, by=manager))
        assert past is not None and past.startswith(
            f"{agent.label} has had 6 notes from you in three hours: it reads this with its next "
            "prompt. Only if it cannot wait: `"
        )
        assert "fleet tell" in past and past.endswith(f'{agent.label} "…"` reaches it now')
    assert fleet_service.retry_deferred_nudges() == 0 and _pasted(tmux, agent) == 6

    assert team_service.unheard(_post(project, "stop, please", to=agent.label)) is None
    assert _pasted(tmux, agent) == 7
    _stop(agent, project)
    _an_hour_on(monkeypatch, 4)
    assert team_service.unheard(_post(project, "task 8", to=agent.label, by=manager)) is None
    assert _pasted(tmux, agent) == 8, "hours on it is woken as usual"


def test_a_busy_agent_goes_on_hearing_its_manager(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Twenty turns in each of three hours, or its limit in each, all for other agents' notes: a
    sum of its turns would leave its manager less than any of them."""
    agent = guards._waiting(tmux, project, "coder")
    awake[agent.pane_id] = agent
    manager = guards._waiting(tmux, project, news=False).session_id
    for n, turns in enumerate((20, team_service.continuation_cap())):
        with store_session() as store:
            for back in range(3):
                when = datetime.now(tz=UTC) - timedelta(hours=back)
                key = team_service.continuation_key(agent.session_id or "", when)
                store.set_meta(key, str(turns))

        given = _post(project, f"task {n}", to=agent.label, by=manager)

        assert team_service.unheard(given) is None and _pasted(tmux, agent) == n + 1, turns
        _stop(agent, project)
        _later(tmux, agent)


def test_a_managers_tell_to_an_agent_at_work_is_never_lost_in_silence(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It is filed as a note, and the limit of the hour kept the turn's end from handing it over."""
    monkeypatch.setattr(team_service, "continuation_cap", lambda: 3)
    agent = guards._waiting(tmux, project, "coder")
    awake[agent.pane_id] = agent
    manager = guards._waiting(tmux, project, news=False).session_id
    for n in range(1, 8):
        _board_session(agent, "working")
        tmux.output_at[agent.pane_id] = datetime.now(tz=UTC)
        _has_had_its_wakes(agent)
        told = fleet_service.tell(project, agent.label, f"task {n}", sender=manager)
        assert "filed as board note" in told.how
        _stop(agent, project)
        fleet_service.retry_deferred_nudges()
        past = n > 6
        assert _pasted(tmux, agent) == min(n, 6), "a wake brings it"
        assert ("has had 6 notes from you in three hours" in told.how) is past, told.how
        _later(tmux, agent)

    assert told.how.endswith("` reaches it once its turn is over)"), told.how


def test_a_note_within_the_limit_or_to_a_role_is_just_shared(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, awake: dict[str, FleetAgent]
) -> None:
    agent = guards._waiting(tmux, project, "coder")
    awake[agent.pane_id] = agent
    assert team_service.unheard(_post(project, THE_NOTE, to=agent.label)) is None
    _has_had_its_wakes(agent)
    by = guards._waiting(tmux, project, "reviewer").session_id
    assert team_service.unheard(_post(project, THE_NOTE, to="tester", by=by)) is None


def test_our_line_that_no_enter_takes_is_pressed_once_a_minute_after_a_while(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Each look pressed Enter twice on it and took four seconds, in which no other was woken. And
    never again was no cure: a dialog had stood over it for 20 minutes, and was closed."""
    for role in ("coder", "manager"):
        agent = guards._waiting(tmux, project, role, news=False)
        tmux.screens[agent.pane_id] = guards._box(fleet_service.NUDGE_TEXT)
        _post(project, THE_NOTE, to=agent.label)
        now = datetime.now(tz=UTC)
        with store_session() as store:
            for held, tried, pressed in ((1, 0.2, True), (16, 0.2, False), (20, 20, True)):
                for key, ago in ((fleet_service.NUDGE_DEFERRED, held), ("nudge:", tried)):
                    then = now - timedelta(minutes=ago)
                    store.set_meta(f"{key}{agent.session_id}", then.isoformat())
                tmux.typed.clear()
                fleet_service.retry_deferred_nudges()
                keys = [key for pane, _, key in tmux.typed if pane == agent.pane_id]
                assert ("Enter" in keys) is pressed, (role, held, tried, tmux.typed)


def test_nothing_is_typed_before_its_first_message_came(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, awake: dict[str, FleetAgent]
) -> None:
    """The wake's prompt would mark the first message as taken."""
    agent = fleet_service.spawn(project, "coder", worktree=False, prompt="fix the parser").agent
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = guards._box()
    awake[agent.pane_id] = agent
    assert agent.first_prompt == "pending"
    before = list(tmux.typed)

    _post(project, THE_NOTE, to=agent.label)
    assert fleet_service.retry_deferred_nudges() == 0 and tmux.typed == before

    assert THE_NOTE in _prompt(agent, project), "its first message brings it"
    assert fleet_service.retry_deferred_nudges() == 0 and guards._deferred(agent) is None


def test_nor_while_its_first_message_is_still_to_be_sent_again(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, awake: dict[str, FleetAgent]
) -> None:
    """No turn took it, and the row says so: the note's wake began a turn without its brief."""
    agent = fleet_service.spawn(project, "coder", worktree=False, prompt="fix the parser").agent
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = guards._box()
    awake[agent.pane_id] = agent
    _post(project, THE_NOTE, to=agent.label)
    assert fleet_service._first_prompt_unsent(agent, "no turn began")
    before = list(tmux.typed)

    assert fleet_service.retry_deferred_nudges() == 0 and tmux.typed == before
    with store_session() as store:
        row = store.get_fleet_agent(agent.id)
    assert row is not None and row.first_prompt == "unsent"
    assert THE_NOTE in _prompt(agent, project)


def test_what_a_wake_leaves_goes_with_the_session(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, awake: dict[str, FleetAgent]
) -> None:
    agent = guards._waiting(tmux, project, "coder")
    awake[agent.pane_id] = agent
    _post(project, THE_NOTE, to=agent.label)
    with store_session() as store:
        store.set_meta(f"{fleet_service.NUDGE_DEFERRED}{agent.session_id}", "2020-01-01T00:00:00Z")
        store.end_fleet_agent_if_live(agent.id, exit_status=0, ended_by="stopped")
        kinds = ("wake_counted:", fleet_service.NUDGE_DEFERRED)
        assert all(store.list_meta(kind) for kind in kinds)
        store.reset_project(project.id, apply=True)
        assert not any(store.list_meta(kind) for kind in kinds)


# --- the hourly limit -----------------------------------------------------------------------------


def test_two_agents_that_answer_one_another_come_to_rest(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each wake is a turn, and each turn a note to the other: they count against
    ``[fleet] max_continuations_per_hour``, with the turns a note kept going. The last note
    waits for a prompt or a later note; nobody is told that it was read."""
    monkeypatch.setattr(team_service, "continuation_cap", lambda: 5)
    pair = [guards._waiting(tmux, project, role) for role in ("coder", "tester")]
    awake.update({agent.pane_id: agent for agent in pair})
    _post(project, "thank you", to=pair[0].label)
    turns = 0
    for _ in range(100):
        working = [agent for agent in pair if _session(agent).state == "working"]
        if not working:
            break
        me = working[0]
        other = pair[1 - pair.index(me)]
        turns += 1
        _post(project, f"thank you, {turns}", to=other.label, by=me.session_id)
        _stop(me, project, active=turns % 2 == 0)
        for agent in pair:
            _later(tmux, agent)
        fleet_service.retry_deferred_nudges()

    assert 5 <= turns <= 10, turns
    assert [_session(agent).state for agent in pair] == ["waiting", "waiting"]
    typed = len(tmux.typed)
    assert fleet_service.retry_deferred_nudges() == 0 and len(tmux.typed) == typed
    assert any("thank you" in _prompt(agent, project) for agent in pair), "its next prompt has it"


def test_nor_do_they_start_again_when_the_hour_turns(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """They went on with two turns an hour, for as long as anybody looked."""
    monkeypatch.setattr(team_service, "continuation_cap", lambda: 5)
    pair = [guards._waiting(tmux, project, role) for role in ("coder", "tester")]
    awake.update({agent.pane_id: agent for agent in pair})
    _post(project, "thank you", to=pair[0].label)
    turns = [0] * 6
    for hour in range(6):
        _an_hour_on(monkeypatch, hour)
        for _ in range(30):
            fleet_service.retry_deferred_nudges()
            for me, other in (pair, pair[::-1]):
                if _session(me).state == "working":
                    turns[hour] += 1
                    _post(project, f"thank you, {turns}", to=other.label, by=me.session_id)
                    _stop(me, project)
                _later(tmux, me)

    assert 5 <= turns[0] <= 10 and turns[1:] == [0] * 5, turns


def test_an_agent_that_had_a_busy_hour_is_woken_as_usual_in_the_next(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    awake: dict[str, FleetAgent],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Notes of work come on, six an hour: it got one wake an hour for all of them."""
    agent = guards._waiting(tmux, project, "coder")
    by = guards._waiting(tmux, project, "tester").session_id
    awake[agent.pane_id] = agent
    turns = []
    for hour, written in enumerate((40, 6, 6)):
        _an_hour_on(monkeypatch, hour)
        before = _pasted(tmux, agent)
        for n in range(written):
            _post(project, f"finding {hour}.{n}", to=agent.label, by=by)
            _stop(agent, project)
            _later(tmux, agent)
        turns.append(_pasted(tmux, agent) - before)

    assert turns == [team_service.continuation_cap(), 6, 6]


def test_writers_at_one_moment_count_the_one_wake_they_make_once(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each saw that a wake was sent, and each counted it: two wakes used up nine of the hour's."""
    agent = guards._waiting(tmux, project, "coder")
    wake, others = fleet_service.wake_for_answer, [3]

    def while_others_write(row: FleetAgent, since: datetime) -> bool:
        if others[0]:
            others[0] -= 1
            team_service.wake_for_notes(row)
        return wake(row, since)

    monkeypatch.setattr(fleet_service, "wake_for_answer", while_others_write)

    _post(project, THE_NOTE, to=agent.label)

    assert _pasted(tmux, agent) == 1 and others == [0]
    with store_session() as store:
        used = store.list_meta(f"continuations:{agent.session_id}")
    assert list(used.values()) == ["1"]


def test_a_wake_that_was_not_made_costs_nothing(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Else thirty notes to a busy agent would use up what its turn's end needs."""
    agent = guards._waiting(tmux, project, "coder")
    assert agent.session_id is not None
    tmux.screens[agent.pane_id] = guards._box(guards.DRAFT)
    for n in range(3):
        _post(project, f"finding {n}", to=agent.label)
    with store_session() as store:
        used = store.list_meta(f"continuations:{agent.session_id}")
    assert not used


# --- the other agents -----------------------------------------------------------------------------


def _codex(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    mp: pytest.MonkeyPatch,
    role: str = "coder",
) -> Any:
    """A Codex agent whose turn is over, as its own hooks leave it, and its window idle."""
    agent = fleet_service.spawn(project, role, agent="codex", worktree=False).agent
    (tmp_path / "codex-home").mkdir()
    native = codex_fleet.Codex(agent, project, tmp_path / "codex-home", tmux, mp)
    mp.setenv("AISQUARE_ROLE", role)  # it starts as a coder
    native.start("thread-n")
    native.hook("UserPromptSubmit", "thread-n", prompt="begin", turn_id="turn-1")
    native.hook("Stop", "thread-n", turn_id="turn-1", stop_hook_active=False)
    tmux.set_command(agent.pane_id, "codex")
    return codex_fleet._row(agent.id), codex_fleet.IDLE_PROMPT, codex_fleet.TRUST_DIALOG


def _kimi(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    mp: pytest.MonkeyPatch,
    role: str = "coder",
) -> Any:
    kimi_defaults._spawned(project, tmux, role)
    with store_session() as store:
        (agent,) = store.fleet_agents(project.id, live_only=True)
        if agent.session_id is None:  # bound by its first hook
            until = datetime.now(tz=UTC) + timedelta(hours=1)
            assert store.adopt_fleet_agent_session(agent.id, None, "kimi-session-1", until)
        (agent,) = store.fleet_agents(project.id, live_only=True)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "kimi")
    screens = kimi_defaults.KIMI_SCREENS
    idle = screens["its empty prompt, fresh (No session yet)"]["rows"]
    return agent, idle, screens["a draft in its prompt"]["rows"]


@pytest.mark.parametrize("which", [_codex, _kimi])
def test_codex_and_kimi_code_are_woken_as_claude_code_is(
    which: Callable[..., Any],
    tmux: FakeTmux,
    claude_on_path: Path,
    codex_on_path: Path,
    kimi_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At its prompt a note wakes it; with something in the way there, the wake waits."""
    agent, idle, in_the_way = which(tmux, project, tmp_path, monkeypatch)
    tmux.screens[agent.pane_id] = in_the_way
    _post(project, THE_NOTE, to=agent.label)
    assert tmux.typed == [], "nothing typed, no key pressed"

    tmux.screens[agent.pane_id] = idle
    fleet_service.retry_deferred_nudges()

    assert _pasted(tmux, agent) == 1
    assert THE_NOTE in _prompt(agent, project)
