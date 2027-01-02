"""Quit rlx with or without its agents, and restart the agents (QR1).

The owner: "when i quit rlx i dont get an option to quit tmux and rlx, just rlx with tmux
running ... i had to reboot system". A reboot
ended rlx's tmux server and every agent with it, and at the next start each agent came back
with its session resumed. This module gives a person that outcome without the reboot, from
the app (``cli.ui.quit_menu``) and from the menu bar (``services.tray``, in its own process),
the same functions behind both:

- :func:`stop_agents`, *Quit rlx and stop agents*: every running agent of every project is
  PAUSED (``fleet.pause_agent``: ``/exit`` as ``fleet stop`` types it, the transcript on disk,
  its claims, worktree, branch and session kept), the project's manager first. Then the
  fleet's own off switch, ``fleet.shutdown`` of every project, stops what the pause leaves
  running (one whose pause failed, an agent started meanwhile) and takes down the fleet's
  ``asq-`` sessions, the dead windows of agents that ended earlier among them. A tmux server
  with no session left ends by itself (:func:`end_server` makes sure, and ends one only when it
  holds nothing).
- The list of who comes back (``services.come_back``): each agent is on it from just before it
  is stopped until it is back. So a stop or a return cut off anywhere, or an agent whose start
  was refused (the memory floor, the agent limit), leaves it there, for the next start of rlx
  or a *Resume agents* to bring back.
- :func:`bring_back_waiting`, at the next start of the app (``FleetApp``'s ``bring_back``): each
  agent on the list is started again under its label, pinned to its row, its session resumed
  when its transcript is on disk (``fleet.restart``, the way ``fleet resume`` brings a paused
  agent back), its team first and its manager last, so the manager is told of no teammate this
  brings back. One whose task closed meanwhile comes back with no task, as one auto-stop parked
  does: it ran until the quit.
- :func:`restart_agents`, *Restart agents*: both at once. The agents that run now are stopped
  and rlx's tmux server ends, then every one is brought back: the first restart starts a NEW
  server. From the app its global environment is this process's now (``core.tmux._tmux`` hands
  tmux ``tmux_client_env()`` of ``os.environ``), the person's shell, never the old server's:
  that is the point of it. The menu bar's own is the service's, and bare, so it alone carries
  the old server's over (:func:`_carried_over`). It does not mend what lies outside rlx: a fresh
  agent asks the same Mac for the network as the old one did (NR1). Refused from an SSH login
  on a Mac before anything stops (:class:`NotOverSsh`): no server may start there for an agent
  whose login is in the Keychain (#20), so none would come back.

A stop killed between its steps (its window closed, the Mac shut down) is undone or finished by
the next one that meets its agent: the hand-over mark and the exit command typed without its
Enter are taken back from one that runs on, and one that exited is paused as it would have been.

Each project's ``fleet pause`` stays as it was: the agents come back, so what the owner paused
is paused still.

One of them runs at a time, whichever process asked (:func:`_one_at_a_time`): the app, the menu
bar and the start's return of the agents share the list and the server.

Why a pause and not a plain ``fleet stop``: a stopped agent's row ends ``stopped`` on purpose,
so a Restart all leaves it, its claims are released for any other session to take, and
``rlx tidy`` (reap's rule) removes its worktree and fleet branch once they hold no unpushed
work, after which it can never be restarted: the "stopped reviewer that cannot restart" of
0.10.5's own fleets. A paused row keeps all of that until it is resumed (``fleet.ended_trees``
never offers a paused agent's tree), which is what a bring-back needs. Its ``/exit`` is the
same one.

Only rlx's own: the agents its fleet rows name, the fleet's ``asq-`` sessions (shutdown's
rule), and today's fleet server (``fleet.server()``, the config's socket), which is ended
only when no session is left on it. Never another server, a session rlx did not make, or a
process rlx did not start. A server that still holds another session is left running, and the
result says so (the restarted agents then run on it, its environment unchanged).

For people only, as *Spawn anyway* (AD1) and *Flush DNS* (NR1) are: one call stops every agent
on the Mac, the manager's too. :func:`stop_agents` and :func:`restart_agents` refuse
(:class:`PeopleOnly`) before they read or stop anything when this process carries a mark rlx
or an agent puts on an agent's processes (``services.agent_marks``). That
refusal is the guard. Beside it, no command of the CLI reaches them, nor any board command or
``fleet tell``: the app's menu and the menu bar's own process are their only callers
(``tests/test_quit_and_restart.py`` scans for it).
"""

from __future__ import annotations

import contextlib
import importlib
import logging
import os
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from aisquare.core import locking, login_session, paths, spawn
from aisquare.core import tmux as tmux_core
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError, TmuxServer, TmuxUnavailable
from aisquare.core.workspace import project_id_for
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import agent_marks, come_back, one_model, quit_words, watch
from aisquare.services import fleet as fleet_service
from aisquare.services import project as project_service
from aisquare.services.come_back import Kept

_log = logging.getLogger(__name__)

ACTOR = "user"
"""Who stops and brings back, on the board: the person, as Settings ▸ Fleet's actions are."""

SERVER_GONE_SECONDS = 5.0
"""How long :func:`end_server` waits for a server with no session left to go."""
_POLL = 0.05

