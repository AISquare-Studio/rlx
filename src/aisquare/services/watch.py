"""``aisquare watch``: the fleet's one non-AI watcher (P2-W2, #284).

A manager watched the fleet with its own turns: a Monitor watch, a ``sleep`` loop or a
``gh`` poll is a turn, every turn re-sends the manager's whole context, and most checks
find nothing new. A Monitor also expires (30 minutes at most). This is one plain process
that looks every ``[watch] interval_seconds`` and wakes a manager only for something new,
with a count and a file path and no text.

What it looks at, composed and never classified a third time:

- **Needs** (:func:`remote_needs.scan_needs_you`, the phone's scan, the phone's
  dismissals honoured): a permission or question dialog, an agent asking, a limit, a
  crash, a lost or failed agent, a manager or fleet down.
- **Stale agents** (the captain queue's ``stale`` rule, :func:`captain.queue.observe`).
- **Pull requests** (:mod:`aisquare.services.github_prs`), with ``[watch] github = true``:
  approved, changes requested, checks done; every ``github_every_seconds``.
- **The operator's commands** (``[watch.sources.<name>]``), each printing JSON lines
  ``{"id", "project", "kind", "summary"}`` every ``every_seconds``. aisquare ships no
  integration with any outside service: such a source is the operator's own script.
- **Held spawns** (:func:`fleet.freed_holds`): a project auto admission held
  (``capacity_busy``) whose capacity has freed up, as ``capacity_freed``, so its manager
  retries the spawn without polling. Delivered, the hold is forgotten: one wake per hold.

Delivery, per tick: the ids seen are kept in ``~/.rlx/watch/state.json`` (written whole
under its lock). Per project with new items, the full items go to
``~/.rlx/watch/<project>/<UTC stamp>.json`` (mode 600); one board event of kind
``watch`` addressed to the manager carries the counts and that path, never an excerpt
(``watch: 3 new (2 permission, 1 pr_approved): aisquare watch show <path>``); then the
manager's guarded nudge (``fleet.nudge_manager``, P0-W2). A working manager gets the
event at its turn's end: an event addressed to it is a wake (P1 WS-2's ``wake_class``).
With ``[watch] auto_stop`` each tick also stops the finished workers (P2-W1b), unless
``[fleet] auto_stop_finished`` is off (AS1b: ``autostop.reap_finished`` reads it), and wakes
each one it parked that has something addressed to it waiting on the board (AS1).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import signal
import stat
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from aisquare.core import atomic, home_away, locking, selfcli
from aisquare.core import program as prog
from aisquare.core.config import WatchSettings, load_config
from aisquare.core.spawn import untraced_env
from aisquare.core.store import ContextStore, KeptOpen, store_session
from aisquare.core.version import __version__, release_name
from aisquare.models import BOSSMAN, PROJECT_BOARD, ProjectInfo
from aisquare.services import github_prs, managers

if TYPE_CHECKING:
    from aisquare.services.tidy import PassReport

STATE_LOCK_WAIT = 10.0
"""How long a tick waits for ``state.json``'s lock."""
SOURCE_TIMEOUT = 60.0
"""Seconds an operator's source command may run in one tick."""
DETACHED_SESSION = "asq-watch"
"""The tmux session ``watch --detach`` runs the watcher in, on the fleet's own server."""
OLD_ENDS_WITHIN = 3600.0
"""Seconds a watcher that takes over waits for the one before it, which ends between two looks."""
TAKES_OVER_WITHIN = 10.0
"""Seconds :func:`renew` looks on as the new watcher starts."""
LEFT_SAID = "watch:left-said"
"""``team_meta``: the watcher, and the release, that :func:`renew_at_the_apps_start` told of."""
COMES_BACK = "watch:comes-back"
"""``team_meta``: the detached watcher that *Restart agents* or *Quit rlx and stop agents* took down
with the agents, until one runs again (:func:`start_again`): its pid."""

_log = logging.getLogger(__name__)

_sleep: Callable[[float], None] = time.sleep


def _now() -> datetime:
    return datetime.now(tz=UTC)


def watch_dir() -> Path:
    return github_prs.watch_dir()


def state_path() -> Path:
    return watch_dir() / "state.json"


def lock_path() -> Path:
    """The one-watcher-per-home lock: held for the life of a running watcher."""
    return watch_dir() / "watch.lock"


def pid_path() -> Path:
    return watch_dir() / "watch.pid"


def release_path() -> Path:
    """The running watcher's pid and the release it runs, ``<pid> <release>``: a file of its own,
    as a release before 0.10.6 reads ``watch.pid`` as the pid alone."""
    return watch_dir() / "watch.release"


@dataclass(frozen=True)
class WatchItem:
    """One thing the watcher saw. ``id`` is stable for what it says, so the same news is
    never new twice, and something new (another prompt, another review) is a new id."""

    id: str
    project_id: str
    project_name: str
    kind: str
    summary: str
    detail: Mapping[str, object] = field(default_factory=dict)
    branch: str = ""
    """The branch a pull request is from: whose it is, of several managers (:func:`_whose`)."""
    held: tuple[str, ...] | None = None
    """The managers whose spawn a freed hold held (``fleet.Hold.managers``)."""

    def as_json(self) -> dict[str, object]:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "project": self.project_name,
            "kind": self.kind,
            "summary": self.summary,
            "detail": dict(self.detail),
        }


@dataclass
class TickReport:
    """What one tick saw and did."""

    at: datetime
    items: list[WatchItem]
    new: list[WatchItem]
    files: dict[str, Path] = field(default_factory=dict)
    """Project id → the detail file its new items were written to."""
    nudged: list[str] = field(default_factory=list)
    stopped: list[str] = field(default_factory=list)
    """Labels of the finished workers auto-stop stopped this tick."""
    woken: list[str] = field(default_factory=list)
    """A line for each parked agent this tick woke, or whose wake was refused, for something
    addressed to it (AS1, ``autostop.wake_waiting``)."""
    notes: list[str] = field(default_factory=list)
    """Lines for the operator: a source failing (once per streak), a GitHub error."""
    tidied: PassReport | None = None
    """What tidy's periodic job did (``services.tidy.periodic_pass``, #59), in the tick that
    found its pass finished: it runs off the tick, at most every ``[tidy] every_minutes``."""

    def as_json(self) -> dict[str, object]:
        return {
            "at": self.at.isoformat(timespec="seconds"),
            "new": [item.as_json() for item in self.new],
            "items": len(self.items),
            "files": {pid: str(path) for pid, path in self.files.items()},
            "nudged": self.nudged,
            "stopped": self.stopped,
            "woken": self.woken,
            "notes": self.notes,
            "tidied": self.tidied.as_json() if self.tidied is not None else None,
        }


