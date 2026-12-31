"""Auto-stop of finished workers (P2-W1b, #283; AS1).

A tester that posted its verdict, a reviewer whose review is in, a coder whose pull request
is in review: each kept its seat, its memory and a slot of ``max_agents_total`` until someone
stopped it, and the manager, woken for nothing else, spent a turn on each. A finished worker
is stopped by the fleet itself, with ``actor: "auto-stop"`` on its ``agent_exited``, which
wakes nobody (P1 WS-2's ``wake_class``: a clean exit that left nothing open is news, not a
wake).

:func:`finished` is the one predicate. A worker has finished when all of these hold:

- its role is in ``[fleet] auto_stop_roles``, every worker role by default, coders included
  (never a manager or the captain);
- it reads ``waiting`` (not working, ``attention`` or ``limited``);
- it has been idle ``auto_stop_idle_minutes``, by its board row and by its pane's output;
- it holds no claim but on a task in review (its own, handed off);
- it has handed its work off: the task it was spawned for, or holds, is closed; or that task
  is in review and it is its coder (it ran ``task review``); or its newest line on that task
  is its verdict (a ``result``, or the ``task reopen`` a FAIL sends with it); or, spawned for
  none and holding none, it wrote a ``result``, or a wake brought it back after it had (below)
  and a turn has ended since;
- nothing addressed to it waits past its cursor: a line to its label, or a note to its role, a
  decision, a question or a result as much as a plain one (:func:`_is_to`, what wakes a parked
  agent too);
- nothing is queued that its cycle would take (``task next`` for its role), when it was
  spawned for no task;
- its input box is drawn, idle and empty, so a human's draft is never killed;
- nothing of its own runs (:func:`running_refusal`): its footer counts no background shell,
  monitor or agent, and its pane's tree holds no command its tools started (a ``pytest``
  under ``fleet gate``, a build). When either cannot be read, it is kept.

**Stopped is not lost** (AS1). The stop is a pause (``fleet.pause_agent``, its ``finished``):
the agent's row, label, worktree, branch, account and transcript stay, its claims stay its own
as a pause keeps them (a task in review stays claimed by its coder), and the row is marked
parked (``fleet.auto_parked``). ``fleet ls`` and the sidebar show it done, ``✓ done · wakes
when told``, and it counts toward no limit. Something addressed to it wakes it
(``fleet.wake_parked``: ``fleet restart``'s, its session resumed): a ``fleet tell``
(``fleet.tell``), anything addressed to its label, a note to its role, or a task it held
reopened, on the board it reads (:func:`waiting_for`). The line's writer wakes it at once
(:func:`wake_for`: ``note`` and ``task reopen``, from the CLI or the MCP server, and
Remote's note), only the agents of its own board; anything else waits for the watcher's next
tick (:func:`wake_waiting`, every ``[watch] interval_seconds`` while it runs): the captain's
reopen, and a line whose writer's wake failed. A wake that is refused (capacity, power saver,
a spent account) leaves the message on the board, and the next tick tries again. Power saver
holds the tick's wakes and an agent's, as it holds their spawns, and not the owner's: a note from
their shell or their phone starts the agent it wakes while rlx is over its limits. While the owner's
``fleet pause`` holds its project, none is tried until the fleet resumes. One a person or a
manager stopped or paused on purpose is never woken, nor one whose task has closed. ``fleet
reap`` ends it, as it ended every stopped agent.

**A woken agent's seat is bounded** (AS3). One with a task keeps it until it gives its verdict
again or the task closes (:func:`_handed_off`). One with none has neither to wait for, and one
"fyi" to a role wakes every parked agent of it: once a turn has ended since the wake it has
finished again, on the result it had given before, under every other clause above.

Three triggers stop one, no daemon:

- **(a) Its Stop.** :func:`arm` runs from the Stop hook of an auto-stoppable fleet agent whose
  predicate holds bar the idle clause. It starts ``aisquare hook auto-stop`` detached, and
  the worker (:func:`check`) sleeps, asks again and stops it. Each Stop writes a new token
  (``autostop:<session>``), so a later turn supersedes an earlier worker.
- **(b) The watcher's tick, or ``aisquare fleet reap --finished``** (:func:`reap_finished`):
  ``aisquare watch`` (W2) calls it each tick, as it is, so it stops nothing while
  ``auto_stop_finished`` is off; a person's ``reap --finished`` is ``asked``, and stops what has
  finished with it off too. ``--dry-run`` lists the candidates and stops none.
- **(c) A refused spawn.** With ``auto_stop_finished`` on, a spawn that ``max_agents_total``
  or the memory floor refuses stops the finished workers first and asks once more
  (``services.fleet.spawn``); one auto admission would hold (``capacity_busy``: the machine
  busy, the project at ``busy_floor``) stops that project's finished workers and counts
  again before it holds.

**Off is off** (AS1b). With ``[fleet] auto_stop_finished = false`` nothing stops a finished
agent on its own: :func:`arm` arms nothing, :func:`check` (a worker an earlier Stop armed)
stops nothing, and :func:`reap_finished` stops and lists nothing unless a person asked
(``asked``, ``fleet reap --finished``), so the watcher's tick, a refused spawn and a busy
project's count, which call it as it is, stop nothing either. ``[watch] auto_stop = false``
still turns the watcher's stops (and its wakes) off by itself. A parked agent is still woken
when told: waking it stops nothing.
"""

