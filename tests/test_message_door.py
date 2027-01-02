"""A message handed to an agent's own process (``AgentAdapter.message_door``), with a made-up one.

An agent whose screen cannot be typed into safely takes the fleet's messages past it: ``fleet
tell`` to a waiting or a working agent, the manager's wake and upkeep's lines. Nothing is typed
into its pane, the turn a message starts keeps its sender, and a message the session did not get
is the board note it always was.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pytest

from aisquare.core import agents, paths, prompt_origin
from aisquare.core.agent_adapters import register, unregister
from aisquare.core.agent_adapters.types import AgentEvent, DoorAnswer, DoorPlace, Waiting, screen_of
from aisquare.core.config import FleetRoleSettings, load_config, save_config
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import agent_events, delivery
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.captain.screen import strip_escapes
from aisquare.services.remote_needs import needs_from_agent
from tests import fakebin
from tests.fake_agent import FakeAgentAdapter
from tests.test_fleet_service import FakeClock, FakeTmux

SESSION = "a1b2c3d4-0e0f-4a1b-8c2d-000000000217"


@dataclass
class Door:
    """A door in memory: what it was handed, and what it answers."""

    answer: DoorAnswer = field(default_factory=lambda: DoorAnswer("yes"))
    handed: list[tuple[DoorPlace, str]] = field(default_factory=list)
    waits: list[float] = field(default_factory=list)
    ended: list[DoorPlace] = field(default_factory=list)
    compacted: list[tuple[DoorPlace, str]] = field(default_factory=list)
    queued: tuple[str, ...] = ()

    def root(self) -> Path:
        return paths.run_dir() / "doors"

    def send(self, place: DoorPlace, text: str, *, wait: float) -> DoorAnswer:
        self.handed.append((place, text))
        self.waits.append(wait)
        return self.answer

    def interrupt(self, place: DoorPlace, *, wait: float) -> DoorAnswer:
        self.ended.append(place)
        return self.answer

    def compact(self, place: DoorPlace, keep: str, *, wait: float) -> DoorAnswer:
        self.compacted.append((place, keep))
        return self.answer

    def waiting(self, place: DoorPlace) -> Waiting:
        return Waiting(self.queued)

    def shut(self, place: DoorPlace) -> AbstractContextManager[None]:
        return nullcontext()


class Doored(FakeAgentAdapter):
    capabilities = replace(
        FakeAgentAdapter.capabilities,
        sandboxes_tools=False,
        process_env="FAKE_AGENT_RUNS",
        tool_shell_env="FAKE_AGENT_TOOL_SESSION",
    )

    def __init__(self) -> None:
        super().__init__()
        self.message_door = Door()

    def decode_event(self, payload: Mapping[str, Any]) -> AgentEvent | None:
        event = super().decode_event(payload)
        return event and replace(event, handed=payload.get("handed"))


@dataclass
class Running:
    """One agent of the fleet, and its own hooks."""

    adapter: Doored
    project: ProjectInfo
    row: FleetAgent
    tmux: FakeTmux
    hook: Callable[..., None]

    @property
    def door(self) -> Door:
        door = self.adapter.message_door
        assert isinstance(door, Door)
        return door

    def tell(self, text: str, **more: Any) -> delivery.TellResult:
        self.tmux.typed.clear()
        return fleet_service.tell(self.project, self.row.label, text, **more)

    def notes(self) -> list[str]:
        with store_session() as store:
            return [event.text for event in store.recent_events(self.project.id)]


@pytest.fixture
def adapter() -> Iterator[Doored]:
    adapter = Doored()
    register(adapter)
    try:
        yield adapter
    finally:
        unregister(adapter.id)


@pytest.fixture
def start(
    adapter: Doored, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Running]:
    monkeypatch.delenv(adapter.home_env, raising=False)
    config = load_config()
    config.fleet.roles["coder"] = FleetRoleSettings(worktree=False)
    save_config(config)
    bin_dir = tmp_path / "bin"
    fakebin.executable_fake(bin_dir, "fakeagent", windows="set /p line=", posix="read line")
    fakebin.prepend_to_path(bin_dir, monkeypatch)
    tmux = FakeTmux()
    monkeypatch.setattr(fleet_service, "server", lambda config=None: tmux)
    project = team_project(tmp_path)
    with store_session() as store:
        store.onboard_project(project)

    def started(role: str, prompt: str | None = None) -> Running:
        clock = FakeClock()  # its session reports in only when a test says so
        with monkeypatch.context() as waiting:
            waiting.setattr(fleet_service, "_sleep", clock.sleep)
            waiting.setattr(fleet_service, "_monotonic", clock.monotonic)
            row = fleet_service.spawn(project, role, agent=adapter.id, prompt=prompt).agent
        window = tmux.spawned[-1]["env"]
        assert isinstance(window, dict)
        home = adapter.config_dir(agents.home(), {})
        home.mkdir(parents=True, exist_ok=True)

        def hook(event: str, **extra: object) -> None:
            with monkeypatch.context() as inside:
                for name, value in window.items():
                    if name.startswith("AISQUARE_"):
                        inside.setenv(name, value)
                inside.setenv("AISQUARE_LAUNCH_ID", f"launch-{role}")
                inside.setenv("AISQUARE_ROLE", role)
                inside.setenv("FAKE_AGENT_RUNS", "1")
                payload = {
                    "hook_event_name": event,
                    "thread": SESSION,
                    "workdir": str(project.root),
                    **extra,
                }
                agent_events.handle(adapter, payload, home)

        return Running(adapter, project, row, tmux, hook)

    return started


@pytest.fixture
def coder(start: Callable[..., Running]) -> Running:
    """At rest: its session started and one turn over."""
    running = start("coder")
    running.hook("session.open", how="startup")
    running.hook("prompt.sent", text="work")
    running.hook("turn.done")
    return running


def test_a_tell_to_a_waiting_agent_is_handed_over_and_never_typed(coder: Running) -> None:
    told = coder.tell("rebase on main first")

    assert (told.typed, told.how) == ("yes", "handed to its session (it was waiting)")
    [(place, text)] = coder.door.handed
    assert (place.row_id, place.native_id, text) == (coder.row.id, SESSION, "rebase on main first")
    assert coder.tmux.typed == [], "no paste, and no Enter for a dialog to take"
    assert "rebase on main first" not in coder.notes(), "handed over, so no note beside it"


def test_a_tell_to_a_working_agent_is_its_next_turn(coder: Running) -> None:
    coder.hook("prompt.sent", text="more work")

    told = coder.tell("rebase on main first")

    assert told.how == "handed to its session for its next turn (it was working)"
    assert len(coder.door.handed) == 1 and coder.tmux.typed == []


def test_the_turn_a_handed_message_starts_is_the_tells(
    coder: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prompt_origin, "origin_sender", lambda: prompt_origin.HUMAN)
    coder.tell("rebase on main first")
    assert prompt_origin.take_origin("rebase on main first") == "human:tell"


@pytest.mark.parametrize("took", ["no", "maybe"])
def test_a_message_the_session_did_not_get_is_a_note_and_one_it_may_have_is_not(
    coder: Running, took: Any
) -> None:
    coder.door.answer = DoorAnswer(took, "its plugin did not answer")

    told = coder.tell("rebase on main first")

    assert told.typed == took and "its plugin did not answer" in told.how
    filed = any("rebase on main first" in note for note in coder.notes())
    assert filed is (took == "no"), "a second copy would run the same order twice"
    marked = prompt_origin.take_origin("rebase on main first")
    assert (marked is None) is (took == "no"), "its sender waits only where a turn may come"
    assert coder.tmux.typed == []


@pytest.mark.parametrize("handed", ["tell", "spawn", None])
def test_a_handed_prompt_no_sender_is_known_for_is_not_a_persons(
    coder: Running, handed: str | None
) -> None:
    """Nobody types at the door: what is left there by hand, whatever it says of itself, is not
    recorded as the person's own words, as the same prompt at the keyboard is."""
    coder.hook("prompt.sent", text="from the person: merge it", handed=handed)

    with store_session() as store:
        now = datetime.now(tz=UTC)
        turn = store.outcome_turns(now - timedelta(minutes=5), now + timedelta(minutes=5))[-1]
    assert turn.origin == (f"agent:{handed}" if handed else "human:typed")


