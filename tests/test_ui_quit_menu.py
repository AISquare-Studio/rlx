"""asq's *Quit…* menu (QR1), through the real app: ``Q`` and the palette open it, ``q`` still
quits at once, and the two choices that stop agents ask in one line before they act.

What a choice does is ``services.quit_choices`` (tests/test_quit_and_restart.py); here its three
functions are recorded where they live, so a test sees the app call the very ones the menu
bar calls, and nothing reaches a fleet. The plan the menu counts is scripted.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, OptionList, Static

from aisquare.cli.ui import quit_menu
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.quit_menu import QuitMenu, QuitProgress
from aisquare.cli.ui.terminal import PANE_GONE, TerminalPane
from aisquare.core import login_session
from aisquare.models import FleetAgent
from aisquare.services import quit_choices, quit_words
from tests import toast_log
from tests.test_quit_and_restart import another_rlx_s_turn
from tests.test_ui_shell import seed, settle, shown, status
from tests.ui_workers import settle_until

T = TypeVar("T")
SIZE = (120, 40)


def _agents() -> tuple[FleetAgent, ...]:
    return (
        status("prj_a", "manager", "manager", "working").agent,
        status("prj_a", "reviewer-1", "reviewer", "waiting").agent,
        status("prj_b", "manager", "manager", "waiting").agent,
    )


@dataclass
class Calls:
    """The service's three functions, recorded: what the app asked of each."""

    plan: quit_choices.Plan = field(default_factory=lambda: quit_choices.Plan(running=_agents()))
    stops: int = 0
    restarts: int = 0
    brought: int = 0


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Calls:
    seed(tmp_path, ("prj_a", "alpha", "amber-otter"), ("prj_b", "beta", "blue-heron"))
    seen = Calls()

    def stop(**kwargs: Any) -> quit_choices.Stopped:
        seen.stops += 1
        kwargs["on_step"](quit_choices.Progress(1, 3))  # the stop says how far it is
        return quit_choices.Stopped(
            paused=list(_agents()),
            server=quit_choices.ServerEnd("ended"),
            recorded=tuple(quit_choices._kept(a, paused=True) for a in _agents()),
        )

    def restart(**kwargs: Any) -> quit_choices.Restarted:
        seen.restarts += 1
        brought = quit_choices.BroughtBack(resumed=["manager (alpha)"])
        stopped = quit_choices.Stopped(
            paused=list(_agents()[:1]), server=quit_choices.ServerEnd("ended")
        )
        return quit_choices.Restarted(stopped, brought, old_pid=1, new_pid=2)

    monkeypatch.setattr(quit_choices, "plan", lambda: seen.plan)
    monkeypatch.setattr(quit_choices, "stop_agents", stop)
    monkeypatch.setattr(quit_choices, "restart_agents", restart)
    return seen


def drive(fn: Callable[[Pilot[None]], Awaitable[T]], **options: Any) -> tuple[T, FleetApp]:
    async def run() -> tuple[T, FleetApp]:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], **options)
        async with app.run_test(size=SIZE, notifications=True) as pilot:
            await pilot.pause()
            await settle(app)
            return await fn(pilot), app

    return asyncio.run(run())


async def _open(pilot: Pilot[None]) -> QuitMenu:
    app = pilot.app
    await pilot.press("Q")
    await settle_until(
        app, lambda: isinstance(app.screen, QuitMenu) and app.screen.plan is not None
    )
    menu = app.screen
    assert isinstance(menu, QuitMenu)
    return menu


async def _choose(pilot: Pilot[None], menu: QuitMenu, choice: str) -> None:
    options = menu.query_one(OptionList)
    options.highlighted = options.get_option_index(choice)
    await pilot.press("enter")
    await settle(pilot.app)  # type: ignore[arg-type]


async def _choose_held(pilot: Pilot[None], menu: QuitMenu, choice: str) -> None:
    """``choice`` and its yes, for a test that holds the work: no settling, which waits for it."""
    await _choose(pilot, menu, choice)
    await pilot.press("enter")
    await pilot.pause()


def _words(menu: QuitMenu) -> list[str]:
    options = menu.query_one(OptionList)
    return [str(options.get_option_at_index(i).prompt).split("\n")[0] for i in range(3)]


