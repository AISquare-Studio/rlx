"""An opencode agent of the fleet: switched or restarted onto another account it goes on there as a
copy of its session (``core.agent_adapters.opencode_sessions``), and what it had claimed goes with
it; and what a summary makes of its state.

opencode's own adapter on the fleet's fake tmux; the copy itself is made up here
(``tests/test_opencode_sessions.py`` has it), and live in
``tests/test_opencode_native_sessions.py``."""

from __future__ import annotations

import json
import shlex
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import typer

from aisquare.cli import launch
from aisquare.core import claude_accounts as accounts_core
from aisquare.core import experimental
from aisquare.core.agent_adapters import (
    get_adapter,
    opencode_door,
    opencode_launch,
    opencode_sessions,
)
from aisquare.core.agent_adapters.opencode_launch import FORK_FLAG
from aisquare.core.agent_adapters.types import DoorAnswer, DoorPlace
from aisquare.core.config import FleetRoleSettings, load_config, save_config
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.core.tmux import WindowInfo
from aisquare.models import ClaudeAccount, FleetAgent, ProjectInfo, TeamTask
from aisquare.services import agent_events, delivery, needs, remote_needs
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.remote_needs import needs_from_agent
from tests import fakebin
from tests.test_fleet_service import FakeClock, FakeTmux
from tests.test_opencode_screen import rows as recorded
from tests.test_opencode_transcript import _open, _write

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")

FIRST, SECOND = (f"ses_{n}b3c1f62-7a51-4c62-9f0a-3b0f3c1d2e4f" for n in (0, 1))


@dataclass
class Team:
    project: ProjectInfo
    tmux: FakeTmux
    homes: tuple[ClaudeAccount, ClaudeAccount]
    hook: Callable[..., str]

    def line(self) -> list[str]:
        command = self.tmux.spawned[-1]["command"]
        return shlex.split(command) if isinstance(command, str) else [str(w) for w in command]  # type: ignore[attr-defined]

    def now(self, row: FleetAgent) -> FleetAgent:
        with store_session() as store:
            found = store.get_fleet_agent(row.id)
        assert found is not None
        return found