from __future__ import annotations

import contextlib
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from aisquare.core import claude_screen, process_table, selfcli
from aisquare.core.config import FleetSettings, load_config
from aisquare.core.store import ContextStore, Relevance, store_session
from aisquare.core.tmux import TmuxError
from aisquare.models import (
    CLOSED_STATUSES,
    FleetAgent,
    FleetAgentStatus,
    ProjectInfo,
    TeamEvent,
    TeamSession,
    TeamTask,
)
from aisquare.services import managers
from aisquare.services.captain import screen

ACTOR = "auto-stop"
"""The ``actor`` of an auto-stop's ``agent_exited`` (P1 WS-2)."""
_NEVER = frozenset({"manager", "bossman", "captain"})
_REVIEW_ROLES = frozenset({"tester", "runner", "reviewer", "ui-tester"})
_SETTLE = 5.0
"""Seconds the worker waits past the idle window, so the idle clause holds when it asks."""
OFF = "auto_stop_finished is off"
"""Why :func:`arm` and :func:`check` stop nothing with ``[fleet] auto_stop_finished = false``
(AS1b)."""
VERDICT_KINDS = frozenset({"result", "task_reopened"})
"""A checking agent's last word on a task (AS1): its ``result`` (PASS or FAIL), or the ``task
reopen`` its FAIL sends the task back with."""
_WAKE_PAGE = 200
"""Lines :func:`_first_past` reads at a time, paging to the board's end."""

_sleep: Callable[[float], None] = time.sleep
_read_ps: process_table.Reader | None = None
"""How :func:`running_refusal` reads the process table: ``None`` is the one ``ps`` read
(``process_table.ps_text``); a test's fake otherwise."""
_clock: Callable[[], float] = time.monotonic
LISTING_FOR = 5.0
"""Seconds one pass's process listing (:class:`Listing`) answers for: a pass whose stops took
longer reads the table again for the candidates after them."""


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _settings() -> FleetSettings:
    return load_config().fleet


def arm_key(session_id: str) -> str:
    """The token of the agent's latest Stop: an earlier Stop's worker stands down."""
    return f"autostop:{session_id}"


@dataclass(frozen=True)
class Verdict:
    """What :func:`finished` found: ``reason`` says why it has finished, or ``blocked`` the
    first condition that keeps it."""

    agent: FleetAgent
    reason: str | None
    blocked: str | None
    tasks: tuple[str, ...] = ()
    """The open tasks it holds (a coder's, in review): what its park keeps (AS1), and whose
    reopen wakes it. Not the task a tester or a reviewer was spawned for: a reopen of that
    is the coder's to answer."""
    on: str | None = None
    """The task it finished on, which the list names while it is parked (AR1): its own, or for
    one with none, the task its result was about."""

    @property
    def finished(self) -> bool:
        return self.reason is not None


def _role(agent: FleetAgent) -> str:
    from aisquare.services.team import base_role  # lazy: team imports fleet

    return base_role(agent.role)


def never_stopped(agent: FleetAgent) -> bool:
    """Whether auto-stop never ends ``agent``, whatever it is told: a manager, the captain."""
    return _role(agent) in _NEVER


def _called(agent: FleetAgent) -> tuple[str, frozenset[str]]:
    """The label and the roles a line may address ``agent`` by, as they are compared."""
    names = (agent.role, _role(agent))
    return (
        agent.label.strip().lower(),
        frozenset(name.strip().lower() for name in names if name and name.strip()),
    )