ANOTHER_ENDS_WITHIN = 600.0
"""How long the start's return of the agents waits for a stop or restart another rlx runs: as
long as a stop of any fleet takes (PK1's ``SHUTDOWN_HOLD``)."""
_ASK_AGAIN = 0.5

SWITCH_ENDS_WITHIN = one_model.SWITCH_ENDS_WITHIN
"""How long one of these waits for the one agent that rlx itself is restarting on the one model
for every agent (UM1): a stop and a start. Nobody asked for that one, so nobody is told to try
again for it."""

STARTS_WITHIN = 10.0
"""How long a stop waits for an agent's start under way beside it to write its row: a start takes
a second or two, and one refused in a process that runs on never writes it."""
LATE_LOOKS = 3
"""How often a stop looks again for agents started meanwhile, each look stopping those it finds."""
ANOTHER_STARTS_WITHIN = 3.0
"""How long the return waits for another's start of an agent it could not start itself."""

_sleep = time.sleep
_monotonic = time.monotonic


# --- where they may not run ----------------------------------------------------------------------


class Refused(Exception):
    """*Quit rlx and stop agents* or *Restart agents* asked where it may not run, in plain
    words: nothing was stopped."""


class PeopleOnly(Refused):
    """Asked from an agent's environment: for people only (:data:`quit_words.PEOPLE_ONLY`)."""

    def __init__(self, marks: Sequence[str]) -> None:
        super().__init__(quit_words.PEOPLE_ONLY)
        self.marks = tuple(marks)


class NotOverSsh(Refused):
    """*Restart agents* asked from an SSH login on a Mac (:data:`quit_words.RESTART_OVER_SSH`)."""

    def __init__(self) -> None:
        super().__init__(quit_words.RESTART_OVER_SSH)


class AlreadyWorking(Refused):
    """Asked while another stop, restart or return of every agent runs, here or in another
    process (:data:`quit_words.ALREADY_WORKING`)."""

    def __init__(self) -> None:
        super().__init__(quit_words.ALREADY_WORKING)


def people_only_line(env: Mapping[str, str] | None = None) -> str | None:
    """The line the two that stop agents refuse with in ``env`` (this process's), else
    ``None``: a person's."""
    return quit_words.PEOPLE_ONLY if agent_marks.agent_marks_in(env) else None


def no_restart_line() -> str | None:
    """The line *Restart agents* refuses with from an SSH login on a Mac, else ``None``."""
    return quit_words.RESTART_OVER_SSH if login_session.remote_session() is True else None


def _for_people_only() -> None:
    marks = agent_marks.agent_marks_in()
    if marks:
        raise PeopleOnly(marks)


@contextlib.contextmanager
def _one_at_a_time(*, wait: float = 0.0) -> Iterator[None]:
    """Hold the home's one turn at stopping or bringing back every agent for the block, asking
    for it for ``wait`` seconds: :class:`AlreadyWorking` when another rlx process, or another
    thread of this one, keeps it, but for the moment that rlx takes to switch one agent
    (:data:`SWITCH_ENDS_WITHIN`). The list is written as each agent stops, so without this an
    rlx opened halfway through the menu bar's stop would bring agents back under it."""
    global _ours
    lock = paths.quit_choices_lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    held = locking.open_lock_file(lock, mode=0o600)
    try:
        began, once_more = _monotonic(), True
        while True:
            try:
                locking.acquire(held, wait_s=0)
                break
            except TimeoutError:
                spent = _monotonic() - began
                if spent < wait or (spent < SWITCH_ENDS_WITHIN and one_model.under_way()):
                    once_more = True
                elif once_more:
                    once_more = False  # a switch that ended between the two questions
                    continue
                else:
                    raise AlreadyWorking from None
            _sleep(_ASK_AGAIN)
        _ours = True
        try:
            yield
        finally:
            _ours = False
    finally:
        os.close(held)


_ours = False
"""Whether the turn is this process's now (:func:`_one_at_a_time`)."""


def another_works() -> bool:
    """Whether another process stops, restarts or brings back every agent now: the menu bar's,
    say, for an open app to say why a pane went. Never this one, whose own return at its start
    holds the same turn. Asked of their lock, and nothing is kept."""
    if _ours:
        return False
    try:
        held = locking.open_lock_file(paths.quit_choices_lock_path(), create=False)
    except OSError:
        return False
    try:
        locking.acquire(held, wait_s=0, shared=True)
    except TimeoutError:
        return True
    except OSError:
        return False
    finally:
        os.close(held)
    return False


# --- the list of who comes back ------------------------------------------------------------------


def _kept(agent: FleetAgent, *, paused: bool = True, state: str = "waiting") -> Kept:
    ended = agent.ended_at is not None
    return Kept(agent.id, agent.project_id, agent.label, agent.role, paused, ended, state)


def waiting() -> tuple[Kept, ...]:
    """The agents on the list: what the next start brings back (``come_back.waiting``)."""
    return come_back.waiting()


def projects_of(project_ids: Iterable[str]) -> int:
    """How many projects ``project_ids`` are, to say: the rlx home, where the captain runs, is
    none of the person's."""
    return len(set(project_ids) - {project_id_for(paths.aisquare_home().resolve())})