def _project_name(project: ProjectInfo) -> str:
    return project.codename or project.root.name or project.id


class Watcher:
    """The watcher's memory across ticks: the needs scan's dates, streaks and kept items,
    when each slow source last ran, and which sources are failing."""

    def __init__(
        self,
        settings: WatchSettings | None = None,
        *,
        needs_sources: Callable[[], Any] | None = None,
        stale: bool = True,
        tidy: bool = True,
    ) -> None:
        self.settings = settings or load_config().watch
        self._needs_sources = needs_sources
        self._stale = stale
        self.tidy_job: TidyJob | None = TidyJob() if tidy else None
        """Tidy's periodic job, run off the tick (#59); ``None``: this watcher runs none
        (``watch --once``, which looks once and exits)."""
        self.first_seen: dict[str, datetime] = {}
        self.failing: set[str] = set()
        self.kept: list[Any] = []
        self.last_run: dict[str, datetime] = {}
        self.slow_items: dict[str, list[WatchItem]] = {}
        """What each slow source (GitHub, a command) said when it last ran: it stands until
        that source runs again."""
        self.failing_sources: set[str] = set()

    # -- what it looks at ---------------------------------------------------------------

    def _projects(self) -> list[ProjectInfo]:
        with store_session() as store:
            return store.list_projects()

    def needs(self, now: datetime) -> list[WatchItem]:
        from aisquare.services import fleet as fleet_service
        from aisquare.services import remote_needs

        sources = (
            self._needs_sources() if self._needs_sources else remote_needs.live_needs_sources()
        )
        with fleet_service.one_answer_per_server():
            found = remote_needs.scan_needs_you(
                sources,
                now=now,
                dismissed=remote_needs.load_needs_dismissals(),
                first_seen=self.first_seen,
                failing=self.failing,
                kept=self.kept,
            )
        self.kept = list(found)
        return [
            WatchItem(
                id=f"needs:{item.id}",
                project_id=item.project_id,
                project_name=item.project_name,
                kind=item.kind,
                summary=f"{item.agent or item.project_name}: {item.reason}",
                detail={
                    "agent": item.agent,
                    "reason": item.reason,
                    "excerpt": item.excerpt,
                    "since": item.since.isoformat(timespec="seconds"),
                    "actions": list(item.actions),
                },
            )
            for item in found
        ]

    def stale(self, now: datetime) -> list[WatchItem]:
        if not self._stale:
            return []
        from aisquare.services import fleet as fleet_service
        from aisquare.services.captain import queue

        sources = queue.StoreSources()
        projects = sources.projects()
        cursors = {p.id: sources.latest_seq(p.id) for p in projects}  # no events re-read
        with fleet_service.one_answer_per_server():
            seen = queue.observe(sources, cursors=cursors, now=now)
        items = []
        for o in seen.observations:
            if o.kind != "stale":
                continue
            quiet = queue.QUIET in o.text
            if quiet and _idle_by_design(o.source_ref):
                continue
            items.append(
                WatchItem(
                    id=f"stale:{o.key}",
                    project_id=o.project,
                    project_name=o.project_name,
                    kind="stale",
                    summary=o.text,
                    detail={
                        "agent": o.agent,
                        "seen_at": o.seen_at.isoformat(timespec="seconds"),
                        "quiet": quiet,
                    },
                )
            )
        return items

    def _due(self, name: str, every: float, now: datetime) -> bool:
        last = self.last_run.get(name)
        return last is None or (now - last).total_seconds() >= every

    def github(self, now: datetime, notes: list[str]) -> list[WatchItem]:
        if not self.settings.github:
            return []
        if not self._due("github", self.settings.github_every_seconds, now):
            return self.slow_items.get("github", [])
        self.last_run["github"] = now
        cache = github_prs.Cache.load()
        items: list[WatchItem] = []
        repos: dict[str, list[ProjectInfo]] = {}
        for project in self._projects():
            repo = github_prs.repo_of(project.root)
            if repo is not None:
                repos.setdefault(repo, []).append(project)
        try:
            for repo, projects in repos.items():
                for state in github_prs.open_pull_requests(repo, cache):
                    for pr in github_prs.pr_items(state):
                        items += [
                            WatchItem(
                                id=f"{pr.id}@{project.id}",
                                project_id=project.id,
                                project_name=_project_name(project),
                                kind=pr.kind,
                                summary=pr.summary,
                                detail={"url": pr.url, "repo": repo, "number": state.number},
                                branch=state.branch,
                            )
                            for project in projects
                        ]
            self.failing_sources.discard("github")
        except github_prs.GhError as exc:
            if "github" not in self.failing_sources:
                notes.append(f"github: {exc}")
            self.failing_sources.add("github")
            return self.slow_items.get("github", [])
        finally:
            cache.save()
        self.slow_items["github"] = items
        return items

    def commands(self, now: datetime, notes: list[str]) -> list[WatchItem]:
        items: list[WatchItem] = []
        projects = {p.id: p for p in self._projects()}
        # A source may still say a codename the project gave up at a rename; one a project
        # holds now names that project.
        with store_session() as store:
            former = store.codename_alias_owners()
        by_name = {name: projects[pid] for name, pid in former.items() if pid in projects}
        by_name.update({p.codename: p for p in projects.values() if p.codename})
        for name, source in sorted(self.settings.sources.items()):
            key = f"source:{name}"
            if not self._due(key, source.every_seconds, now):
                items += self.slow_items.get(key, [])
                continue
            self.last_run[key] = now
            try:
                said = _run_source(source.command)
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                if key not in self.failing_sources:
                    notes.append(f"source {name} is failing: {exc}")
                self.failing_sources.add(key)
                items += self.slow_items.get(key, [])
                continue
            if key in self.failing_sources:
                notes.append(f"source {name} works again")
                self.failing_sources.discard(key)
            made = []
            for line in said:
                ref = str(line.get("project") or "")
                project = projects.get(ref) or by_name.get(ref)
                if project is None:
                    continue
                made.append(
                    WatchItem(
                        id=f"{key}:{line.get('id')}",
                        project_id=project.id,
                        project_name=_project_name(project),
                        kind=str(line.get("kind") or name),
                        summary=str(line.get("summary") or ""),
                        detail={"source": name},
                    )
                )
            self.slow_items[key] = made
            items += made
        return items

    def capacity(self, now: datetime) -> list[WatchItem]:
        from aisquare.services import fleet as fleet_service

        return [
            WatchItem(
                id=f"capacity:{freed.project.id}:{freed.hold.held_at.isoformat()}",
                project_id=freed.project.id,
                project_name=_project_name(freed.project),
                kind="capacity_freed",
                summary=f"a held spawn may start: {freed.why} — retry it",
                detail={
                    "held_at": freed.hold.held_at.isoformat(),
                    "until": freed.hold.until.isoformat(),
                    "signal": freed.hold.signal,
                    "why": freed.why,
                },
                held=freed.hold.managers,
            )
            for freed in fleet_service.freed_holds(now)
        ]

    def look_all(
        self, now: datetime, notes: list[str] | None = None, failed: set[str] | None = None
    ) -> list[WatchItem]:
        """Everything worth a look right now, across every project. Each look is guarded:
        one that raises is a note and the others go on, and its name joins ``failed``, so
        the tick keeps what it had seen of it (review of #377, 1)."""
        notes = notes if notes is not None else []
        failed = failed if failed is not None else set()
        looks: list[tuple[str, Callable[[], list[WatchItem]]]] = [
            ("needs", lambda: self.needs(now)),
            ("stale", lambda: self.stale(now)),
            ("github", lambda: self.github(now, notes)),
            ("sources", lambda: self.commands(now, notes)),
            ("capacity", lambda: self.capacity(now)),
        ]
        items: list[WatchItem] = []
        for name, look in looks:
            try:
                items += look()
            except Exception as exc:  # one look's failure never costs the others
                failed.add(name)
                notes.append(f"{name}: {type(exc).__name__}: {exc}")
        return items

    # -- one tick -------------------------------------------------------------------------

    def tick(self, now: datetime | None = None) -> TickReport:
        """Scan, then for each project with new items: the detail file, one ``watch`` event
        to its manager, one nudge. Then, with ``[watch] auto_stop``, the finished workers (none
        with ``[fleet] auto_stop_finished`` off, AS1b), and the parked ones something
        addressed to them wakes (AS1).

        An item is marked seen only once its project's delivery went through: a delivery
        that raises (a busy store, say) is a note, and its items are new again next tick
        (review of #377, 2). What a failed look had seen stays seen."""
        now = now or _now()
        notes: list[str] = []
        failed: set[str] = set()
        items = self.look_all(now, notes, failed)
        watch_dir().mkdir(parents=True, exist_ok=True)
        # One hold from the read of `seen` to its write, delivery between: two ticks that
        # overlap (`--once` beside the loop) would each find the same items new and deliver
        # them twice (review of #377, round 1). The second waits, or raises after the wait.
        with locking.holding(_state_lock(), wait_s=STATE_LOCK_WAIT):
            state = read_watch_state()
            seen = set(state.get("seen") or [])
            new = [item for item in items if item.id not in seen]
            report = TickReport(at=now, items=items, new=new, notes=notes)
            _standby_on_questions(items, notes)  # before delivery: what standby holds waits
            by_project: dict[str, list[WatchItem]] = {}
            for item in new:
                if for_the_manager(item):  # the rest is the person's: seen, not delivered
                    by_project.setdefault(item.project_id, []).append(item)
            undelivered: set[str] = set()
            for project_id, to, found in _lines(by_project, undelivered, notes):
                try:
                    if to == THE_PERSON:
                        _tell_the_person(project_id, found)
                        continue
                    path = _write_detail(project_id, found, now)
                    report.files[project_id] = path
                    if _deliver(project_id, found, path, to) and project_id not in report.nudged:
                        report.nudged.append(project_id)
                except Exception as exc:  # the news waits for the next tick
                    undelivered |= {item.id for item in found}
                    notes.append(f"delivery to {project_id} failed: {type(exc).__name__}: {exc}")
            kept = {i for i in seen if _look_of(i) in failed}
            _save_watch_state(
                {
                    **state,
                    "seen": sorted(({item.id for item in items} - undelivered) | kept),
                    "last_scan_at": now.isoformat(timespec="seconds"),
                }
            )
        _release_woken_holds(item for item in items if item.id not in undelivered)
        # A scheduled manager's routine news, held until due (#41): sent from here too, so a
        # fleet run with neither the rlx service nor asq still hears it. Theirs alone: every
        # other held nudge is the rlx service's and asq's to send, as before.
        from aisquare.services import fleet as fleet_service

        fleet_service.retry_deferred_nudges(scheduled_only=True)
        # Background processes an ended agent left running (FS1), on every tick: what live
        # agents run is noted, so a later tick knows whose an orphan is, and what ended ones
        # left is said, never ended. Before the sweep below, which removes the records that
        # say whose a key was.
        with contextlib.suppress(Exception):
            from aisquare.services import leftovers

            leftovers.after_tick(now)
        # Ended agents' own temporary directories (#57), on every tick: quiet, and a sweep
        # that fails costs the tick nothing.
        with contextlib.suppress(Exception):
            from aisquare.services import agent_tmp

            agent_tmp.sweep_ended()
        # macOS's file-event service holding 1 GB or more (#92): one quiet board line a day at
        # most, looked at every ten minutes; a look that fails costs the tick nothing.
        with contextlib.suppress(Exception):
            from aisquare.services import file_events

            if self._due("file-events", file_events.LOOK_EVERY_S, now):
                self.last_run["file-events"] = now
                file_events.after_tick(now)
        if self.settings.auto_stop:
            with contextlib.suppress(Exception):  # a stop never costs the tick its news
                from aisquare.services import autostop

                report.stopped = [
                    done.verdict.agent.label
                    for done in autostop.reap_finished(autostop.every_project())
                    if done.stopped
                ]
            with contextlib.suppress(Exception):  # nor does a merged task's agent leaving (AR1)
                from aisquare.services import retire

                retire.retire_waiting_agents()
            with contextlib.suppress(Exception):  # nor does a wake (AS1)
                from aisquare.services import autostop

                report.woken = [autostop.woken_said(w) for w in autostop.wake_waiting()]
        if self.tidy_job is not None:
            report.tidied = self.tidy_job.after_tick(now, notes)
        return report


