"""Retiring a merged task's agents (AR1).

An agent that has finished is parked (``services.autostop``): it stays in the list and wakes when
told, for the next round of its task. Once the task's work is merged no round comes, and its
coder, reviewer and tester sat there until a person asked for the list to be cleared.

**The one signal is a manager's or a person's word**, ``rlx task done <id> --merged``
(:func:`refuse_unless_its_to_say`). Nothing else says it surely. A pull request that is merged
does not: a task can have two, and its coder is at work on the other. A branch found inside
another remote branch does not either: a pull request stacked on another holds its commits, and
neither is merged. And a tester's ``task done`` comes before the merge.

**Whose agents** (:func:`_agents_on_merged`): those spawned for the task, those that held it, and
those that gave a verdict on it, which a reviewer with no task of its own does.

**In doubt an agent stays, and the board's line says why** (of a dead one that stays, nothing):
one too many in the list is a small thing, one ended too soon loses the next round of its other
task. So one stays that

- is still needed (:func:`_need_of`): it held, was spawned for, was handed or judged another task,
  in whatever session it ran as then, and that task is open, or was closed by a word that did not
  say it is merged (a tester's, before the merge); or it asked something on one that is open; or
  a line addressed to it is unread;
- was given something since (:func:`_given_since`): a prompt, a line addressed to it, a question
  of its own. What the merge ends is the work there was. The merge itself starts no turn of theirs,
  and the line rlx gives an agent that it starts again is nobody's word (:data:`_NOBODYS`).

**When.** The command retires those that are parked (:func:`retire_merged_agents`). One that still
runs is left to finish: the close leaves a mark (:data:`MERGED`), and the watcher's tick
(:func:`retire_waiting_agents`) takes it once auto-stop has parked it. The command looks first
(:data:`_ITS_COMMANDS`), so that it can say who left. A task that is reopened
takes the mark away, and an agent given something since leaves it: it is parked and wakes when
told, like any other. One that rlx starts again meanwhile (a restart, a pause and its resume, a
switch, a revive) is the same agent: the mark waits for it (:func:`_may_be_back`) and goes with it
into a new session where its own does not go along (:func:`_agent_marked`), and what the row before
it was spawned for and judged still counts (:func:`merged_under`). One that died, before the
merge or after it, and that rlx does not bring back, has finished too (:func:`_stays_dead`).

Retired is what ``fleet stop`` of a parked agent does: its row ends, its transcript stays, its
worktree waits for ``fleet reap``, which keeps one that holds work found nowhere else. The
board's line names that work (:class:`Left`). With ``[fleet] auto_stop_finished`` off nothing is
retired, as nothing is parked.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aisquare.core import prompt_origin
from aisquare.core.config import load_config
from aisquare.core.store import FLEET_HELD, FLEET_RETIRED_META, ContextStore, store_session
from aisquare.models import CLOSED_STATUSES, FleetAgent, TeamSession, TeamTask
from aisquare.services import autostop, managers

MERGED = "autostop:merged:"
"""The prefix of the store meta key of a task closed as merged whose agents have not all gone, by
task id (:class:`_Mark`)."""

_HELD_KINDS = frozenset({"task_claimed", "task_review"})
_NOBODYS = frozenset(
    {
        prompt_origin.AGENT_NOTICE,
        prompt_origin.AGENT_CONTINUATION,
        *(prompt_origin.compose_origin(by, prompt_origin.RESTART) for by in prompt_origin.AUTHORS),
    }
)
"""Turns that give an agent nothing: Claude Code's notice that a background job of the agent's own
has ended; a Stop that kept its turn going, with board news read for itself
(``autostop.addressed_since``); and rlx's own line to an agent that it started again, whoever ran
the restart. Not the line of a finished agent's wake: somebody wanted it."""
_TURNS = 50
_ONE_HOOK = timedelta(minutes=1)
"""How far a prompt's stamp may be from the start of the turn it began: one hook writes both."""
_BETWEEN = timedelta(minutes=10)
"""How long after its stop a restart or a switch may still be starting the replacement."""
_ITS_COMMANDS = timedelta(minutes=1)
"""How long the watcher leaves a new close to the command that made it: the watcher's look between
the close and the command's took the agents, and the command had nothing to say."""
_NAMED = 3
"""How many tasks a line names before it counts the rest."""