# --- what a stop would stop ----------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """What a stop would stop, read now: the confirm's counts (``quit_words``)."""

    running: tuple[FleetAgent, ...] = ()
    """Every agent with a process rlx can reach, in every project: what stops."""
    waiting: tuple[Kept, ...] = ()
    """The agents an earlier stop wrote down that are not running now: a restart brings them
    back with the rest."""
    unread: tuple[str, ...] = ()
    """The projects whose agents could not be read, each with why."""
    no_tmux: str | None = None
    """Why there is no tmux here (Windows, or none installed): then no agent runs, and none
    is stopped or restarted."""
    refused: str | None = None
    """Why the two that stop agents refuse here (:func:`people_only_line`): this process is an
    agent's. ``None`` for a person's."""
    no_restart: str | None = None
    """Why *Restart agents* alone refuses here (:func:`no_restart_line`): an SSH login."""

    @property
    def agents(self) -> int:
        return len(self.running)

    @property
    def projects(self) -> int:
        return projects_of(agent.project_id for agent in self.running)

    @property
    def to_restart(self) -> tuple[int, int]:
        """``(agents, projects)`` a restart brings back: the running and the waiting."""
        ids = {agent.id for agent in self.running}
        extra = [kept for kept in self.waiting if kept.agent_id not in ids]
        of = [*(agent.project_id for agent in self.running), *(kept.project_id for kept in extra)]
        return len(self.running) + len(extra), projects_of(of)

    def stop_question(self) -> str:
        return quit_words.stop_question(self.agents, self.projects)

    def restart_question(self) -> str:
        return quit_words.restart_question(*self.to_restart)


def _stops(row: fleet_service.BulkRow) -> bool:
    """Whether a stop stops ``row``'s agent: it has a process, on a server rlx reaches, and it
    is not the caller's own window. The captain too, which a ``fleet pause`` leaves."""
    status = row.status
    return (
        status.state in fleet_service.PROCESS_STATES
        and not status.held
        and row.skip != fleet_service.THIS_SESSION
    )


def no_tmux() -> str | None:
    """Why rlx's fleet has no tmux here, else ``None``."""
    try:
        fleet_service.server().binary()
    except TmuxUnavailable as exc:
        return str(exc)
    return None


def plan() -> Plan:
    """What a stop would stop now, and who an earlier one left to bring back. Never raises:
    a fleet that cannot be read is said in :attr:`Plan.unread`. In an agent's environment, a
    plan that says so (:attr:`Plan.refused`)."""
    refused, no_restart = people_only_line(), no_restart_line()
    missing = no_tmux()
    if missing is not None:
        return Plan(waiting=waiting(), no_tmux=missing, refused=refused, no_restart=no_restart)
    try:
        bulk = fleet_service.bulk_plan("pause")
    except Exception as exc:  # the fleet unread is a line to show, never a crash
        unread = (f"the fleet: {exc}",)
        return Plan(waiting=waiting(), unread=unread, refused=refused, no_restart=no_restart)
    running = tuple(row.agent for row in bulk.rows if _stops(row))
    ids = {agent.id for agent in running}
    return Plan(
        running=running,
        waiting=tuple(k for k in waiting() if k.agent_id not in ids),
        unread=tuple(f"{_name(project)}: {why}" for project, why in bulk.unread),
        refused=refused,
        no_restart=no_restart,
    )


# --- the stop ------------------------------------------------------------------------------------

ServerState = Literal["ended", "none", "left", "no-tmux", "unknown"]


@dataclass(frozen=True)
class ServerEnd:
    """What became of rlx's tmux server (today's: ``fleet.server()``)."""

    state: ServerState
    """``ended``: it ran and is gone. ``none``: none was running. ``left``: it still holds
    sessions rlx did not take down (:attr:`sessions`), so it runs on. ``no-tmux``: no tmux
    here. ``unknown``: tmux could not be asked (:attr:`detail`)."""
    sessions: tuple[str, ...] = ()
    detail: str | None = None

    @property
    def gone(self) -> bool:
        """Whether no server of rlx's runs now: the next agent starts a new one."""
        return self.state in ("ended", "none")

    @property
    def stays(self) -> bool:
        """Whether it runs on after the stop, or may: what a person is told (:meth:`said`)."""
        return self.state in ("left", "unknown")

    def said(self) -> str:
        if self.state == "ended":
            return "rlx's tmux server ended"
        if self.state == "none":
            return "rlx's tmux server was not running"
        if self.state == "left" and self.detail is not None:
            return f"rlx's tmux server keeps running: {self.detail}"
        if self.state == "left":
            held = ", ".join(self.sessions)
            return f"rlx's tmux server keeps running: it holds sessions rlx did not stop ({held})"
        if self.state == "no-tmux":
            return f"no tmux here ({self.detail})"
        return f"rlx's tmux server could not be asked ({self.detail})"


def server_pid(srv: TmuxServer | None = None) -> int | None:
    """The pid of rlx's tmux server, or ``None`` when none answers (or tmux cannot be asked)."""
    srv = fleet_service.server() if srv is None else srv
    try:
        said = srv.run("display-message", "-p", "#{pid}").strip()
    except (TmuxError, OSError):
        return None
    return int(said) if said.isdigit() else None