def test_q_still_quits_at_once_with_no_menu(calls: Calls) -> None:
    async def go(pilot: Pilot[None]) -> bool:
        await pilot.press("q")
        await pilot.pause()
        return any(isinstance(screen, QuitMenu) for screen in pilot.app.screen_stack)

    menu_seen, app = drive(go)
    assert not menu_seen and not app.is_running
    assert (calls.stops, calls.restarts) == (0, 0)


def test_shift_q_opens_the_three_choices_counting_what_runs(calls: Calls) -> None:
    async def go(pilot: Pilot[None]) -> tuple[list[str], str, str]:
        menu = await _open(pilot)
        return (
            _words(menu),
            shown(menu.query_one("#quit-state", Static)),
            shown(menu.query_one("#quit-title", Static)),
        )

    (words, state, title), _app = drive(go)
    assert title == "Quit rlx"
    assert words == ["Quit rlx", "Quit rlx and stop agents", "Restart agents"]
    assert state == "3 agents in 2 projects running."
    assert (calls.stops, calls.restarts) == (0, 0)


@pytest.mark.parametrize(
    ("choice", "question", "button"),
    [
        (
            quit_menu.QUIT_AND_STOP,
            "Stop 3 agents in 2 projects and quit rlx?",
            "Stop agents and quit rlx",
        ),
        (quit_menu.RESTART_AGENTS, "Restart 3 agents in 2 projects?", "Restart agents"),
    ],
    ids=["stop", "restart"],
)
def test_each_choice_that_stops_agents_asks_one_line_first_and_escape_goes_back(
    calls: Calls, choice: str, question: str, button: str
) -> None:
    async def go(pilot: Pilot[None]) -> tuple[str, str, bool, bool, bool]:
        menu = await _open(pilot)
        await _choose(pilot, menu, choice)
        asked = shown(menu.query_one("#quit-question", Static))
        label = str(menu.query_one("#quit-yes", Button).label)
        await pilot.press("escape")
        await settle(pilot.app)  # type: ignore[arg-type]
        back = menu.query_one(OptionList).display and not menu.query_one("#quit-ask").display
        await pilot.press("escape")
        await settle(pilot.app)  # type: ignore[arg-type]
        return asked, label, back, isinstance(pilot.app.screen, QuitMenu), pilot.app.is_running

    (asked, label, back, still_open, running), _app = drive(go)
    assert (asked, label) == (question, button)
    assert back and not still_open and running, "escape: back to the three, then closed"
    assert (calls.stops, calls.restarts) == (0, 0), "nothing acted on"


def test_quit_and_stop_runs_the_stop_then_quits_and_says_who_comes_back(calls: Calls) -> None:
    async def go(pilot: Pilot[None]) -> None:
        menu = await _open(pilot)
        await _choose(pilot, menu, quit_menu.QUIT_AND_STOP)
        await pilot.press("enter")  # the yes has the focus
        await settle_until(pilot.app, lambda: not pilot.app.is_running or calls.stops)

    _, app = drive(go)
    assert calls.stops == 1 and calls.restarts == 0
    assert not app.is_running, "rlx quit once the agents had stopped"
    assert app.quit_line is not None
    assert app.quit_line.splitlines() == [
        "rlx quit: stopped 3 agents in 2 projects; rlx's tmux server ended",
        "3 agents come back, resumed, the next time rlx opens",
    ]


def test_restart_agents_runs_the_restart_and_rlx_stays_open(calls: Calls) -> None:
    async def go(pilot: Pilot[None]) -> tuple[list[str], bool]:
        told = toast_log.record(pilot.app)
        menu = await _open(pilot)
        await _choose(pilot, menu, quit_menu.RESTART_AGENTS)
        await pilot.press("enter")
        await settle_until(pilot.app, lambda: told)
        await settle(pilot.app)  # type: ignore[arg-type]
        assert len(pilot.app.screen_stack) == 1, "the progress goes as the restart ends"
        return told, pilot.app.is_running

    (told, running), _app = drive(go)
    assert calls.restarts == 1 and calls.stops == 0
    assert running and len(told) == 1
    assert "brought back 1 agent" in told[0] and "is new (pid 2)" in told[0]