@dataclass(frozen=True)
class _Mark:
    """What a close as merged leaves: who said it, when, the board's newest line then, the
    sessions still to retire, why the board was told that each of them stays, and whether the
    command that closed it has yet to look."""

    by: str = "user"
    at: datetime | None = None
    seq: int = 0
    agents: tuple[str, ...] = ()
    said: Mapping[str, str] = field(default_factory=dict)
    new: bool = False

    def dumped(self) -> str:
        return json.dumps(
            {
                "by": self.by,
                "at": self.at.isoformat() if self.at is not None else None,
                "seq": self.seq,
                "agents": list(self.agents),
                "said": dict(self.said),
                "new": self.new,
            }
        )


@dataclass(frozen=True)
class _Need:
    """What a parked agent is still needed for besides the merged task; false for nothing."""

    now: str | None = None
    """A task that is open, or a line it has not read."""
    unsaid: tuple[str, ...] = ()
    """The tasks closed by a word that did not say they are merged."""

    def __bool__(self) -> bool:
        return self.now is not None or bool(self.unsaid)

    def __str__(self) -> str:
        if self.now is not None:
            return self.now
        verb = "is" if len(self.unsaid) == 1 else "are"
        return f"{_counted(self.unsaid)} {verb} closed, not said to be merged"


@dataclass(frozen=True)
class StillParked:
    """The agents a close without ``--merged`` left parked, that it would have retired."""

    labels: tuple[str, ...] = ()
    others: tuple[str, ...] = ()
    """The other tasks, closed the same way, that hold some of them as well."""


@dataclass(frozen=True)
class Left:
    """What a retired agent's worktree holds that is nowhere else, in reap's words."""

    label: str
    tree: Path
    why: str


@dataclass(frozen=True)
class Retirement:
    """What :func:`retire_merged_agents` did with the agents of one task."""

    task: TeamTask
    retired: tuple[str, ...] = ()
    gone: tuple[str, ...] = ()
    """``retired`` in words: of one that had died, that too (:func:`_gone_said`)."""
    left: tuple[Left, ...] = ()
    kept: tuple[tuple[str, str], ...] = ()
    """Those that stay: the label, and why."""
    running: tuple[str, ...] = ()
    """Those that have not finished: the watcher's tick retires them once they are parked."""
    off: bool = field(default=False)
    """``[fleet] auto_stop_finished`` is off: nothing is retired."""
    unread: bool = field(default=False)
    """The store could not be read: the watcher's next look retires them."""


def refuse_unless_its_to_say(store: ContextStore, session: TeamSession | None) -> None:
    """Raise :class:`managers.ManagersWord` unless ``session`` is a manager's, or none is named
    and a person runs the command: ``--merged`` ends agents, and a tester or a coder says done
    before the merge. An agent is one whatever became of its row (a parked tester's read as
    nobody's), whether the fleet started it or a person did in a terminal
    (``team.read_by_an_agent``); a numbered seat (``manager2``) is one like any other
    (``FleetAgent.is_manager``)."""
    from aisquare.services import team

    if session is not None:
        row = managers.acting(store, session.id)
        says = row.is_manager if row is not None else session.role == "manager"
    else:
        says = not team.read_by_an_agent()
    if not says:
        raise managers.ManagersWord(
            "only a manager or a person says that a task is merged, since that ends its agents: "
            "say done without --merged, or send it to review"
        )