def _is_to(event: TeamEvent, label: str, roles: Collection[str]) -> bool:
    """Whether ``event`` is addressed to the agent ``label``, of ``roles``: the one rule for what
    keeps an idle agent (:func:`finished`) and what wakes a parked one (:class:`_Ears`).
    Anything to its label; to its role, what ``note --to`` writes, of every kind
    (``team.NOTE_KINDS``): counted as a plain note alone, a question to the role was left
    unread by the agent it stopped, and woke no one. A task added for its own label is for it.
    One added for the role is the manager's to hand out (:func:`_queued` asks what its own cycle
    would take), also where an agent is labelled as its role is and the two read the same: it
    kept every coder in review, and woke every parked agent of the role."""
    from aisquare.services.team import NOTE_KINDS  # lazy: team imports fleet

    to = (event.to_role or "").strip().lower()
    if to in roles:
        return event.kind in NOTE_KINDS or (to == label and event.kind != "task_added")
    return to == label


def _first_past(
    store: ContextStore,
    board: str,
    cursor: int,
    relevant: Relevance,
    said: Callable[[TeamEvent], str | None],
    reads: tuple[str, ...] | None = None,
) -> str | None:
    """What ``said`` says of the first line past ``cursor`` it says anything of, among those
    ``relevant`` keeps, on the boards of ``reads`` (``managers.Seat.reads``), paging to the
    board's end."""
    while True:
        page = store.events_since(
            board, cursor, relevant=relevant, managers=reads, closed_boards=False, limit=_WAKE_PAGE
        )
        for event in page:
            why = said(event)
            if why is not None:
                return why
        if len(page) < _WAKE_PAGE:
            return None
        cursor = page[-1].seq


def _turned_since_its_wake(store: ContextStore, agent: FleetAgent, session: TeamSession) -> bool:
    """Whether a wake brought ``agent`` back (``fleet.AUTO_WOKEN``) and it has had a prompt
    since: with its state read ``waiting``, that turn has ended."""
    from aisquare.services import fleet  # lazy: fleet imports this module

    return (
        session.prompted_at is not None
        and session.prompted_at >= agent.created_at
        and store.get_meta(f"{fleet.AUTO_WOKEN}{agent.id}") is not None
    )


def finished(
    status: FleetAgentStatus,
    store: ContextStore,
    settings: FleetSettings,
    *,
    idle: bool = True,
    now: datetime | None = None,
) -> Verdict:
    """Whether the agent ``status`` lists has finished (see the module), and why.

    ``idle=False`` leaves the idle clause out: what the Stop asks before it arms a worker
    that will ask everything again once the window has passed.
    """
    agent = status.agent
    now = now or _now()

    def keep(why: str) -> Verdict:
        return Verdict(agent, None, why)

    role = _role(agent)
    if role in _NEVER or role not in settings.auto_stop_roles:
        return keep(f"{role} is not in auto_stop_roles")
    if agent.ended_at is not None:
        return keep("it has ended")
    if status.state != "waiting":
        return keep(f"it reads {status.state}")
    session = status.session
    if session is None or agent.session_id is None:
        return keep("it has no board session")
    window = timedelta(minutes=settings.auto_stop_idle_minutes)
    if idle and now - session.last_seen_at < window:
        return keep(f"its last turn ended under {settings.auto_stop_idle_minutes:g} min ago")
    tasks = store.team_tasks(session.project_id)
    held = [task for task in tasks if task.claimed_by == session.id]
    working = [task for task in held if task.status not in CLOSED_STATUSES | {"review"}]
    if working:
        # A claim on a task in review is its handed-off work, parked with it (AS1): any other
        # is work it has not handed off.
        return keep(f"it holds a claim on #{working[0].number} ({working[0].status})")
    from aisquare.services import retire  # lazy: it imports this module

    # A close takes the task off a running agent's row, which then read as spawned for none: a
    # coder, which writes no result, was never finished. One closed as merged still counts (AR1).
    task_id = agent.task_id or (None if held else retire.merged_under(store, agent))
    spawned = (
        next((task for task in tasks if task.id == task_id), None) if task_id is not None else None
    )
    if task_id is not None and spawned is None:
        return keep("the task it was spawned for is still open")
    own = spawned or (held[0] if held else None)
    kept = tuple(task.id for task in held if task.status not in CLOSED_STATUSES)
    on = own.id if own is not None else None
    if own is not None:
        reason = _handed_off(store, session, agent, own)
        if reason is None:
            if own is spawned:
                return keep("the task it was spawned for is still open")
            return keep(f"its task #{own.number} is {own.status}")
    else:
        # Its own newest result, however many lines the board took since (AS2): a look at the
        # board's newest 200 lines missed one written before them, and kept it.
        wrote = store.filtered_events(
            session.project_id, session_id=session.id, kind="result", limit=1
        )
        if wrote and wrote[-1].created_at >= agent.created_at:
            reason, on = "it posted its result", wrote[-1].task_id
        elif _turned_since_its_wake(store, agent, session):
            # Its result from before the wake stands (AS3): with no task to close, only a new
            # one would ever have freed its seat.
            reason = "it had finished before it was woken, and has had its turn since"
        else:
            return keep("it has written no result since it was spawned")
    label, roles = _called(agent)
    seat = managers.seat_of(store, agent.session_id, row=agent)
    # Only the lines addressed to it, asked of the query itself (AS2), as :func:`waiting_for`
    # asks for what wakes it: the oldest of them past its cursor, however far behind it sits.
    # The oldest 200 lines past the cursor were read before: a line to it behind them was
    # missed, and it was stopped with that line unread.
    unread = _first_past(
        store,
        session.project_id,
        session.cursor,
        Relevance(names=tuple(sorted(roles | {label})), decisions=False),
        lambda event: (
            f"a {event.kind} addressed to it is unread (#{event.seq})"
            if _is_to(event, label, roles)
            else None
        ),
        seat.reads if seat is not None else None,
    )
    if unread is not None:
        return keep(unread)
    pool = seat.works if seat is not None else None
    if agent.task_id is None and own is None and _queued(store, session.project_id, role, pool):
        return keep(f"a task is queued that a {role} would take")
    return Verdict(agent, reason, None, tuple(dict.fromkeys(kept)), on)