def end_server(
    srv: TmuxServer | None = None, *, was_running: bool = True, wait: float = SERVER_GONE_SECONDS
) -> ServerEnd:
    """See rlx's tmux server end once its sessions are down; what became of it.

    A tmux server with no session ends by itself, at once. One that still answers then holds
    nothing (only possible with ``exit-empty off``) and is ended here. One that still holds a
    session is left running, with that session named: it is not rlx's, or it holds an agent
    the stop had to leave, and either way is not this function's to end. ``was_running``:
    whether a server answered before the stop, so a gone one reads ``ended`` or ``none``.
    """
    srv = fleet_service.server() if srv is None else srv
    try:
        srv.binary()
    except TmuxUnavailable as exc:
        return ServerEnd("no-tmux", detail=str(exc))
    deadline = _monotonic() + wait
    killed = False
    while True:
        try:
            if not srv.reachable():
                return ServerEnd("ended" if was_running or killed else "none")
            sessions = srv.sessions_or_raise()
            if sessions:
                return ServerEnd("left", sessions=tuple(sessions))
            if not killed:
                # Nothing of anyone's is on it: the end it would come to by itself.
                srv.kill_server()
                killed = True
        except TmuxError as exc:
            return ServerEnd("unknown", detail=str(exc))
        if _monotonic() >= deadline:
            return ServerEnd("unknown", detail="it still answers with no session on it")
        _sleep(_POLL)


@dataclass
class Stopped:
    """What :func:`stop_agents` did."""

    paused: list[FleetAgent] = field(default_factory=list)
    stopped: list[FleetAgent] = field(default_factory=list)
    """Stopped by the shutdown after the pause: one the pause failed on, one started meanwhile."""
    failed: list[tuple[str, str]] = field(default_factory=list)
    """``(agent, why)`` for each one that could not be stopped, or a step that failed."""
    left: list[tuple[str, str]] = field(default_factory=list)
    """``(agent, why)`` for each the shutdown left running (a server rlx cannot reach)."""
    left_running: tuple[FleetAgent, ...] = ()
    """The agents of :attr:`left`."""
    server: ServerEnd = field(default_factory=lambda: ServerEnd("none"))
    on_tasks: dict[str, set[str]] = field(default_factory=dict, repr=False)
    """The tasks each session was on, by its id, as it was last paused (:func:`_tasks_held`)."""
    recorded: tuple[Kept, ...] = ()
    """Everyone on the list now: these, and any an earlier stop left."""

    def down(self) -> set[tuple[str, str]]:
        """Who stopped, by project and label: one resumed partway and stopped again has two rows
        here, and one that was paused, resumed and then would not stop is down no more."""
        went = {(agent.project_id, agent.label) for agent in (*self.paused, *self.stopped)}
        return went - {(agent.project_id, agent.label) for agent in self.left_running}

    @property
    def count(self) -> int:
        return len(self.down())

    def fail(self, who: str, why: str) -> None:
        """One line of :attr:`failed`, said once however often the stop looks again."""
        if (who, why) not in self.failed:
            self.failed.append((who, why))

    def lines(self) -> list[str]:
        """What it did, in a few lines, for the terminal and the toasts."""
        projects = projects_of(project_id for project_id, _ in self.down())
        said = [
            f"stopped {quit_words.agents_in_projects(self.count, projects)}"
            if self.count
            else "no agent was running"
        ]
        said += [f"not stopped: {who}: {why}" for who, why in self.failed]
        said += [f"left running: {who}: {why}" for who, why in self.left]
        said.append(self.server.said())
        return said


@dataclass(frozen=True)
class Progress:
    """How far a stop, or a return, of many agents is."""

    done: int
    total: int
    back: bool = False
    """A return (*2 of 8 agents back*), else a stop (*3 of 8 agents stopped*)."""

    def line(self) -> str:
        return quit_words.progress(self.done, self.total, back=self.back)


Step = Callable[[Progress], None]


def _say(step: Step | None, done: int, total: int, *, back: bool = False) -> None:
    """Tell ``step`` how far this is. What listens is a view, so its failure is logged and the
    agents are stopped or brought back all the same."""
    if step is None or not max(done, total):
        return
    try:
        step(Progress(done, max(done, total), back))
    except Exception:
        _log.warning("could not show how far the agents are", exc_info=True)


def _name(project: ProjectInfo) -> str:
    try:
        return project_service.display_name(project)
    except Exception:
        return project.id


def _who(agent: FleetAgent, project: ProjectInfo | None = None) -> str:
    """``manager (rlx)``: every project has a manager, so each agent is named with its own."""
    if project is None:
        try:
            project = fleet_service.project_of(agent)
        except Exception:
            return agent.label
    return f"{agent.label} ({_name(project)})"


def _hold_the_revives(*, ending: bool = False) -> None:
    """Keep rlx from bringing a killed agent back while this stop runs, as ``fleet shutdown``
    does: rlx revives an agent a signal from outside ended, and one revived halfway through a
    quit would start on the server the quit is taking down. Held as the stop begins for longer
    than any stop takes, and for a minute past it as it ends (``ending``). The revive is PK1's
    ``services.revive``, looked up by name as it lands in a PR of its own: where this rlx has
    none, nothing is revived and there is nothing to hold."""
    try:
        revive = importlib.import_module("aisquare.services.revive")
    except ModuleNotFoundError:
        return
    held = revive.SHUTDOWN_TAIL if ending else revive.SHUTDOWN_HOLD
    revive.hold_revives(revive.SHUTDOWN_HOLD_WHY, seconds=held.total_seconds())