def retirement_payload(done: Retirement) -> dict[str, object]:
    """``done`` for ``task done --merged --json``."""
    return {
        "agents": list(done.retired),
        "left_work": [
            {"label": each.label, "worktree": str(each.tree), "why": each.why} for each in done.left
        ],
        "kept": [{"label": label, "why": why} for label, why in done.kept],
        "still_running": list(done.running),
        "auto_stop_off": done.off,
        "unread": done.unread,
    }


def note_merged(store: ContextStore, task: TeamTask, by: str | None) -> None:
    """Leave the mark that ``task``, just closed by the session ``by``, is merged, naming the
    agents on it now. After the close's own line, which has the word: a look in between found a
    mark with no word to it, and took it for a second round's."""
    if not _retiring_is_on():
        return
    agents = tuple(row.session_id for row in _agents_on_merged(store, task, by) if row.session_id)
    if agents:
        seq = store.latest_seq(task.project_id)
        mark = _Mark(by or "user", datetime.now(UTC), seq, agents, new=True)
        store.set_meta(f"{MERGED}{task.id}", mark.dumped())


def still_parked(task: TeamTask, session_ref: str | None) -> StillParked:
    """The agents parked on ``task``, closed without ``--merged``, that it would have retired:
    for a caller who may say it, else none. Never raises: the close is done."""
    if not _retiring_is_on():
        return StillParked()
    from aisquare.services import fleet, team

    try:
        with store_session() as store:
            session = team._resolve_session(store, session_ref)
            refuse_unless_its_to_say(store, session)
            needs = {
                row.label: _need_of(store, row, task)
                for row in _agents_on_merged(
                    store, task, session.id if session is not None else None
                )
                if fleet.auto_parked(store, row) is not None
            }
    except Exception:
        return StillParked()
    left = {label: need for label, need in needs.items() if need.now is None}
    others = dict.fromkeys(name for need in left.values() for name in need.unsaid)
    return StillParked(tuple(left), tuple(others))


def still_parked_said(parked: StillParked) -> str:
    """``parked`` for who closed the task: a close that may have meant a merge."""
    if len(parked.labels) == 1:
        said = "1 agent of it is still parked; --merged retires it"
    else:
        said = f"{len(parked.labels)} agents of it are still parked; --merged retires them"
    if not parked.others:
        return said
    verb = "is" if len(parked.others) == 1 else "are"
    return f"{said}, once {_counted(parked.others)} {verb} said to be merged too"