def _handed_off(
    store: ContextStore, session: TeamSession, agent: FleetAgent, task: TeamTask
) -> str | None:
    """How the agent handed ``task`` off (AS1), or ``None`` while it has not: the task is
    closed; it is in review and the agent is its coder (it ran ``task review`` and holds it);
    or the agent's newest line on it is its verdict (:data:`VERDICT_KINDS`), written since
    the agent was started."""
    if task.status in CLOSED_STATUSES:
        return f"its task #{task.number} is {task.status}"
    if task.status == "review" and task.claimed_by == session.id:
        return f"its task #{task.number} is in review, handed off by it"
    # A verdict written before this row started is not one (AS2, NIT 5 of the AS1 review): a
    # tester restarted, or woken by a note to it, keeps its seat until it gives its verdict
    # again or its task closes; one with no task has neither, and is bounded by its turn
    # (AS3, :func:`finished`). Deliberately: whatever reached it after its verdict (a delta
    # to check, a question about what it found) is the work it was started for, and nothing
    # here can tell that a turn answered it. Holding a seat is the safe side of that doubt;
    # a stop on the other side would end a second check half-way.
    lines = store.filtered_events(
        session.project_id, session_id=session.id, task_id=task.id, limit=1
    )
    newest = lines[-1] if lines else None
    if (
        newest is not None
        and newest.kind in VERDICT_KINDS
        and newest.created_at >= agent.created_at
    ):
        return f"it posted its verdict on #{task.number}"
    return None


def _queued(
    store: ContextStore, project_id: str, role: str, pool: tuple[str, ...] | None = None
) -> bool:
    """Whether ``task next`` would hand a task-less ``role`` something: the review pool for a
    checking role, its role's ready tasks for any other; on the boards of ``pool``
    (``managers.Seat.works``)."""
    if role in _REVIEW_ROLES:
        return store.next_task(project_id, status="review", managers=pool) is not None
    if role == "validator":
        return False  # it gates once, when it is spawned
    return store.next_task(project_id, role=role, managers=pool) is not None


def pane_refusal(agent: FleetAgent, lines: Sequence[str] | None = None) -> str | None:
    """Why ``agent``'s pane is not an idle prompt with an empty input box, or ``None``: the
    last check before a stop, so a human's half-typed draft is never killed with it. Then
    P0-W2's typing lease (:func:`delivery.human_typing`, the guard's other half), which adds
    someone typing into the pane in ``asq`` within ``[fleet] draft_quiet_seconds``: a draft
    the box reader cannot see, or a key between two reads (W1b's owner call 6). ``lines`` is
    the pane as the caller captured it; ``None`` captures it here."""
    from aisquare.services import delivery, fleet  # lazy: fleet imports this module

    try:
        srv = fleet.server_of(agent)
        if lines is None:
            lines = srv.capture(agent.pane_id).lines
    except (TmuxError, OSError) as exc:
        return f"tmux would not show its pane ({exc})"
    # By the pane's own agent (`screen.ready`: its input drawn, idle and empty where it reads
    # one).
    if not screen.ready(agent, lines):
        # Its box in Claude Code's shell mode (a draft there is the owner's command), under a
        # mark no reader knows, or not found, said as what it is (GS1).
        return screen.input_unsafe(agent, lines) or "it is not idle at its prompt"
    # A draft Claude Code's box holds is named before someone typing, which the guard asks
    # first: a pane that shows both is a draft, as 0.9.0 said (review r23 of #113, nit).
    if claude_screen.composer_text(lines):
        return "a draft is in its input box"
    # The box is read from the lines above; what only the lease shows is asked of it alone,
    # so the pane is captured once, not again by the guard for the same box (r24 12).
    try:
        if delivery.human_typing(srv, agent.pane_id, quiet=fleet.settings().draft_quiet_seconds):
            return "someone is typing in its pane"
    except (TmuxError, OSError) as exc:
        return f"tmux would not show its pane ({exc})"
    return None