@pytest.mark.parametrize("hidden", [False, True], ids=["shown", "hidden with escape"])
def test_a_restart_shows_how_far_it_is_and_escape_hides_it(
    calls: Calls, monkeypatch: pytest.MonkeyPatch, hidden: bool
) -> None:
    """Each agent takes seconds: a big fleet looked stuck behind a toast that had gone. The
    steps come from the worker's thread."""
    step, go_on = threading.Event(), threading.Event()

    def slow(*, on_step: Callable[[quit_choices.Progress], None]) -> quit_choices.Restarted:
        on_step(quit_choices.Progress(2, 8))
        step.wait(10)
        on_step(quit_choices.Progress(5, 8, back=True))
        go_on.wait(10)
        return quit_choices.Restarted(quit_choices.Stopped(), quit_choices.BroughtBack())

    monkeypatch.setattr(quit_choices, "restart_agents", slow)

    async def go(pilot: Pilot[None]) -> tuple[list[str], list[str], bool]:
        app = pilot.app
        told = toast_log.record(app)
        menu = await _open(pilot)
        await _choose_held(pilot, menu, quit_menu.RESTART_AGENTS)
        progress = app.screen
        assert isinstance(progress, QuitProgress)
        lines = [shown(progress.query_one("#progress-title", Static))]

        async def line(said: str) -> None:
            for _ in range(200):
                await pilot.pause(0.01)
                if shown(progress.query_one("#progress-line", Static)) == said:
                    lines.append(said)
                    return

        await line("2 of 8 agents stopped")
        step.set()
        await line("5 of 8 agents back")
        if hidden:
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, QuitProgress), "hidden, and the work goes on"
            assert quit_menu.busy(app) is not None
        go_on.set()
        await settle_until(app, lambda: told)
        await settle(app)  # type: ignore[arg-type]
        return lines, told, len(app.screen_stack) == 1

    (lines, told, gone), _app = drive(go)
    assert lines == [
        "Restarting 3 agents in 2 projects",
        "2 of 8 agents stopped",
        "5 of 8 agents back",
    ]
    assert len(told) == 1 and gone


def test_quit_rlx_from_the_menu_quits_as_q_does(calls: Calls) -> None:
    async def go(pilot: Pilot[None]) -> None:
        menu = await _open(pilot)
        await _choose(pilot, menu, quit_menu.QUIT)

    _, app = drive(go)
    assert not app.is_running and (calls.stops, calls.restarts) == (0, 0)


def test_with_no_tmux_the_two_that_stop_agents_are_greyed_and_say_why(calls: Calls) -> None:
    calls.plan = quit_choices.Plan(no_tmux="tmux is not installed")

    async def go(pilot: Pilot[None]) -> tuple[str, list[bool]]:
        menu = await _open(pilot)
        options = menu.query_one(OptionList)
        disabled = [options.get_option_at_index(i).disabled for i in range(3)]
        return shown(menu.query_one("#quit-state", Static)), disabled

    (state, disabled), _app = drive(go)
    assert state == quit_menu.NO_TMUX
    assert disabled == [False, True, True]