TIDY_THREAD = "rlx-tidy-pass"
"""The name of the thread a watcher runs tidy's periodic job on."""


class TidyJob:
    """Tidy's periodic job (#59), off the tick (reviewer #3894): one thread the watcher owns,
    started by a tick when a pass is due (``services.tidy.pass_due``) and none runs; a later
    tick reads what it did. A tick never waits on it, so a pass of minutes (an upgrade's
    backlog) holds back no news, and the Doctor never finds the watcher stuck.

    A pass is due on its interval, or early, when rlx's folders cross their limit by the
    tick's estimate (OA6, ``services.tidy._early``): the last full count plus how far the free
    space has dropped since, one ``statvfs`` per volume and never a walk on the tick; at most
    one early pass every ten minutes.

    The thread is a daemon: a stop ends the watcher at once, and a pass ended mid-delete wrote
    no stamp, so the next one is due and frees what is left. Quiet, one pass at a time on the
    machine, its own lock and cadence: ``services.tidy.periodic_pass``. A pass that raised is
    one line in the notes of the tick that reads it, and is tried again an interval on."""

    def __init__(self) -> None:
        self.thread: threading.Thread | None = None
        self.began: datetime | None = None
        """The time the running (or last) pass was started for."""
        self.last_attempt: datetime | None = None
        """When this watcher's last pass ran, in memory: a stamp that could not be written
        still spaces the passes (reviewer #3894, MINOR 1)."""
        self._outcome: PassReport | Exception | None = None

    def after_tick(self, now: datetime, notes: list[str]) -> PassReport | None:
        """Each tick: what a pass that finished since did (said in ``notes`` when it raised or
        its stamp could not be written), and a pass started when one is due and none runs.
        Never waits."""
        done = self._finished(notes)
        if self.thread is not None:
            return done
        try:
            from aisquare.services import tidy

            due = tidy.pass_due(now, last_attempt=self.last_attempt)
        except Exception as exc:
            notes.append(f"the tidy pass failed: {type(exc).__name__}: {exc}")
            return done
        if not due:
            return done
        thread = threading.Thread(
            target=self._pass_off_the_tick,
            args=(now, self.last_attempt),
            name=TIDY_THREAD,
            daemon=True,
        )
        try:
            thread.start()
        except Exception as exc:  # "can't start new thread": once, then an interval on
            # Kept only once it runs (reviewer #3926, MINOR 1): a thread that never started
            # cannot be joined, and every later tick would raise there, its news with it.
            self.last_attempt = now
            notes.append(f"the tidy pass could not start: {type(exc).__name__}: {exc}")
            return done
        self.began, self.thread = now, thread
        return done

    def _pass_off_the_tick(self, now: datetime, last_attempt: datetime | None) -> None:
        try:
            from aisquare.services import tidy

            self._outcome = tidy.periodic_pass(now, last_attempt=last_attempt)
        except Exception as exc:  # said by the tick that reads it
            self._outcome = exc

    def _finished(self, notes: list[str]) -> PassReport | None:
        if self.thread is None or self.thread.is_alive():
            return None
        self.thread.join()
        self.thread = None
        outcome, self._outcome = self._outcome, None
        if isinstance(outcome, Exception):
            self.last_attempt = self.began
            notes.append(f"the tidy pass failed: {type(outcome).__name__}: {outcome}")
            return None
        if outcome is None:  # not due after all, off, another pass ran, or a move of the home
            return None
        self.last_attempt = outcome.at
        if outcome.stamp_error is not None:
            notes.append(
                f"tidy freed what it planned, but its stamp could not be written "
                f"({outcome.stamp_error}): this watcher waits an interval before the next pass"
            )
        return outcome