def retire_merged_agents(task: TeamTask) -> Retirement:
    """End the parked agents of ``task``, which :func:`note_merged` marked, and say it on its
    board in one line, with those that stay and why, each reason once. Never raises: the task is
    closed either way."""
    if not _retiring_is_on():
        return Retirement(task, off=True)
    from aisquare.services import fleet

    retired: list[FleetAgent] = []
    cleared: list[FleetAgent] = []
    kept: list[tuple[str, str]] = []
    news: list[tuple[str, str]] = []
    running: list[str] = []
    waiting: list[str] = []
    said: dict[str, str] = {}
    try:
        with store_session() as store:
            mark = _read_merged_mark(store.get_meta(f"{MERGED}{task.id}"))
    except Exception:  # locked: the mark is there, and the next tick looks
        return Retirement(task, unread=True)
    for session_id in mark.agents:
        try:
            with store_session() as store:
                row, ran, moved_on = _agent_marked(store, session_id)
                if row is None:
                    continue
                runs_as = ran[-1]
                parked = fleet.auto_parked(store, row) is not None
                project = store.get_project(row.project_id)
                if project is None:
                    continue
                ended = row.ended_at is not None and not parked
                dead = ended and _stays_dead(store, row)
                need = _need_of(store, row, task) if parked or dead else _Need()
                asked = not need and (dead or not ended)
                since = (moved_on or _given_since(store, row, mark, ran)) if asked else None
                if ended and (not dead or need or since is not None):
                    if _may_be_back(store, row):
                        waiting.append(session_id)  # what it was told in it is not read yet
                    continue  # else stopped or reaped since: nothing of it is in the list
            why, stays = (str(need), True) if need else (since, False)
            if why is None and row.id in fleet.running_unlisted([row]):
                # Parked by these files, and at work in a window from before them (HM1): that
                # one is closed only by its person, asked about it.
                why, stays = f"it {fleet.RUNS_UNLISTED_DETAIL}", True
            if why is not None:
                kept.append((row.label, why))
                if mark.said.get(session_id) != why:
                    news.append((row.label, why))
                if stays:
                    waiting.append(runs_as)
                    said[runs_as] = why
                continue
            if not parked and not dead:
                running.append(row.label)
                waiting.append(runs_as)
                continue
            stopped = fleet.stop(
                project,
                row.label,
                agent_id=row.id,
                actor=mark.by,
                reason=f"{_merged_task_name(task)} is merged",
                nudge=False,
                live_only=False,
            )
            # With no window of it left, a dead one had gone from the list before.
            (cleared if dead and stopped.marked_only else retired).append(row)
        except Exception:  # woken, stopped or locked meanwhile: the next tick looks again
            waiting.append(session_id)
    with contextlib.suppress(Exception), store_session() as store:
        if waiting:
            still = replace(mark, agents=tuple(waiting), said=said, new=False)
            if still != mark:  # looked at every minute, for as long as one of them stays
                store.set_meta(f"{MERGED}{task.id}", still.dumped())
        else:
            store.delete_meta(f"{MERGED}{task.id}")
    left = tuple(found for row in (*retired, *cleared) if (found := _work_left_by(row)) is not None)
    gone = tuple(_gone_said(row) for row in retired)
    if gone or news or left:
        _say_retired(task, gone, news, left)
    labels = tuple(row.label for row in retired)
    return Retirement(task, labels, gone, left, tuple(kept), tuple(running))


def retire_waiting_agents() -> list[Retirement]:
    """The watcher's tick: every task closed as merged some of whose agents are still there. One
    reopened since is not merged any more, closed again or not, and its mark goes. One closed
    just now is its command's to look at first."""
    if not _retiring_is_on():
        return []
    with store_session() as store:
        due: list[TeamTask] = []
        for key, raw in store.list_meta(MERGED).items():
            task = store.get_task(key.removeprefix(MERGED))
            if task is None or not _is_merged(store, task):
                store.delete_meta(key)
                continue
            mark = _read_merged_mark(raw)
            if mark.new and mark.at is not None and abs(_now() - mark.at) < _ITS_COMMANDS:
                continue
            due.append(task)
    return [retire_merged_agents(task) for task in due]


def retirement_said(done: Retirement) -> list[str]:
    """``done`` for the person or manager who closed the task, a line each."""
    if done.off:
        return ["auto-stop is off: its agents stay until you stop them"]
    if done.unread:
        return ["its agents could not be looked at: the watcher retires them in a minute or two"]
    lines = []
    if done.retired:
        lines.append(f"retired {', '.join(done.gone)}: {_merged_task_name(done.task)} is merged")
    lines += [_work_left_said(left) for left in done.left]
    lines += [f"kept {label}: {why}" for label, why in done.kept]
    if done.running:
        lines.append(f"still running, retired once finished: {', '.join(done.running)}")
    return lines


def _now() -> datetime:
    """The clock an ended row's age and a mark's are read by (a test's fake one)."""
    return datetime.now(UTC)


def _may_be_back(store: ContextStore, row: FleetAgent) -> bool:
    """Whether the ended ``row`` may yet be started again in its session: ``fleet pause`` holds
    it, it died, or a restart or a switch stopped it and is starting its replacement, or could
    not. Any other stop is announced on the board, and ends it."""
    from aisquare.services import fleet

    if row.ended_at is None or row.paused_at is not None:
        return True
    within = fleet.DEAD_RESTART_WITHIN
    if row.ended_by == "stopped" and not fleet._replacement_failed(store, row):
        within = _BETWEEN
        if row.session_id is None or store.newest_session_event(
            fleet.board_of_row(row), row.session_id, "agent_exited", since=row.ended_at
        ):
            return False
    return _now() - row.ended_at <= within