def stop_agents(*, on_step: Step | None = None) -> Stopped:
    """*Quit rlx and stop agents*: pause every running agent, shut the fleet down for what is
    left, and see rlx's tmux server end, each agent on the list of who comes back from before it
    is stopped. ``on_step`` hears how far it is as each one stops.

    Never raises for one agent or one step: each failure is a line of the result, and the
    rest go on, so a person who asked for everything to stop is never left with half a fleet
    and no word of it. Raises :class:`Refused` before anything is read or stopped: in an
    agent's environment, or beside another stop or restart.
    """
    _for_people_only()
    with _one_at_a_time():
        return _stop_all(on_step)


def _stop_all(on_step: Step | None) -> Stopped:
    """The stop itself, for its caller that holds the turn (:func:`_one_at_a_time`)."""
    result = Stopped()
    srv = fleet_service.server()
    missing = no_tmux()
    was_running = missing is None and srv.answers()
    if missing is not None:
        result.server = ServerEnd("no-tmux", detail=missing)
        result.recorded = waiting()
        return result
    _hold_the_revives()
    watch.note_that_it_runs()
    began = datetime.now(tz=UTC)
    result.on_tasks = _tasks_held()
    for kept in _waiting_or_none(result):
        if not kept.ended:  # a stop was killed on it, and is over: this turn is ours
            with contextlib.suppress(Exception):  # it is stopped with the rest all the same
                _mend_a_cut_off_stop(kept)
    _list_one_a_switch_left(result)
    not_paused: dict[str, tuple[str, str]] = {}
    asked: set[str] = set()
    for _ in range(1 + LATE_LOOKS):  # again for an agent started meanwhile, from its own page, …
        _pause_who_runs(result, not_paused, asked, on_step)
        # The paused agents' rows are ended, so the shutdown leaves them; it stops what still runs.
        inside = _shutdown(result, not_paused)
        if inside or not _started_meanwhile(result, began):
            break
    _say(on_step, result.count, result.count + len(result.left))
    result.failed += list(not_paused.values())
    if inside:
        result.server = ServerEnd("left", detail="this rlx runs in it")
    else:
        result.server = end_server(srv, was_running=was_running)
    result.recorded = _waiting_or_none(result)
    _hold_the_revives(ending=True)
    return result


def _list_one_a_switch_left(result: Stopped) -> None:
    """An agent that rlx stopped to switch its model, and was killed before it started again
    (UM1), comes back with the rest at the next start, not into a fleet that was just stopped."""
    try:
        left = one_model.left_stopped()
    except Exception as exc:  # the stop goes on: the next look for a switch finds it
        _log.warning("a switch that was cut off could not be read", exc_info=exc)
        return
    if left is not None:
        _list(result, left, "waiting", paused=False)


def _tasks_held(board: str | None = None) -> dict[str, set[str]]:
    """The tasks in progress, by the session each is claimed by: every board's, or one's. An
    agent's are on the board it reads (``fleet.board_of_row``), a hub's say, which need not be
    its project's."""
    held: dict[str, set[str]] = {}
    with contextlib.suppress(Exception), store_session() as store:
        ids = (
            [project.id for project in store.list_projects(all=True, include_forgotten=True)]
            if board is None
            else [board]
        )
        for task in (task for one in ids for task in store.team_tasks(one, status="doing")):
            if task.claimed_by is not None:
                held.setdefault(task.claimed_by, set()).add(task.id)
    return held


def _pause_who_runs(
    result: Stopped, not_paused: dict[str, tuple[str, str]], asked: set[str], step: Step | None
) -> None:
    """Pause every agent that runs, and then those that started while it did (*Resume* on an
    agent's own page), each row asked once (``asked``). One that would not
    pause is in ``not_paused``, for the shutdown after this to stop."""
    for _ in range(1 + LATE_LOOKS):
        rows: list[fleet_service.BulkRow] = []
        try:
            found = fleet_service.bulk_plan("pause").rows
            rows = [row for row in found if _stops(row) and row.agent.id not in asked]
        except Exception as exc:  # the shutdown still takes down what it finds
            result.fail("the fleet", f"could not be read: {exc}")
        if not rows:
            return
        total = len(result.down() | {(row.agent.project_id, row.agent.label) for row in rows})
        _say(step, result.count, total)
        for row in rows:
            asked.add(row.agent.id)
            _pause_one(row, result, not_paused)
            _say(step, result.count, total)


def _pause_one(
    row: fleet_service.BulkRow, result: Stopped, not_paused: dict[str, tuple[str, str]]
) -> None:
    agent, project, state = row.agent, row.project, _state_of(row)
    _list(result, agent, state)
    try:
        receipt = fleet_service.pause_agent(project, agent.label, agent_id=agent.id, actor=ACTOR)
    except fleet_service.NoSuchAgent:
        _strike(agent.id)  # it ended meanwhile: nothing ran to stop
    except Exception as exc:  # the shutdown stops it the plain way
        not_paused[agent.id] = (_who(agent, project), str(exc) or type(exc).__name__)
        _list(result, agent, state, paused=False)
    else:
        result.paused.append(receipt.agent)
        if agent.session_id is not None:  # what it finished, or took up, before this
            held = _tasks_held(fleet_service.board_of_row(agent)).get(agent.session_id, set())
            result.on_tasks[agent.session_id] = held