IDLE_BY_DESIGN_KINDS: frozenset[str] = frozenset({"result", "question", "task_review", "task_done"})
"""An agent whose last board act was one of these, or a note to the manager, is waiting by
design: on its manager, a tester or its person. Its own act already woke the manager, until
someone answers it (``team.answered_since``), and never while it holds a task in doing."""


def _idle_by_design(agent_id: str | None) -> bool:
    """Whether a waiting agent gone quiet is waiting by design (R12): it holds no task in
    doing, its last act on its board was addressed to the manager or handed its task on
    (:data:`IDLE_BY_DESIGN_KINDS`), and nothing has answered it since: no note addressed to
    it, no reopen of that act's task (``team.answered_since``). Then it is no stale news for
    the manager: the act woke it already. Answered and still quiet, it is stale again: a note
    to a waiting agent waits for a turn end that never comes, and the manager must hear of it
    (#145's reopen, F2). Never raises; an agent this cannot place is stale news, as before.

    A manager is always so: with nothing to do it is left alone. Its own quiet was a line to
    itself, which woke it every half hour to find nothing (owner, MM0, 11)."""
    if agent_id is None:
        return False
    from aisquare.services import fleet as fleet_service
    from aisquare.services import team as team_service

    try:
        with store_session() as store:
            agent = store.get_fleet_agent(agent_id)
            if agent is not None and agent.is_manager:
                return True
            if agent is None or agent.session_id is None:
                return False
            board = fleet_service.board_of_row(agent)
            if any(
                task.claimed_by == agent.session_id
                for task in store.team_tasks(board, status="doing")
            ):
                return False  # mid-task: its quiet is news, whatever it said last
            last = store.filtered_events(board, session_id=agent.session_id, limit=1)
            if not last:
                return False
            act = last[-1]
            if act.kind not in IDLE_BY_DESIGN_KINDS and not team_service._addressed_to_manager(
                act.to_role
            ):
                return False
            return not team_service.answered_since(
                store, board, agent.session_id, act.seq, task_id=act.task_id
            )
    except Exception:
        return False


FOR_THE_PERSON_KINDS: frozenset[str] = frozenset({"board_result", "board_question"})
"""Needs that are the person's (asq's "needs you", Remote), never the manager's line: the board
event behind each already wakes the manager when a teammate wrote it, and is the manager's
own when it wrote it (R12)."""

NOT_URGENT_KINDS: frozenset[str] = frozenset({"capacity_freed"})
"""Watch's routine news: a manager in standby is not woken for it (``team.held_in_standby``).
Pull requests and the operator's sources are routine too (:func:`_urgent`)."""


def for_the_manager(item: WatchItem) -> bool:
    """Whether ``item`` goes on the project's manager line (R12). What is the person's does
    not (:data:`FOR_THE_PERSON_KINDS`), nor the manager's own turn ending on a question
    (``asked`` about it): that question is to its person, who sees it in asq and on the phone,
    where these items stay."""
    if item.kind in FOR_THE_PERSON_KINDS:
        return False
    agent = str(item.detail.get("agent") or "").strip().lower()
    return not (item.kind == "asked" and _names_a_manager(item.project_id, agent))


def _names_a_manager(project_id: str, label: str) -> bool:
    """Whether ``label`` (lower case) is what a manager of the project is called: the reserved
    label, else that of a live manager row. No store read for the reserved one."""
    from aisquare.services import fleet as fleet_service

    if label == fleet_service.MANAGER_LABEL:
        return True
    try:
        with store_session() as store:
            return any(row.label.lower() == label for row in store.fleet_managers(project_id))
    except Exception:
        return False


def _urgent(item: WatchItem) -> bool:
    """Whether ``item`` wakes a manager in standby: a need (a dialog, an agent asking, a limit,
    a crash, a lost agent, a manager or fleet down) or a lost or unknown agent does; an idle
    agent gone quiet, a pull request, an operator's source and freed capacity do not."""
    if item.kind in NOT_URGENT_KINDS:
        return False
    if item.id.startswith("needs:"):
        return True
    if item.kind == "stale":
        return not item.detail.get("quiet", False)
    return False