def _stays_dead(store: ContextStore, row: FleetAgent) -> bool:
    """Whether the ended ``row`` died and is listed so until somebody takes it off: no look of
    rlx's brings it back (``services.revive``), no other agent has its label, and its window runs
    nothing. What it was at is merged, so there is nothing for it to come back to. Not one that
    died as it was started: its row keeps the reason, which is a person's to put right, and the
    one-model switch moves no other agent to where that one could not start."""
    from aisquare.services import delivery, fleet, one_model, revive

    if row.ended_by != "died" or row.paused_at is not None:
        return False
    if revive.may_come_back(store, row, _now()):
        return False
    if one_model._never_came_up(store, row) or delivery.failed_start(row.id) is not None:
        return False
    head = store.fleet_agent_by_label(row.project_id, row.label, live_only=False)
    if head is None or head.id != row.id:
        return False
    placed = fleet.resolve_place(row)
    return isinstance(placed, fleet.Placed) and not fleet._pane_alive(placed.pane)


def _retiring_is_on() -> bool:
    return load_config().fleet.auto_stop_finished


def merged_under(store: ContextStore, row: FleetAgent) -> str | None:
    """The task closed as merged while ``row`` ran, which it was spawned for or had claimed, and
    the last thing it was given: ``autostop.finished`` takes it for handed off, where no row
    names it any more. For a ``row`` that rlx started after the close, one it had judged as well:
    its verdict stands under the row before it, where ``finished`` does not look. ``None`` for one
    given something since, or handed another task to check that is still open: auto-stop's own
    rules say when that one has finished."""
    for key, raw in store.list_meta(MERGED).items():
        mark = _read_merged_mark(raw)
        if row.session_id is None or row.session_id not in mark.agents:
            continue
        task = store.get_task(key.removeprefix(MERGED))
        if task is None or not _is_merged(store, task):
            continue
        sessions = store.sessions_of_fleet_agent(row.id)
        again = mark.at is not None and row.created_at > mark.at
        kinds = _HELD_KINDS | autostop.VERDICT_KINDS if again else _HELD_KINDS
        if task.id != _spawned_for_closed(store, row) and task.id not in {
            each for each, _ in store.tasks_written_to(task.project_id, sessions, kinds)
        }:
            continue
        if _given_since(store, row, mark, [row.session_id]) is None and not _checks_another(
            store, sessions, task
        ):
            return task.id
    return None


def _checks_another(store: ContextStore, sessions: Sequence[str], merged: TeamTask) -> bool:
    """Whether ``task next`` handed one of ``sessions`` a task to check that is still open. A
    checker claims none, so that record is all there is until its verdict."""
    handed = {each for session_id in sessions for each in store.checking(session_id)}
    found = [store.get_task(each) for each in handed - {merged.id}]
    return any(task is not None and task.status not in CLOSED_STATUSES for task in found)


def _is_merged(store: ContextStore, task: TeamTask) -> bool:
    return task.status == "done" and bool(store.tasks_said_merged(task.project_id, [task.id]))


def _given_since(
    store: ContextStore, row: FleetAgent, mark: _Mark, ran: Sequence[str]
) -> str | None:
    """What ``row`` was given after the close that left ``mark``, or asked, in the sessions
    ``ran``, or ``None``: all that the merge ends is the work there was. A prompt is known by the
    session's stamp. A note read at the end of a turn, which goes on with it, leaves none: the
    lines addressed to it are asked for too. A running agent whose session is not on the board has
    not begun."""
    sessions = [store.get_session(each) for each in ran]
    if mark.at is None or (None in sessions and row.ended_at is not None):
        return "what it was given since the merge cannot be read"
    for session in sessions:
        if (
            session is not None
            and session.prompted_at is not None
            and session.prompted_at > mark.at
            and not _only_nobodys_turns(store, session.id, mark.at, session.prompted_at)
        ):
            return "it was given something to do after the merge"
    line = autostop.addressed_since(store, row, mark.seq)
    if line is not None:
        return f"{line} came after the merge"
    for session in sessions:
        asked = session and store.filtered_events(
            session.project_id, session_id=session.id, since_seq=mark.seq, kind="question", limit=1
        )
        if asked:
            return f"it asked something after the merge (#{asked[0].seq})"
    return None