class Listing:
    """The process table one pass asks of every candidate it looks at (AS2): read once, by the
    first candidate that gets as far as :func:`running_refusal`, and shared by the rest. A
    pass ran ``ps -A`` once per candidate.

    Read again once it is older than :data:`LISTING_FOR`: each candidate's own clauses (its
    state, its idle window, its footer's background count, its input box) are read as it is
    looked at, and a stop of the candidate before it takes seconds, so the table is kept
    within that bound of them. A read that failed is kept as long as one that worked: every
    candidate it answers for is kept (fail closed), and ``ps`` is not run again for each."""

    def __init__(self) -> None:
        self._table: process_table.Table | None = None
        self._read_at: float | None = None

    def table(self) -> process_table.Table | None:
        """The table as last read, or read now when there is none or it is too old."""
        now = _clock()
        if self._read_at is None or now - self._read_at > LISTING_FOR:
            self._table = process_table.read(_read_ps)
            self._read_at = now
        return self._table


def running_refusal(
    agent: FleetAgent, lines: Sequence[str] | None, listing: Listing | None = None
) -> str | None:
    """Why ``agent`` still has work of its own running, which its stop would kill, or ``None``
    (AS1): ``services.fleet_top.own_work_running``, the one predicate power saver asks too,
    on ``lines`` (its pane as captured, ``None`` when it was not) and the process table, its
    pane's tree in it. ``listing`` is the pass's one read of the table (:class:`Listing`);
    ``None`` reads it here. Fail closed: a screen, a pane pid or a process table that cannot
    be read keeps it, and says so."""
    from aisquare.services import fleet, fleet_top  # lazy: fleet imports this module

    try:
        root = fleet.server_of(agent).pane_pid(agent.pane_id)
    except (TmuxError, OSError):
        root = None
    table = (listing or Listing()).table()
    why = fleet_top.own_work_running(agent, root=root, table=table, lines=lines)
    return None if why is None else f"work of its own may be running: {why}"


def _pane_idle_since(agent: FleetAgent) -> datetime | None:
    from aisquare.services import fleet

    try:
        facts = fleet.server_of(agent).pane_facts(agent.pane_id)
    except (TmuxError, OSError):
        return None
    return None if facts is None else facts.last_output


def _stop(project: ProjectInfo, verdict: Verdict) -> bool:
    """Park the finished agent (AS1, ``fleet.pause_agent``'s ``finished``): stopped,
    ``actor=auto-stop``, nudging nobody, its claims, label, worktree and session kept, and
    woken when told. ``False`` when it was no longer there to stop."""
    from aisquare.services import fleet

    try:
        fleet.pause_agent(
            project,
            verdict.agent.label,
            agent_id=verdict.agent.id,
            actor=ACTOR,
            finished=verdict.reason,
            tasks=verdict.tasks,
            on=verdict.on,
        )
    except fleet.FleetError:
        return False
    return True


def _decide(
    status: FleetAgentStatus, settings: FleetSettings, listing: Listing | None = None
) -> Verdict:
    """:func:`finished`, then the pane's own clauses: its last output as old as the idle
    window, an empty input box, and nothing of its own running (:func:`running_refusal`, on
    ``listing``, the pass's process table), all from one capture of the pane."""
    from aisquare.services import fleet

    with store_session() as store:
        verdict = finished(status, store, settings)
    if not verdict.finished:
        return verdict
    agent = status.agent
    window = timedelta(minutes=settings.auto_stop_idle_minutes)
    printed = _pane_idle_since(agent)
    if printed is not None and _now() - printed < window:
        return Verdict(agent, None, "its pane printed within the idle window")
    try:
        lines: list[str] = fleet.server_of(agent).capture(agent.pane_id).lines
    except (TmuxError, OSError) as exc:
        return Verdict(agent, None, f"tmux would not show its pane ({exc})")
    why = pane_refusal(agent, lines) or running_refusal(agent, lines, listing)
    if why is not None:
        return Verdict(agent, None, why)
    return verdict


# --- (a) its Stop -------------------------------------------------------------------------