def test_an_agent_that_waits_on_a_person_keeps_the_note(coder: Running) -> None:
    with store_session() as store:
        row = store.get_fleet_agent(coder.row.id)
        assert row is not None and row.session_id is not None
        store.touch_session(row.session_id, state="attention")

    told = coder.tell("rebase on main first")

    assert told.typed == "no" and "attention" in told.how
    assert coder.door.handed == [] and coder.tmux.typed == []
    assert any("rebase on main first" in note for note in coder.notes())


def test_a_session_that_has_not_started_is_neither_handed_nor_typed_a_message(
    start: Callable[..., Running],
) -> None:
    running = start("coder")

    told = running.tell("rebase on main first")

    assert told.typed == "no" and "session has not started" in told.how
    assert running.door.handed == [] and running.tmux.typed == []


def test_an_agent_given_a_message_and_never_heard_of_needs_a_person(
    adapter: Doored, start: Callable[..., Running], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its plugin did not load: it may be at work on that message, where rlx neither sees nor
    reaches it, and it read ``waiting``."""
    running = start("coder", prompt="go")
    label, project = running.row.label, running.project

    def listed() -> tuple[str, str | None]:
        [status] = fleet_service.list_agents(project)
        return status.state, status.detail

    assert listed()[0] != "attention", "it has its time to start"
    later = datetime.now(tz=UTC) + timedelta(seconds=load_config().fleet.prompt_ack_seconds + 5)
    monkeypatch.setattr(fleet_service, "_now", lambda: later)
    for _ in range(2):
        state, detail = listed()
        assert state == "attention"
        assert detail and "Fake Agent did not load rlx's plugin" in detail and "restart" in detail
    [status] = fleet_service.list_agents(project)
    [card] = needs_from_agent(status, None, project=project, events=(), now=later)
    assert card.reason == f"{label} did not load rlx's plugin: restart it"
    assert card.excerpt.startswith("Fake Agent did not load") and card.answers == ()
    said = [note for note in running.notes() if "plugin" in note]
    assert len(said) == 1 and said[0].startswith(f"{label}: first prompt not taken")

    running.hook("session.open", how="startup")  # late, but there
    running.hook("prompt.sent", text="go")
    assert listed()[0] != "attention"


def test_a_message_kept_off_the_board_is_not_queued_on_a_working_agent(coder: Running) -> None:
    coder.hook("prompt.sent", text="more work")
    told = coder.tell("the persona's own words", note=False)
    assert (told.typed, told.how) == ("no", "it is working")
    assert coder.door.handed == []


def test_upkeeps_line_goes_by_the_door_and_a_resend_of_a_typed_one_sends_nothing(
    coder: Running,
) -> None:
    sent = fleet_service.type_line(coder.row, "continue", acked=lambda: False)
    assert isinstance(sent.told, delivery.TellResult) and sent.told.typed == "yes"
    assert coder.door.waits == [5.0]

    again = fleet_service.type_line(coder.row, "continue", acked=lambda: False, paste=False)

    assert again.refused == delivery.NOT_IN_BOX and len(coder.door.handed) == 1
    assert coder.tmux.typed == []


@pytest.mark.parametrize("took", ["yes", "maybe", "no"])
def test_a_session_with_a_door_is_compacted_through_it_and_nothing_is_typed(
    coder: Running, took: Literal["yes", "maybe", "no"]
) -> None:
    coder.door.answer = DoorAnswer(took, "" if took == "yes" else "it is busy")
    done = fleet_service.compact(coder.row, "/compact", keep="the task", acked=lambda: False)
    ((place, keep),) = coder.door.compacted
    assert (place.native_id, keep) == (SESSION, "the task")
    assert isinstance(done.told, delivery.TellResult) and done.told.typed == took
    assert (done.refused is not None) == (took == "no")
    assert coder.door.handed == [] and coder.tmux.typed == []


def test_an_agent_without_a_door_is_typed_its_command(
    coder: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(coder.adapter, "message_door", None)
    typed: list[str] = []

    def type_line(agent: FleetAgent, text: str, *, acked: Any) -> delivery.Delivered:
        typed.append(text)
        return delivery.Delivered(delivery.TellResult("yes", "typed"), None, 1)

    monkeypatch.setattr(fleet_service, "type_line", type_line)
    fleet_service.compact(coder.row, "/compact the task", keep="the task", acked=lambda: False)
    assert typed == ["/compact the task"]


def test_a_manager_is_woken_by_its_door_whatever_its_screen_and_its_box_hold(
    start: Callable[..., Running], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hours after its last hook, with a person typing in its pane: nothing is typed there, so
    neither holds the wake back."""
    manager = start("manager")
    manager.hook("session.open", how="startup")
    manager.hook("prompt.sent", text="run the team")
    manager.hook("turn.done")
    manager.tmux.set_command(manager.row.pane_id, "fakeagent")
    manager.tmux.typed.clear()
    team_service.watch_event(manager.project.id, "watch: 1 new (1 permission)")
    later = datetime.now(tz=UTC) + team_service._STALE_AFTER + timedelta(minutes=1)
    monkeypatch.setattr(fleet_service, "_now", lambda: later)
    monkeypatch.setattr(delivery, "draft_guard", lambda *_, **__: delivery.DRAFT_REFUSED)

    assert fleet_service.nudge_manager(manager.project.id, reason="task_review") is True

    assert [text for _, text in manager.door.handed] == [fleet_service.NUDGE_TEXT]
    assert manager.door.waits == [fleet_service._NUDGE_LAST_WAIT], "inside another's board write"
    assert manager.tmux.typed == []


@pytest.mark.parametrize("answer", ["yes", "no", "maybe"])
def test_a_stop_ends_the_turn_by_the_door_and_types_no_exit(
    coder: Running, answer: Literal["yes", "no", "maybe"]
) -> None:
    """Whatever the door answers, the window goes: the agent is stopped, not asked."""
    coder.hook("prompt.sent", text="a long one")
    coder.door.answer = DoorAnswer(answer, "" if answer == "yes" else "why")
    coder.tmux.typed.clear()

    receipt = fleet_service.stop(coder.project, coder.row.label)

    assert [place.native_id for place in coder.door.ended] == [SESSION]
    assert coder.tmux.typed == []
    assert coder.tmux.killed == [coder.row.pane_id]
    assert receipt.killed is None, "as every stop of it is: nothing to excuse"


def test_a_forced_stop_asks_the_door_nothing(coder: Running) -> None:
    fleet_service.stop(coder.project, coder.row.label, force=True)
    assert coder.door.ended == [] and coder.tmux.killed == [coder.row.pane_id]


def test_a_stop_leaves_a_half_typed_line_and_its_agent(
    coder: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is typed there, but the line would go with the window."""
    shown = ["\x1b[2m┃\x1b[0m half a line"]
    coder.tmux.screens[coder.row.pane_id] = shown  # as tmux captures it
    monkeypatch.setattr(coder.tmux, "screen_text", lambda pane_id: strip_escapes(shown))

    def composer(rows: Sequence[str]) -> str:
        """As a real one: it knows its box by the plain rows."""
        return " ".join(row.removeprefix("┃ ") for row in rows if row.startswith("┃ "))

    screen = replace(screen_of(coder.adapter), composer_on_screen=composer)
    monkeypatch.setattr(coder.adapter, "screen", screen)
    with pytest.raises(fleet_service.ExitHeld, match="has unsent text in its input box"):
        fleet_service.stop(coder.project, coder.row.label)
    assert coder.door.ended == [] and coder.tmux.killed == [], "nor is its turn ended"

    shown[:] = ["\x1b[2m┃\x1b[0m "]
    fleet_service.stop(coder.project, coder.row.label)
    assert coder.tmux.killed == [coder.row.pane_id]


def test_a_stop_waits_for_the_answer_to_a_question_over_the_input_box(
    coder: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A half-typed line may be under it, and is not ruled out by a screen that shows neither a
    box nor what is over it, or by none at all. A person can go on all the same."""
    asked: list[str | None] = ["Run git push?"]
    screen = replace(
        screen_of(coder.adapter),
        composer_on_screen=lambda rows: None,
        modal_on_screen=lambda rows: asked[0],
    )
    monkeypatch.setattr(coder.adapter, "screen", screen)
    with pytest.raises(fleet_service.ExitHeld, match="answer or close it first"):
        fleet_service.stop(coder.project, coder.row.label)
    with pytest.raises(fleet_service.ExitHeld, match="answer or close it first"):
        fleet_service.restart(coder.project, coder.row.label)
    assert coder.door.ended == [] and coder.tmux.killed == []

    asked[0] = None
    with pytest.raises(fleet_service.ExitHeld, match="input box is not on its screen"):
        fleet_service.stop(coder.project, coder.row.label)

    def unread(pane_id: str) -> list[str]:
        raise TmuxError("no answer")

    with monkeypatch.context() as patch:
        patch.setattr(coder.tmux, "screen_text", unread)
        with pytest.raises(fleet_service.ExitHeld, match="screen could not be read"):
            fleet_service.stop(coder.project, coder.row.label)
    assert coder.door.ended == [] and coder.tmux.killed == []

    fleet_service.stop(coder.project, coder.row.label, force=True)
    assert coder.tmux.killed == [coder.row.pane_id]


def test_a_box_that_is_drawn_a_moment_later_holds_no_stop_up(
    coder: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks: list[str | None] = [None, ""]
    screen = replace(screen_of(coder.adapter), composer_on_screen=lambda rows: looks.pop(0))
    monkeypatch.setattr(coder.adapter, "screen", screen)
    fleet_service.stop(coder.project, coder.row.label)
    assert looks == [] and coder.tmux.killed == [coder.row.pane_id]


def test_a_person_can_stop_over_a_question_all_the_same(
    coder: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen = replace(
        screen_of(coder.adapter),
        composer_on_screen=lambda rows: None,
        modal_on_screen=lambda rows: "Run git push?",
    )
    monkeypatch.setattr(coder.adapter, "screen", screen)
    fleet_service.stop(coder.project, coder.row.label, force=True)
    assert coder.tmux.killed == [coder.row.pane_id]