def _only_nobodys_turns(
    store: ContextStore, session_id: str, since: datetime, prompted: datetime
) -> bool:
    """Whether every turn since ``since``, up to the one that ``prompted`` began, is one that
    gave the agent nothing (:data:`_NOBODYS`). No for a turn that was not recorded."""
    turns = store.turn_metrics(session_id=session_id, limit=_TURNS)  # the newest first
    began = [turn for turn in turns if turn.started_at > since]
    if not began or len(began) == _TURNS or prompted - began[0].started_at > _ONE_HOOK:
        return False
    return all(turn.origin in _NOBODYS for turn in began)


def _counted(names: Sequence[str]) -> str:
    """``#2``, ``#2 and #3``, or the first few and how many more."""
    shown = list(names[:_NAMED])
    if len(names) > _NAMED:
        shown.append(f"{len(names) - _NAMED} more")
    return shown[0] if len(shown) == 1 else f"{', '.join(shown[:-1])} and {shown[-1]}"


def _merged_task_name(task: TeamTask) -> str:
    return f"#{task.number}" if task.number is not None else task.id


def _read_merged_mark(raw: str | None) -> _Mark:
    """A mark as it was left; one that names nobody for a torn one, or one with no time: what
    its agents were given since cannot be told, so they stay."""
    try:
        read = json.loads(raw) if raw is not None else {}
        return _Mark(
            str(read.get("by") or "user"),
            datetime.fromisoformat(read["at"]),
            int(read["seq"]),
            tuple(str(each) for each in read.get("agents") or ()),
            {str(session): str(why) for session, why in (read.get("said") or {}).items()},
            read.get("new") is True,
        )
    except (ValueError, AttributeError, TypeError, KeyError):
        return _Mark()


def _agent_marked(
    store: ContextStore, session_id: str
) -> tuple[FleetAgent | None, list[str], str | None]:
    """The agent a mark names by ``session_id``; the sessions it has run as from that one on, as
    rlx started it again; and what it did where it left the last of them by itself: a ``/clear``
    begins another conversation."""
    from aisquare.services import fleet

    ran = [session_id]
    while True:
        row = store.last_fleet_agent_for_session(ran[-1])
        if row is not None and (row.ended_at is None or fleet.auto_parked(store, row) is not None):
            return row, ran, None
        held = store.get_meta(f"{FLEET_HELD}{ran[-1]}")
        moved = store.get_fleet_agent(held) if held is not None else None
        if moved is None or moved.session_id is None or moved.session_id in ran:
            return row, ran, None
        if not _rlx_moved(store, moved, ran[-1]):
            return moved, ran, "it began a new conversation after the merge"
        ran.append(moved.session_id)


def _rlx_moved(store: ContextStore, row: FleetAgent, left: str) -> bool:
    """Whether it was rlx that brought ``row`` from the session ``left`` to its own, starting it in
    the place of the row that ran there: afresh, on another agent, or on a copy of the conversation
    where an account cannot open another's. Its launch says so, whatever the agent
    (``LaunchSpec.took_over``). No where the row has left another session since, by itself."""
    if row.launch_spec is None or row.launch_spec.took_over != left:
        return False
    others = set(store.sessions_of_fleet_agent(row.id)) - {left, row.session_id}
    return all(store.get_meta(f"{FLEET_HELD}{each}") != row.id for each in others)