def _started_meanwhile(result: Stopped, began: datetime) -> bool:
    """Whether an agent started beside this stop, ``began`` then, and is not down yet: from its
    own page, a terminal, Remote. Its row may come after the shutdown's look, naming a window
    that went with its session, so the starts under way are waited for first
    (``fleet.starts_under_way``), those that began just before the stop among them."""
    deadline = _monotonic() + STARTS_WITHIN
    while fleet_service.starts_under_way(began - timedelta(seconds=STARTS_WITHIN)):
        if _monotonic() >= deadline:
            break
        _sleep(_POLL)
    with contextlib.suppress(Exception), store_session() as store:
        left = {agent.id for agent in result.left_running}
        return any(
            row.id not in left or row.created_at >= began for row in store.live_fleet_agents()
        )
    return False


def _waiting_or_none(result: Stopped) -> tuple[Kept, ...]:
    try:
        return waiting()
    except Exception as exc:
        result.fail("the list of who comes back", f"could not be read: {exc}")
        return ()


def _state_of(row: fleet_service.BulkRow) -> str:
    """What ``row``'s session says it is doing, for an undone stop to say again."""
    session = row.status.session
    return session.state if session is not None else "waiting"


def _mend_a_cut_off_stop(kept: Kept) -> FleetAgent | None:
    """One agent on the list whose row never ended: the stop of it was killed between its steps.
    Undone for one that runs on (``fleet.undo_a_cut_off_stop``); finished, as the pause it was,
    for one that has exited. Its row as it is now, or ``None`` when there is none."""
    with store_session() as store:
        row = store.get_fleet_agent(kept.agent_id)
    if row is None or row.ended_at is not None:
        return row
    fleet_service.undo_a_cut_off_stop(row, kept.state)
    if fleet_service.status_of(row).state in fleet_service.PROCESS_STATES:
        return row
    project = fleet_service.project_of(row)
    return fleet_service.pause_agent(project, row.label, agent_id=row.id, actor=ACTOR).agent


def _list(result: Stopped, agent: FleetAgent, state: str, *, paused: bool = True) -> None:
    """Put ``agent`` on the list of who comes back. One that cannot be is a line of the result,
    and it is stopped all the same: paused, a *Resume agents* still brings it back."""
    try:
        come_back.write_down(_kept(agent, paused=paused, state=state))
    except Exception as exc:
        result.fail(_who(agent), f"not on the list of who comes back: {exc}")


def _strike(agent_id: str) -> None:
    with contextlib.suppress(Exception), store_session() as store:
        come_back.strike(store, [agent_id])


def _as_paused(agent: FleetAgent, held: Collection[str] = (), *, actor: str | None = None) -> bool:
    """Record ``agent``, which this module's shutdown stopped, as paused, its claims kept
    (``held``), so that a *Resume agents* finds it while it waits to come back, and no reap
    takes its tree."""
    with contextlib.suppress(Exception):
        return fleet_service.pause_over_a_stop(agent, held=held, actor=actor) is not None
    return False


def _both(one: str, other: str) -> str:
    """Why an agent would not pause, and why it would not stop: said once when one says it all,
    as they do where tmux refused its pane to both."""
    if one in other:
        return other
    return one if other in one else f"{one}; {other}"


def _shutdown(result: Stopped, not_paused: dict[str, tuple[str, str]]) -> bool:
    """``fleet.shutdown`` of every project: what the pause left running, and every ``asq-``
    session, taken down. One the pause could not stop and the shutdown did is taken off
    ``not_paused``, and waits to come back as a paused one does. So is one that started during
    the stop, whose window went with its session (``ShutdownReport.recorded``): ended as stopped
    and on no list, a *Resume agents* pressed meanwhile lost it (board 13247). One it left
    running is on ``result.left``, and off the list. Whether it took nothing down because this
    rlx runs in a window of that very server: its agents are paused all the same, and the server
    runs on."""
    try:
        report = fleet_service.shutdown(None, actor=ACTOR, coming_back=True)
    except fleet_service.InsideTheFleet:
        return True
    except fleet_service.FleetInterrupted as exc:
        report = exc.report
        result.fail("the shutdown", str(exc))
    except Exception as exc:
        result.fail("the shutdown", str(exc) or type(exc).__name__)
        return False
    finally:
        # The shutdown's end left its own minute's hold over this stop's: the stop runs on.
        _hold_the_revives()
    paused = {agent.id for agent in result.paused}
    for agent in (*report.stopped, *(row.agent for row in report.recorded)):
        if agent.id in paused:
            continue
        result.stopped.append(agent)
        not_paused.pop(agent.id, None)
        held = result.on_tasks.get(agent.session_id or "", set())
        _list(result, agent, "waiting", paused=_as_paused(agent, held, actor=ACTOR))
    result.left.clear()  # this look says who is left, an earlier one no more
    result.left_running = tuple(row.agent for row in report.failed)
    for row in report.failed:
        why = not_paused.pop(row.agent.id, None)
        reason = row.reason if why is None else _both(why[1], row.reason)
        result.left.append((_who(row.agent), reason))
        _strike(row.agent.id)
    for session in report.sessions_failed:
        result.fail(f"session {session}", "tmux would not take it down")
    return False