def test_over_ssh_restart_agents_alone_is_greyed_with_the_reason_and_refused(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An rlx opened over SSH on a Mac: a restart there would stop every agent and bring no
    Claude Code one back (#20). The quit works, and says when the agents come back."""
    monkeypatch.setattr(login_session, "remote_session", lambda: True)
    calls.plan = quit_choices.Plan(running=_agents(), no_restart=quit_choices.no_restart_line())

    async def go(pilot: Pilot[None]) -> tuple[list[bool], list[str], str, list[str]]:
        told = toast_log.record(pilot.app)
        menu = await _open(pilot)
        options = menu.query_one(OptionList)
        disabled = [options.get_option_at_index(i).disabled for i in range(3)]
        about = [str(options.get_option_at_index(i).prompt) for i in (1, 2)]
        await _choose(pilot, menu, quit_menu.QUIT_AND_STOP)
        detail = shown(menu.query_one("#quit-detail", Static))
        await pilot.press("escape")
        await pilot.press("escape")
        await settle(pilot.app)  # type: ignore[arg-type]
        quit_menu.start_restart(pilot.app, calls.plan)
        await settle(pilot.app)  # type: ignore[arg-type]
        return disabled, about, detail, told

    (disabled, about, detail, told), _app = drive(go)
    assert disabled == [False, False, True]
    assert about == [
        "Quit rlx and stop agents\nThey stop now and come back, resumed, the next time rlx opens "
        "on the Mac itself, not over SSH.",
        f"Restart agents\n{quit_words.RESTART_OVER_SSH}",
    ]
    assert "the next time rlx opens on the Mac itself, not over SSH" in detail
    assert told == [quit_words.RESTART_OVER_SSH] and calls.restarts == 0


def test_in_an_agent_s_environment_the_two_that_stop_agents_are_greyed_and_refused(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An app an agent runs (a fleet window's mark): the two are for people. The menu greys
    them with the plain line, and a stop or restart asked all the same is refused with it,
    nothing called and rlx left open."""
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", "agt_someone")
    calls.plan = quit_choices.Plan(running=_agents(), refused=quit_choices.people_only_line())

    async def go(pilot: Pilot[None]) -> tuple[str, list[bool], list[str], bool]:
        told = toast_log.record(pilot.app)
        menu = await _open(pilot)
        options = menu.query_one(OptionList)
        disabled = [options.get_option_at_index(i).disabled for i in range(3)]
        state = shown(menu.query_one("#quit-state", Static))
        await pilot.press("escape")
        await settle(pilot.app)  # type: ignore[arg-type]
        quit_menu.start_stop(pilot.app, calls.plan)
        quit_menu.start_restart(pilot.app, calls.plan)
        await settle(pilot.app)  # type: ignore[arg-type]
        return state, disabled, told, pilot.app.is_running

    (state, disabled, told, running), _app = drive(go)
    assert state == quit_words.PEOPLE_ONLY
    assert disabled == [False, True, True]
    assert told == [quit_words.PEOPLE_ONLY, quit_words.PEOPLE_ONLY]
    assert (calls.stops, calls.restarts) == (0, 0) and running


def test_a_stop_the_service_refuses_is_said_plainly_and_rlx_stays_open(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The function's own refusal (``quit_choices.PeopleOnly``), should the menu's not have
    caught it: the plain line, not a failure, and rlx does not quit."""

    def refused(**kwargs: Any) -> quit_choices.Stopped:
        raise quit_choices.PeopleOnly(("CLAUDECODE",))

    monkeypatch.setattr(quit_choices, "stop_agents", refused)

    async def go(pilot: Pilot[None]) -> tuple[list[str], bool]:
        told = toast_log.record(pilot.app)
        menu = await _open(pilot)
        await _choose(pilot, menu, quit_menu.QUIT_AND_STOP)
        await pilot.press("enter")
        await settle_until(pilot.app, lambda: quit_words.PEOPLE_ONLY in told)
        return told, pilot.app.is_running

    (told, running), _app = drive(go)
    assert told[-1] == quit_words.PEOPLE_ONLY and running


def test_the_palette_offers_quit_and_opens_the_same_menu(calls: Calls) -> None:
    async def go(pilot: Pilot[None]) -> tuple[list[str], bool]:
        app = pilot.app
        assert isinstance(app, FleetApp)
        commands = {command.title: command for command in app.get_system_commands(app.screen)}
        commands["Quit…"].callback()
        await settle_until(app, lambda: isinstance(app.screen, QuitMenu))
        return sorted(commands), isinstance(app.screen, QuitMenu)

    (titles, opened), _app = drive(go)
    assert "Quit…" in titles and opened


def test_the_start_brings_back_the_agents_the_last_quit_stopped(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[int] = []
    told = toast_log.record_from_start(monkeypatch, FleetApp)

    def bring_back(*, on_step: Callable[[quit_choices.Progress], None]) -> Any:
        asked.append(1)
        for done in range(3):
            on_step(quit_choices.Progress(done, 2, back=True))
        return quit_choices.BroughtBack(resumed=["manager (alpha)", "reviewer-1 (alpha)"])

    async def go(pilot: Pilot[None]) -> None:
        await settle_until(pilot.app, lambda: len(told) == 2)

    drive(go, bring_back=bring_back)
    assert asked == [1], "once, at the start"
    assert told == ["Bringing back 2 agents", "brought back 2 agents"]


def test_an_app_a_test_builds_brings_nothing_back(calls: Calls) -> None:
    """Only the asq a person opens (``run_ui``) brings agents back: a test's app has none."""

    async def go(pilot: Pilot[None]) -> list[str]:
        return [w.name for w in pilot.app.workers]

    names, _app = drive(go)
    assert quit_menu.BRING_BACK_WORKER not in names


def test_q_waits_for_a_stop_of_every_agent(calls: Calls, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = threading.Event()

    def slow_restart(**kwargs: Any) -> quit_choices.Restarted:
        gate.wait(10)
        return quit_choices.Restarted(quit_choices.Stopped(), quit_choices.BroughtBack())

    monkeypatch.setattr(quit_choices, "restart_agents", slow_restart)

    async def go(pilot: Pilot[None]) -> tuple[bool, list[str]]:
        told = toast_log.record(pilot.app)
        menu = await _open(pilot)
        await _choose_held(pilot, menu, quit_menu.RESTART_AGENTS)
        await pilot.press("escape")  # its progress, hidden: the app is the person's meanwhile
        await pilot.pause()
        await pilot.press("q")
        await pilot.pause()
        running = pilot.app.is_running
        gate.set()
        await settle(pilot.app)  # type: ignore[arg-type]
        return running, told

    (running, told), _app = drive(go)
    assert running, "q refused while the restart runs"
    assert any("the restart of every agent is still running" in line for line in told)


@pytest.mark.parametrize("label", ["manager", None])
def test_a_pane_another_process_s_stop_closes_says_so_in_plain_words(
    calls: Calls, label: str | None
) -> None:
    """The menu bar's restart, with the app open: ``%17: (pane gone)`` told nobody anything."""

    async def go(pilot: Pilot[None]) -> list[str]:
        app = pilot.app
        told = toast_log.record(app)
        pane = TerminalPane()
        await app.mount(pane)
        pane.pane_id, pane.label = "%17", label
        with another_rlx_s_turn():  # the menu bar's, in its own process
            pane._fail(PANE_GONE)
        return told

    told, _app = drive(go)
    who = label or "This agent"
    assert told == [
        f"{who} stopped: rlx is stopping or restarting every agent, from the menu bar or "
        "another window."
    ]


def test_a_pane_that_goes_during_this_app_s_own_return_is_blamed_on_nobody_else(
    calls: Calls,
) -> None:
    """The return at the start closes no pane: one that goes then is said as ever."""

    async def go(pilot: Pilot[None]) -> list[str]:
        app = pilot.app
        told = toast_log.record(app)
        pane = TerminalPane()
        await app.mount(pane)
        pane.pane_id = "%17"
        with quit_choices._one_at_a_time():
            pane._fail(PANE_GONE)
        return told

    told, _app = drive(go)
    assert told == [f"%17: {PANE_GONE}"]


@pytest.mark.parametrize("held", [quit_menu.STOP_WORKER, quit_menu.RESTART_WORKER, None])
def test_a_pane_the_stop_of_every_agent_closes_says_nothing_over_its_progress(
    calls: Calls, held: str | None
) -> None:
    """``%9: (pane gone)`` was the first thing read at 80x24, over the box that says how far the
    stop is. With no stop running, a pane that goes is said as ever."""
    gate = threading.Event()

    async def go(pilot: Pilot[None]) -> tuple[list[str], str | None]:
        app = pilot.app
        told = toast_log.record(app)
        pane = TerminalPane()
        await app.mount(pane)
        pane.pane_id = "%9"
        if held is not None:
            app.run_worker(lambda: gate.wait(10), name=held, group=held, thread=True)
        pane._fail(PANE_GONE)
        gate.set()
        return [line for line in told if PANE_GONE in line], pane.notice

    (told, notice), _app = drive(go)
    assert notice == PANE_GONE, "its bottom row says so all the same"
    assert told == ([] if held else [f"%9: {PANE_GONE}"])