def _agents_on_merged(store: ContextStore, task: TeamTask, by: str | None) -> list[FleetAgent]:
    """The agents that work on ``task``, running, parked or dead (:func:`_lately_died`): spawned
    for it, or by what they did there. A running one's row no longer names a task that has closed;
    the close kept that. Of a project's several managers, ``by`` ends its own agents alone, as any
    of its commands does (:func:`managers.own_agents`)."""
    from aisquare.services import fleet

    only = managers.own_agents(store, by)
    found = {}
    for row in [*store.live_fleet_agents(), *fleet.parked_rows(store), *_lately_died(store)]:
        if row.session_id is None or fleet.board_of_row(row) != task.project_id:
            continue
        if autostop.never_stopped(row) or (only is not None and not only.has(row)):
            continue
        its = _tasks_of(store, row)
        if task.id in its.named | its.held | its.judged:
            found[row.id] = row
    return list(found.values())


def _lately_died(store: ContextStore) -> list[FleetAgent]:
    """The agents that died and that the list may still show: each label's newest row, for as long
    as it shows a dead one's window (``fleet.RECENTLY_ENDED``)."""
    from aisquare.services import fleet

    since = _now() - fleet.RECENTLY_ENDED
    return [
        row
        for row in store.fleet_label_heads()
        if row.ended_by == "died"
        and row.paused_at is None
        and row.ended_at is not None
        and row.ended_at >= since
    ]


def _spawned_for_closed(store: ContextStore, row: FleetAgent) -> str | None:
    """The task that closed while ``row``, which was spawned for it, ran, or while the row did
    that it replaces (``fleet._respawn`` hands the record on)."""
    raw = store.get_meta(f"{FLEET_RETIRED_META}{row.id}")
    try:
        return str(json.loads(raw)["task"]) if raw is not None else None
    except (ValueError, KeyError, TypeError):
        return None


@dataclass(frozen=True)
class _Tasks:
    """The tasks an agent has to do with, by id, as any session it has run as: a ``/clear`` moves
    its claims to the new one, not what it wrote."""

    sessions: tuple[str, ...]
    named: frozenset[str]
    """By its own record: it was spawned for them, held them when it was parked, or was handed
    them to check."""
    held: frozenset[str]
    judged: frozenset[str]
    asked: frozenset[str]
    """Those it asked something on: no work of its own, but the answer is for it."""


def _tasks_of(store: ContextStore, row: FleetAgent) -> _Tasks:
    from aisquare.services import fleet

    park = fleet.auto_parked(store, row) or {}
    sessions = store.sessions_of_fleet_agent(row.id)
    named = {row.task_id, _spawned_for_closed(store, row), *(park.get("tasks") or ())} - {None}
    handed = {each for session_id in sessions for each in store.checking(session_id)}
    kinds = _HELD_KINDS | autostop.VERDICT_KINDS | {"question"}
    wrote = store.tasks_written_to(fleet.board_of_row(row), sessions, kinds)
    return _Tasks(
        tuple(sessions),
        frozenset({str(each) for each in named} | handed),
        frozenset(each for each, kind in wrote if kind in _HELD_KINDS),
        frozenset(each for each, kind in wrote if kind in autostop.VERDICT_KINDS),
        frozenset(each for each, kind in wrote if kind == "question"),
    )


def _on_now(store: ContextStore, row: FleetAgent) -> list[TeamTask]:
    """The tasks ``row`` is on, open or done, by number. One that another agent has claimed since
    is that one's, unless ``row`` judged or was handed it; one it only asked about is no longer
    its concern once closed; a dropped one is nobody's."""
    its = _tasks_of(store, row)
    found = []
    for task_id in its.named | its.held | its.judged | its.asked:
        task = store.get_task(task_id)
        if task is None or task.status == "dropped":
            continue
        if (
            task.id in its.named | its.judged
            or (task.id in its.held and task.claimed_by in (None, *its.sessions))
            or (task.id in its.asked and task.status not in CLOSED_STATUSES)
        ):
            found.append(task)
    return sorted(found, key=lambda task: (task.number or 0, task.id))