# --- the bring-back ------------------------------------------------------------------------------


@dataclass
class BroughtBack:
    """What :func:`bring_back` did, agent by agent."""

    resumed: list[str] = field(default_factory=list)
    """Back with its session resumed."""
    fresh: list[str] = field(default_factory=list)
    """Back, but started afresh (no transcript on disk to resume)."""
    running: list[str] = field(default_factory=list)
    """Already running, or brought back by another start meanwhile: nothing to do."""
    left: list[tuple[str, str]] = field(default_factory=list)
    """``(agent, why)``: left as it is, on purpose (started again, or stopped, since)."""
    failed: list[tuple[str, str]] = field(default_factory=list)
    """``(agent, why)`` for each one that did not start: still paused, and on the list, so a
    *Resume agents*, or the next start of rlx, tries it again."""

    @property
    def back(self) -> int:
        return len(self.resumed) + len(self.fresh)

    def lines(self) -> list[str]:
        said: list[str] = []
        if self.back:
            how = f", {len(self.fresh)} started afresh" if self.fresh else ""
            said.append(f"brought back {quit_words.count_words(self.back, 'agent')}{how}")
        if self.running:
            count = quit_words.count_words(len(self.running), "agent")
            were = "was" if len(self.running) == 1 else "were"
            said.append(f"{count} {were} running already: {', '.join(self.running)}")
        said += [f"left: {who}: {why}" for who, why in self.left]
        refused: dict[str, list[str]] = {}
        for who, why in self.failed:  # one line per reason: a full machine refuses many alike
            refused.setdefault(why, []).append(who)
        said += [f"not brought back: {', '.join(who)}: {why}" for why, who in refused.items()]
        if self.failed:
            said.append(quit_words.try_again(len(self.failed)))
        return said


def _manager_last(kept: Sequence[Kept]) -> list[Kept]:
    """The team before its manager, as a resume brings them back: the manager's first line
    then names no teammate this is about to bring back."""
    return sorted(kept, key=lambda k: k.role == fleet_service.MANAGER_ROLE)


def bring_back(kept: Sequence[Kept], *, on_step: Step | None = None) -> BroughtBack:
    """Start each agent of ``kept`` again under its label, pinned to its row, its session
    resumed when its transcript is on disk (``fleet.restart``; ``resume`` for a paused one,
    as ``fleet resume`` brings it back), and take it off the list once it is back. One whose
    label was started again since, or whose pause someone ended since, is left, and off the
    list too; one that runs already is counted so. One whose start is refused stays on the
    list, paused and named. Never raises."""
    result = BroughtBack()
    over_ssh = _no_start_over_ssh()
    if over_ssh is not None:
        # Not tried one by one: an agent whose login is a file would start a server no Claude
        # Code agent may join afterwards, at the Mac either (#20).
        result.failed = [(_kept_who(want), over_ssh) for want in kept]
        return result
    _say(on_step, 0, len(kept), back=True)
    for want in _manager_last(kept):
        if not _bring_one_back(want, result):
            _strike(want.agent_id)
        _say(on_step, result.back + len(result.running), len(kept), back=True)
    return result


def _bring_the_watcher_back(result: BroughtBack) -> None:
    """The detached watcher that the stop took down too (``watch.note_that_it_runs``), after the
    agents, in the server they started. Left to the next start where none may start here."""
    try:
        noted = watch.noted_to_run()
        if noted is not None and _no_start_over_ssh() is None:
            watch.start_again(noted)
    except Exception as exc:
        result.left.append(("the watcher", f"{exc}; rlx's next start tries it again"))


def _no_start_over_ssh() -> str | None:
    """Why no agent is started here, else ``None``: an SSH login on a Mac with no server of the
    fleet's running, whose start would be the SSH login's own (#20)."""
    if no_restart_line() is None or fleet_service.server().answers():
        return None
    return fleet_service.SSH_START_REFUSAL


def _bring_one_back(want: Kept, result: BroughtBack) -> bool:
    """One agent of :func:`bring_back`, said on ``result``; whether it stays on the list."""
    who = want.label
    try:
        who = _kept_who(want)
        row = _mend_a_cut_off_stop(want)
        if row is None:
            result.left.append((who, "its row is gone"))
            return False
        project = fleet_service.project_of(row)
        if row.ended_at is None:
            result.running.append(who)
            return False
        if row.paused_at is None:
            if want.paused and row.ended_by == "stopped":
                result.left.append((who, "its pause was ended since"))
                return False
            # Stopped by a shutdown, or dead by a listing's word, before this module could
            # pause it: paused from here, so that it waits as the rest do if it is refused.
            row = _read_again(row) if _as_paused(row) else row
        fleet_service.end_cut_off_starts(row, want.at)
        receipt = fleet_service.restart(
            project,
            row.label,
            agent_id=row.id,
            spawned_by=ACTOR,
            verb="resume" if row.paused_at is not None else "restart",
            team=(),
        )
    except fleet_service.AlreadyBack as exc:
        # Another start of it won, or its conversation is open under another label: either way
        # it is not started again, now or at rlx's next start.
        if row is not None and (exc.live.project_id, exc.live.label) == (
            row.project_id,
            row.label,
        ):
            result.running.append(who)
        else:
            result.left.append((who, str(exc)))
        return False
    except Exception as exc:  # one agent's refusal is its line, never the rest's
        if _runs_by_now(want):
            result.running.append(who)
            return False
        if isinstance(exc, fleet_service.NoSuchAgent):
            result.left.append((who, str(exc)))
            return False
        result.failed.append((who, str(exc) or type(exc).__name__))
        return True
    (result.resumed if receipt.resumed else result.fresh).append(who)
    return False