def _standby_on_questions(items: Iterable[WatchItem], notes: list[str]) -> None:
    """A manager whose turn ended on a question to its person (an ``asked`` item about it,
    the phone's test) goes into standby, while nothing is in flight on its board
    (``team.standby_on_its_question``, R12): its person is who it waits on, and watch's
    routine lines stop waking it until their next prompt. Never costs the tick."""
    from aisquare.services import team as team_service

    asked: dict[str, set[str]] = {}
    for item in items:
        if item.kind == "asked":
            label = str(item.detail.get("agent") or "").strip().lower()
            asked.setdefault(item.project_id, set()).add(label)
    for project_id in sorted(asked):
        try:
            with store_session() as store:
                for row in store.fleet_managers(project_id):
                    if row.label.lower() not in asked[project_id] or not row.session_id:
                        continue
                    session = store.get_session(row.session_id)
                    if session is not None:
                        team_service.standby_on_its_question(store, session)
        except Exception as exc:
            notes.append(f"standby of {project_id}'s manager: {type(exc).__name__}: {exc}")


def _release_woken_holds(delivered: Iterable[WatchItem]) -> None:
    """Forget each hold a delivered ``capacity_freed`` woke the manager for: that hold only,
    so one a later spawn wrote stays, and wakes again when it frees up."""
    from aisquare.services import fleet as fleet_service

    for item in delivered:
        if item.kind != "capacity_freed":
            continue
        with contextlib.suppress(KeyError, ValueError):
            held_at = datetime.fromisoformat(str(item.detail["held_at"]))
            fleet_service.release_hold(item.project_id, held_at)


def _look_of(item_id: str) -> str:
    """Which look an item id came from (:meth:`Watcher.look_all`'s names)."""
    if item_id.startswith("needs:"):
        return "needs"
    if item_id.startswith("capacity:"):
        return "capacity"
    if item_id.startswith("stale:"):
        return "stale"
    if item_id.startswith("source:"):
        return "sources"
    return "github"


def _run_source(command: Sequence[str]) -> list[dict[str, Any]]:
    """An operator source's JSON lines. Raises on a failure, a timeout or bad JSON."""
    if not command:
        raise ValueError("no command")
    done = subprocess.run(
        list(command),
        capture_output=True,
        text=True,
        timeout=SOURCE_TIMEOUT,
        check=False,
        env=untraced_env(),  # an operator's source may run a model (`claude -p`)
    )
    if done.returncode != 0:
        said = (done.stderr or "").strip().splitlines()
        raise ValueError(f"exit {done.returncode}{': ' + said[-1] if said else ''}")
    lines = []
    for raw in done.stdout.splitlines():
        if raw.strip():
            parsed = json.loads(raw)
            if not isinstance(parsed, dict) or "id" not in parsed:
                raise ValueError("a line that is not an object with an id")
            lines.append(parsed)
    return lines


# --- state.json, detail files ----------------------------------------------------------


def _state_lock() -> Path:
    return watch_dir() / "state.json.lock"


def read_watch_state() -> dict[str, Any]:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_watch_state(data: Mapping[str, Any]) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_replacing(path, json.dumps(data), durable=False)


def _write_detail(project_id: str, items: Sequence[WatchItem], now: datetime) -> Path:
    """The full items of one tick for one project, mode 600: pane excerpts stay local."""
    with store_session() as store:
        project = store.get_project(project_id, include_forgotten=True)
    folder = watch_dir() / (project.codename or project_id if project else project_id)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    path = folder / f"{stamp}.json"
    n = 1
    while path.exists():  # a second writer in the same second (`--once` beside the loop)
        n += 1
        path = folder / f"{stamp}-{n}.json"
    body = {
        "project_id": project_id,
        "at": now.isoformat(timespec="seconds"),
        "items": [item.as_json() for item in items],
    }
    atomic.write_replacing(path, json.dumps(body, indent=2), owner_only=True)
    return path