def arm(session_id: str, *, detach: Callable[[list[str]], None]) -> str | None:
    """From the Stop hook: start the worker for a fleet agent that may have finished. Returns
    why not (for the caller's log), or ``None`` when the worker was started.

    Every Stop of an auto-stoppable agent writes a new token, whether it arms or not: the
    worker an earlier turn started stands down."""
    settings = _settings()
    if not settings.auto_stop_finished:
        return OFF
    from aisquare.services import fleet

    with store_session() as store:
        agent = store.fleet_agent_for_session(session_id)
        if agent is None or agent.ended_at is not None:
            return "not a live fleet agent"
        if _role(agent) in _NEVER or _role(agent) not in settings.auto_stop_roles:
            return f"{agent.role} is not in auto_stop_roles"
        token = uuid.uuid4().hex
        store.set_meta(arm_key(session_id), token)
    status = fleet.status_of(agent)
    with store_session() as store:
        verdict = finished(status, store, settings, idle=False)
    if not verdict.finished:
        return verdict.blocked
    after = settings.auto_stop_idle_minutes * 60 + _SETTLE
    detach(
        selfcli.argv_for(
            ["--quiet", "hook", "auto-stop", session_id, "--after", f"{after:g}", "--token", token]
        )
    )
    return None


def check(session_id: str, *, after: float, token: str) -> str:
    """The worker (``aisquare hook auto-stop``): sleep ``after`` seconds, then stop the agent
    if its Stop's token is still the latest and it has finished. Returns what happened.

    ``[fleet] auto_stop_finished`` is read again when it wakes: turned off while it slept,
    it stops nothing (AS1b)."""
    from aisquare.services import fleet

    _sleep(after)
    settings = _settings()
    if not settings.auto_stop_finished:
        return f"kept: {OFF}"
    with store_session() as store:
        if store.get_meta(arm_key(session_id)) != token:
            return "a later turn ended since it was armed"
        agent = store.fleet_agent_for_session(session_id)
        project = store.get_project(agent.project_id) if agent is not None else None
    if agent is None or project is None or agent.ended_at is not None:
        return "it has ended"
    verdict = _decide(fleet.status_of(agent), settings)
    if not verdict.finished:
        return f"kept: {verdict.blocked}"
    return "stopped" if _stop(project, verdict) else "it was gone"


# --- (b) fleet reap --finished, and (c) a refused spawn -------------------------------------


@dataclass(frozen=True)
class Finished:
    """One live agent :func:`reap_finished` looked at: its verdict, and whether it was
    stopped."""

    verdict: Verdict
    stopped: bool


def reap_finished(
    projects: Sequence[ProjectInfo],
    *,
    dry_run: bool = False,
    asked: bool = False,
    only: managers.Own | None = None,
) -> list[Finished]:
    """Every live agent of ``projects`` that has finished, stopped unless ``dry_run``. The
    ones kept are listed too, with the condition that keeps them, for ``--dry-run``.

    With ``[fleet] auto_stop_finished = false`` it returns nothing at once, reading no pane
    (AS1b): every automatic caller (the watcher's tick, a refused spawn, a busy project's
    count) calls it as it is, so the flag is read here, where a new caller cannot miss it.
    ``asked`` is a person's own ``fleet reap --finished``, which stops (or lists) what has
    finished whatever the flag says, since they asked for it. ``only``: the agents it looks at,
    as for ``fleet.reap``.

    The process table is read once for the pass (:class:`Listing`), by the first candidate
    that gets that far, not once per candidate (AS2). Which agents are candidates is read from
    each tmux server's one answer for all of them (``fleet.one_answer_per_server``, WT1); each
    candidate's own pane is then asked anew, and that alone decides a stop."""
    from aisquare.services import fleet

    settings = _settings()
    if not (asked or settings.auto_stop_finished):
        return []
    looked: list[tuple[ProjectInfo, FleetAgent, Verdict]] = []
    with fleet.one_answer_per_server():
        for project in projects:
            with store_session() as store:
                agents = store.fleet_agents(project.id, live_only=True)
            for agent in agents:
                if only is not None and not only.has(agent):
                    continue
                if _role(agent) in _NEVER or _role(agent) not in settings.auto_stop_roles:
                    continue
                with contextlib.suppress(fleet.FleetError):
                    status = fleet.status_of(agent)
                    with store_session() as store:
                        looked.append((project, agent, finished(status, store, settings)))
    out: list[Finished] = []
    listing = Listing()
    for project, agent, verdict in looked:
        with contextlib.suppress(fleet.FleetError):
            if verdict.finished:  # by the one answer for all: asked of its own pane, now
                verdict = _decide(fleet.status_of(agent), settings, listing)
            stopped = verdict.finished and not dry_run and _stop(project, verdict)
            out.append(Finished(verdict, stopped))
    return out