def _runs_by_now(want: Kept) -> bool:
    """Whether the agent this could not start runs all the same: another start of it won, a
    person's *Resume* on its own page. That start may be a moment from its row
    (``fleet.starts_under_way``), so it is waited for, briefly. Said as killed, or as still
    paused, it read as lost while it worked (board 13341)."""
    deadline = _monotonic() + ANOTHER_STARTS_WITHIN
    while True:
        with contextlib.suppress(Exception):
            with store_session() as store:
                row = store.get_fleet_agent(want.agent_id)
                label = want.label if row is None else row.label
                live = store.fleet_agent_by_label(want.project_id, label, live_only=True)
            if live is not None:
                return fleet_service.status_of(live).state in fleet_service.PROCESS_STATES
        if _monotonic() >= deadline or not fleet_service.starts_under_way(want.at, by_others=True):
            return False
        _sleep(_POLL)


def _kept_who(want: Kept) -> str:
    with contextlib.suppress(Exception), store_session() as store:
        row = store.get_fleet_agent(want.agent_id)
        if row is not None:
            return _who(row)
    return want.label


def _read_again(row: FleetAgent) -> FleetAgent:
    with store_session() as store:
        return store.get_fleet_agent(row.id) or row


def bring_back_waiting(*, on_step: Step | None = None) -> BroughtBack | None:
    """What the app does at its start: the agents on the list brought back; ``None`` when there
    is none. It waits for a stop or restart that another rlx runs (the menu bar's, as a person
    opens rlx during it), then brings back who that left on the list."""
    with contextlib.suppress(Exception):
        come_back.sweep()
    if not waiting() and watch.noted_to_run() is None:
        return None
    with _one_at_a_time(wait=ANOTHER_ENDS_WITHIN):
        kept = waiting()
        result = bring_back(kept, on_step=on_step) if kept else BroughtBack()
        _bring_the_watcher_back(result)
        return result if kept or result.left else None


# --- both at once --------------------------------------------------------------------------------


@dataclass
class Restarted:
    """What :func:`restart_agents` did: the stop, the bring-back, and the server's pids."""

    stopped: Stopped
    brought: BroughtBack
    old_pid: int | None = None
    new_pid: int | None = None

    @property
    def new_server(self) -> bool:
        """Whether the agents run on a tmux server started by this restart."""
        return (
            self.stopped.server.gone and self.new_pid is not None and self.new_pid != self.old_pid
        )

    def lines(self) -> list[str]:
        said = [*self.stopped.lines(), *self.brought.lines()]
        if self.new_server:
            said.append(f"rlx's tmux server is new (pid {self.new_pid}), its environment taken now")
        return said


_THIS_PROCESS_S = (
    "HOME",
    paths.RLX_HOME_ENV,
    paths.HOME_ENV_VAR,
    spawn.TMUX_DIR_ENV,
    "TMUX",
    "TMUX_PANE",
)
"""What a new server never takes from the old one's environment: they say which home and which
tmux server this process works on."""


def _carried_over(old: Mapping[str, str]) -> dict[str, str] | None:
    """What the new tmux server starts with when the menu bar restarts the agents: the old
    server's environment (``old``) over this process's own, the service's, which has little more
    than ``PATH``, so no agent loses the proxy, the locale or the token it had. ``None``, this
    process's alone, when no server ran. An agent's marks are never carried
    (``services.agent_marks``)."""
    if not old:
        return None
    mine = dict(os.environ)
    marks = set(agent_marks.every_mark())
    both = {**mine, **{name: value for name, value in old.items() if name not in marks}}
    for name in _THIS_PROCESS_S:
        both.pop(name, None)
        if name in mine:
            both[name] = mine[name]
    return both


def restart_agents(*, on_step: Step | None = None, carry_environment: bool = False) -> Restarted:
    """*Restart agents*: the stop of :func:`stop_agents`, then every agent on the list brought
    back at once (:func:`bring_back`), those an earlier quit left among them. rlx's tmux server
    has ended in between (unless it holds a session that is not rlx's, said), so the first agent
    brought back starts a new one with this process's environment now; with
    ``carry_environment``, the menu bar's, with the old server's (:func:`_carried_over`).

    Each agent is on the list until it is back, so a restart cut off anywhere leaves the rest
    for the next start. Raises :class:`Refused` before anything is read or stopped: in an
    agent's environment, from an SSH login on a Mac, or beside another stop or restart."""
    _for_people_only()
    if no_restart_line() is not None:
        raise NotOverSsh
    with _one_at_a_time():
        old = server_pid()
        held = fleet_service.server().whole_environment() if carry_environment else {}
        stopped = _stop_all(on_step)
        with tmux_core.servers_start_with(_carried_over(held)):
            brought = bring_back(stopped.recorded, on_step=on_step)
            _bring_the_watcher_back(brought)
    return Restarted(stopped, brought, old, server_pid() if brought.back else None)