def open_task_of(store: ContextStore, row: FleetAgent) -> TeamTask | None:
    """The first open task that still needs the parked ``row``, or ``None``. What keeps its seat
    is what may wake it (``fleet.wake_refusal``), and what the list names."""
    return next((task for task in _on_now(store, row) if task.status not in CLOSED_STATUSES), None)


def unmerged_task_of(store: ContextStore, row: FleetAgent) -> TeamTask | None:
    """The first closed task of the parked ``row`` that nobody said is merged, or ``None``: what
    keeps it once none is open (:func:`_need_of`), and what the list then names."""
    done = [task for task in _on_now(store, row) if task.status == "done"]
    if not done:
        return None
    said = store.tasks_said_merged(done[0].project_id, [task.id for task in done])
    return next((task for task in done if task.id not in said), None)


def _need_of(store: ContextStore, row: FleetAgent, merged: TeamTask) -> _Need:
    """What the parked ``row`` is still needed for besides ``merged``. Another task frees it only
    when it was dropped, or closed as merged: its tester says done before the merge, with the
    pull request open."""
    from aisquare.services import fleet

    on = [task for task in _on_now(store, row) if task.id != merged.id]
    still_open = next((task for task in on if task.status not in CLOSED_STATUSES), None)
    if still_open is not None:
        return _Need(f"{_merged_task_name(still_open)} is still open")
    session = store.get_session(row.session_id) if row.session_id is not None else None
    line = autostop.addressed_since(store, row, session.cursor) if session is not None else None
    if line is not None:
        refused = fleet.wake_refusal(store, row)
        why = f"{line} is unread"
        return _Need(f"{why}, and does not wake it, as {refused}" if refused is not None else why)
    said = store.tasks_said_merged(merged.project_id, [task.id for task in on])
    return _Need(unsaid=tuple(_merged_task_name(task) for task in on if task.id not in said))


def _work_left_by(row: FleetAgent) -> Left | None:
    """What reap would keep ``row``'s worktree for, or ``None``."""
    from aisquare.services import fleet

    if not row.worktree:
        return None
    try:
        with store_session() as store:
            project = store.get_project(row.project_id)
        why = fleet.kept_for(project.root, row.cwd) if project is not None else None
    except Exception:
        why = "what is in it could not be read"
    return Left(row.label, row.cwd, why) if why is not None else None


def _work_left_said(left: Left) -> str:
    return f"{left.label} left work in its worktree, which stays: {left.why} ({left.tree})"


def _gone_said(row: FleetAgent) -> str:
    """``row`` for the board and for who closed the task: whoever waits for its answer reads where
    it never finished."""
    if row.ended_by != "died":
        return row.label
    status = f", exit {row.exit_status}" if row.exit_status is not None else ""
    return f"{row.label} (it had died{status})"


def _say_retired(
    task: TeamTask, gone: Sequence[str], stay: Sequence[tuple[str, str]], left: Sequence[Left]
) -> None:
    """One line on the task's board. The watcher's kind, addressed to nobody: news that wakes no
    one, where a note to nobody is what everyone is told, and one to the manager with no session
    is the person's answer to it."""
    from aisquare.services import team

    text = f"{_merged_task_name(task)} is merged"
    if gone:
        count = f"{len(gone)} agent{'s' if len(gone) != 1 else ''}"
        text += f": retired its {count}, {', '.join(gone)}"
    text += "".join(f". {label} stays: {why}" for label, why in stay)
    text += "".join(f". {_work_left_said(each)}" for each in left)
    with contextlib.suppress(Exception), store_session() as store:
        team._emit(
            store,
            task.project_id,
            "watch",
            text,
            task_id=task.id,
            meta={"urgent": False, "at": datetime.now(UTC).isoformat(timespec="seconds")},
            manager=task.manager,
        )