def event_text(items: Sequence[WatchItem], path: Path) -> str:
    """``watch: 3 new (2 permission, 1 pr_approved): rlx watch show <path>``: counts
    and a path, never an excerpt (a manager pays for every character in its context)."""
    counts = Counter(item.kind for item in items)
    said = ", ".join(
        f"{n} {kind}" for kind, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    return f"watch: {len(items)} new ({said}): {prog.word()} watch show {path}"


def _lines(
    by_project: Mapping[str, list[WatchItem]], undelivered: set[str], notes: list[str]
) -> Iterator[tuple[str, managers.Address | None, list[WatchItem]]]:
    """Each line one tick writes: its project, whom it is for, and its items. One a project,
    for its manager (``None``); in a project with several (MM1), one for each manager that has
    news, and one for what is no one manager's; what is about a manager itself goes to another
    (:func:`_instead_of_itself`). A project whose managers could not be read
    goes to ``undelivered``: new again at the next tick."""
    for project_id, found in by_project.items():
        lines: dict[object, tuple[managers.Address | None, list[WatchItem]]] = {}
        try:
            with store_session() as store:
                several = len(store.manager_boards(project_id)) > 1
                for item in found:
                    to = _instead_of_itself(store, item)
                    if to is None and several:
                        to = _whose(store, item)
                    lines.setdefault(repr(to), (to, []))[1].append(item)
        except Exception as exc:
            undelivered |= {item.id for item in found}
            notes.append(f"delivery to {project_id} failed: {type(exc).__name__}: {exc}")
            continue
        for to, items in lines.values():
            yield project_id, to, items


THE_PERSON: Final = managers.Address("")
"""Whom a line of :func:`_lines` is for that no agent can read."""


def _instead_of_itself(store: ContextStore, item: WatchItem) -> managers.Address | None:
    """Who is told of ``item`` instead, where it is about the one agent its line would go to, a
    manager or Bossman: one that is lost, stopped or cannot be woken reads no line, and nobody
    else heard of it (NW2). Bossman for a manager, where he runs, else the person. ``None`` for
    any other item."""
    label = str(item.detail.get("agent") or "")
    row = store.fleet_agent_by_label(item.project_id, label, live_only=False) if label else None
    if row is not None and row.is_bossman:
        return THE_PERSON
    if row is None or not row.is_manager or row.ended_at is not None:
        return None  # of a manager that ended, the next one in its seat reads it
    for_him = store.fleet_agent_by_label(item.project_id, BOSSMAN, live_only=True)
    if for_him is not None and for_him.is_bossman:
        return managers.Address(BOSSMAN, PROJECT_BOARD)
    return THE_PERSON


def _tell_the_person(project_id: str, items: Sequence[WatchItem]) -> None:
    """One human-only line for each of ``items`` (:data:`THE_PERSON`) that no need shows already."""
    from aisquare.services import fleet as fleet_service
    from aisquare.services import team as team_service

    with store_session() as store:
        seated = store.fleet_managers(project_id)
    board = fleet_service.board_of_row(seated[-1]) if seated else project_id
    for item in items:
        if not item.id.startswith("needs:"):
            team_service.hook_notice(board, f"watch: {item.summary}")


def _whose(store: ContextStore, item: WatchItem) -> managers.Address:
    """Which of its project's several managers ``item`` is for: its agent's, a pull request's
    by the agent on its branch, freed capacity's by whose spawn was held; else all that have
    work (``managers.no_ones``)."""
    if item.held is not None:
        everyone = [board.name for board in store.manager_boards(item.project_id)]
        return managers.for_some([name for name in item.held if name in everyone] or everyone)
    label = str(item.detail.get("agent") or "")
    row = None
    if label:
        row = store.fleet_agent_by_label(item.project_id, label, live_only=False)
    elif item.branch:
        rows = store.fleet_agents(item.project_id, live_only=False)
        named = [row for row in rows if row.branch == item.branch]
        row = max(named, key=lambda row: row.created_at, default=None)
    if row is not None and row.manager is not None:
        return managers.for_one(row.manager)
    return managers.no_ones(store, item.project_id)


def _deliver(
    project_id: str,
    items: Sequence[WatchItem],
    path: Path,
    to: managers.Address | None = None,
) -> bool:
    """One ``watch`` event addressed to the project's manager (``to``, of several), on the
    board its row reads, then its guarded nudge. Whether the nudge went."""
    from aisquare.services import fleet as fleet_service
    from aisquare.services import team as team_service

    with store_session() as store:
        seated = store.fleet_managers(project_id)
        opened = store.manager_boards(project_id) if to is not None else []
    manager = seated[-1] if seated else None
    board = fleet_service.board_of_row(manager) if manager is not None else project_id
    if opened:
        board = next((one.board_id for one in opened if to and one.name == to.manager), board)
    team_service.watch_event(
        board,
        event_text(items, path),
        urgent=any(map(_urgent, items)),
        project_id=project_id,
        to=to,
    )
    if manager is None:
        return False
    return fleet_service.nudge_manager(project_id, reason="watch", board=board)


# --- the loop, detached ----------------------------------------------------------------


class AlreadyWatching(RuntimeError):
    """Another watcher holds this home's lock; the message names it."""


class HomeLeft(RuntimeError):
    """The home :func:`run` watches is not there any more, or is another one (``home_away.Watch``):
    why. The command waits for it and starts anew."""


class EndedAsItStarted(RuntimeError):
    """The new watcher ended before it held the lock; the message has its last words."""


def running_pid() -> int | None:
    """The pid of the watcher running for this home, or ``None``: one holds the lock. ``-1``
    for a holder that left no pid file. ``flock`` is per open file, so asking from this
    process's own descriptor never drops a lock it holds elsewhere."""
    try:
        fd = locking.open_lock_file(lock_path(), create=False)
    except FileNotFoundError:
        return None
    try:
        try:
            locking.acquire(fd, wait_s=0)
        except TimeoutError:
            try:
                return int(pid_path().read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                return -1
        with contextlib.suppress(OSError):
            locking.unlock(fd)
        return None
    finally:
        os.close(fd)


def _take_over(fd: int, old: int) -> None:
    """Hold the lock ``fd`` after the watcher ``old``, which is asked to stop and finishes the look
    it is on first. ``TimeoutError`` where another took its place, or it has not ended within
    :data:`OLD_ENDS_WITHIN`."""
    if running_pid() == old:
        with contextlib.suppress(OSError):
            os.kill(old, signal.SIGTERM)
    until = time.monotonic() + OLD_ENDS_WITHIN
    while True:
        try:
            return locking.acquire(fd, wait_s=0)
        except TimeoutError:
            if running_pid() not in (old, -1, None) or time.monotonic() >= until:
                raise
        _sleep(0.2)


def _window_of(pid: int) -> str | None:
    """The pane in which the detached watcher ``pid`` runs: asked while it does, as tmux names no
    process for a window whose program ended."""
    from aisquare.services import fleet as fleet_service

    with contextlib.suppress(Exception):
        server = fleet_service.server(fleet_service.settings())
        for each in server.windows_or_raise(DETACHED_SESSION):
            if not each.dead and server.pane_pid(each.pane_id) == pid:
                return each.pane_id
    return None


def _close_the_old_window(pane_id: str) -> None:
    """Close the window of the watcher before this one, which rlx's tmux keeps after its end."""
    from aisquare.services import fleet as fleet_service

    with contextlib.suppress(Exception):
        server = fleet_service.server(fleet_service.settings())
        for _ in range(50):  # up to 5 s: it let go of the lock just before it ends
            facts = server.pane_facts(pane_id)
            if facts is None:
                return
            if facts.dead:
                return server.kill_window(pane_id)
            _sleep(0.1)


def run(
    *,
    interval: float | None = None,
    on_tick: Callable[[TickReport], None],
    on_error: Callable[[str], None] = lambda said: None,
    after: int | None = None,
) -> None:
    """The watcher's loop, holding this home's lock for its whole life; returns on
    SIGTERM or SIGINT. ``after``: in the place of the watcher with that pid, which is asked to
    stop (:func:`renew`). Raises :class:`AlreadyWatching`."""
    watch_dir().mkdir(parents=True, exist_ok=True)
    home = home_away.Watch()  # as it is before any wait for the lock
    fd = locking.open_lock_file(lock_path())
    before = _window_of(after) if after is not None else None
    try:
        if after is None:
            locking.acquire(fd, wait_s=0)
        else:
            _take_over(fd, after)
    except TimeoutError as exc:
        os.close(fd)
        pid = running_pid()
        raise AlreadyWatching(
            f"a watcher already runs for this home (pid {pid})"
            + prog.shell_advice(f": `{prog.word()} watch --status`")
        ) from exc
    gone = home.left()
    if gone is not None:  # the lock is the old home's: nothing of another one is this one's
        os.close(fd)
        raise HomeLeft(gone)
    stop = False
    kept = KeptOpen()

    def stopping(signum: int, frame: object) -> None:
        nonlocal stop
        stop = True

    try:
        # Its release first: who reads this pid then never misses the release beside it.
        release_path().write_text(f"{os.getpid()} {__version__}\n", encoding="utf-8")
        pid_path().write_text(str(os.getpid()), encoding="utf-8")
        with contextlib.suppress(ValueError):  # not the main thread (tests)
            signal.signal(signal.SIGTERM, stopping)
        if before is not None:
            _close_the_old_window(before)
        watcher = Watcher()
        every = interval or watcher.settings.interval_seconds
        while not stop:
            left = home.left()
            if left is not None:
                raise HomeLeft(left)
            kept.keep()  # every other process's look at the store then costs no file events
            try:
                on_tick(watcher.tick())
            except Exception as exc:  # one bad tick never ends the watcher (review of #377)
                on_error(f"{type(exc).__name__}: {exc}")
            waited = 0.0
            while not stop and waited < every:
                _sleep(min(1.0, every - waited))
                waited += 1.0
    finally:
        kept.close()
        for path in (pid_path(), release_path()) if home.left() is None else ():
            with contextlib.suppress(OSError):
                path.unlink()
        os.close(fd)


def detach() -> int:
    """Start the watcher in a window of the fleet's private tmux server (session
    :data:`DETACHED_SESSION`), so it outlives this shell; its pid, or -1 for one that is not up
    within 5 s and may be yet. Raises :class:`AlreadyWatching`, and :class:`EndedAsItStarted`,
    its window closed."""
    from aisquare.services import fleet as fleet_service

    pid = running_pid()
    if pid is not None:
        raise AlreadyWatching(
            f"a watcher already runs for this home (pid {pid})"
            + prog.shell_advice(f": `{prog.word()} watch --status`")
        )
    config = fleet_service.settings()
    server = fleet_service.server(config)
    window = fleet_service.open_window(  # the one way a window opens at the fleet's socket
        server,
        DETACHED_SESSION,
        name="watch",
        cwd=Path.home(),
        command=selfcli.argv_for(["watch"]),
        config=config,
    )
    for _ in range(50):  # up to 5 s for it to take the lock
        pid = running_pid()
        if pid is not None:
            return pid
        facts = server.pane_facts(window.pane_id)
        if (facts is None or facts.dead) and running_pid() is None:  # else it lost to another
            said: list[str] = []
            with contextlib.suppress(Exception):  # gone already, its window with it
                rows = [row.strip() for row in server.screen_text(window.pane_id)]
                said = [row for row in rows if row and not row.startswith(fleet_service._DEAD_PANE)]
                server.kill_window(window.pane_id)
            raise EndedAsItStarted(": ".join(["it ended as it started", *said[-1:]]))
        _sleep(0.1)
    return -1


def stop_detached() -> int | None:
    """Stop the running watcher (SIGTERM) and its tmux session; the pid it had, or
    ``None`` when none ran."""
    from aisquare.services import fleet as fleet_service

    pid = running_pid()
    if pid is not None and pid > 0:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
    with contextlib.suppress(Exception):
        fleet_service.server(fleet_service.settings()).kill_session(DETACHED_SESSION)
    with contextlib.suppress(Exception), store_session() as store:
        store.delete_meta(COMES_BACK)  # stopped on purpose, since rlx was quit too
    return pid


def note_that_it_runs() -> None:
    """Before the stop of every agent, which takes the detached watcher's window down with theirs:
    it comes back with them. Not one in a terminal of the person's, which runs on. Never raises."""
    with contextlib.suppress(Exception):
        pid = running_pid()
        if pid is not None and _window_of(pid) is not None:
            with store_session() as store:
                store.set_meta(COMES_BACK, str(pid))


def noted_to_run() -> str | None:
    with store_session() as store:
        return store.get_meta(COMES_BACK)


def start_again(noted: str) -> None:
    """Start a watcher of this release in the place of ``noted``, which the stop of every agent took
    down, unless one runs, or it was stopped on purpose meanwhile (:func:`stop_detached`). Raises
    where none is seen to start: the next start of rlx tries again."""
    until = time.monotonic() + TAKES_OVER_WITHIN
    while str(running_pid()) == noted and _window_of(int(noted)) is None:
        if time.monotonic() > until:
            raise TimeoutError("the one before it has not ended yet")
        _sleep(0.1)  # its window is gone, and it ends
    if running_pid() is None:
        if noted_to_run() != noted:
            return
        with contextlib.suppress(AlreadyWatching):  # another start was first
            if detach() == -1:
                raise TimeoutError("it is not up yet, after 5 s")
    with store_session() as store:
        store.delete_meta(COMES_BACK, expected=noted)


def _release_of(pid: int | None) -> str | None:
    """The release the watcher ``pid`` runs, as it recorded it when it started
    (:func:`release_path`); ``None`` for one that recorded none, a release before 0.10.6."""
    try:
        said, _, release = release_path().read_text(encoding="utf-8").strip().partition(" ")
    except (OSError, ValueError):
        return None
    return release or None if said == str(pid) else None


def restart_detached() -> int:
    """Stop the running watcher, wait for it to end, and start one as :func:`detach` does, on the
    release of this command; its pid. One step, as the way back to a watcher must not hang on a
    second press: the Doctor's *Stop the watcher* left a row with nothing to start it again.
    Raises :class:`AlreadyWatching` when the old one has not ended: one in a terminal of its own
    finishes the look it is on, however long that takes, and after it none runs."""
    asked = stop_detached()
    for _ in range(150):  # up to 15 s: it ends between two looks
        if running_pid() is None:
            break
        _sleep(0.1)
    else:
        if asked and asked > 0 and running_pid() == asked:
            raise AlreadyWatching(
                f"the old watcher (pid {asked}) is still stopping: it finishes the look it is on "
                "first, and then no watcher runs. Try again in a moment"
                + prog.shell_advice(f": `{prog.words('watch', '--restart')}`")
            )
    return detach()


def renew() -> str | None:
    """At the start of the app and of the service: a detached watcher that an older release started
    gives its place to one of this release. A process keeps the code it started with, so an update
    reached it only when somebody restarted it. The line for the person where rlx leaves it as it
    is, saying what to do; ``None`` where there is nothing to say. Never raises.

    The new one stands in a window of its own beside the old before that is asked to stop
    (:func:`_take_over`). So rlx's tmux server never loses its last window, which would end it,
    and one that does not start leaves the old one at work. Left alone: a watcher of this release
    or a newer one, one that a person runs in a terminal, and, from an SSH login on a Mac, any."""
    try:
        return _renew()
    except Exception:
        _log.warning("the watcher of an older release was not looked at", exc_info=True)
        return None


def _renew() -> str | None:
    from aisquare.core import login_session
    from aisquare.services import fleet as fleet_service

    found = watch_status()
    if found.pid is None or not found.older_than(__version__):
        return None
    runs = f"The fleet watcher still runs {found.left_on(__version__)}"
    config = fleet_service.settings()
    server = fleet_service.server(config)
    standing = [each for each in server.windows_or_raise(DETACHED_SESSION) if not each.dead]
    if found.pid not in [server.pane_pid(each.pane_id) for each in standing]:
        if running_pid() != found.pid:
            return None  # another start has replaced it since
        return f"{runs}, in a terminal of your own: stop it there and start it again"
    takes_over = f"watch-{found.pid}"  # by its name: the session has other homes' watchers too
    if takes_over in [each.name for each in standing]:
        return None  # another start opened it
    if login_session.remote_session() is True:
        return f"{runs}. Over SSH rlx leaves it as it is: open rlx at the Mac, which restarts it"
    failed = f"{runs}, as a new one did not start: restart it from the Doctor"
    try:
        window = fleet_service.open_window(
            server,
            DETACHED_SESSION,
            name=takes_over,
            cwd=Path.home(),
            command=selfcli.argv_for(["watch", "--take-over", str(found.pid)]),
            config=config,
        )
    except Exception:
        _log.warning("no window for the new watcher", exc_info=True)
        return failed
    until = time.monotonic() + TAKES_OVER_WITHIN
    while time.monotonic() < until:
        if running_pid() not in (found.pid, -1, None):
            return None
        facts = server.pane_facts(window.pane_id)
        if (facts is None or facts.dead) and running_pid() == found.pid:
            _log.warning("the new watcher ended as it started")
            server.kill_window(window.pane_id)
            return failed
        _sleep(0.2)
    return None  # it stands there, and waits for the look that the old one is on


def a_start_replaces(found: Status, version: str) -> bool:
    """Whether a start of rlx ``version`` puts a watcher of its own in the place of ``found``, the
    running one (:func:`renew`): an older one, in the window that rlx opened for it. An SSH login
    is the caller's to ask of. Never raises."""
    return found.pid is not None and found.older_than(version) and _window_of(found.pid) is not None


def renew_at_the_apps_start() -> str | None:
    """:func:`renew`, and its line once for each watcher and release, for the app to say: the
    service has nobody to tell, and the Doctor's row says it for as long as it is so."""
    said = renew()
    if said is None:
        return None
    mine = f"{running_pid()} {__version__}"
    try:
        with store_session() as store:
            if store.get_meta(LEFT_SAID) == mine:
                return None
            store.set_meta(LEFT_SAID, mine)
    except Exception:
        _log.debug("whether the watcher was told of is not known", exc_info=True)
    return said


@dataclass(frozen=True)
class Status:
    pid: int | None
    last_scan_at: datetime | None
    release: str | None = None
    """The release the watcher runs; ``None`` when none runs or it recorded none
    (:func:`_release_of`)."""

    def left_on(self, version: str) -> str | None:
        """The release the running watcher keeps when that is not ``version``, in words: a
        process keeps the code it started with, so one started before an update runs the
        release before it until it is restarted. ``None`` when it runs ``version``, when none
        runs, and while one that is starting has not said who it is."""
        if self.pid is None or self.pid < 0:
            return None
        if self.release is None:
            return "an older rlx"
        return None if self.release == version else release_name(self.release)

    def older_than(self, version: str) -> bool:
        """Whether the running watcher's release is one before ``version``: a start of rlx puts one
        of its own in its place (:func:`renew`). One that recorded none is from before 0.10.6."""
        from aisquare.services import install_route

        if self.pid is None or self.pid < 0:
            return False
        return self.release is None or install_route.is_newer(version, self.release) is True

    def age(self, now: datetime | None = None) -> timedelta | None:
        if self.last_scan_at is None:
            return None
        return (now or _now()) - self.last_scan_at


def watch_status() -> Status:
    said = read_watch_state().get("last_scan_at")
    try:
        last = datetime.fromisoformat(said) if isinstance(said, str) else None
    except ValueError:
        last = None
    pid = running_pid()
    return Status(pid, last, _release_of(pid))


# --- watch show ------------------------------------------------------------------------


def detail_files() -> list[Path]:
    """Every detail file, newest last."""
    root = watch_dir()
    if not root.is_dir():
        return []
    files = [p for p in root.glob("*/*.json") if p.is_file()]
    return sorted(files, key=lambda p: (p.name, str(p)))


def show(path: Path | None) -> dict[str, Any]:
    """A detail file's items: ``path``, or the newest with ``None``. Raises
    ``FileNotFoundError``.

    Run by a sandboxed agent's broker (``services.store_broker``, which runs it outside the
    sandbox: a manager's watch line names it), only a detail file of the launch's own
    project (:func:`_own_projects`): ``path`` must be one in the watch directory, and the
    newest is its project's newest. Any other path is refused (``OutOfScope``): read for it,
    a JSON file anywhere the user may read (an agent's login among them) was printed."""
    own = _own_projects()
    if path is None:
        files = detail_files()
        if own is not None:
            files = [found for found in files if _project_of(found) in own]
        if not files:
            raise FileNotFoundError("no watch detail file yet")
        path = files[-1]
    elif own is not None:
        path = _own_detail_file(Path(path), own)
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a watch detail file")
    data["path"] = str(path)
    return data


def _own_projects() -> frozenset[str] | None:
    """The projects whose detail files a brokered ``watch show`` may read: the launch's
    board and its project pool (``store_broker.own_board``, ``own_pool``); ``None`` for a
    command that is not brokered, which reads any."""
    from aisquare.services import store_broker

    if not store_broker.brokered_call():
        return None
    return frozenset(
        found for found in (store_broker.own_board(), store_broker.own_pool()) if found
    )


def _project_of(path: Path) -> str | None:
    """The ``project_id`` a detail file records, or ``None`` when it records none."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    found = data.get("project_id") if isinstance(data, dict) else None
    return found if isinstance(found, str) else None


def _own_detail_file(path: Path, own: frozenset[str]) -> Path:
    """``path``, resolved, when it is a detail file of one of ``own``'s projects in the watch
    directory (``<watch>/<project>/<stamp>.json``); else ``OutOfScope``."""
    from aisquare.services.store_broker import OutOfScope

    refused = OutOfScope(
        f"{path} is not a watch detail file of this agent's project: a command from its "
        "sandbox reads only the ones its own watch lines name"
    )
    # Taken as written, never resolved: resolving a path looks at the whole way, and a link out
    # of the tree with a `..` back said whether what it names is there; "no such file" said as
    # much of any path (review r38 of #113, finding 1). Only a name in the watch directory, as
    # the watch line spells it or as it resolves, is looked at, and a link there is no file.
    named = path.expanduser()
    if not named.is_absolute() or os.pardir in named.parts or os.curdir in named.parts:
        raise refused
    directory = watch_dir()
    try:
        homes = {directory, directory.resolve(strict=True)}
    except (OSError, RuntimeError):
        raise refused from None
    if named.parent.parent not in homes or named.suffix != ".json":
        raise refused
    try:
        status = os.lstat(named)
    except OSError:
        raise refused from None
    if not stat.S_ISREG(status.st_mode) or _project_of(named) not in own:
        raise refused
    return named


def kinds(items: Iterable[WatchItem]) -> dict[str, int]:
    return dict(Counter(item.kind for item in items))