def every_project() -> list[ProjectInfo]:
    """The projects with a live fleet agent: where a refused spawn looks for finished
    workers (``max_agents_total`` and memory are the whole machine's)."""
    with store_session() as store:
        ids = {agent.project_id for agent in store.live_fleet_agents()}
        found = [store.get_project(pid) for pid in sorted(ids)]
    return [project for project in found if project is not None]


# --- waking a parked agent (AS1) -----------------------------------------------------------


@dataclass(frozen=True)
class Woken:
    """One parked agent :func:`wake_waiting` found something waiting for: the row it parked,
    what addressed it, and the row its wake started, or why the wake was refused."""

    agent: FleetAgent
    why: str
    started: FleetAgent | None = None
    refused: str | None = None


@dataclass(frozen=True)
class _Ears:
    """What wakes one agent auto-stop parked (:func:`waiting_for`): a line on the board its
    session reads, past that session's cursor, addressed to its label, a note of any kind to
    its role (:func:`_is_to`), or a reopen of a task it held when it was parked, written since
    the park."""

    session: TeamSession
    label: str
    roles: frozenset[str]
    kept: frozenset[str]
    since: datetime
    reads: tuple[str, ...] | None = None
    """The boards it reads, of one of several managers (``managers.Seat.reads``)."""

    @property
    def relevant(self) -> Relevance:
        """The query's own filter: only lines to its label or role, or on a task it kept."""
        return Relevance(
            task_ids=tuple(sorted(self.kept)),
            names=tuple(sorted(self.roles | {self.label})),
            decisions=False,
        )

    def hears(self, event: TeamEvent) -> str | None:
        """Why ``event`` wakes it, or ``None``. A line on another board, or one it read
        before its park, is never one: :func:`wake_for` asks one line of every parked
        agent's ears, whichever board each reads (AS2)."""
        if event.project_id != self.session.project_id or event.seq <= self.session.cursor:
            return None
        if None not in (self.reads, event.manager) and event.manager not in (self.reads or ()):
            return None
        if _is_to(event, self.label, self.roles):
            return f"a {event.kind} addressed to it (#{event.seq})"
        if (
            event.kind == "task_reopened"
            and event.task_id in self.kept
            and event.created_at >= self.since
        ):
            return f"its task was reopened (#{event.seq})"
        return None


def _ears(store: ContextStore, agent: FleetAgent) -> _Ears | None:
    """What wakes ``agent`` (:class:`_Ears`), or ``None`` for a row auto-stop did not park, or
    one with no board session."""
    from aisquare.services import fleet

    park = fleet.auto_parked(store, agent)
    if park is None or agent.session_id is None:
        return None
    session = store.get_session(agent.session_id)
    if session is None:
        return None
    try:
        since = datetime.fromisoformat(str(park.get("at")))
    except ValueError:
        since = agent.ended_at or agent.created_at
    label, roles = _called(agent)
    seat = managers.seat_of(store, agent.session_id, row=agent)
    return _Ears(
        session=session,
        label=label,
        roles=roles,
        kept=frozenset(each for each in park.get("tasks") or () if isinstance(each, str)),
        since=since,
        reads=seat.reads if seat is not None else None,
    )


def waiting_for(store: ContextStore, agent: FleetAgent) -> str | None:
    """What waits on the board for the agent auto-stop parked (``fleet.auto_parked``), or
    ``None``: a line addressed to its label past its session's cursor (a note, a ``fleet
    tell`` whose wake was refused), a note addressed to its role, or a reopen of a task it held
    when it was parked (its coder's, a FAIL sending it back), written since the park
    (:class:`_Ears`). ``None`` for a row that is not parked.

    A parked agent's cursor does not move, so the board past it only grows: the query asks
    for those lines alone (addressed to its label or role, or on a task it kept), and pages
    to the end, so no number of other lines ever hides one."""
    ears = _ears(store, agent)
    if ears is None:
        return None
    session = ears.session
    return _first_past(
        store, session.project_id, session.cursor, ears.relevant, ears.hears, ears.reads
    )


def addressed_since(store: ContextStore, agent: FleetAgent, seq: int) -> str | None:
    """The first line past ``seq`` addressed to ``agent`` (:func:`_is_to`), read or not, or
    ``None``: whether it was told anything since (``services.retire``)."""
    session = store.get_session(agent.session_id) if agent.session_id is not None else None
    if session is None:
        return None
    label, roles = _called(agent)
    seat = managers.seat_of(store, agent.session_id, row=agent)
    return _first_past(
        store,
        session.project_id,
        seq,
        Relevance(names=tuple(sorted(roles | {label})), decisions=False),
        lambda event: (
            f"a {event.kind} addressed to it (#{event.seq})"
            if _is_to(event, label, roles)
            else None
        ),
        seat.reads if seat is not None else None,
    )