@pytest.fixture
def team(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Team:
    monkeypatch.setenv(experimental.OPENCODE.env, "1")
    config = load_config()
    config.fleet.roles["coder"] = FleetRoleSettings(worktree=False)
    save_config(config)
    fakebin.executable_fake(
        tmp_path / "bin",
        "opencode",
        windows="echo opencode v2.7.0\nset /p line=",
        posix="echo opencode v2.7.0",
    )
    fakebin.prepend_to_path(tmp_path / "bin", monkeypatch)
    tmux, clock = FakeTmux(), FakeClock()

    def copied(
        session: str, whose: Path, home: Path, *, cwd: Path, binary: str, env: Mapping[str, str]
    ) -> str:
        assert session == FIRST and tmux.killed == [], "made while the agent is there still"
        _write(opencode_sessions.journal(home, SECOND), _open(cwd))
        return SECOND

    monkeypatch.setattr(opencode_launch, "copied", copied)
    monkeypatch.setattr(fleet_service, "server", lambda config=None: tmux)
    monkeypatch.setattr(fleet_service, "_sleep", clock.sleep)
    monkeypatch.setattr(fleet_service, "_monotonic", clock.monotonic)
    project = team_project(tmp_path)
    with store_session() as store:
        store.onboard_project(project)
    homes = accounts_core.create_account("opencode"), accounts_core.create_account("opencode")

    def hook(
        event: str, session: str, home: ClaudeAccount, role: str = "coder", **extra: object
    ) -> str:
        """A hook of the newest window's."""
        window = tmux.spawned[-1]["env"]
        assert isinstance(window, dict)
        with monkeypatch.context() as inside:
            for name, value in window.items():
                if name.startswith("AISQUARE_"):
                    inside.setenv(name, value)
            inside.setenv("AISQUARE_LAUNCH_ID", f"launch-{session}")
            inside.setenv("AISQUARE_ROLE", role)
            told = {"hook_event_name": event, "session_id": session, "cwd": str(project.root)}
            return agent_events.handle(get_adapter("opencode"), {**told, **extra}, home.config_dir)

    return Team(project, tmux, homes, hook)


def test_it_starts_on_a_plan_of_kimis_too(team: Team) -> None:
    """Its provider's name alone reads as Kimi's, whose models other accounts do not run."""
    name, home = "kimi-code-plan-global/k3.1-pro", team.homes[0]
    row = fleet_service.spawn(
        team.project, "coder", agent="opencode", account=str(home.slot), model=name
    ).agent
    assert (row.agent, row.account_slot) == ("opencode", home.slot)
    assert name in team.line()


def _task(team: Team) -> TeamTask:
    return team_service.add_task("merge the queue", cwd=team.project.root)[0]


def _at_rest(team: Team) -> FleetAgent:
    """A coder on the first account: one turn over, and a task claimed."""
    home = team.homes[0]
    row = fleet_service.spawn(team.project, "coder", agent="opencode", account=str(home.slot)).agent
    _write(opencode_sessions.journal(home.config_dir, FIRST), _open(team.project.root))
    team.hook("session_start", FIRST, home, source="startup", turn_id=0)
    team.hook("prompt", FIRST, home, turn_id=1, prompt="work")
    team.hook("stop", FIRST, home, turn_id=1)
    team.tmux.screens[row.pane_id] = recorded("both turns done")
    opencode_door.folder(FIRST).mkdir(parents=True)  # its launch's, with no plugin to answer
    return team.now(row)


@pytest.mark.parametrize("how", ["switch", "restart"])
def test_on_another_account_it_goes_on_as_a_copy_that_holds_its_claims(
    team: Team, how: str
) -> None:
    _, two = team.homes
    row = _at_rest(team)
    assert row.session_id is not None
    task = _task(team)
    team_service.claim_task(task.id, session_ref=row.session_id)

    moved: fleet_service.SwitchReceipt | fleet_service.RestartReceipt
    if how == "switch":
        moved = fleet_service.switch(team.project, row.label, to=str(two.slot))
    else:
        moved = fleet_service.restart(team.project, row.label, account=str(two.slot))

    assert moved.resumed and moved.started.account_slot == two.slot, moved.notes
    line = team.line()
    assert line[line.index("--session") + 1] == SECOND and FORK_FLAG not in line
    team.hook("session_start", SECOND, two, source="startup", turn_id=0)
    now = team.now(moved.started)
    assert now.session_id == agent_events.session_key(
        get_adapter("opencode"), two.config_dir, SECOND
    )
    with store_session() as store:
        held = store.get_task(task.id)
    assert held is not None and (held.status, held.claimed_by) == ("doing", now.session_id)


@pytest.mark.parametrize("works", [False, True])
@pytest.mark.parametrize("how", ["switch", "restart"])
def test_an_agent_whose_session_cannot_be_copied_stays_where_it_is(
    team: Team, how: str, works: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person hears why, and one that was at work goes on with it."""
    home, two = team.homes
    row = _at_rest(team)
    if works:
        team.hook("prompt", FIRST, home, turn_id=2, prompt="more")

    def fails(*_: object, **__: object) -> str:
        raise opencode_sessions.NotCopied("the disk is full")

    monkeypatch.setattr(opencode_launch, "copied", fails)
    door = get_adapter("opencode").message_door
    handed: list[str] = []

    def hand(place: object, message: dict[str, str], wait: float) -> DoorAnswer:
        handed.append(message.get("do") or message["text"])
        return DoorAnswer("yes")

    monkeypatch.setattr(door, "_hand", hand)
    with pytest.raises(fleet_service.FleetError, match="the disk is full — it stays") as said:
        if how == "switch":
            fleet_service.switch(team.project, row.label, to=str(two.slot))
        else:
            fleet_service.restart(team.project, row.label, account=str(two.slot))

    assert team.tmux.killed == [] and team.now(row).ended_at is None
    assert len(team.tmux.spawned) == 1, "nothing was started for it"
    assert handed == ["interrupt", *([fleet_service.STAYED] if works else [])]
    assert ("goes on with its work" in str(said.value)) is works
    assert _state(team, row) == ("working" if works else "waiting")


@pytest.mark.parametrize("copies", [True, False])
@pytest.mark.parametrize("how", ["switch", "restart"])
def test_an_agent_at_its_limit_is_copied_before_its_own_wait_is_ended(
    team: Team, how: str, copies: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode tries again by itself: an agent that stays goes on with that, with nobody there."""
    home, two = team.homes
    row = _at_rest(team)
    team.hook("prompt", FIRST, home, turn_id=2, prompt="more")
    facts = {"error": "provider.rate-limit", "message": "Too many requests"}
    team.hook("turn_failed", FIRST, home, turn_id=2, **facts)
    assert _state(team, row) == "limited"
    done: list[str] = []
    real = opencode_launch.copied

    def copied(*args: Any, **kwargs: Any) -> str:
        done.append("copy")
        if not copies:
            raise opencode_sessions.NotCopied("the disk is full")
        return real(*args, **kwargs)

    def hand(place: object, message: dict[str, str], wait: float) -> DoorAnswer:
        done.append(message.get("do") or message["text"])
        return DoorAnswer("yes")

    monkeypatch.setattr(opencode_launch, "copied", copied)
    monkeypatch.setattr(get_adapter("opencode").message_door, "_hand", hand)

    def move() -> object:
        if how == "switch":
            return fleet_service.switch(team.project, row.label, to=str(two.slot))
        return fleet_service.restart(team.project, row.label, account=str(two.slot))

    if copies:
        move()
        assert done[:2] == ["copy", "interrupt"] and done.count("copy") == 1
    else:
        with pytest.raises(fleet_service.FleetError, match="the disk is full — nothing was"):
            move()
        assert done == ["copy"] and _state(team, row) == "limited"
        assert team.now(row).ended_at is None


def _first_message(team: Team) -> str:
    line = team.line()
    return Path(line[line.index(delivery.FIRST_PROMPT_FLAG) + 1]).read_text(encoding="utf-8")


@pytest.mark.parametrize("fresh", [False, True])
def test_what_an_agent_was_not_given_yet_is_told_to_the_one_in_its_place(
    team: Team, fresh: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _at_rest(team)
    told = ("rebase on main first", "and tell me\nwhen it is done")
    monkeypatch.setattr(opencode_sessions, "waiting", lambda home, session: told)
    fleet_service.switch(team.project, row.label, to=str(team.homes[1].slot), fresh=fresh)
    first = _first_message(team)
    assert first.endswith("not given it yet:\n\n" + "\n\n".join(told)), first
    assert not first.startswith("This was sent"), "after what it goes on with"


def test_that_what_waited_cannot_be_read_is_said_to_the_one_who_goes_on(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _at_rest(team)

    def unreadable(home: Path, session: str) -> tuple[str, ...]:
        raise ValueError("the file is no database")

    monkeypatch.setattr(opencode_sessions, "waiting", unreadable)
    fleet_service.switch(team.project, row.label, to=str(team.homes[1].slot))
    said = "[rlx could not read what you were sent: the file is no database]"
    assert _first_message(team).endswith(said)


def test_on_its_own_account_what_waits_in_its_session_is_not_said_twice(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _at_rest(team)
    monkeypatch.setattr(opencode_sessions, "waiting", lambda home, session: ("rebase first",))
    fleet_service.restart(team.project, row.label)
    assert "rebase first" not in _first_message(team)


def test_on_its_own_account_with_nothing_to_resume_what_waited_is_said(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _at_rest(team)
    monkeypatch.setattr(opencode_sessions, "waiting", lambda home, session: ("rebase first",))
    monkeypatch.setattr(fleet_service, "_resumable", lambda *a: (None, "no transcript on disk"))
    assert not fleet_service.restart(team.project, row.label).resumed
    assert _first_message(team).endswith("not given it yet:\n\nrebase first")


def test_on_its_own_account_what_its_session_never_got_is_said(team: Team) -> None:
    """Taken by the plugin, and not opencode's yet: the next launch clears the folder it lies in."""
    row = _at_rest(team)
    at, key = opencode_door.open_door(FIRST)
    old = json.dumps({"key": key, "text": "rebase first"})
    (at / f"{time.time_ns() - 60 * 10**9}-a.taken").write_text(old, encoding="utf-8")
    fleet_service.restart(team.project, row.label)
    assert _first_message(team).endswith("not given it yet:\n\nrebase first")


@pytest.mark.parametrize(
    "gap", ["before the copy", "while it is made", "after it", "at a limit", "at a limit, after"]
)
@pytest.mark.parametrize("how", ["switch", "restart", "fresh"])
def test_a_tell_while_an_agent_is_moved_is_a_note_that_the_one_in_its_place_reads(
    team: Team, how: str, gap: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What its old session takes from there on nobody would ever see."""
    home, two = team.homes
    row = _at_rest(team)
    team.hook("prompt", FIRST, home, turn_id=2, prompt="more")
    if gap.startswith("at a limit"):
        facts = {"error": "provider.rate-limit", "message": "Too many requests"}
        team.hook("turn_failed", FIRST, home, turn_id=2, **facts)
    if how == "fresh" and gap in ("while it is made", "at a limit"):
        pytest.skip("nothing is copied for a fresh one")
    handed: list[str] = []
    told: list[fleet_service.TellResult] = []

    def hand(place: object, message: dict[str, str], wait: float) -> DoorAnswer:
        handed.append(message.get("do") or message["text"])
        return DoorAnswer("yes")

    def then(real: Callable[..., Any]) -> Callable[..., Any]:
        def run(*args: Any, **kwargs: Any) -> Any:
            if not told:
                told.append(fleet_service.tell(team.project, row.label, "rebase first"))
            return real(*args, **kwargs)

        return run

    if gap == "before the copy":
        monkeypatch.setattr(opencode_sessions, "waiting", then(opencode_sessions.waiting))
    elif gap in ("while it is made", "at a limit"):
        monkeypatch.setattr(opencode_launch, "copied", then(opencode_launch.copied))
    else:
        monkeypatch.setattr(team.tmux, "kill_window", then(team.tmux.kill_window))
    monkeypatch.setattr(get_adapter("opencode").message_door, "_hand", hand)
    to = home if how == "fresh" else two
    if how == "switch":
        fleet_service.switch(team.project, row.label, to=str(two.slot))
    else:
        fresh = how == "fresh"
        account = None if fresh else str(two.slot)
        fleet_service.restart(team.project, row.label, account=account, fresh=fresh)

    assert handed in ([], ["interrupt"]), "nothing went into the session that ends"
    assert told[0].typed == "no" and "filed as board note" in told[0].how, told
    team.hook("session_start", SECOND, to, source="resume", turn_id=0)
    first = team.hook("prompt", SECOND, to, turn_id=1, prompt="go on")
    assert "rebase first" in first
    assert "rebase first" not in team.hook("prompt", SECOND, to, turn_id=2, prompt="and?")


def test_the_one_in_its_place_reads_what_an_agent_had_not_read_and_nothing_else(
    team: Team,
) -> None:
    home, two = team.homes
    row = _at_rest(team)
    fleet_service.tell(team.project, row.label, "read long ago", note=True)
    assert "read long ago" in team.hook("prompt", FIRST, home, turn_id=2, prompt="more")
    facts = {"error": "provider.rate-limit", "message": "Too many requests"}
    team.hook("turn_failed", FIRST, home, turn_id=2, **facts)
    told = fleet_service.tell(team.project, row.label, "rebase first")
    assert "it is limited" in told.how, "a note, while nobody reads it"
    fleet_service.switch(team.project, row.label, to=str(two.slot))
    team.hook("session_start", SECOND, two, source="resume", turn_id=0)
    first = team.hook("prompt", SECOND, two, turn_id=1, prompt="go on")
    assert "rebase first" in first and "read long ago" not in first


def test_a_move_that_is_refused_leaves_the_door_open(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, two = team.homes
    row = _at_rest(team)
    facts = {"error": "provider.rate-limit", "message": "Too many requests"}
    team.hook("turn_failed", FIRST, home, turn_id=2, **facts)
    place = DoorPlace(row.id, FIRST, str(home.config_dir))

    def held(*_: object, **__: object) -> None:
        raise fleet_service.FleetError("another hand-over has it")

    monkeypatch.setattr(fleet_service, "_mark_handing_over", held)
    with pytest.raises(fleet_service.FleetError, match="another hand-over") as said:
        fleet_service.switch(team.project, row.label, to=str(two.slot))
    monkeypatch.setattr(opencode_door, "SHUT_SECONDS", 0)
    with opencode_door.DOOR.shut(place):
        assert said.value is not None, "it could be shut again"


def test_a_move_whose_new_agent_ends_at_once_is_no_move(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its row says why, what waited for the agent is on the board and its sender hears so, and
    the next restart goes on with the copy, which reads all it was told since."""
    home, two = team.homes
    sender = fleet_service.spawn(
        team.project, "reviewer", agent="opencode", account=str(home.slot), worktree=False
    ).agent
    other = f"ses_2{FIRST[5:]}"
    team.hook("session_start", other, home, source="startup", turn_id=0)
    row = _at_rest(team)
    team.hook("prompt", FIRST, home, turn_id=2, prompt="more")
    team.tmux.screens[row.pane_id] = recorded("a turn in the middle of its answer")
    monkeypatch.setattr(get_adapter("opencode").message_door, "_hand", lambda *_: DoorAnswer("yes"))
    text = "rebase on main first"
    told = fleet_service.tell(team.project, row.label, text, sender=team.now(sender).session_id)
    assert told == fleet_service.TellResult(
        "yes", "handed to its session for its next turn (it was working)"
    )
    monkeypatch.setattr(opencode_sessions, "waiting", lambda home, session: (text,))
    opens = team.tmux.spawn_window

    def dies(*args: Any, **kwargs: Any) -> WindowInfo:
        window = opens(*args, **kwargs)
        team.tmux.die(window.pane_id, 1)
        agent_id = str(kwargs["env"]["AISQUARE_FLEET_AGENT"])
        delivery.note_failed_start(agent_id, "opencode's settings cannot be read")
        return window

    monkeypatch.setattr(team.tmux, "spawn_window", dies)
    with pytest.raises(fleet_service.DiedAtStart, match="as it started: opencode's settings"):
        fleet_service.switch(team.project, row.label, to=str(two.slot))

    (now,) = [
        status
        for status in fleet_service.list_agents(team.project)
        if status.agent.label == row.label
    ]
    assert (now.state, now.detail) == ("exited", "exit 1: opencode's settings cannot be read")
    assert fleet_service.exit_code_of(now) == 1
    with store_session() as store:
        said = [(one.to_role, one.text) for one in store.recent_events(team.project.id)]
    assert (row.label, text) in said
    assert any(to == sender.label and "before it was given" in what for to, what in said), said
    assert not any("moved from" in what for _, what in said)

    team_service.add_note("and squash it", to_role=row.label, project_id=team.project.id)
    with pytest.raises(fleet_service.DiedAtStart):
        fleet_service.restart(team.project, row.label)
    monkeypatch.setattr(team.tmux, "spawn_window", opens)
    again = fleet_service.restart(team.project, row.label)
    line = team.line()
    assert again.resumed and line[line.index("--session") + 1] == SECOND, again.notes
    team.hook("session_start", SECOND, two, source="resume", turn_id=0)
    first = team.hook("prompt", SECOND, two, turn_id=1, prompt="go on")
    assert text in first and "and squash it" in first
    assert "and squash it" not in team.hook("prompt", SECOND, two, turn_id=2, prompt="and?")


def test_a_spawn_of_an_agent_that_ends_at_once_says_what_its_window_said(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    opens = team.tmux.spawn_window

    def dies(*args: Any, **kwargs: Any) -> WindowInfo:
        window = opens(*args, **kwargs)
        team.tmux.die(window.pane_id, 7)
        shown = ["Error: no such model", "", "Pane is dead (status 7)"]
        team.tmux.screens[window.pane_id] = shown
        return window

    monkeypatch.setattr(team.tmux, "spawn_window", dies)
    with pytest.raises(fleet_service.DiedAtStart, match=r"coder-1 ended.*: Error: no such model"):
        fleet_service.spawn(
            team.project, "coder", agent="opencode", account=str(team.homes[0].slot)
        )


def test_a_launch_that_refuses_leaves_its_reason_on_its_row(
    team: Team, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """In a terminal of the person's own there is no row, and they read it there."""
    row = _at_rest(team)
    with pytest.raises(typer.Exit):
        launch.fail("no such\nfolder", error="nowhere")
    assert delivery.failed_start(row.id) is None
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", row.id)
    with pytest.raises(typer.Exit):
        launch.fail("no such\nfolder", error="nowhere")
    assert delivery.failed_start(row.id) == "no such folder"
    assert capsys.readouterr().err.count("no such\nfolder") == 2


@pytest.mark.parametrize(
    ("facts", "detail", "lane", "card"),
    [
        (
            {"asks": "settings", "resources": ["/work/opencode.json"]},
            "/work/opencode.json",
            "follows new settings: open it",
            "follows settings nobody said yes to",
        ),
        (
            {"asks": "plugin"},
            "took rlx's plugin out",
            "runs without rlx's checks: restart it",
            "runs without rlx's checks: restart it",
        ),
    ],
)
def test_what_needs_a_person_with_nothing_on_the_screen_is_said_as_that(
    team: Team, facts: dict[str, Any], detail: str, lane: str, card: str
) -> None:
    """On its row, under Needs you, and on the phone."""
    row, home = _at_rest(team), team.homes[0]
    team.hook("attention", FIRST, home, turn_id=2, **facts)
    (status,) = fleet_service.list_agents(team.project)
    assert status.state == "attention"
    assert status.detail and detail in status.detail
    assert needs.waiting_said(status) == f"{row.label} {lane}"
    with store_session() as store:
        events = store.recent_events(team.project.id)
    now = datetime.now(tz=UTC)
    (need,) = needs_from_agent(status, None, project=team.project, events=events, now=now)
    assert need.reason == f"{row.label} {card}"
    assert set(remote_needs.NO_DIALOG) == set(team_service.NO_DIALOG)


def test_on_its_own_account_it_goes_on_in_the_same_session(team: Team) -> None:
    row = _at_rest(team)
    again = fleet_service.restart(team.project, row.label)
    assert again.resumed
    line = team.line()
    assert line[line.index("--session") + 1] == FIRST and FORK_FLAG not in line


def test_a_message_told_before_a_restart_has_started_waits_on_the_board(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new launch clears what lies at its session's door, and that is the old one's."""
    handed: list[str] = []

    def take(door: object, place: DoorPlace, text: str, *, wait: float) -> DoorAnswer:
        handed.append(text)
        return DoorAnswer("yes")

    monkeypatch.setattr(opencode_door.OpencodeDoor, "send", take)
    row = _at_rest(team)
    fleet_service.restart(team.project, row.label)

    early = fleet_service.tell(team.project, row.label, "the first of two")
    assert (early.typed, handed) == ("no", [])
    assert "session has not started" in early.how
    with store_session() as store:
        notes = [event.text for event in store.recent_events(team.project.id)]
    assert any("the first of two" in note for note in notes)

    team.hook("session_start", FIRST, team.homes[0], source="resume", turn_id=0)
    later = fleet_service.tell(team.project, row.label, "the second")
    assert (later.typed, handed) == ("yes", ["the second"])


def test_a_fork_leaves_the_claims_with_the_one_it_is_of(team: Team) -> None:
    row = _at_rest(team)
    task = _task(team)
    team_service.claim_task(task.id, session_ref=row.session_id or "")
    forked = fleet_service.hand_off(team.project, row.label)
    assert forked.started.agent.label != row.label and FORK_FLAG in team.line()
    team.hook("session_start", SECOND, team.homes[0], source="startup", turn_id=0)
    with store_session() as store:
        held = store.get_task(task.id)
    assert held is not None and held.claimed_by == row.session_id


def _state(team: Team, row: FleetAgent) -> str | None:
    with store_session() as store:
        session = store.get_session(team.now(row).session_id or "")
    return session.state if session else None


def test_an_agent_that_was_summed_up_at_rest_waits(team: Team) -> None:
    """No turn ends after it: taken for one in mid-turn, it read ``working`` until somebody
    wrote to it, and no message woke it."""
    row, home = _at_rest(team), team.homes[0]
    team.hook("session_start", FIRST, home, source="compact", turn_id=1, at_rest=True)
    assert _state(team, row) == "waiting"


def test_an_agent_that_is_summed_up_in_mid_turn_works_on(team: Team) -> None:
    row, home = _at_rest(team), team.homes[0]
    team.hook("prompt", FIRST, home, turn_id=2, prompt="more")
    team.hook("session_start", FIRST, home, source="compact", turn_id=2, at_rest=False)
    assert _state(team, row) == "working"