_Due = tuple[FleetAgent, str, ProjectInfo | None]


def _wake(due: Iterable[_Due], *, spawned_by: str) -> list[Woken]:
    """``fleet.wake_parked`` each of ``due``, the row, why and its project. A wake that fails,
    refused or for any other reason (a store locked past its busy timeout), is reported with
    why and costs the others nothing, as a tell of a parked agent reports it."""
    from aisquare.services import fleet

    out: list[Woken] = []
    for row, why, project in due:
        if project is None:
            continue
        try:
            receipt = fleet.wake_parked(project, row.label, agent_id=row.id, spawned_by=spawned_by)
        except Exception as exc:
            out.append(Woken(row, why, refused=str(exc)))
        else:
            out.append(Woken(row, why, started=receipt.started))
    return out


def _may_wake(store: ContextStore, row: FleetAgent) -> bool:
    """Neither closed (``fleet.wake_refusal``) nor held by the owner's ``fleet pause``
    (``fleet.wake_held``)."""
    from aisquare.services import fleet

    return fleet.wake_refusal(store, row) is None and fleet.wake_held(store, row) is None


def wake_waiting(projects: Iterable[ProjectInfo] | None = None) -> list[Woken]:
    """Wake each agent auto-stop parked that has something waiting for it (:func:`waiting_for`)
    in ``projects``, or in every project: ``fleet.wake_parked``, its session resumed. The
    watcher's tick, after its ``reap --finished``, which so wakes an agent for a line whose
    writer did not wake it at once (:func:`wake_for`: the captain's reopen, a refused wake's
    note). Its wakes are auto-stop's own (``spawned_by`` :data:`ACTOR`): no line's writer asked
    for them. A wake that is refused is reported with why; its message stays on the board, and
    the next call tries again. Never one whose task has closed; none while the owner's ``fleet
    pause`` holds its project (``fleet.wake_held``), which waits unreported until the fleet
    resumes."""
    from aisquare.services import fleet

    with store_session() as store:
        rows = (
            fleet.parked_rows(store)
            if projects is None
            else [row for project in projects for row in fleet.parked_rows(store, project.id)]
        )
        due = [
            (row, why, store.get_project(row.project_id))
            for row in rows
            if _may_wake(store, row)
            for why in [waiting_for(store, row)]
            if why is not None
        ]
    return _wake(due, spawned_by=ACTOR)


def wake_for(seq: int | None) -> list[Woken]:
    """Wake at once the agents auto-stop parked that the board line ``seq``, just written,
    addresses (AS2): a note to the label or the role of one, or a reopen of a task one kept
    (:class:`_Ears`). What ``note`` and ``task reopen`` ask, from the CLI and from the MCP
    server, and Remote's note, once their line is on the board.

    Only the agents that read that line's board: it woke every parked agent of every project
    that anything waited for, with the line's writer as each one's spawner. The writer is the
    spawner (``spawned_by``) of these wakes, which its line asked for: its session, or ``user``
    for a line no session wrote (the owner's shell, the phone). Anything else waiting is the
    watcher's tick's (:func:`wake_waiting`). ``None`` (no line was written) wakes nothing.

    Never raises: the line is on the board, and a wake that fails costs its writer nothing;
    the watcher's next tick tries again."""
    if seq is None:
        return []
    from aisquare.services import fleet

    try:
        with store_session() as store:
            line = store.get_event_by_seq(seq)
            if line is None or not (line.to_role or line.kind == "task_reopened"):
                return []
            due = [
                (row, why, store.get_project(row.project_id))
                for row in fleet.parked_rows(store)
                for ears in [_ears(store, row)]
                if ears is not None
                for why in [ears.hears(line)]
                if why is not None and _may_wake(store, row)
            ]
        return _wake(due, spawned_by=line.session_id or "user")
    except Exception:
        return []


def woken_said(woken: Woken) -> str:
    """One line for a wake :func:`wake_for` or :func:`wake_waiting` made or was refused, for
    ``note``, ``task reopen``, the MCP server and the watcher to print."""
    said = f"{woken.agent.label} had finished and was stopped; {woken.why}"
    if woken.refused is not None:
        return f"{said}, but restarting it was refused ({woken.refused}); it waits on the board"
    return f"{said}: restarted with its session"
