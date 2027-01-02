"""The agent orchestrator: shared working memory for parallel agent sessions.

One project = one board. Sessions are registered automatically by the Claude
Code hooks (``hook_*`` functions below); agents talk to the orchestrator through the
``team``/``task``/``note``/``board`` commands. Every mutation appends a
:class:`TeamEvent` to the pipe, and each session receives the events it has
not yet seen as a compact delta on its next prompt.

Activation is deliberate: hooks stay silent in a project until a session is
launched with ``AISQUARE_ROLE`` set or someone runs ``aisquare team on`` —
so repos that never opted in never see team output.
"""

from __future__ import annotations

import enum
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import EllipsisType
from typing import Any, Final, Literal, NamedTuple, NoReturn

from aisquare.core import (
    agent_sessions,
    event_time,
    experimental,
    harness,
    insights,
    launch_seal,
    netcheck,
    orchestrator,
    paths,
    procs,
    role_names,
    workspace,
)
from aisquare.core import claude_accounts as claude_accounts_core
from aisquare.core import program as prog
from aisquare.core.agent_adapters import DEFAULT_AGENT, recorded_adapter
from aisquare.core.config import FleetSettings, load_config
from aisquare.core.ids import new_event_id, new_task_id
from aisquare.core.store import (
    LAUNCH_AGENT_META,
    RETIRED_LABEL,
    AmbiguousIdError,
    ContextStore,
    Relevance,
    SessionNameRow,
    store_session,
    unmet_needs,
)
from aisquare.core.tmux import TmuxError
from aisquare.core.version import PRODUCT_NAME
from aisquare.models import (
    BOSSMAN,
    CLOSED_STATUSES,
    FleetAgent,
    FleetAgentStatus,
    ManagerBoard,
    ProjectInfo,
    TaskStatus,
    TeamEvent,
    TeamSession,
    TeamTask,
)
from aisquare.services import manager_seat, mcp_host, model_memory
from aisquare.services import managers as managers_service
from aisquare.services import project as project_service

#: The fail-open reads of the fleet row say here what they swallowed. Nothing
#: in the CLI configures logging, so a WARNING reaches stderr through the
#: logging module's last-resort handler — a hook's stderr is Claude Code's hook
#: log — as one line: a traceback is what an operator must never be handed for
#: a preference that stopped working.
_log = logging.getLogger(__name__)

_SHORT_ID = 8
_DELTA_LIMIT = 10
_BOARD_TASKS = 8
_BOARD_EVENTS = 5
_STALE_AFTER = timedelta(minutes=30)

#: How long a session must be silent before its IN-PROGRESS CLAIMS are returned
#: to the pool — deliberately far longer than ``_STALE_AFTER`` (#49).
#:
#: Retiring presence and orphaning work are different decisions with different
#: costs. For an AGENT, thirty minutes of silence is not idleness; it is one
#: long tool call — a multi-PR review, a build, a fan-out of subagents — and
#: nothing on the board distinguishes that from a crashed terminal. Retiring
#: presence too eagerly is self-healing: the next heartbeat re-registers the
#: session. Releasing a claim too eagerly is not: a second agent picks up work
#: the first is still doing, and both push.
#:
#: So presence goes at ``_STALE_AFTER`` and claims wait for this. A caller that
#: genuinely knows the session is dead passes ``release_claims=True``.
_CLAIM_ORPHAN_AFTER = timedelta(hours=4)

MANAGER_ROLE = "manager"
"""The one role whose ``Stop`` hook may keep it going (docs/plans/fleet-tui.md §7.3)."""

CAPTAIN_ROLE = "captain"
"""The home-level captain's role (services.captain): briefed by :func:`_captain_briefing`."""

_COMPACT_SOURCE = "compact"
"""The ``SessionStart`` source of a compaction — the one start that can come mid-turn."""
_RESUME_SOURCE = "resume"
"""The ``SessionStart`` source of a resumed session (``capabilities.resumes_at_its_prompt``)."""

CLEAR_REASON = "clear"
"""Claude Code's ``SessionEnd`` reason for ``/clear``: the session id ends, the process
does not — and the ``SessionStart`` of the id that follows comes AFTER this end
(measured on 2.1.272). See rule 2 in the fleet-row section below."""

HANDOVER_STATE = "switching"
"""The ``team_session.state`` ``fleet switch`` sets before it ``/exit``s an agent that is
about to start again under another account (#146), and ``fleet restart`` before it
``/exit``s a running one (#163): its ``SessionEnd`` then parks the claims, as a
``/clear`` does, instead of releasing them (review of #205, finding 6) — for the SAME
id when the replacement resumes the session, for the replacement's new id to take over
when it starts fresh (fourth round). Transient — a resumed session's start hook writes
``working`` over it, a fresh start retires the old presence — and unknown to
``fleet._derive``, which falls back to the pane. The agent's own hooks between the
``/exit`` and its end — the turn it finishes first, a notification, a failed turn —
leave it where it is (review of #163, round 2). Besides that start and the command
taking it back, no state write replaces it: the store keeps it
(``SqliteStore.touch_session``; review of the #205 fold, round 1). So ``switch`` and
``restart`` take it back as soon as their ``stop`` returns or raises — the one reader,
the old process's ``SessionEnd``, has run by then or never will (round 2)."""

#: A numbered SEAT: a first-class role with a crew index glued on — ``coder1``,
#: ``reviewer2``. ``cli/launch.py`` accepts these because crews run several agents
#: in one role and need them apart on the board; the base is derived by stripping
#: the digits rather than matched against a second copy of the role list, so the


def base_role(role: str) -> str:
    """The first-class role a numbered seat belongs to — ``coder1`` → ``coder``.

    A one-line delegate to :func:`aisquare.core.harness.base_role`, which is the
    one home for the rule: the harness itself now keys its profile lookups on
    it, so a seat gets its role's cycle, ladder and effort offset. Kept as a
    name here because this module's callers read as board logic, not harness
    plumbing.
    """
    return harness.base_role(role)


#: The board kinds worth waking a manager for: a sub-agent's verdict or hand-off
#: (``task_review``, ``task_done``), a task that needs the manager back
#: (``task_blocked``, ``task_reopened``), a result or a question on the board, and an
#: agent parked on a usage limit (#146: switch it, or wait). An exit is not a kind that
#: wakes: :func:`wake_class` wakes for one that failed or left a claim open (P1 WS-2,
#: #279). A plain note, a decision, a claim, a clean exit, a switch or a restart is news,
#: not a decision the manager has to make — it arrives with the next wake or prompt delta.
MANAGER_WAKE_KINDS: frozenset[str] = frozenset(
    {
        "task_review",
        "task_done",
        "task_blocked",
        "task_reopened",
        "result",
        "question",
        # #146: an agent parked on a usage limit needs a decision (switch it, or
        # wait) — unless the automatic hand-over is moving it, which is its own kind,
        # `LIMITED_HANDING_OVER`, and no wake (#277). A hand-over that moved one is
        # news, not a decision: `switched` arrives with the next delta. One that could
        # not is the manager's to act on: `handover_failed`.
        "limited",
        "handover_failed",
        # P0-W1a (#122): an agent whose first message never started a turn sits idle
        # until someone tells it again or restarts it.
        "prompt_unsent",
    }
)

#: The kind of the usage-limit line when the automatic hand-over is about to move the agent
#: (``on_limit = "switch"``): the manager has nothing to do, so it is no wake kind. Woken by
#: a ``limited`` line, a manager following its cycle switched the agent too — once the
#: hand-over had finished, it moved the replacement again (#277). Its own KIND, not a
#: phrase in the text: a reworded line must not change who is woken (review of #304).
LIMITED_HANDING_OVER = "limited_handing_over"
#: Every kind a usage-limit line is written as, for the readers that show one.
LIMITED_KINDS: frozenset[str] = frozenset({"limited", LIMITED_HANDING_OVER})
#: The line ``[accounts] before_limit = "warn"`` writes when an agent's account reads over
#: ``switch_at`` and another has room (F2 of #400): the move ``switch`` would have made, named,
#: once per crossing of the line. The operator's to act on, so a human-board kind: no wake,
#: and in no teammate's delta (:data:`HUMAN_BOARD_KINDS`), where six agents on one full
#: account took a slot of every delta each. ``switch`` writes ``switched`` instead.
BEFORE_LIMIT_KIND = "before_limit"
#: What that line says of the hand-over.
HANDING_OVER_SAID = "moving it to another account automatically"

WakeClass = Literal["own", "wake", "info"]

#: Event kinds written for the HUMAN board only: the ● transition and a Claude
#: Code notification's feed line (#153). They never reach a teammate's prompt
#: delta or a manager's wake-up reason — no agent can answer another's permission
#: prompt, and each one would take a ``_DELTA_LIMIT`` slot from the real news.
#: ``captain_action`` is the captain's audit line (``services.captain.actions``):
#: one per tool call, reads included, for the owner — the effects it records
#: (a note, a claim, a tell) reach teammates as their own events. ``before_limit`` is
#: ``[accounts] before_limit = "warn"``'s line: a move for the operator to make.
#:
#: No agent-facing reader shows any of them: not the delta or the wake-up, and not
#: the recent updates of a briefing (:func:`_briefing_events`) or of the MCP
#: ``team_board``. Each leaves them out IN its query, before the LIMIT (the store's
#: ``exclude_kinds``). Dropped after it, or not at all, a few questions to the
#: captain briefed the next coder with five audit lines and no decision, and a run
#: of 62 of them hid a coder's result from a waiting manager's wake-up (review of
#: #240, finding 11).
HUMAN_BOARD_KINDS: frozenset[str] = frozenset(
    {"attention", "notice", "captain_action", BEFORE_LIMIT_KIND}
)

#: The one of them the human board's own recent list leaves out too (``aisquare
#: board``, its watch): the audit is one line per captain tool call, with the tool's
#: arguments and the owner's words, and it filled that list. The bell and the notices
#: stay, they are that board's own; ``aisquare captain log`` reads the audit.
CAPTAIN_AUDIT_KINDS: frozenset[str] = frozenset({"captain_action"})

#: The last sentence of every wake-up reason. Claude Code continues the turn with
#: the reason as its instruction, so the instruction must license stopping — a
#: reason that only says "here is news" is an invitation to loop.
WAKEUP_CLOSE = "If nothing needs you, stop."

NOTE_KINDS: frozenset[str] = frozenset({"note", "decision", "question", "result"})
"""What ``aisquare note --kind`` writes, and so what turn-end delivery hands an agent a note
addressed to it as (P0-W2, #276). A task added for a role names the role too, and is not a
note: the pool reaches an agent through its cycle, never by keeping it going."""


def _addressed_to_manager(to_role: str | None) -> bool:
    """Whether a board write is addressed to the manager (``--to manager``).

    The fleet's manager label and the manager role are the same word
    (``services.fleet.MANAGER_LABEL``), so one comparison covers both
    ``note --to manager`` and ``fleet tell manager``'s board-note fallback.
    Case- and space-insensitive because the CLI passes through whatever the
    operator typed.
    """
    return (to_role or "").strip().lower() == MANAGER_ROLE


def wake_class(event: TeamEvent, me: TeamSession) -> WakeClass:
    """What one board event is to the manager ``me`` (P1 WS-2, #279; fleet-tui §7.3).

    - ``own``: ``me`` caused it (its ``actor``): its own ``fleet stop``, written under the
      stopped agent's session. Never shown to it, and left out in the query
      (``exclude_actor``), as what it wrote is (``exclude_session``).
    - ``wake``: a kind of :data:`MANAGER_WAKE_KINDS`; or addressed to the manager (§7.3
      path 2: a mailbox that delivers only while the recipient is idle is not one); or an
      exit that failed (a non-zero status, or none: a kill or a loss) or that left a claim
      open (``meta.released``, owner Q4: an orphaned task).
    - ``info``: everything else — a clean exit, a switch, a restart, a claim, a note, a
      decision. It stays past the cursor and rides along with the next wake or delta.

    Every Stop's wake-up, its deferral, and the nudges of an exit read this one rule, so
    none of them disagrees about what is worth a manager's turn: each such turn re-sends
    the manager's whole context to act on nothing.
    """
    if event.actor is not None and event.actor == me.id:
        return "own"
    if event.kind in MANAGER_WAKE_KINDS or _addressed_to_manager(event.to_role):
        return "wake"
    if event.kind == "agent_exited" and exit_wakes(
        event.meta if event.meta is not None else _exit_meta_from_text(event.text)
    ):
        return "wake"
    return "info"


#: An exit's text as ``services.fleet._emit_exit`` wrote it before the details were stored:
#: ``coder-1 exited (0)``, ``(?)`` for no status, ``: <why>`` after it when there was one.
_EXIT_TEXT = re.compile(r" exited \((-?\d+|\?)\)(?:: (.+))?$")


def _exit_meta_from_text(text: str) -> dict[str, object] | None:
    """The details of an exit written before ``meta`` existed, read from its text, so an
    upgrade does not wake a manager once for every clean exit past its cursor (review of
    #336, 4). ``None`` for a text that does not say: that exit wakes, nothing says it was
    clean."""
    found = _EXIT_TEXT.search(text.split(" — stopped by ")[0])
    if found is None:
        return None
    status = None if found.group(1) == "?" else int(found.group(1))
    return {"status": status, "released": 0, "why": found.group(2)}


def exit_wakes(meta: Mapping[str, object] | None) -> bool:
    """Whether an ``agent_exited`` with these details wakes a manager (:func:`wake_class`).

    A failed exit (a non-zero status, or none: a kill or a loss), one that released an
    open claim, or one with a reason beyond its status (``why``: a hand-over whose
    replacement did not start) does. An exit from before the details (no ``meta``) does
    too: nothing says it was clean."""
    if meta is None:
        return True
    status = meta.get("status")
    released = meta.get("released")
    # A reason beyond its status (a hand-over whose replacement did not start) wakes too.
    return status != 0 or (isinstance(released, int) and released > 0) or bool(meta.get("why"))


# --- a manager's quiet (RLX R12, #145) ------------------------------------------------------

ECHO_WINDOW = timedelta(minutes=30)
"""How far back a task's review or done looks for its author's own word to the manager."""

ECHO_KINDS: frozenset[str] = frozenset({"task_review", "task_done"})
"""The task moves that repeat what their author has just told the manager."""

_TOLD_MANAGER_KINDS: frozenset[str] = frozenset({"note", "result", "decision"})
"""What can carry a move's news to the manager ahead of it. Never a question: a question asks,
and the manager's answer to it is not the news of the move that follows (#145's reopen)."""

IN_FLIGHT: frozenset[TaskStatus] = frozenset({"doing", "review"})
"""A task someone is working on or testing: a board with one is a fleet at work."""

STANDBY_META = "standby:"
"""``team_meta`` key prefix, then a manager's session id: its standby (:func:`standby_of`)."""

STALE_MARK = "(stale)"
"""What a board writes after a session quiet past :data:`_STALE_AFTER` and not on standby."""

STANDBY_MARK = "(on standby)"
"""What a board writes in its place after one on standby (:func:`standing_by`, RA10): quiet by
design, waiting on its person, and present."""

STANDBY_OFF_META = "standby-off:"
"""``team_meta`` key prefix, then a manager's session id: its ``team standby --off``. Until its
next turn begins, the question its last turn ended on does not put it back in standby
(:func:`standby_on_its_question`, :func:`standby_turn_began`)."""

WORK_RETURNS_KINDS: frozenset[str] = frozenset({"task_claimed", "task_reopened", "task_review"})
"""A task going back into flight after a standby began: work is back, and standby ends."""

HAND_STANDBY_QUIET = timedelta(hours=24)
"""How long a manager no fleet row holds stands by when its standby names no process of its own
(:attr:`Standby.process`: an agent that exports no pid, Codex's, or a mark set from a shell no
agent of its own runs): quiet past it, it reads gone (:func:`standing_by`)."""


def wakes_its_manager(
    event: TeamEvent, me: TeamSession, seat: managers_service.Seat | None
) -> bool:
    """:func:`wake_class` for the manager ``me`` among its project's others (``seat``,
    ``services.managers.seat_of``): what is on its own board as ever, what is on the project
    board only when it names ``me`` or every manager (MM1). ``None``: its project's one manager,
    which every rule here was written for."""
    kind = wake_class(event, me)
    if kind == "own":
        return False
    mine = managers_service.concerns(event, seat)
    return kind == "wake" if mine is None else mine


def is_echo(store: ContextStore, event: TeamEvent, me: TeamSession) -> bool:
    """Whether ``event`` only repeats what ``me`` has already read: a task's review or done
    right after its author's own word to the manager, about it. The coder's "DONE, moving to
    review" woke the manager; the review a minute later kept it going a second time to read
    the same news, at the end of the very turn that acted on the note (33 of 59 noise wakes
    on cli-next-release, R12's replay). Read in one delta with that note, the pair is one
    wake, as before.

    The word must be the author's LAST board act before the move (its notes and task
    writes), within :data:`ECHO_WINDOW`: a note or decision ``--to manager``, or a result
    (:data:`_TOLD_MANAGER_KINDS`), that the manager has read, about the SAME task
    (:func:`_about_the_task`). And nothing may come between them: no word addressed to the
    author, no reopen of the task (:func:`answered_since`). A second round's review after a
    reopen, a second task's review, and a verdict after an answered question all wake
    (#145's reopen, F1)."""
    if event.kind not in ECHO_KINDS or event.session_id is None or event.session_id == me.id:
        return False
    since = (event.created_at - ECHO_WINDOW).isoformat()
    acts = [
        said
        for said in store.filtered_events(
            event.project_id, session_id=event.session_id, since_iso=since, limit=50
        )
        if said.seq < event.seq and _board_act(said)
    ]
    if not acts:
        return False
    said = acts[-1]
    return (
        said.seq <= me.cursor
        and said.kind in _TOLD_MANAGER_KINDS
        and (said.kind == "result" or _addressed_to_manager(said.to_role))
        and _about_the_task(store, said, event)
        and not answered_since(
            store,
            event.project_id,
            event.session_id,
            said.seq,
            task_id=event.task_id,
            before=event.seq,
        )
    )


_TASK_NUMBER = re.compile(r"#(\d+)\b")
"""A task's number as agents write it in a note: ``DONE #134 …``."""


def _about_the_task(store: ContextStore, said: TeamEvent, move: TeamEvent) -> bool:
    """Whether the word ``said`` is about the task ``move`` moved, and that task alone: filed
    with it (``--task``), or filed with none and naming its number (``#N``) as the ONLY task
    number it names. A number that is no task on the board (a pull request's ``#507``) is not
    a task number. Agents write "DONE #134 …" far more often than they pass ``--task``: of the
    70 such pairs on cli-next-release's board, 20 were filed with the task, 25 named it alone,
    and 24 named other tasks too ("DONE #134; #135 is next"), which wake (the manager's ruling
    on #145's reopen)."""
    if move.task_id is None:
        return False
    if said.task_id is not None:
        return said.task_id == move.task_id
    task = store.get_task(move.task_id, project_ids=(move.project_id,))
    if task is None or task.number is None:
        return False
    named = {int(number) for number in _TASK_NUMBER.findall(said.text or "")}
    tasks_named = {
        number
        for number in named
        if number == task.number or store.task_by_number(move.project_id, number) is not None
    }
    return tasks_named == {task.number}


def _board_act(event: TeamEvent) -> bool:
    """Whether ``event`` is something its session did on the board: a note of any kind, or
    a task write. Not what hooks and the fleet file under it (an attention line, an exit)."""
    return event.kind in NOTE_KINDS or event.kind.startswith("task_")


def addressee_names(store: ContextStore, session_id: str) -> frozenset[str]:
    """The names a note reaches ``session_id`` by, lower case, as turn-end delivery reads
    them (:func:`_turn_end_delivery`): its role, the role its seat is numbered from, its
    label, the label of the fleet row it runs in (that row's role too: the session's), and its
    session's id, whole or short (:func:`session_ids`)."""
    session = store.get_session(session_id)
    row = store.fleet_agent_for_session(session_id)
    names: set[str] = session_ids(session_id)
    if row is not None:
        names |= {row.label, row.role or "", base_role(row.role or "")}
    if session is not None:
        names |= {session.role, base_role(session.role), session.label or ""}
    return frozenset(name.strip().lower() for name in names if name and name.strip())


def answered_since(
    store: ContextStore,
    board_id: str,
    session_id: str,
    seq: int,
    *,
    task_id: str | None = None,
    before: int | None = None,
) -> bool:
    """Whether, past board event ``seq`` (and before ``before``), someone else addressed
    ``session_id`` (a note to one of its :func:`addressee_names`) or reopened ``task_id``:
    news that its own last word did not carry. R12's echo (:func:`is_echo`) and watch's idle
    by design both end there (#145's reopen, F1 and F2)."""
    names = addressee_names(store, session_id)
    relevant = Relevance(
        task_ids=(task_id,) if task_id else (), names=tuple(sorted(names)), decisions=False
    )
    if not relevant.task_ids and not relevant.names:
        return False
    for later in store.events_since(
        board_id,
        seq,
        exclude_session=session_id,
        relevant=relevant,
        managers=managers_service.reads(store, session_id),
        limit=200,
    ):
        if before is not None and later.seq >= before:
            return False
        if later.kind in NOTE_KINDS and (later.to_role or "").strip().lower() in names:
            return True
        if later.kind == "task_reopened" and task_id is not None and later.task_id == task_id:
            return True
    return False


def work_in_flight(
    store: ContextStore, board_id: str, managers: Collection[str] | None = None
) -> bool:
    """Whether a task on ``board_id`` is being worked on or tested (:data:`IN_FLIGHT`): on the
    boards of ``managers`` alone, for one of several (``services.managers.reads``)."""
    return store.has_team_task_in(board_id, IN_FLIGHT, managers=managers)


@dataclass(frozen=True)
class Standby:
    """A manager waiting on its person (R12): ``why`` is ``explicit`` (``team standby``) or
    ``asked`` (its turn ended on a question to its person, nothing in flight)."""

    since: datetime
    why: str
    process: procs.ProcessRef | None = None
    """The agent process of a manager no fleet row holds, which ``team standby`` ran under
    (:func:`_agent_process`): the standby holds only while it runs (:func:`standing_by`).
    ``None`` for a manager a fleet row holds (its row says whether it runs), and where no pid
    could be told."""


def standby_of(store: ContextStore, me: TeamSession, *, tidy: bool = True) -> Standby | None:
    """``me``'s standby while it holds, else ``None``.

    One its manager asked for (``team standby``, ``explicit``) holds with tasks in flight,
    until ``--off`` or its person's next prompt (:func:`standby_turn_began`): a fleet of
    35 agents always has one, and the standby never held (#551). One watch inferred from a
    question to its person (``asked``) holds while nothing is in flight on its board
    (:func:`work_in_flight`), and ends for good when work comes back after it began
    (:data:`WORK_RETURNS_KINDS`): a fleet at work reaches a manager that did not ask for
    quiet. The person's next prompt ends it too.

    A mark that no longer holds for good is deleted, unless ``tidy`` is false: a reader of
    presence (:func:`standing_by`) writes nothing, the board panel's among them, which reads on
    the event loop."""
    raw = store.get_meta(STANDBY_META + me.id)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        standby = Standby(
            since=datetime.fromisoformat(data["since"]),
            why=str(data["why"]),
            process=_process_in(data),
        )
    except (ValueError, KeyError, TypeError):
        if tidy:
            store.delete_meta(STANDBY_META + me.id)
        return None
    if standby.why == "explicit":
        return standby
    reads = managers_service.reads(store, me.id)
    returned = store.filtered_events(
        me.project_id, since_iso=standby.since.isoformat(), managers=reads, limit=200
    )
    if any(e.kind in WORK_RETURNS_KINDS and e.created_at > standby.since for e in returned):
        if tidy:
            store.delete_meta(STANDBY_META + me.id)
        return None
    if work_in_flight(store, me.project_id, reads):
        return None
    return standby


def standing_by(
    store: ContextStore,
    sessions: Iterable[TeamSession],
    *,
    now: datetime | None = None,
    quiet_after: timedelta = _STALE_AFTER,
    rows: Iterable[FleetAgentStatus] | None = None,
    ask: bool = True,
) -> frozenset[str]:
    """The ids of ``sessions`` quiet past ``quiet_after`` that are on standby, and so present
    however long they stay quiet (RA10): a manager waiting on its person fires no hook, and
    read as gone at 30 minutes to every reader of presence. The one rule they read, through
    :func:`present`.

    Standby is known by its mark (``standby:<id>``, :func:`begin_standby`: ``team standby``, or
    watch's look at a turn that ended on a question to its person) while :func:`standby_of`
    says it holds. A session really gone never stands by, whatever mark outlived it:
    - one ended (``SessionEnd``, a prune, ``fleet stop``);
    - one the fleet started whose row has ended: stopped, paused, reaped, or a death a listing
      recorded (a crash, its window standing: ``fleet._end_dead_rows``);
    - one whose fleet row reads gone in ``rows``, the listing the caller holds
      (:func:`gone_in`: its pane gone, held by another tmux server, exited or paused).
      Without ``rows`` each candidate's own live row is asked when ``ask`` holds
      (``fleet.status_of``: one tmux call, only for a session with a mark, quiet past the
      window, with a live row); a caller that will hold the listing itself passes
      ``ask=False`` and takes :func:`gone_in` off at its paint, as the board panel does.

    A session no fleet row ever held (started by hand) has no row to say it went, so its standby
    is bound by the process ``team standby`` ran under (:attr:`Standby.process`), and it is
    gone at once when that process is: killed with no ``SessionEnd``, its terminal closed. A
    process whose pid went to another is told by when it started (``procs.inspect``: one ``ps``
    on macOS, a ``/proc`` read on Linux), asked only when ``ask`` holds; a caller that passes
    ``ask=False`` asks whether the pid runs (``procs.alive``), no process started. Where no
    process could be told (Codex exports no pid), it stands by for :data:`HAND_STANDBY_QUIET`
    of quiet, then reads gone. Gone, the captain's queue raises its coders' questions to the
    owner again, and a prune ends it.

    Only a manager stands by (``base_role``), as ``team standby`` allows only a manager: a mark
    on any other session holds nothing.

    Reads only, never writes (``tidy=False``): the board panel reads it on its event loop. One
    query when no manager is quiet with a mark, which is nearly always."""
    when = now or _now()
    quiet = [
        s
        for s in sessions
        if s.ended_at is None
        and base_role(s.role) == MANAGER_ROLE
        and when - s.last_seen_at > quiet_after
    ]
    if not quiet:
        return frozenset()
    marked = store.list_meta(STANDBY_META)
    quiet = [s for s in quiet if STANDBY_META + s.id in marked]
    if not quiet:
        return frozenset()
    in_fleet = store.fleet_labels_for_sessions([s.id for s in quiet])
    held: list[TeamSession] = []
    live_rows: list[FleetAgent] = []
    for session in quiet:
        row = store.fleet_agent_for_session(session.id) if session.id in in_fleet else None
        if session.id in in_fleet and row is None:
            continue  # the fleet started it, and its row has ended
        standby = standby_of(store, session, tidy=False)
        if standby is None:
            continue
        if row is None and not _hand_standby_holds(standby, session, when, ask=ask):
            continue  # started by hand, and its process is gone or its quiet too long
        held.append(session)
        if row is not None:
            live_rows.append(row)
    if not held:
        return frozenset()
    if rows is None and ask and live_rows:
        rows = _asked_rows(live_rows)
    gone = gone_in(rows) if rows is not None else frozenset()
    return frozenset(s.id for s in held if s.id not in gone)


def _hand_standby_holds(
    standby: Standby, session: TeamSession, when: datetime, *, ask: bool
) -> bool:
    """Whether the standby of ``session``, which no fleet row holds, still holds at ``when``:
    while the process it names runs (:func:`_still_runs`), else for :data:`HAND_STANDBY_QUIET`
    of quiet."""
    if standby.process is None:
        return when - session.last_seen_at <= HAND_STANDBY_QUIET
    return _still_runs(standby.process, ask=ask)


def _still_runs(process: procs.ProcessRef, *, ask: bool) -> bool:
    """Whether ``process`` runs: its pid does, and, when ``ask`` holds, it started when
    ``process`` did, so a pid that went to another process is not it. One that cannot be read
    is read as gone, as ``mcp_host`` reads it: it is the manager's own, this user's."""
    if not procs.alive(process.pid):
        return False
    if not ask:
        return True
    info = procs.inspect(process.pid)
    return info is not None and info.started == process.started


def _asked_rows(rows: Iterable[FleetAgent]) -> list[FleetAgentStatus]:
    """Each live fleet row's derived state, as a listing reads it (``fleet.status_of``); one
    tmux could not be asked about is left out, so it stands by as its store says."""
    from aisquare.services import fleet as fleet_service  # lazy: fleet imports this module

    asked: list[FleetAgentStatus] = []
    for row in rows:
        try:
            asked.append(fleet_service.status_of(row))
        except Exception:
            _log.debug("could not ask tmux about %s's standby", row.label, exc_info=True)
    return asked


def gone_in(rows: Iterable[FleetAgentStatus]) -> frozenset[str]:
    """The sessions whose fleet rows all read gone in ``rows``, a listing: each with no process
    there (not one of ``fleet.PROCESS_STATES``: exited, lost or paused) or held by another tmux
    server, out of reach (``FleetAgentStatus.held``, as RA4 reads it). A session one of whose
    rows has a process (a resume that kept its id beside the row it ended) is there."""
    from aisquare.services import fleet as fleet_service  # lazy: fleet imports this module

    seen: set[str] = set()
    there: set[str] = set()
    for status in rows:
        session_id = status.agent.session_id
        if not session_id:
            continue
        seen.add(session_id)
        if not status.held and status.state in fleet_service.PROCESS_STATES:
            there.add(session_id)
    return frozenset(seen - there)


def present(
    session: TeamSession,
    now: datetime,
    standing: Collection[str] = frozenset(),
    *,
    window: timedelta = _STALE_AFTER,
) -> bool:
    """Whether ``session`` is present on its board: not ended, and seen within ``window`` or on
    standby (``standing``, :func:`standing_by`). What every reader of "stale" and "no manager
    live" asks."""
    return session.ended_at is None and (
        now - session.last_seen_at <= window or session.id in standing
    )


def begin_standby(store: ContextStore, me: TeamSession, *, why: str) -> Standby:
    """Put ``me`` in standby from now (:func:`standby_of`). For a manager no fleet row holds,
    with the agent process this runs under (:func:`_agent_process`), which bounds it
    (:func:`standing_by`)."""
    hand = store.fleet_agent_for_session(me.id) is None
    standby = Standby(since=_now(), why=why, process=_agent_process(me) if hand else None)
    mark: dict[str, object] = {"since": standby.since.isoformat(), "why": standby.why}
    if standby.process is not None:
        mark |= {"pid": standby.process.pid, "started": standby.process.started}
    store.set_meta(STANDBY_META + me.id, json.dumps(mark))
    return standby


def _agent_process(me: TeamSession) -> procs.ProcessRef | None:
    """The process of ``me``'s agent that this command runs under, as rlx tells it: the pid
    its adapter exports (``pid_env``, read as ``orchestrator.env_agent_pid`` reads it: Claude
    Code's ``CLAUDE_PID``, which it writes into every process it starts, its tool shells'
    included), with its start, and only while that pid is one of this process's own ancestors
    (``mcp_host.claude_process``): a shell that inherited another agent's value names a
    process this command does not run under. ``None`` for an agent that exports no pid
    (Codex), and where none can be told."""
    adapter = recorded_adapter(me.agent)
    variable = adapter.capabilities.pid_env if adapter is not None else None
    if variable is None:
        return None
    try:
        return mcp_host.claude_process(names=(variable,))
    except Exception:
        _log.debug("could not tell the agent process of %s", me.id, exc_info=True)
        return None


def _process_in(mark: Mapping[str, object]) -> procs.ProcessRef | None:
    """The process a standby mark names (:func:`begin_standby`), or ``None``: none recorded,
    or not a pid and a start token."""
    pid, started = mark.get("pid"), mark.get("started")
    if isinstance(pid, bool) or not isinstance(pid, int) or not isinstance(started, str):
        return None
    return procs.ProcessRef(pid, started)


def standby_on_its_question(store: ContextStore, me: TeamSession) -> Standby | None:
    """``me``'s standby once its turn ended on a question to its person: begun now unless one
    holds already or work is in flight on its board (:func:`work_in_flight`). ``aisquare
    watch`` calls it when its look finds the manager ``asked`` (the phone's own test of a
    turn's last words), so the decision stays off the hooks; and it is watch's routine lines
    alone that standby holds, so a fleet with no watcher loses nothing."""
    standby = standby_of(store, me)
    if standby is not None:
        return standby
    if store.get_meta(STANDBY_OFF_META + me.id):
        return None  # turned off since that turn ended: it holds until the next one
    if work_in_flight(store, me.project_id, managers_service.reads(store, me.id)):
        return None
    return begin_standby(store, me, why="asked")


def standby_turn_began(store: ContextStore, session_id: str, *, by_person: bool) -> None:
    """A turn of ``session_id`` began (``UserPromptSubmit``): a ``team standby --off`` held
    only until now, and a prompt its person typed (``by_person``) ends its standby. A fleet
    wake or a teammate's ``fleet tell`` does not: standby holds watch's routine lines until
    its person speaks. Never raises.

    It runs on EVERY prompt of every agent, inside the prompt hook's own store session
    (``hooks.capture_prompt``): two key reads, and a write only for a mark that is there,
    which few sessions ever have. Its own session and two deletes cost every prompt a store
    open and two write transactions (#514's CI, brief 212)."""
    try:
        keys = [STANDBY_OFF_META + session_id, *([STANDBY_META + session_id] if by_person else [])]
        for key in keys:
            if store.get_meta(key) is not None:
                store.delete_meta(key)
    except Exception:
        return


def held_in_standby(event: TeamEvent) -> bool:
    """What a manager in standby is not woken for: a ``watch`` event its writer marked not
    urgent (an idle agent gone quiet, a pull request, an operator's source, freed capacity).
    Everything else that wakes it still does: a teammate's result or question, a task's
    move, a note to it, a failed exit, a limit, a hand-over that failed, an unsent first
    prompt, a dialog, a lost agent, and a note with no session (another board's manager or
    the person at a terminal, which the board cannot tell apart)."""
    return (
        event.kind == "watch"
        and isinstance(event.meta, Mapping)
        and event.meta.get("urgent", True) is False
    )


def manager_wakes(
    store: ContextStore,
    event: TeamEvent,
    me: TeamSession,
    standby: Standby | None,
    seat: managers_service.Seat | None = None,
) -> bool:
    """Whether ``event`` wakes the manager ``me``: :func:`wakes_its_manager` (``seat``, where
    its project has several), less an echo of news it has read (:func:`is_echo`) and, in
    standby, what standby holds (:func:`held_in_standby`). The one rule every door reads: the
    nudge, the Stop hook, its deferral."""
    if not wakes_its_manager(event, me, seat) or is_echo(store, event, me):
        return False
    return standby is None or not held_in_standby(event)


# --- a scheduled manager (#551, #41) ---------------------------------------------------------

SCHEDULED_DELTA_LIMIT = 50
"""A scheduled manager's delta page (``services.manager_seat``): woken for routine news at most
every N minutes, it reads that news in one turn rather than :data:`_DELTA_LIMIT` lines a turn.
Its prompt's delta is cut to :data:`_SCHEDULED_DELTA_BUDGET` too, and its Stop reason clips
its lines to its budget (:func:`_render_wakeup`)."""

_SCHEDULED_DELTA_BUDGET = 8_000
"""What a scheduled manager's prompt delta may cost, in characters, under the cap Claude Code
puts on a hook's output (:data:`HOOK_OUTPUT_CAP`); the lines past it wait for the next page."""

URGENT_KINDS: frozenset[str] = frozenset(
    {"question", "note", "limited", "handover_failed", "prompt_unsent", "agent_exited", "watch"}
)
"""The kinds a scheduled manager can be woken for at once (:func:`_urgent` decides), asked IN
the query: an urgent line behind a page of results is found all the same."""

_URGENT_PAGE = 200

DUE_META = "manager-due:"
"""``team_meta`` key prefix, then a scheduled manager's session id: the board seq through which
its routine news is due (:func:`_due_through`). It says how far routine news is due, never what
was read: the delta's cursor is the one read position, and a due line stays due until the
delta has passed it, a page at a time."""


@dataclass(frozen=True)
class Pending:
    """What is past a manager's cursor for it (:func:`pending_wake`). ``now``: the first event
    that wakes it now; ``held``: routine news a schedule holds until it is due; ``scheduled``:
    whether its project's policy is ``schedule`` (``services.manager_seat``)."""

    now: TeamEvent | None = None
    held: bool = False
    scheduled: bool = False


def schedule_of(store: ContextStore, me: TeamSession) -> tuple[manager_seat.Policy, str] | None:
    """The policy and fleet project of ``me`` when it is the manager, in the live ``manager``
    row, of a fleet project whose policy is ``schedule``; else ``None``: every board write
    wakes it, as every manager was woken before the policy. A manager launched by hand, which
    no row holds, has no fleet project to read a policy from."""
    if me.role != MANAGER_ROLE:
        return None
    row = store.fleet_agent_for_session(me.id)
    if row is None or row.ended_at is not None or not row.is_manager:
        return None
    policy = manager_seat.policy(store, row.project_id)
    return (policy, row.project_id) if policy.scheduled else None


def pending_wake(store: ContextStore, me: TeamSession) -> Pending:
    """What wakes the manager ``me`` now, the one rule its doors read: the nudge
    (``services.fleet._nudge``), the Stop hook and its deferral.

    Under ``every_write`` (the default): the first event of its delta's window that
    :func:`manager_wakes` counts, as always. Under ``schedule``: the first urgent event past
    its cursor (:func:`_urgent`), looked for past the window; else the first routine one (what
    :func:`manager_wakes` counts) that is due (:func:`_due_through`). Routine news that is not
    due yet is ``held``: a nudge records it for the tickers to send once it is."""
    standby = standby_of(store, me)
    scheduled = schedule_of(store, me)
    seat = managers_service.seat_of(store, me.id)
    if scheduled is None:
        candidates = _wake_candidates(store, me, seat=seat)
        return Pending(
            next((e for e in candidates if manager_wakes(store, e, me, standby, seat)), None)
        )
    policy, project = scheduled
    urgent = _first_urgent(store, me, project, seat)
    if urgent is not None:
        return Pending(urgent, scheduled=True)
    window = _wake_candidates(store, me, limit=SCHEDULED_DELTA_LIMIT * 3 + 1, seat=seat)
    routine = [event for event in window if manager_wakes(store, event, me, standby, seat)]
    if not routine:
        return Pending(scheduled=True)
    through = _due_through(store, me, policy, standby, routine[-1].seq)
    due = next((event for event in routine if event.seq <= through), None)
    return Pending(due, held=due is None, scheduled=True)


def _first_urgent(
    store: ContextStore,
    me: TeamSession,
    project: str,
    seat: managers_service.Seat | None = None,
) -> TeamEvent | None:
    """The first event past ``me``'s cursor that wakes it at once (:func:`_urgent`), read a page
    of :data:`URGENT_KINDS` at a time until the board ends."""
    names = _own_names(store, me)
    cursor = me.cursor
    while True:
        page = store.events_since(
            me.project_id,
            cursor,
            exclude_session=me.id,
            include_kinds=URGENT_KINDS,
            exclude_actor=me.id,
            managers=seat.reads if seat is not None else None,
            closed_boards=False,
            limit=_URGENT_PAGE,
        )
        found = next((e for e in page if _urgent(store, e, me, project, names, seat)), None)
        if found is not None or len(page) < _URGENT_PAGE:
            return found
        cursor = page[-1].seq


def _urgent(
    store: ContextStore,
    event: TeamEvent,
    me: TeamSession,
    project: str,
    names: frozenset[str],
    seat: managers_service.Seat | None = None,
) -> bool:
    """Whether ``event`` wakes ``me``, the scheduled manager of fleet ``project``, at once:

    - a question to it: by its session id, short or full, or a name of its own (``names``);
      or to ``manager``, or to no one, for its fleet (:func:`_for_its_fleet`);
    - a note from no session (its person, at a terminal or on the phone) addressed to it so;
    - ``limited``, ``handover_failed``, ``prompt_unsent``, an exit that wakes
      (:func:`exit_wakes`) and a watch line standby does not hold (a dialog, an agent asking,
      a crash): each for its fleet.

    An agent's note, a result, a task's move, a question to another agent and watch's routine
    lines are routine: they wait for their due time (:func:`pending_wake`). What is on the
    project board is urgent only where it names ``me`` or every manager (``seat``, MM1)."""
    kind = event.kind
    mine = managers_service.concerns(event, seat)
    if mine is False:
        return False
    if kind in ("question", "note"):
        if kind == "note" and event.session_id is not None:
            return False
        to = (event.to_role or "").strip().lower()
        if to and to != MANAGER_ROLE and not managers_service.to_every_manager(to):
            return to in names
        if kind == "note" and not to:
            return False
        return _for_its_fleet(store, event, project)
    if kind == "agent_exited":
        meta = event.meta if event.meta is not None else _exit_meta_from_text(event.text)
        if not exit_wakes(meta):
            return False
    elif kind == "watch":
        if held_in_standby(event):
            return False
    elif kind not in ("limited", "handover_failed", "prompt_unsent"):
        return False
    return _for_its_fleet(store, event, project)


def _own_names(store: ContextStore, me: TeamSession) -> frozenset[str]:
    """What a question names ``me`` by, and ``me`` alone: its session id, full and short, and
    its own names (:func:`addressee_names`), less ``manager``, which every manager on a hub
    answers to (:func:`_for_its_fleet` decides that one)."""
    own = {me.id.lower(), short_id(me.id).lower(), *addressee_names(store, me.id)}
    return frozenset(own - {MANAGER_ROLE})


def _for_its_fleet(store: ContextStore, event: TeamEvent, project: str) -> bool:
    """Whether ``event`` is for the manager of fleet ``project``, on a board the managers of
    several fleets may read (a hub): the fleet its writer stamped on it
    (``manager_seat.EVENT_PROJECT``); else that of the fleet row of the session it came from;
    else every fleet's, as before the stamp."""
    stamped = event.meta.get(manager_seat.EVENT_PROJECT) if event.meta is not None else None
    if isinstance(stamped, str):
        return stamped == project
    row = store.fleet_agent_for_session(event.session_id) if event.session_id else None
    return row is None or row.project_id == project


def _due_through(
    store: ContextStore,
    me: TeamSession,
    policy: manager_seat.Policy,
    standby: Standby | None,
    newest: int,
) -> int:
    """The board seq through which ``me``'s routine news is due, ``newest`` the last routine
    line past its cursor. Raised to the board's head when routine news falls due: no
    standby holds, and ``policy.minutes`` have passed since its last prompt (each prompt
    reads the whole delta, so it is when it last read the board). 0 while a standby holds;
    never raised under 0 minutes, where routine news waits for an urgent wake or its person."""
    if standby is not None:
        return 0
    key = DUE_META + me.id
    raw = store.get_meta(key) or ""
    through = int(raw) if raw.isdecimal() else 0
    if newest <= through or policy.minutes <= 0:
        return through
    last = me.prompted_at or me.started_at
    if _now() - last < timedelta(minutes=policy.minutes):
        return through
    through = store.latest_seq(me.project_id)
    store.set_meta(key, str(through))
    return through


def _scheduled_manager_named(store: ContextStore, board_id: str, name: str) -> str | None:
    """The fleet project of the scheduled manager on ``board_id`` that ``name`` (lower case)
    names by its session id or a name of its own (:func:`_own_names`), or ``None``: a question
    or a person's note to it wakes it at once, whichever fleet the writer is in. One read
    in a home where no fleet has a schedule."""
    if "schedule" not in store.project_settings(manager_seat.WAKE).values():
        return None
    for session in store.team_sessions(board_id):
        if session.ended_at is not None or session.role != MANAGER_ROLE:
            continue
        if name in _own_names(store, session):
            scheduled = schedule_of(store, session)
            return scheduled[1] if scheduled is not None else None
    return None


def _manager_stamp(
    store: ContextStore, kind: str, writer: str | None, to_role: str | None, project: str
) -> dict[str, object] | None:
    """The ``meta`` that says which fleet's manager a question or a person's note to
    ``manager`` is for (:func:`_for_its_fleet`): ``project``, as the nudge picked it
    (:func:`_nudge_target`), when a live ``manager`` row is there. ``None`` for any other
    write, and for one no fleet's manager was picked for."""
    to = (to_role or "").strip().lower()
    if not (kind == "question" and to in ("", MANAGER_ROLE)) and not (
        kind == "note" and writer is None and to == MANAGER_ROLE
    ):
        return None
    if not store.fleet_managers(project):
        return None
    return {manager_seat.EVENT_PROJECT: project}


def _fleet_stamp(agent: FleetAgent | None) -> dict[str, object] | None:
    """The ``meta`` of a fleet's system event (a limit, a failed hand-over): the fleet of
    the agent's row, whose manager it is for (:func:`_for_its_fleet`)."""
    return {manager_seat.EVENT_PROJECT: agent.project_id} if agent is not None else None


class TeamDisabledError(RuntimeError):
    """Raised when a team command runs with the orchestrator disabled (AISQUARE_TEAM=0)."""

    def __init__(self) -> None:
        super().__init__("the agent orchestrator is disabled (AISQUARE_TEAM=0)")


class ClaimLostError(RuntimeError):
    """Raised when a claim attempt loses to another session."""

    def __init__(self, task: TeamTask) -> None:
        holder = short_id(task.claimed_by) if task.claimed_by else "another session"
        super().__init__(f"task {task.id} is already claimed by {holder}")
        self.task = task


class DeliveryUnconfirmedError(RuntimeError):
    """A committed write could not be read back from a fresh store connection.

    Raised instead of returning success: a ✓ the store cannot corroborate is
    exactly the lying-success failure (#20) this read-back retires.
    """

    def __init__(self, ref: str, board_name: str) -> None:
        super().__init__(
            f"write {ref} was not confirmed on board {board_name} — not reporting success"
            # asq attaches (R13)
            + prog.shell_advice(f"; check `{prog.word()} log` before retrying")
        )
        self.ref = ref
        self.board_name = board_name


class ForeignSessionError(PermissionError):
    """A command an agent rlx launched runs (:func:`scope_to_launch`), or one a sandboxed
    agent's broker runs for it (``services.store_broker.CALLER_ENV``), named a session that
    is not its launch's own: one the agent's own hooks bound to that launch
    (``core.agent_sessions.bind_launch_session``)."""

    def __init__(self, ref: str, own: list[str]) -> None:
        mine = ", ".join(short_id(value) for value in own) or "none yet: its first hook has not run"
        super().__init__(
            f"--as {ref} is not this agent's own session (its own: {mine}): an agent's command "
            "acts only as the sessions its own launch registered"
        )
        self.ref = ref


class NoSuchTaskNumber(KeyError):
    """``12`` / ``#12`` names no task on the caller's board — said so, never looked for
    elsewhere."""

    def __init__(self, number: int, board: str) -> None:
        super().__init__(f"#{number}")
        self.number = number
        self.board = board

    def __str__(self) -> str:
        return f"no task #{self.number} on this board ({self.board})"


class NoSuchSession(KeyError):
    """``--as`` names no session: no id or id prefix, and no live fleet agent of the
    caller's project by that label (:func:`_session_named`). Said as the session it is,
    never as the task ref beside it: ``task claim <id> --as coder1`` said "nothing matches
    '<id>'" of a task that was there (SMOKE12, F4). ``why`` is what more there is to say:
    the agent by that label whose first hook has not bound a session yet."""

    def __init__(self, ref: str, why: str | None = None) -> None:
        super().__init__(ref)
        self.ref = ref
        self.why = why

    def __str__(self) -> str:
        return f"no session matches '{self.ref}'" + (f" ({self.why})" if self.why else "")


class TurnEndDeliveryError(RuntimeError):
    """A non-manager's turn-end delivery failed (P0-W2); the row still says ``waiting``.

    Raised only after the session is marked waiting, as :class:`ManagerWakeupError` is, so the
    CLI reports its own cost line (the notes wait for the agent's next prompt)."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(f"turn-end delivery failed ({type(cause).__name__}: {cause})")
        self.cause = cause


class ManagerWakeupError(RuntimeError):
    """The manager's wake-up branch failed; the row still says ``waiting``, as before.

    Raised only AFTER the session is marked waiting, so the CLI can swallow it and
    report the wake-up's own cost line ("the manager will not be woken by this
    turn's board updates") instead of the generic Stop line — which would be a
    wrong sentence: the board does show the session as waiting.
    """

    def __init__(self, cause: Exception) -> None:
        super().__init__(f"manager wake-up failed ({type(cause).__name__}: {cause})")
        self.cause = cause


@dataclass(frozen=True)
class StopDecision:
    """What a manager's ``Stop`` hook tells Claude Code: keep going, and why (§7.3).

    Printed by ``aisquare hook stop`` as the top-level ``{"decision": "block",
    "reason": …}`` object — the shape the hooks reference documents for Stop and
    SubagentStop (re-checked 2026-08-28: "Other events like PostToolUse and Stop
    continue to use top-level `decision` and `reason`"). The same reference
    offers ``{"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext":
    …}}``, which continues the conversation too but is labelled "Stop hook
    feedback" in the transcript rather than a hook error; switching is one
    function (``agent_adapters.types.block_reply``). Claude Code itself ends the turn
    after 8 consecutive blocks and caps hook output at 10,000 characters, truncating
    the rest — mid-JSON-string if it must, which costs the whole payload and not just
    the tail. The event COUNT
    does not bound that: ``event.text`` is unbounded board text, and the coder's
    own standing cycle asks for ``--note "how to verify + evidence"``. Measured
    with the real renderer: ten ``task_review`` events carrying a 2 KB note each
    rendered a 20,541-character reason, 20,603 as the JSON object — twice the
    cap. So :func:`_render_wakeup` budgets CHARACTERS (see
    :data:`_WAKEUP_REASON_BUDGET`) and the count limit is only the other half.
    """

    reason: str
    cursor: int
    """The event seq the manager's cursor advanced to — what the reason covers."""
    since: int = 0
    """The one it was at before: what it had been handed by the time it wrote its last message."""


@dataclass(frozen=True)
class Delivery:
    """The read-back receipt of one confirmed team-store write.

    ``seq`` is the event's stream position; ``None`` marks a confirmed
    no-event write (an idempotent ``task add`` that matched an existing row).
    """

    seq: int | None
    board_id: str
    board_name: str
    warning: str | None = None

    @property
    def receipt(self) -> str:
        """The human receipt appended to a ✓ line: where the write proved durable.

        Quotes the board's ``project_id``, not its display name — root
        directory names collide across checkouts, and a receipt must name
        its board unambiguously (the ``--json`` envelope always did).
        """
        if self.seq is None:
            return f"on {self.board_id}"
        return f"seq {self.seq} on {self.board_id}"


_DELIVERY: ContextVar[Delivery | None] = ContextVar("aisquare_team_delivery", default=None)


def last_delivery() -> Delivery | None:
    """The receipt of the most recent write in this call context (or ``None``).

    Deliberately out-of-band: the CLI and the MCP server both attach receipts
    to success output, and threading a receipt through every service signature
    would churn an API surface other RC work is touching in parallel. Each
    write resets this before doing anything, so a stale receipt can never leak
    into the next command's output. Hook ``_emit``s are exempt from read-back
    and never set a delivery: hooks print no success marker, so there is no ✓
    for a receipt to make honest.
    """
    return _DELIVERY.get()


_SUPERSEDES: ContextVar[TeamTask | None] = ContextVar("aisquare_task_supersedes", default=None)


def last_supersedes() -> TeamTask | None:
    """The terminal-status (``done``/``dropped``) task that the most recent ``add_task``
    bumped off its key, or ``None``.

    Out-of-band like :func:`last_delivery`, and for the same reason: ``add_task``'s
    return type is unpacked in a dozen call sites, so this rides a context var instead
    of growing a tuple everywhere. ``add_task`` resets it before doing anything.
    """
    return _SUPERSEDES.get()


def supersedes_note(task: TeamTask | None) -> str:
    """`` (supersedes done #1)`` after an add that bumped ``task`` off its key, else ``""``:
    what ``task add``, MCP ``task_add`` and the captain say, so a re-added done or
    dropped title never reads as the original (REVIEW-RC092-MI, minor 1)."""
    if task is None:
        return ""
    ref = f"#{task.number}" if task.number is not None else task.id
    return f" (supersedes {task.status} {ref})"


def short_id(value: str) -> str:
    """The display form of a session id (leading characters, git-style)."""
    return value[:_SHORT_ID]


def session_ids(session_id: str) -> set[str]:
    """What a note sent to ``session_id`` by its id names it by: the whole id, or the short one
    the board shows. ``note --to`` takes any text, and agents write either (MS1 round 2: 7 of
    4,913 lines on rlx's own board, 2 of them to a coder)."""
    return {session_id, short_id(session_id)}


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _require_enabled() -> None:
    if not orchestrator.team_enabled():
        raise TeamDisabledError()


def _project(store: ContextStore, cwd: Path | None, *, write: bool = False) -> ProjectInfo:
    """The board ``cwd`` resolves to, captured as #139 did while ``[projects] capture`` is on.

    Off, nothing is written: a read gets the project as resolved, whose board is empty
    when nobody added it, and a ``write`` there is refused
    (:class:`~aisquare.services.project.NotAdded`) — the board of a directory no list
    shows is not where anyone meant to post.
    """
    project = orchestrator.team_project(cwd)
    if not project_service.tracked(store, project):
        if write:
            raise project_service.NotAdded(project)
        return project
    project_service.capture(store, project)
    return project


def _emit(
    store: ContextStore,
    project_id: str,
    kind: str,
    text: str,
    *,
    session_id: str | None = None,
    task_id: str | None = None,
    to_role: str | None = None,
    actor: str | None = None,
    meta: dict[str, object] | None = None,
    manager: str | None = None,
) -> TeamEvent:
    """Write one board event — and, when configured, spool it for the gateway.

    Every board write funnels through here, which is why the spool call lives
    here and not at each of the twenty call sites: an insight the board records
    but the gateway never hears about is exactly the gap #50 exists to close.
    It runs after the commit and cannot raise, so a full disk costs a span, not
    a note. ``actor`` is who caused it when not its author (:attr:`TeamEvent.actor`),
    ``meta`` its details (:attr:`TeamEvent.meta`). ``manager`` is whose board it is on, where
    its writer knows and nothing it names says it (an agent's row, with no session to look it
    up by); left out, ``services.managers.addressed`` says, and whom news on no one manager's
    board is for.
    """
    event = TeamEvent(
        id=new_event_id(),
        project_id=project_id,
        session_id=session_id,
        kind=kind,
        text=text,
        task_id=task_id,
        to_role=to_role,
        created_at=_now(),
        actor=actor,
        meta=meta,
        manager=manager,
    )
    wakes = kind in MANAGER_WAKE_KINDS or (kind == "agent_exited" and exit_wakes(meta))
    stored = store.add_team_event(managers_service.addressed(store, event, wakes=wakes))
    insights.record_team_event(
        event_kind=stored.kind,
        text=stored.text,
        event_id=stored.id,
        session_id=stored.session_id,
        project_id=stored.project_id,
        task_id=stored.task_id,
        seq=stored.seq,
    )
    return stored


def _resolve_session(
    store: ContextStore, ref: str | None, *, acting: bool = True
) -> TeamSession | None:
    """The session ``ref`` names (an id, an id prefix or a fleet label:
    :func:`_session_named`); the one a command acts as unless it is only a filter
    (``acting``), which a brokered command, or one an agent rlx launched runs, may name only
    when it is its own (:func:`_acting_as`). Left out by an agent rlx launched, the one it acts
    as is its own: its launch's, else its fleet row's (:func:`_launch_sessions`), else none."""
    if ref is None:
        if acting and _LAUNCHED.get():
            own = (store.get_session(found) for found in _launch_sessions(store))
            return next((session for session in own if session is not None), None)
        return None
    session = _session_named(store, ref)
    return _acting_as(store, session, ref) if acting else session


#: What may be a fleet label: a spawn's (``services.fleet.LABEL``) or a bound role's, kept as
#: its role spells it (``data_eng-1``). A session id prefix that starts with a digit is none.
_MAYBE_LABEL = re.compile(r"[a-z][a-z0-9_-]{1,63}")


def _session_named(store: ContextStore, ref: str) -> TeamSession:
    """The session ``ref`` names: a whole session id; else the session of the live fleet
    agent it labels in the caller's project (:func:`_labelled_agent`); else an id prefix.

    A label is what a kickoff names when it is built before its agent's session exists (a
    Codex agent's, whose thread id it learns at its start): ``task claim <id> --as coder1``
    failed for every Codex agent spawned for a task (SMOKE12, F4). It is that agent's
    CURRENT session, as the fleet row has it (a ``/clear`` moves the row with its claims).
    Sound for every caller: a command run here acts as any session it names by id, so a
    label lends it nothing more; a command a sandboxed agent's broker runs still acts only
    as its launch's own (:func:`_acting_as`), whichever way it named it.

    A ref that is both a label and the prefix of another session's id is ambiguous
    (:class:`AmbiguousIdError`), never one of the two picked; one that is neither raises
    :class:`NoSuchSession`, as does a label whose agent has bound no session yet, and one
    UTF-8 cannot hold, which the store cannot be asked (review r39 of #113, finding 6)."""
    if not _utf8(ref):
        raise NoSuchSession(ref)
    ambiguous = False
    try:
        by_id = store.get_session(ref)
    except AmbiguousIdError:
        by_id, ambiguous = None, True
    if by_id is not None and by_id.id == ref:
        return by_id
    agent = _labelled_agent(store, ref)
    if agent is None:
        if ambiguous:
            raise AmbiguousIdError(ref)
        if by_id is None:
            raise NoSuchSession(ref)
        return by_id
    labelled = store.get_session(agent.session_id) if agent.session_id else None
    if ambiguous or (by_id is not None and (labelled is None or labelled.id != by_id.id)):
        raise AmbiguousIdError(ref)
    if labelled is None:
        raise NoSuchSession(
            ref, f"fleet agent {agent.label} has no session yet: its first hook has not run"
        )
    return labelled


def _labelled_agent(store: ContextStore, ref: str) -> FleetAgent | None:
    """The live fleet agent labelled ``ref`` in the caller's project, or ``None``.

    The caller's project is its own fleet row's (``AISQUARE_FLEET_AGENT``: a window's, and
    its broker's, which runs in the launch's environment), else its directory's
    (``orchestrator.directory_project``: a worktree answers as its principal checkout).
    Labels are unique among a project's live agents only, so never another project's.
    Asked only of a ref that may be a label and a live agent holds: one cheap read of the
    live rows, then the directory's ``git`` call only when its own row did not answer."""
    if _MAYBE_LABEL.fullmatch(ref) is None:
        return None
    # Newest first, as ``fleet_agent_by_label`` picks a label's row.
    named = [agent for agent in reversed(store.live_fleet_agents()) if agent.label == ref]
    if not named:
        return None
    own_row = orchestrator.env_fleet_agent()
    row = None
    if own_row is not None:
        with suppress(AmbiguousIdError):
            row = store.get_fleet_agent(own_row)
    if row is not None:
        mine = next((agent for agent in named if agent.project_id == row.project_id), None)
        if mine is not None:
            return mine
    try:
        here = orchestrator.directory_project().id
    except Exception:  # a directory that cannot be asked names no project: no label then
        return None
    return next((agent for agent in named if agent.project_id == here), None)


def brokered() -> bool:
    """Whether this command is one a sandboxed agent's broker runs for it
    (``services.store_broker.CALLER_ENV``)."""
    from aisquare.services.store_broker import brokered_call

    return brokered_call()


_LAUNCHED: ContextVar[bool] = ContextVar("aisquare_team_launched", default=False)
"""Set while a board command an agent rlx launched runs (:func:`scope_to_launch`)."""


def scope_to_launch(environ: Mapping[str, str] | None = None) -> Callable[[], None] | None:
    """Scope the board command this process runs to the agent rlx launched that runs it, as a
    broker scopes a sandboxed agent's (#113, the R2 review's S1): ``--as`` names one of its
    launch's own sessions, or is left out and is its own (:func:`_resolve_session`), and a
    task it names is one of its launch's own board (:func:`_own_task`). Every agent rlx starts
    is told by what its launch set (``store_broker.agent_tree``: its tree, its launch id), as
    ``task add --detail-file`` tells it (#103). A person, the owner or a manager at a shell of
    their own, and a command a broker runs (scoped as ever), are left as they were: ``None``.
    Otherwise the function that ends the scope, which the CLI runs when the command is done
    (``cli.app.LAUNCH_SCOPED_COMMANDS``: the board's commands, never the hooks' or the MCP
    servers', which act for sessions of their own)."""
    from aisquare.services.store_broker import agent_tree, brokered_call

    if brokered_call(environ) or agent_tree(environ) is None:
        return None
    token = _LAUNCHED.set(True)
    return lambda: _LAUNCHED.reset(token)


def _scoped() -> bool:
    """Whether this command acts only as its launch's own: a brokered one, or one an agent rlx
    launched runs (:func:`scope_to_launch`)."""
    return brokered() or _LAUNCHED.get()


def launch_board() -> str | None:
    """:func:`_launch_board`, with a store of its own: what rlx's MCP server binds its tools
    to for an agent rlx launched (``mcp_server._launch_board``)."""
    with store_session() as store:
        return _launch_board(store)


def _launch_board(store: ContextStore) -> str | None:
    """The board of the agent rlx launched that this process runs for, by its launch's tokens
    in its environment: its launch's own sessions' (:func:`_launch_sessions`), else its fleet
    row's; ``None`` when neither says. A command it runs then names no task
    (:func:`_own_task`)."""
    for session_id in _launch_sessions(store):
        session = store.get_session(session_id)
        if session is not None:
            return session.project_id
    row_id = os.environ.get("AISQUARE_FLEET_AGENT", "").strip()
    if row_id:
        with suppress(AmbiguousIdError):
            row = store.get_fleet_agent(row_id)
            if row is not None:
                return row.project_id
    return None


def _task_to_change(
    store: ContextStore,
    ref: str,
    board_id: str | Callable[[], str],
    session: TeamSession | None,
) -> TeamTask:
    """:func:`_own_task` for a command of ``session``'s that changes it, refused to one of
    several managers, or its agent, where the task is another's (``managers.NotYours``)."""
    task = _own_task(store, ref, board_id)
    managers_service.refuse_task(store, task, session.id if session is not None else None)
    return task


def _refuse_as_signed(store: ContextStore, session: TeamSession | None, *texts: str | None) -> None:
    """``managers.refuse_as_signed`` for what a command of ``session``'s writes about a task: its
    title, its contract, or why it is blocked, open again or done. Each is read by itself: a
    reason stands on the board behind the title."""
    for text in texts:
        if text:
            managers_service.refuse_as_signed(store, text, session.id if session else None)


def _own_task(store: ContextStore, ref: str, board_id: str | Callable[[], str]) -> TeamTask:
    """The task ``ref`` names (:func:`find_task`: a number on ``board_id``, the caller's,
    else an id); for a command a sandboxed agent's broker runs, only one of its launch's
    own board (``services.store_broker.BOARD_ENV``): task ids resolve across every board,
    and a task of another one done, blocked or released from a sandbox would retire that
    board's assignments and wake its manager (review r10 of #113, finding 3)."""
    from aisquare.services.store_broker import OutOfScope, own_board

    task = find_task(store, ref, board_id)
    if task is None:
        raise KeyError(ref)
    board = own_board()
    if board is None and _LAUNCHED.get():
        board = _launch_board(store)
        if board is None:
            raise OutOfScope(
                f"task {task.id}: this agent's own board is not known yet (no session of its "
                "launch is on a board), and an agent's command names only its own board's tasks"
            )
    if board is not None and task.project_id != board:
        raise OutOfScope(
            f"task {task.id} is on another board than this agent's: an agent's command names "
            "only its own board's tasks"
        )
    return task


def _out_of_board(message: str) -> NoReturn:
    """Refuse a ref to another board's task: ``ValueError`` as ever, and for a command a
    sandboxed agent's broker runs the scope refusal, which leaves its record (review r11
    of #113, finding 13)."""
    from aisquare.services.store_broker import OutOfScope

    if _scoped():
        raise OutOfScope(message)
    raise ValueError(message)


def note_refusal(project_id: str, text: str, *, key: str) -> bool:
    """Put ``text`` on ``project_id``'s board for its manager, once per ``key``: a refusal
    of what a sandboxed agent asked its broker for (``services.store_broker.
    record_refusal``). ``False`` when this key's note is there already."""
    with store_session() as store, store.transaction():
        # One transaction: a note that fails takes its once-only mark back with it, or that
        # launch's refusals of this kind were never noted again (review r12 of #113, 10).
        if not store.set_meta_once(key, _now().isoformat()):
            return False
        row = orchestrator.env_fleet_agent()
        agent = store.get_fleet_agent(row) if row is not None else None
        # Its own manager's to see to, of several: no session is named, so the row says whose.
        whose = agent.manager if agent is not None else None
        _emit(store, project_id, "note", text, to_role="manager", manager=whose)
    return True


def _acting_as(store: ContextStore, session: TeamSession, ref: str) -> TeamSession:
    """``session``, when this command may act as it: any session for a command a person runs
    at a shell of their own, only its launch's own for one an agent rlx launched runs
    (:func:`scope_to_launch`; #113) or a sandboxed agent's broker runs (:func:`brokered`).
    Its own are the sessions bound to the launch's tokens, which its environment carries (a
    broker's, the launch's, never the caller's) and only the agent's own hooks bind; for a
    sandboxed agent from outside the sandbox, where nothing inside it writes
    (``types.store_read_only``)."""
    if not _scoped():
        return session
    own = _launch_sessions(store)
    if session.id not in own:
        raise ForeignSessionError(ref, own)
    return session


def _launch_sessions(store: ContextStore) -> list[str]:
    """The sessions bound to this process's launch tokens (the launch's, then its fleet
    agent's), each once: a brokered command's own (:func:`_acting_as`). While none is, the one
    its live fleet row's launch record names (:func:`_recorded_sessions`)."""
    bound = dict.fromkeys(
        bound
        for prefix, token in agent_sessions.launch_tokens()
        if (bound := store.get_meta(f"{prefix}-session:{token}"))
    )
    return list(bound) or _recorded_sessions(store)


def _recorded_sessions(store: ContextStore) -> list[str]:
    """The session the launch record of this process's fleet row names (``core.launch_seal``),
    or none: the one its spawn gave it or its restart resumed, known before any hook of the new
    launch has run, and since then the one its own agent's hook reported. A restarted agent was
    refused its own ``--as`` until such a hook had bound it (reviewer-gs1, board 14452; SL1).
    Never the row's own ``session_id``: a fresh hand-over's row starts on the session whose
    claims it takes over, another agent process's. A record is written outside any sandbox, by
    the spawn and the agent's own hooks.

    Only while the row is live: a record outlives its row, and what is left running of an
    agent that ended or was replaced acts as no session by it. Its session's claims are the
    replacement's now, or back in the pool (review of SL1, 1)."""
    row = orchestrator.env_fleet_agent()
    record = launch_seal.read(row) if row is not None else None
    if not isinstance(record, launch_seal.LaunchRecord) or record.session is None:
        return []
    agent = store.get_fleet_agent(record.id)
    live = agent is not None and agent.id == record.id and agent.ended_at is None
    return [record.session.id] if live else []


@dataclass(frozen=True)
class _Board:
    """Where a command delivers, and how to talk about it in receipts: ``name`` is the
    project's as every list names it (``project.display_name``: its nickname, else its
    directory, else its id), from its stored row."""

    id: str
    name: str
    root: Path | None
    warning: str | None = None


TASK_NUMBER_REF = re.compile(r"^#?([0-9]{1,6})$")
"""A task ref that is a board number: ``12`` or ``#12`` (:func:`find_task`)."""


def task_number_of(ref: str) -> int | None:
    """The board number ``ref`` spells (``12``, ``#12``), or ``None`` when it is not one."""
    match = TASK_NUMBER_REF.match(ref.strip())
    return int(match.group(1)) if match else None


def task_label(task: TeamTask) -> str:
    """``#12 tsk_01m4…`` — the number people read, then the id agents keep working with."""
    return f"#{task.number} {task.id}" if task.number is not None else task.id


def find_task(store: ContextStore, ref: str, board_id: str | Callable[[], str]) -> TeamTask | None:
    """The task ``ref`` names, a board number first: ``12`` or ``#12`` on ``board_id``.

    ``board_id`` is the CALLER's board (:func:`_caller_board_id`): numbers are per
    project, so ``7`` means this board's seventh task, never another's. Given as a
    callable, it is asked only for a number: working the board out runs ``git`` in the
    current directory, which an id never needs, and Remote's claim and close, which pass
    the id they resolved, paid it on every write, and failed in a directory since removed
    (review of #259, round 13). A number the
    board does not have, ``12`` or ``#12``, raises :class:`NoSuchTaskNumber` and is never
    looked for as an id: the tail lookup (``get_task``) spans every board, so ``12``
    would close whichever task's id happens to end in ``12``, here or on another
    project's board (review of #261, M1). No real ref needs it: old board lines showed
    eight-character tails, which :data:`TASK_NUMBER_REF` never matches. Anything else is
    the id lookup it always was: a full id, a prefix, a tail. A ref UTF-8 cannot hold (a
    lone surrogate: a shell's byte that is not UTF-8, ``tsk_$'\\xff'``) names no task, and
    the store cannot be asked it: a traceback before (review r39 of #113, finding 6).
    """
    number = task_number_of(ref)
    if number is None:
        return store.get_task(ref) if _utf8(ref) else None
    board = board_id() if callable(board_id) else board_id
    task = store.task_by_number(board, number)
    if task is None:
        raise NoSuchTaskNumber(number, _board_of(store, board).name)
    return task


def _caller_board_id(store: ContextStore, session: TeamSession | None, cwd: Path | None) -> str:
    """The board a task ref is read on: the session's (``--as``), else the directory's —
    as :func:`_board` delivers, but without registering anything for a read."""
    if session is not None:
        return session.project_id
    return orchestrator.team_project(cwd).id


def _board_of(store: ContextStore, project_id: str) -> _Board:
    """The board a known project id names (for task-ref commands).

    One forgotten since is still named and rooted by its row: its tasks and events are
    kept, and the agents whose rows recorded it still read it. Read as one the store does
    not hold, a note ``fleet tell`` or the phone put on a forgotten hub was named by its id
    and rooted in the caller's directory, with a ``git rev-parse``, not the hub's (review of
    #259, round 32, 7/9)."""
    project = store.get_project(project_id, include_forgotten=True)
    if project is None:
        return _Board(id=project_id, name=project_id, root=None)
    return _Board(id=project_id, name=project_service.display_name(project), root=project.root)


def _board_named(store: ContextStore, project: ProjectInfo) -> _Board:
    """``project``'s board, named by its stored row: one worked out from a directory
    (``orchestrator.team_project``) carries no nickname. Named by its folder, a refusal
    said "no task #99 on this board (api-v2)" of the project every list calls "Billing"
    (review of #259, round 14)."""
    named = store.get_project(project.id) or project
    return _Board(id=project.id, name=project_service.display_name(named), root=project.root)


def _board(
    store: ContextStore, session: TeamSession | None, cwd: Path | None, *, write: bool = False
) -> _Board:
    """The board an attributed command delivers to (``write``: :func:`_project`'s).

    With ``--as`` the SESSION's registered board wins — a session legitimately
    works across many worktrees and subdirectories, so cwd is a hint, not an
    identity (#20's misrouting bug: cwd resolution silently sent writes to a
    different board than the session's audience). Without a session, cwd
    resolves the board exactly as before. A cwd that disagrees with the
    session's board produces a warning, never a reroute. A command a sandboxed agent's
    broker runs delivers only to its launch's board (``services.store_broker.BOARD_ENV``), and
    so does an MCP tool of any agent rlx launched (``mcp_server._launch_board``), asked before
    any project is registered.
    """
    from aisquare.services.store_broker import OutOfScope, own_board

    own = own_board()
    if session is None:
        if own is not None and orchestrator.team_project(cwd).id != own:
            raise OutOfScope(
                "this directory's board is not this agent's: an agent's command writes only "
                "its own board"
            )
        return _board_named(store, _project(store, cwd, write=write))
    board = _board_of(store, session.project_id)
    if own is not None and board.id != own:
        raise OutOfScope(
            f"session {short_id(session.id)} is on another board than this agent's launch: "
            "an agent's command writes only its own board"
        )
    cwd_board = orchestrator.team_project(cwd)
    if cwd_board.id == board.id:
        return board
    warning = (
        f"cwd resolves to board {_board_named(store, cwd_board).name}, but session "
        f"{short_id(session.id)} belongs to {board.name} — delivered to {board.name}"
    )
    return _Board(id=board.id, name=board.name, root=board.root, warning=warning)


def _confirm_event(event: TeamEvent, board: _Board) -> TeamEvent:
    """Prove the write landed: re-read the event through a FRESH connection.

    The connection that wrote the row would happily report its own state; a
    new one sees only what actually committed, on the board it committed to.
    Returns the stored event (authoritative ``seq``) or raises
    :class:`DeliveryUnconfirmedError` — callers must not print success first.
    """
    with store_session() as store:
        stored = store.get_event(event.id)
    if stored is None or stored.project_id != board.id:
        raise DeliveryUnconfirmedError(event.id, board.name)
    return stored


def _record_delivery(event: TeamEvent, board: _Board) -> TeamEvent:
    """Confirm ``event`` on ``board`` and publish the receipt for this write."""
    stored = _confirm_event(event, board)
    _DELIVERY.set(
        Delivery(seq=stored.seq, board_id=board.id, board_name=board.name, warning=board.warning)
    )
    return stored


def session_account(
    transcript_path: str | None, agent: str | None = None, row: FleetAgent | None = None
) -> str | None:
    """Which agent config dir (account) a session of ``agent`` runs under, or ``None``: what
    to read where its hook did not name it.

    Asked in the order that cannot be fooled by a shared directory (P2-W7, #198):

    1. the fleet ``row``'s ``account_slot``: the account the launch chose, recorded (one
       ladder numbers every agent's slots);
    2. the agent's home variable (``AgentAdapter.home_env``: ``CLAUDE_CONFIG_DIR``) in the
       hook's environment, which the launch sets for that account;
    3. the transcript path in the payload (``<config-dir>/projects/<slug>/<id>.jsonl``,
       Claude Code's), for a session nothing launched: under a shared root (a slot's
       ``projects/`` linked to the plain claude's, #198's workaround) it names the shared
       directory, not the account. An agent whose hook commands name their config dir
       (``capabilities.hook_names_home``: Codex's ``--config-dir``) is not told its home
       otherwise, so nothing here guesses it from the transcript.
    """
    adapter = recorded_adapter(agent)
    if adapter is None:
        return None
    if row is not None and row.account_slot is not None:
        from aisquare.core import claude_accounts as accounts_core  # lazy: no import cycle

        # The row's own agent's account in its number: a Claude Code and a Codex account can
        # share one (a 0.9.2 rollback's), and the other agent's is never this session's (#106).
        account = accounts_core.find_account(row.account_slot, agent=adapter.id)
        if account is not None:
            return str(account.config_dir)
    env = os.environ.get(adapter.home_env, "").strip()
    if env:
        return env
    if transcript_path and not adapter.capabilities.hook_names_home:
        path = Path(transcript_path)
        # …/<config-dir>/projects/<project-slug>/<session-id>.jsonl
        if len(path.parents) >= 3 and path.parents[1].name == "projects":
            return str(path.parents[2])
    return None


def slot_labels_via(store: ContextStore) -> Mapping[int, str]:
    """Slot → label through the caller's OWN store handle, for a board rendered inside a hook.

    The alias everywhere (review of #205, finding 10 and third round) — but a
    hook renders the board while it holds a session with pending writes, and a
    second connection opened underneath would wait on that write until the
    busy timeout, so the labels are read through the handle it already has.
    Fails open to ``{}``: ``account N`` is the fallback everywhere.
    """
    from aisquare.services import claude_accounts as accounts_service  # lazy: no import cycle

    try:
        return accounts_service.slot_labels(store=store)
    except Exception:
        return {}


def account_label(account: str | None, labels: Mapping[int, str] | None = None) -> str | None:
    """The short display form of an account.

    The slot's label from ``labels`` (``services.claude_accounts.slot_labels``:
    the alias when one is set) when the caller has them, else the built-in
    name — ``plain claude`` for slot 1, ``account N`` for a managed slot — and
    the directory name for one the CLI does not own. A managed slot's
    directory is named by its number alone (``…/claude-accounts/2``), and a
    bare ``[2]`` beside a session row would read as a count. Slot 1 is the
    plain claude's own directory, which ``managed_slot`` does not know, so the
    slot is read with ``slot_of``: through ``managed_slot`` alone an aliased
    slot 1 was ``.claude`` on the board and in ``watch`` while ``fleet ls``
    and the agent header said its alias (review of #205, fourth round).
    """
    if not account:
        return None
    from aisquare.services import claude_accounts as accounts_service  # lazy: no import cycle

    slot = accounts_service.slot_of(account)
    if slot is not None:
        named = (labels or {}).get(slot)
        if named:
            return named
        return claude_accounts_core.slot_name(slot)
    return Path(account).name


def task_key(title: str) -> str:
    """Derive the idempotency key for a task: a slug of its title, in any script (#270).

    The title is NFKC-normalised and casefolded, and every run of characters that are not
    letters, digits or marks (Unicode ``L*``, ``N*``, ``M*``) becomes one ``-``. A mark is
    kept only after a letter, digit or mark it belongs to: Devanagari is not split at the
    virama, and the variation selector after an emoji (U+FE0F) is not a key of its own, as
    it was for ``⚠️`` and ``✔️`` alike (review of #314). ``[a-z0-9]`` alone keyed every title
    with no ASCII letter ``task``, so the second such ``task add`` returned the first. An
    ASCII title keys exactly as before (:func:`_legacy_task_key`); a title with nothing
    left to slug, only emoji, is keyed by a hash of it.
    """
    slug = _title_slug(title)
    if slug:
        return slug[:64]
    if title.isascii():
        return "task"
    folded = unicodedata.normalize("NFKC", title).casefold()
    return "t-" + hashlib.sha256(folded.encode()).hexdigest()[:12]


def _title_slug(title: str) -> str:
    """:func:`task_key`'s slug of ``title``, before it is clipped to 64 characters."""
    folded = unicodedata.normalize("NFKC", title).casefold()
    kept: list[str] = []
    for char in folded:
        category = unicodedata.category(char)[0]
        belongs = category in "LN" or (category == "M" and bool(kept) and kept[-1] != "-")
        kept.append(char if belongs else "-")
    return re.sub(r"-+", "-", "".join(kept)).strip("-")


def _same_title(one: str, other: str) -> bool:
    """Whether two titles name one task as their keys do (case and punctuation folded), with
    nothing clipped: two titles whose first 64 slug characters match are two titles."""

    def identity(title: str) -> str:
        return _title_slug(title) or unicodedata.normalize("NFKC", title).casefold()

    return identity(one) == identity(other)


def _legacy_task_key(title: str) -> str:
    """The key a title had before #270, which tasks added then are stored under."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:64] or "task"


class _Nowhere(enum.Enum):
    """The type of :data:`NOWHERE`."""

    NOWHERE = "nowhere"


NOWHERE: Final = _Nowhere.NOWHERE
"""The ``cwd`` of a writer with no directory of its own: the phone's task write that names no
project. ``None`` is this process's directory, a shell's own; the directory Remote (or
``asq``) was started in is nobody's, and of several managers on a board it picks none
(:func:`_reading_manager`). Read as the process's, a done from the phone on a task no row
works woke the manager of whichever project Remote was started in (review of #259, round
28, 5/10)."""


def _nudge_target(
    store: ContextStore,
    writer: str | None,
    board_id: str,
    cwd: Path | _Nowhere | None = None,
    *,
    task: TeamTask | None = None,
) -> str:
    """The project whose manager a nudge for session ``writer``'s write on board ``board_id``
    wakes: that of the writer's own live fleet row; with none, for a write on ``task``, that
    of the task's own row (:func:`_task_row`); else that of the manager that reads the board
    (:func:`_reading_manager`); else ``board_id``'s, as every nudge was. The live rows those
    two look among are read once: each read is every live row, twice on every phone, shell
    and MCP task write by a writer with no row (review of #259, round 28, 7/10).

    Which manager is a fleet question, the news a board one (docs/fleet.md, "Under a hub: one
    board, many fleet projects"): the nudge types a fixed line into the manager row's pane,
    and the delta that line wakes it to is read from the manager's session's board. Under
    ``AISQUARE_TEAM_HUB`` every session is on the hub's board, where no manager has a row, so
    a coder's ``task done`` or ``task review``, a question to the manager and a manager's own
    deferred wake reached nobody, or woke the hub directory's own manager. The row is the
    writer's, in whichever project: a coder's manager is in its own row's project, as round
    22 spawns it there, and a manager's Stop wakes its own row (review of #259, round 24,
    4/6). A writer with no row (the phone, the human's own shell, an MCP client, a manager
    launched by hand) woke the board's project's manager: under a hub the hub's, where no
    manager has a row, so a note to the manager from the phone never woke it (round 25,
    5/10). Read in the write's own store session, after the write: it cannot raise, as a
    read that fails costs the nudge its target, never the write. The manager it names is
    woken only when it reads ``board_id`` (``fleet.nudge_manager``'s ``board``, which
    :func:`_nudge_manager` passes).

    A task write knows its project better than the writer's directory does. Asked by the
    directory, a ``task done`` from ``~`` or through the MCP server, outside every root, woke
    nobody, and the phone's done with no project, in the pinned one's root, woke that
    project's manager for another's task (review of #259, round 27, 3/7). ``task`` is the
    task as it was before the write, so its rows still name it and its claim is still held.
    """
    try:
        row = store.fleet_agent_for_session(writer) if writer is not None else None
        if row is not None:
            return row.project_id
        live = store.live_fleet_agents()
        row = None if task is None else _task_row(store, task, live)
        if row is not None:
            return row.project_id
        return _reading_manager(store, board_id, cwd, live) or board_id
    except Exception:
        return board_id


def _task_row(store: ContextStore, task: TeamTask, live: Sequence[FleetAgent]) -> FleetAgent | None:
    """The live fleet row a task is worked in: the newest of ``live``, the live rows, spawned
    for it, else the row of the session that claimed it."""
    spawned = [row for row in live if row.task_id == task.id]
    if spawned:
        return spawned[-1]
    if task.claimed_by is None:
        return None
    return store.fleet_agent_for_session(task.claimed_by)


def _reading_manager(
    store: ContextStore, board_id: str, cwd: Path | _Nowhere | None, live: Sequence[FleetAgent]
) -> str | None:
    """The project of the ``manager`` row of ``live``, the live rows, whose agent reads board
    ``board_id``, as its spawn recorded (``FleetAgent.board``). Of several, as under a hub,
    the one whose project's root holds the writer's directory, ``cwd`` or this process's (the
    phone writes a project's note in its root), the deepest root of those that do; of none
    that holds it, none, and none for a writer with no directory (:data:`NOWHERE`).

    The deepest, not the oldest: a project rooted in a sub-folder of another's reads the same
    board, the checkout's, and its directory is inside both roots, so a note to its manager
    from the phone woke the older project's, and its own waited on (review of #259, round 26,
    5/11).
    """
    managers = [row for row in live if row.is_manager and row.board == board_id]
    if len({row.project_id for row in managers}) == 1:
        return managers[0].project_id  # one project's: each of its managers is asked (MM1)
    if isinstance(cwd, _Nowhere):
        return None
    here = (cwd or Path.cwd()).resolve()
    holding = [
        project
        for manager in managers
        for project in [store.get_project(manager.project_id)]
        if project is not None and here.is_relative_to(project.root)
    ]
    deepest = max(holding, key=lambda project: len(project.root.parts), default=None)
    return deepest.id if deepest is not None else None


def _wake_the_answered(board_id: str) -> None:
    """Wake the agents that a note just written answers, where their manager wraps up and waits
    for them (``wrap_up.unread_answers``). An observer of the write, as :func:`_nudge_manager`."""
    try:
        from aisquare.services import fleet, wrap_up  # lazy: both import this module

        with store_session() as store:
            found = [
                one
                for project_id in store.manager_projects(board_id)
                for one in wrap_up.unread_answers(store, project_id)
            ]
        for agent, at in found:
            fleet.wake_for_answer(agent, at)
    except Exception:
        _log.debug("an agent was not woken for its answer", exc_info=True)


def _wake_bossman(board_id: str) -> None:
    """Wake the Bossman that a post just written on ``board_id`` is addressed to
    (``services.bossman``). An observer of the write, as :func:`_nudge_manager`."""
    with suppress(Exception):
        from aisquare.services import bossman  # lazy: it imports this module

        with store_session() as store:
            projects = store.manager_projects(board_id)
        bossman.wake_bossmen(projects)


def _wake_the_named(event: TeamEvent) -> None:
    """Wake the agent that the note ``event``, just written, names by its label or its session's
    id (:func:`wake_for_notes`, which asks whether it is for that one alone). An observer of the
    write, as :func:`_nudge_manager`."""
    if event.kind not in NOTE_KINDS:
        return
    with suppress(Exception):
        with store_session() as store:
            named = _named_by(store, event)
        for row in named:
            wake_for_notes(row)


def _named_by(store: ContextStore, event: TeamEvent) -> list[FleetAgent]:
    """The running agents that ``event`` names by a name of their own, but its writer."""
    to = (event.to_role or "").strip().lower()
    return [
        row
        for row in (store.live_fleet_agents() if to else ())
        if (row.board or row.project_id) == event.project_id
        and to in _addresses_of(row)
        and row.session_id != event.session_id
    ]


def _addresses_of(row: FleetAgent) -> set[str]:
    """The names a note's ``--to`` may give ``row`` that are its own: its label and its
    session's id."""
    ids = session_ids(row.session_id) if row.session_id else set()
    return {name.strip().lower() for name in {row.label, *ids} if name.strip()}


def _note_waiting(store: ContextStore, row: FleetAgent) -> TeamEvent | None:
    """The newest of :func:`_notes_waiting`; ``None`` where there is none."""
    return next(reversed(_notes_waiting(store, row)), None)


def _notes_waiting(store: ContextStore, row: FleetAgent) -> list[TeamEvent]:
    """The notes to the agent ``row`` alone that it has not read, where it may be woken for them
    (NW1), oldest first.

    By its own names. A label that another agent there answers to as its role ("coder", beside
    "coder-2") addresses the role, and a note to a role wakes nobody. A manager and Bossman are
    woken their own way. Not where the person turned the turn-end delivery off, or allows these
    wakes no turn an hour (:func:`wakes_used_up`): its next prompt hands it the note then."""
    if row.is_manager or row.is_bossman or row.ended_at is not None or row.session_id is None:
        return []
    me = store.get_session(row.session_id)
    if me is None or me.ended_at is not None or me.state == HANDOVER_STATE:
        return []
    names, label = _addresses_of(row), row.label.strip().lower()
    if any(
        label in {other.role.lower(), base_role(other.role)}
        for other in store.live_fleet_agents()
        if other.id != row.id and (other.board or other.project_id) == me.project_id
    ):
        names.discard(label)
    notes = store.events_since(
        me.project_id,
        me.cursor,
        exclude_session=me.id,
        exclude_actor=me.id,
        include_kinds=NOTE_KINDS,
        relevant=Relevance(names=tuple(sorted(names)), decisions=False),
        managers=managers_service.reads(store, me.id),
        closed_boards=False,
        limit=_NOTES_LOOKED_AT,
    )
    if (
        not notes
        or not deliver_notes_at_turn_end()
        or not orchestrator.delta_enabled()
        or continuation_cap() < 1
    ):
        return []
    return notes


def wakes_used_up(store: ContextStore, session_id: str, when: datetime) -> bool:
    """Whether ``session_id`` has had the turns of ``when``'s hour that begin without a prompt of a
    person's (``[fleet] max_continuations_per_hour``). A wake for a note counts against them."""
    return _count(store.get_meta(continuation_key(session_id, when))) >= continuation_cap()


def past_the_limit(store: ContextStore, row: FleetAgent) -> bool:
    """Whether notes wait for the agent ``row`` and none of them wakes it: each was written in an
    hour that had no wake left for it (:func:`wakes_used_up`).

    By the hour a note was written in, so that two agents that thank one another come to rest: the
    last one is not tried when the hour turns, or they would go on, hour by hour. The next note of
    a later hour wakes, and hands over what waited too. Whoever speaks for a person is heard
    whatever other agents wrote, up to a number of notes of its own (:func:`_wrote_too_many`). A
    person's note always wakes."""

    def used_up(note: TeamEvent) -> bool:
        if speaks_for_a_person(store, note):
            return _wrote_too_many(store, row, note)
        return wakes_used_up(store, row.session_id or "", note.created_at)

    notes = _notes_waiting(store, row)
    return bool(notes) and all(note.session_id is not None and used_up(note) for note in notes)


PAIR_WINDOW = timedelta(hours=3)


def pair_limit() -> int:
    """How many notes of one manager's wake one agent in :data:`PAIR_WINDOW`."""
    return 2 * continuation_cap()


def _wrote_too_many(store: ContextStore, row: FleetAgent, note: TeamEvent) -> bool:
    """Whether the writer of ``note`` has sent ``row``'s agent more than :func:`pair_limit` notes
    in the :data:`PAIR_WINDOW` before it. A manager's own wakes have no limit, so it and its agent
    would thank one another all night. What the two write is counted, not the agent's turns: a busy
    agent goes on hearing its manager."""
    written = store.team_events_since(
        note.project_id,
        note.created_at - PAIR_WINDOW,
        kinds=(),
        session_kinds=sorted(NOTE_KINDS),
        sessions=[note.session_id or ""],
    )
    names = _addresses_of(row)
    return sum((e.to_role or "").strip().lower() in names for e in written) > pair_limit()


def speaks_for_a_person(store: ContextStore, note: TeamEvent) -> bool:
    """Whether a manager, Bossman or the captain wrote ``note``."""
    author = store.get_session(note.session_id) if note.session_id else None
    return author is not None and author.role in (MANAGER_ROLE, BOSSMAN, CAPTAIN_ROLE)


_NOTES_LOOKED_AT = 200


FIRST_MESSAGE_OPEN = ("pending", "unsent")
"""``FleetAgent.first_prompt`` while its agent has not taken its first message."""


def wake_for_notes(row: FleetAgent) -> bool:
    """Wake the agent ``row``, where it waits at its prompt, for the notes to it alone that it has
    not read (:func:`_note_waiting`), by the fleet's one wake line; its prompt hands them over.
    Whether it was woken now. Never raises.

    Asked when a note is written, when a turn ended that held one back, and by what sends held
    nudges (``fleet.send_deferred_nudges``) for one that a draft, a dialog, a pause of the fleet,
    the hour's limit or a wake just sent was in the way of. One in a turn is left alone: that
    turn's end hands them over. One at a question keeps the wake that was held for it, and gets
    none. A manager and Bossman are woken their own way, and the wake held for one is that way's
    to send."""
    if row.is_manager or row.is_bossman:
        return False
    try:
        from aisquare.services import fleet  # lazy: it imports this module

        mark = f"{fleet.NUDGE_DEFERRED}{row.session_id}"
        with store_session() as store:
            note = _note_waiting(store, row)
            me = store.get_session(row.session_id) if row.session_id else None
            if note is None or me is None:
                if store.get_meta(mark):
                    store.set_meta(mark, "")
                return False
            if (
                fleet_paused(store, row)
                or row.first_prompt in FIRST_MESSAGE_OPEN
                or past_the_limit(store, row)
            ):
                # A first message on its way, or still to be sent again, brings the note itself,
                # and the prompt of a wake typed before it would be taken for it.
                if me.state == "waiting":
                    fleet._hold(store, me, _now())
                return False
            before = store.get_meta(f"nudge:{me.id}")
            last = datetime.fromisoformat(before) if before else None
            # The prompt of a wake sent a moment ago is on its way, and reads this note too.
            under_way = (
                last is not None
                and _now() - last < fleet.NUDGE_DEBOUNCE
                and (me.prompted_at is None or me.prompted_at < last)
            )
        woken = not under_way and fleet.wake_for_answer(row, note.created_at)
        # Nothing is typed twice for one note: a line of ours left in the box is all that is
        # still to be sent then.
        tried = last is not None and last > note.created_at
        due = under_way or not tried or (not woken and fleet.wake_may_stand(row))
        with store_session() as store:
            after = store.get_meta(f"nudge:{me.id}")
            typed = after is not None and after != before
            if after is not None and typed and _first_to_count(store, me.id, after):
                key = continuation_key(me.id, _now())
                store.set_meta(key, str(_count(store.get_meta(key)) + 1))
            if not woken and me.state == "waiting" and (typed or due):
                fleet._hold(store, me, _now())
            elif me.state != "attention" and store.get_meta(mark):
                store.set_meta(mark, "")
        return woken
    except Exception:
        _log.debug("an agent was not woken for a note", exc_info=True)
        return False


ESC: Final = "esc:"
"""``team_meta`` ``esc:<session id>``: when a person last ended its turn with Esc, where its agent
reports that (Codex and Kimi Code do, Claude Code does not), or a look saw its question closed
(``questions.look``)."""


def ended_with_esc(store: ContextStore, session_id: str) -> None:
    """The person ended ``session_id``'s turn with Esc: it waits at its prompt."""
    if store.get_session(session_id):
        store.touch_session(session_id, state="waiting")
        store.set_meta(f"{ESC}{session_id}", _now().isoformat())


def _hold_for_notes(store: ContextStore, session_id: str) -> None:
    """Hold a wake for the agent whose turn just ended on an error, with a note to it alone unread,
    or a manager with news (:func:`pending_wake`): no Stop ran to hand it over. For what sends held
    nudges, never typed from the hook, as rlx may be about to start this agent again
    (``one_model.turn_failed``). After a failure of the network's, rlx's own continue brings it.
    Bossman's look finds what he has not read by itself (``bossman.wake_bossmen``)."""
    from aisquare.services import fleet  # lazy: it imports this module

    row, me = store.fleet_agent_for_session(session_id), store.get_session(session_id)
    if row is None or me is None:
        return
    if row.is_manager:
        news = pending_wake(store, me)
        waits = news.held or news.now is not None
    else:
        waits = _note_waiting(store, row) is not None
    if waits:
        fleet._hold(store, me, _now())


def _first_to_count(store: ContextStore, session_id: str, wake: str) -> bool:
    """Whether the ``wake`` of ``session_id``, by when it was taken, is counted here, and by no
    other writer: several that post at one moment make one wake, and each sees that it was sent."""
    key = f"wake_counted:{session_id}"
    last = store.get_meta(key)
    if last is None:
        return store.set_meta_once(key, wake)
    return last != wake and store.compare_meta(key, last, wake)


def _nudge_manager(project_id: str, *, reason: str, board: str) -> None:
    """Wake the project's WAITING manager after a board write it must act on (§7.3, path 2);
    ``project_id`` is :func:`_nudge_target`'s, ``board`` the board the write went on.

    Only a manager that reads ``board`` is woken (``fleet.nudge_manager``): the line wakes it
    to its own board's delta. A coder spawned without the hub its manager was spawned under
    writes on its project's board, and the manager it woke read the hub's, found nothing and
    waited again, while Remote counted the question handled (review of #259, round 26, 4/11).

    Runs inside the writing agent's CLI process, after the write is confirmed, so
    it is an observer of the write: it may never raise, and a fleet that is not
    wired (no tmux, no manager, an older ``services.fleet``) costs exactly the
    nudge. The fleet decides whether a nudge is due — state ``waiting``, pane
    alive, debounced — and what the one fixed line says; the details reach the
    manager through the delta its next prompt injects, never through the nudge.
    That process may be a command in Codex's sandbox, which tmux refuses: the fleet
    then leaves the nudge owed, for the agent's hooks to send from outside it.
    """
    try:
        from aisquare.services import fleet as fleet_service  # lazy: fleet imports the store

        nudge = getattr(fleet_service, "nudge_manager", None)
        if nudge is not None:
            nudge(project_id, reason=reason, board=board)
    except Exception:  # the write already succeeded; a lost nudge is the whole cost
        return


# --- commands ----------------------------------------------------------------


def activate(cwd: Path | None = None) -> ProjectInfo:
    """Turn the orchestrator on for this project (``team on``)."""
    _require_enabled()
    _DELIVERY.set(None)
    with store_session() as store:
        # `team on` is deliberate (#139): one onboarding write, not _project's capture first.
        project = store.onboard_project(orchestrator.team_project(cwd))
        event = None
        if not store.team_active(project.id):
            event = _emit(store, project.id, "activate", "agent orchestrator activated")
        board = _board_named(store, project)
    if event is not None:
        _record_delivery(event, board)
    return project


Boards = str | Collection[str] | None
"""Which of several managers' boards a read is of (MM1): one, by its manager's name
(``managers.PROJECT_BOARD`` for the one they share), several, or ``None`` for all."""


def manager_names(board_id: str) -> list[str]:
    """The names of the several managers that read team board ``board_id`` now; none where each
    project on it has one (MM1)."""
    with store_session() as store:
        return [one.name for one in store.board_managers(board_id)]


def boards_shown(manager: str | None, *, project: ProjectInfo | None = None) -> Boards:
    """Which boards a command prints for ``--manager`` (``managers.view``), of ``project`` or this
    folder's. ``KeyError`` for a name no manager has."""
    _require_enabled()
    with store_session() as store:
        board_id = project.id if project is not None else _project(store, None).id
        try:
            return managers_service.view(store, board_id, manager)
        except ValueError:
            raise KeyError(manager) from None


def _boards_of(manager: Boards) -> tuple[str, ...] | None:
    return (manager,) if isinstance(manager, str) else tuple(manager) if manager else None


def _on_boards(
    store: ContextStore,
    boards: tuple[str, ...] | None,
    sessions: list[TeamSession],
    tasks: list[TeamTask],
    named: Collection[str] = (),
) -> tuple[list[TeamSession], list[TeamTask]]:
    """``sessions`` and ``tasks`` as the boards of ``boards`` hold them: the tasks on them, and
    the sessions of those managers and their agents, with any ``named`` by what is shown. A row
    that says no manager is on every board, and so is a session no fleet row holds."""
    if boards is None:
        return sessions, tasks
    owners = store.session_managers({session.id for session in sessions})
    return (
        [one for one in sessions if one.id in named or owners.get(one.id) in (None, *boards)],
        [task for task in tasks if task.manager in (None, *boards)],
    )


def board_data(
    cwd: Path | None = None,
    *,
    events: int = _BOARD_EVENTS,
    since_seq: int | None = None,
    project: ProjectInfo | None = None,
    glance: bool = False,
    exclude_kinds: Collection[str] = (),
    manager: Boards = None,
) -> tuple[ProjectInfo, list[TeamSession], list[TeamTask], list[TeamEvent]]:
    """Everything the board shows: sessions, tasks and recent events.

    ``since_seq`` turns the event fetch incremental (only rows past it) so a
    watch UI polling every few seconds does not rehydrate its whole window.
    ``project`` lets a long-lived caller resolve identity once and pass it in,
    sparing a ``git rev-parse`` per call (the watch TUI does this).
    ``glance`` reads what a reader of the events alone needs: of the sessions
    only those the events name, newest seen first as ever, and no task. The
    rest is every session and task the project ever had, and the remote's
    ``board`` frame, read every second while a phone shows its Board tab, read
    all of it to drop it.
    ``exclude_kinds`` leaves those event kinds out of either fetch, inside the
    query, so ``events`` counts what is shown: the human board passes
    :data:`CAPTAIN_AUDIT_KINDS`, an agent's (the MCP ``team_board``)
    :data:`HUMAN_BOARD_KINDS`. By default nothing is left out.
    ``manager`` as for :func:`board_read`.
    """
    _require_enabled()
    with store_session() as store:
        return _read_board(
            store,
            cwd,
            events=events,
            since_seq=since_seq,
            project=project,
            glance=glance,
            exclude_kinds=exclude_kinds,
            manager=manager,
        )


def board_data_in(
    store: ContextStore,
    cwd: Path | None = None,
    *,
    events: int = _BOARD_EVENTS,
    since_seq: int | None = None,
    project: ProjectInfo | None = None,
    glance: bool = False,
    exclude_kinds: Collection[str] = (),
) -> tuple[ProjectInfo, list[TeamSession], list[TeamTask], list[TeamEvent]]:
    """:func:`board_data` through a store the CALLER holds open: Remote's ``board`` frame,
    which finds the board it shows in that store first (``remote_server``'s
    ``remote_board_payload``), read every second while a phone shows its Board tab."""
    _require_enabled()
    return _read_board(
        store,
        cwd,
        events=events,
        since_seq=since_seq,
        project=project,
        glance=glance,
        exclude_kinds=exclude_kinds,
    )


OPEN_STATUSES: frozenset[TaskStatus] = frozenset({"todo", "doing", "review", "blocked"})
"""Every status but :data:`CLOSED_STATUSES`: the tasks a paged board reads at each tick."""


TASK_MOVES = frozenset(
    {
        "task_added",
        "task_claimed",
        "task_review",
        "task_done",
        "task_blocked",
        "task_reopened",
        "task_released",
        "task_dropped",
    }
)
"""The kinds of a task's moves, whose text is its title, then a note (``title — note``) or why
(``title (why)``): the lines a run of one task's moves is made of, whose later ones the Board
draws with the task's ``#n`` in its title's place (BF4), and the reader says without it."""


class BoardRead(NamedTuple):
    """What a painted board shows: :func:`board_data`'s four, the ``fleet switch`` of each
    limited session's chip (:func:`fleet_switches`), and each session's fleet row's label, live
    or ended (:func:`fleet_labels`), which names it as asq's left pane does
    (``cli.board_names``, #140); then the status of each task the read names, by id, and how
    many tasks are in each of :data:`CLOSED_STATUSES` (one left out has none).

    A paged read (:func:`board_read`'s ``sessions`` or ``closed=False``) holds only what a
    board's tick shows, and ``statuses`` and ``closed`` say what it does not hold (#44)."""

    project: ProjectInfo
    sessions: list[TeamSession]
    tasks: list[TeamTask]
    events: list[TeamEvent]
    switches: dict[str, str]
    fleet_labels: dict[str, str] = {}  # noqa: RUF012 — a NamedTuple default, never mutated
    statuses: dict[str, str] = {}  # noqa: RUF012 — a NamedTuple default, never mutated
    closed: dict[str, int] = {}  # noqa: RUF012 — a NamedTuple default, never mutated
    failed: frozenset[str] = frozenset()
    """The live sessions whose failed hand-over needs the person (:func:`handover_failures`),
    read from the store, as the fleet's ● reads them, not from the lines the read holds."""
    standing: frozenset[str] = frozenset()
    """The sessions on standby by the store (:func:`standing_by`, ``ask=False``): a painter
    takes off those its fleet rows read gone (:func:`gone_in`), so no tmux is asked here."""
    heads: dict[str, tuple[int | None, str]] = {}  # noqa: RUF012 — a NamedTuple default, never mutated
    """The number and title, by id, of each task the read's task moves name (:data:`TASK_MOVES`)
    that it did not read and the board does not hold (:func:`board_read`'s ``known_heads``):
    what a Stream line says in a title's place on a run's later lines (``#12``, BF4)."""


def board_read(
    cwd: Path | None = None,
    *,
    events: int = _BOARD_EVENTS,
    since_seq: int | None = None,
    project: ProjectInfo | None = None,
    exclude_kinds: Collection[str] = (),
    closed: bool = True,
    sessions: Collection[str] | None = None,
    task_ids: Collection[str] = (),
    known_heads: Collection[str] | None = None,
    manager: Boards = None,
) -> BoardRead:
    """:func:`board_data` for a board that paints its sessions, with their chips' switches,
    in its one store session.

    ``manager``: one board alone, of several managers' (MM1) — what is on it, what says no
    manager, and the sessions of its manager's agents, with those a line or a task of it names.
    Left out, the whole project's.

    The board panel and ``aisquare board``'s frame asked :func:`fleet_switches` for them
    after :func:`board_data` had closed its session, and that opened another: a new
    connection, the migration check and the presence pass, on the event loop, at every 2 s
    tick of every visible board for as long as a session stayed limited, which is hours
    (review of #259, round 23). ``exclude_kinds`` as in :func:`board_data`.

    **Paged, at each tick (#44).** By default it reads every task and session the project
    ever had, as :func:`board_data` does. A board's tick asks for less, and it shows the
    same:

    - ``closed=False``: the open tasks alone (:data:`OPEN_STATUSES`), the done archive
      counted (``closed``) and read when it is unfolded.
    - ``sessions``: the live sessions, these, those the events read name and those the tasks
      read are claimed by, and every session called what one of them is called
      (:func:`board_sessions`), not every session ever.
    - ``statuses`` holds the status of every task read, every task their ``needs`` name,
      every task the events read name, and ``task_ids``: what a line shows of a task it
      names, the feed's earlier lines' among them, which the board passes.
    - ``heads``, asked for with ``known_heads`` (the tasks whose number and title the board
      holds), holds the number and title of every other task the task moves read name
      (:data:`TASK_MOVES`, the lines a run is made of) that the read did not hold (BF4), in one
      read by id, inside this one store session; one no longer on the board, ``(None, "")``,
      so the board holds it too and never asks again. Not asked for, none are read.
    """
    _require_enabled()
    with store_session() as store:
        if closed and sessions is None:
            read = _read_board(
                store,
                cwd,
                events=events,
                since_seq=since_seq,
                project=project,
                exclude_kinds=exclude_kinds,
                manager=manager,
            )
            tasks = read[2]
            return BoardRead(
                *read,
                fleet_switches(store, read[1]),
                fleet_labels(store, read[1]),
                {task.id: str(task.status) for task in tasks},
                _closed_counts(tasks),
                handover_failures(store, read[1]),
                standing_by(store, read[1], ask=False),
            )
        return _paged_board(
            store,
            cwd,
            events=events,
            since_seq=since_seq,
            project=project,
            exclude_kinds=exclude_kinds,
            closed=closed,
            sessions=sessions or (),
            task_ids=task_ids,
            known_heads=known_heads,
            manager=manager,
        )


def _closed_counts(tasks: Sequence[TeamTask]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for task in tasks:
        if task.status in CLOSED_STATUSES:
            counts[task.status] = counts.get(task.status, 0) + 1
    return counts


def _paged_board(
    store: ContextStore,
    cwd: Path | None,
    *,
    events: int,
    since_seq: int | None,
    project: ProjectInfo | None,
    exclude_kinds: Collection[str],
    closed: bool,
    sessions: Collection[str],
    task_ids: Collection[str],
    known_heads: Collection[str] | None = None,
    manager: Boards = None,
) -> BoardRead:
    """:func:`board_read`'s paged read: what one tick of a board shows, and no more (#44)."""
    resolved = project if project is not None else _project(store, cwd)
    boards = _boards_of(manager)
    if since_seq is None:
        fetched = store.recent_events(
            resolved.id, exclude_kinds=exclude_kinds, managers=boards, limit=events
        )
    else:
        fetched = store.events_since(
            resolved.id, since_seq, exclude_kinds=exclude_kinds, managers=boards, limit=events
        )
    if closed:
        _, tasks = _on_boards(store, boards, [], store.team_tasks(resolved.id))
        counts = _closed_counts(tasks)
    else:
        _, tasks = _on_boards(store, boards, [], store.team_tasks_in(resolved.id, OPEN_STATUSES))
        counts = store.team_task_counts(resolved.id, CLOSED_STATUSES, managers=boards)
    statuses: dict[str, str] = {task.id: task.status for task in tasks}
    named = {*task_ids, *(event.task_id for event in fetched if event.task_id)}
    named.update(need for task in tasks for need in task.needs)
    statuses.update(store.team_task_statuses(resolved.id, named - statuses.keys()))
    heads: dict[str, tuple[int | None, str]] = {}
    if known_heads is not None:
        moved = {event.task_id for event in fetched if event.task_id and event.kind in TASK_MOVES}
        unknown = moved - {task.id for task in tasks} - set(known_heads)
        if unknown:
            # One the board no longer has is said to have no number, so it is asked once.
            heads = {task_id: (None, "") for task_id in unknown}
            heads.update(store.team_task_heads(resolved.id, unknown))
    wanted = {*sessions, *(event.session_id for event in fetched if event.session_id)}
    wanted.update(task.claimed_by for task in tasks if task.claimed_by)
    read_sessions, labels = board_sessions(store, resolved.id, wanted)
    read_sessions, _ = _on_boards(store, boards, read_sessions, [], wanted)
    return BoardRead(
        resolved,
        read_sessions,
        tasks,
        fetched,
        fleet_switches(store, read_sessions),
        labels,
        statuses,
        counts,
        handover_failures(store, read_sessions),
        standing_by(store, read_sessions, ask=False),
        heads,
    )


def board_sessions(
    store: ContextStore, project_id: str, ids: Collection[str]
) -> tuple[list[TeamSession], dict[str, str]]:
    """The sessions a paged board reads (#44), in :meth:`ContextStore.team_sessions`' order,
    with their fleet rows' labels (:func:`fleet_labels`): the live ones, those in ``ids``, and
    of their namesakes the few that decide what the board calls them.

    ``cli.board_names`` tells sessions of one name apart by all of them: the live one, else the
    newest started, keeps the name, and every other gets the time it started, or its short id
    where another of the name started in that minute. So an earlier round's agent of the same
    label, ended and named by nothing on the board, still decides whether the board shows its
    namesake as ``coder-1`` or ``coder-1 (14:02)``. Every namesake is read by the columns that
    decide it (:meth:`ContextStore.session_name_rows`), and only those that do are read whole:
    the one that keeps a name, and those that started in a minute one read here started in.
    Names are told apart within a name, never across, so each is named as a read of every
    session would name it."""
    read = store.board_sessions(project_id, ids)
    labels = fleet_labels(store, read)
    names = {board_name(session, labels) for session in read}
    have = {session.id for session in read}
    namesakes = store.session_ids_called(project_id, names) - have
    if not namesakes:
        return read, labels
    their_labels = _fleet_labels_of(store, namesakes)
    every = {**labels, **their_labels}
    rows = store.session_name_rows(project_id, have | namesakes)
    groups: dict[str, list[SessionNameRow]] = {}
    for row in rows:
        name = every.get(row.id) or row.label or row.role
        if name in names:
            groups.setdefault(name, []).append(row)
    wanted: set[str] = set()
    for group in groups.values():
        # As ``cli.board_names`` keeps a name: sorted stably, in team_sessions' order.
        kept, *others = sorted(group, key=lambda row: (not row.ended, row.started_at), reverse=True)
        wanted.add(kept.id)
        minutes = {event_time.clock_minute(row.started_at) for row in others if row.id in have}
        wanted.update(
            row.id for row in others if event_time.clock_minute(row.started_at) in minutes
        )
    wanted -= have
    if not wanted:
        return read, labels
    order = {row.id: index for index, row in enumerate(rows)}
    more = store.team_sessions_seen_since(project_id, None, ids=sorted(wanted))
    sessions = sorted([*read, *more], key=lambda session: order.get(session.id, -1))
    labels.update({sid: label for sid, label in their_labels.items() if sid in wanted})
    return sessions, labels


def _fleet_labels_of(store: ContextStore, session_ids: Collection[str]) -> dict[str, str]:
    """:func:`fleet_labels`, by id: a read that fails costs the names, never the board."""
    try:
        found = store.fleet_labels_for_sessions(sorted(session_ids))
    except Exception as exc:
        _log.warning("the board's namesakes are named by their own labels (%s)", exc)
        return {}
    return {sid: label.removeprefix(RETIRED_LABEL) for sid, label in found.items()}


def _read_board(
    store: ContextStore,
    cwd: Path | None,
    *,
    events: int,
    since_seq: int | None,
    project: ProjectInfo | None,
    glance: bool = False,
    exclude_kinds: Collection[str] = (),
    manager: Boards = None,
) -> tuple[ProjectInfo, list[TeamSession], list[TeamTask], list[TeamEvent]]:
    """The body of :func:`board_data`, through the caller's store."""
    resolved = project if project is not None else _project(store, cwd)
    boards = _boards_of(manager)
    if since_seq is None:
        fetched = store.recent_events(
            resolved.id, exclude_kinds=exclude_kinds, managers=boards, limit=events
        )
    else:
        fetched = store.events_since(
            resolved.id, since_seq, exclude_kinds=exclude_kinds, managers=boards, limit=events
        )
    if glance:
        named = sorted({event.session_id for event in fetched if event.session_id})
        sessions = store.team_sessions_seen_since(resolved.id, None, ids=named)
        return resolved, sessions, [], fetched
    writers = {event.session_id for event in fetched if event.session_id}
    every, tasks = store.team_sessions(resolved.id), store.team_tasks(resolved.id)
    sessions, tasks = _on_boards(store, boards, every, tasks, writers)
    return resolved, sessions, tasks, fetched


def board_scope_note(cwd: Path | None = None) -> str | None:
    """Name the board a cwd-resolved read answers for, when it may not be yours.

    Board reads resolve from the current directory. A session in a linked
    worktree, or anywhere outside a repository, silently reads a DIFFERENT
    board — and the harmful case is not the empty one. Measured while this team
    was live: the project directory returned 200 events, a worktree 0, and
    ``$HOME`` TWELVE. Empty invites suspicion; a populated wrong board reads as
    a successful answer.

    Silent when the caller sits in a repository whose team project matches it,
    which is every ordinary invocation — a banner on those is how people learn
    to ignore banners.

    Never raises. This is a diagnostic about a read, and the doctrine is that an
    observer may cost its own output and never the command.
    """
    start = cwd or Path.cwd()
    try:
        board = orchestrator.team_project(start)
        common = workspace.git_common_root(start)
    except OSError:  # a diagnostic must not break a read; git or the fs, not a typo
        return None
    name = (board.root.name if board.root else "") or board.id
    if common is None:
        return (
            f"reading board {name} — {start} is not a git repository, so the board "
            "follows your directory; pass --as <session> to read your own"
        )
    if board.root is not None and board.root != common:
        return (
            f"reading board {name}, not {common.name} — this directory resolves "
            "elsewhere; pass --as <session> to read your own"
        )
    return None


def resolve_project(cwd: Path | None = None) -> ProjectInfo:
    """The team project for ``cwd`` (resolved once by long-lived callers)."""
    _require_enabled()
    return orchestrator.team_project(cwd)


def terminal_attribution(
    cwd: Path | None = None, *, project: ProjectInfo | None = None
) -> dict[str, TeamEvent]:
    """Who closed each task, and when — from the store, not a feed window."""
    _require_enabled()
    with store_session() as store:
        resolved = project if project is not None else _project(store, cwd)
        return store.terminal_events(resolved.id)


def log_events(
    cwd: Path | None = None,
    *,
    limit: int = 30,
    by: str | None = None,
    since: datetime | None = None,
    since_seq: int | None = None,
    kind: str | None = None,
    task_ref: str | None = None,
    session_ref: str | None = None,
    manager: str | None = None,
) -> list[TeamEvent]:
    """The recent team-pipe events for this board, oldest first.

    Filters compose (AND). ``by`` is a session id prefix, resolved like
    ``--as``; ``session_ref`` routes board resolution through the acting
    session's row, exactly like attributed writes (#20). ``since`` filters on
    event time, ``since_seq`` on stream position (cursor semantics, like the
    MCP ``team_log`` tool). ``manager``: which of several managers' boards
    (``managers.view``); an agent's own by default, asked by kind or not, and
    all of them when it asks by session or by task.
    """
    _require_enabled()
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        board = _board(store, session, cwd)
        author = _resolve_session(store, by, acting=False)
        task_id: str | None = None
        if task_ref is not None:
            task = find_task(store, task_ref, board.id)
            if task is None:
                raise KeyError(task_ref)
            task_id = task.id
        asked = author is not None or task_id is not None
        boards = (
            None
            if asked and manager is None
            else managers_service.view(
                store, board.id, manager, session.id if session is not None else None
            )
        )
        if author is None and since is None and since_seq is None and kind is None and not task_id:
            return store.recent_events(board.id, managers=boards, limit=limit)
        return store.filtered_events(
            board.id,
            session_id=author.id if author is not None else None,
            since_iso=since.astimezone(UTC).isoformat() if since is not None else None,
            since_seq=since_seq,
            kind=kind,
            task_id=task_id,
            managers=boards,
            limit=limit,
        )


@dataclass(frozen=True)
class VerifyResult:
    """The outcome of a receipt check (``team verify``).

    ``board_id`` is what receipts quote (#20 hardening: directory names
    collide across checkouts); ``board_name`` stays for human messages.
    """

    event: TeamEvent | None
    board_id: str
    board_name: str
    elsewhere: str | None = None
    line: str | None = None


def verify_receipt(
    receipt: str, *, session_ref: str | None = None, cwd: Path | None = None
) -> VerifyResult:
    """Re-prove a write: is the receipt's event on the caller's board?

    ``receipt`` is a stream seq (a number) or an event id (prefix ok) — the
    two forms every ✓ receipt quotes. Board resolution follows attributed
    writes (#20): the session's registered board wins over cwd. A receipt
    that exists on a DIFFERENT board is an honest not-found here, with a
    hint naming the board that actually holds it; for a command a sandboxed agent's
    broker runs (:func:`brokered`), the not-found alone, as for no event at all: walking
    the seqs, it learnt every other board's name (r37 finding 10 of #113).
    """
    _require_enabled()
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        board = _board(store, session, cwd)
        try:
            seq = int(receipt)
        except ValueError:
            seq = None
        if seq is not None:
            event = store.get_event_by_seq(seq)
        else:  # an id UTF-8 cannot hold names no event, and the store cannot be asked it
            event = store.find_event_by_id(receipt) if _utf8(receipt) else None
        if event is None:
            return VerifyResult(event=None, board_id=board.id, board_name=board.name)
        if event.project_id != board.id:
            elsewhere = None if brokered() else _board_of(store, event.project_id).name
            return VerifyResult(
                event=None, board_id=board.id, board_name=board.name, elsewhere=elsewhere
            )
        roles = {s.id: s.role for s in store.team_sessions(board.id)}
        line = event_line(event, roles, store.task_numbers(board.id))
        return VerifyResult(event=event, board_id=board.id, board_name=board.name, line=line)


@dataclass(frozen=True)
class ShownEvent:
    """One board event with everything around it (``aisquare team show``, P1 WS-2, #279)."""

    event: TeamEvent | None
    board_id: str
    board_name: str
    elsewhere: str | None = None
    author: TeamSession | None = None
    task: TeamTask | None = None


def show_event(
    receipt: str, *, session_ref: str | None = None, cwd: Path | None = None
) -> ShownEvent:
    """The event ``receipt`` names, in full: what an agent's one-line update points at.

    Found as :func:`verify_receipt` finds it — a seq or an event id, on the caller's
    board — and a receipt on another board is refused the same way, naming that board
    (never through a sandboxed agent's broker).
    """
    _require_enabled()
    with store_session() as store:
        found = verify_receipt(receipt, session_ref=session_ref, cwd=cwd)
        event = found.event
        if event is None:
            return ShownEvent(None, found.board_id, found.board_name, found.elsewhere)
        author = store.get_session(event.session_id) if event.session_id else None
        task = store.get_task(event.task_id) if event.task_id else None
        return ShownEvent(event, found.board_id, found.board_name, author=author, task=task)


_SIGNAL_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_SIGNAL_VALUE = re.compile(r"\S{1,128}")
#: The fleet's own signals (``services.fleet.PAUSE_SIGNAL``, ``fleet-paused``): set by the
#: fleet and its operator, never by a command a sandboxed agent's broker runs.
_FLEET_SIGNAL_PREFIX = "fleet-"


@dataclass(frozen=True)
class SignalState:
    """One named board state: the current value, who set it, and when (#23)."""

    name: str
    value: str
    set_by: str | None
    seq: int
    updated_at: datetime | None


_SIGNALS = "signal/"
"""The ``team_meta`` prefix every board's named states are kept under (:func:`_signal_key`)."""


def _signal_key(project_id: str, name: str) -> str:
    return f"{_SIGNALS}{project_id}/{name}"


def _signal_state(name: str, blob: str) -> SignalState:
    data = json.loads(blob)
    raw_updated = data.get("updated_at")
    return SignalState(
        name=name,
        value=str(data.get("value", "")),
        set_by=data.get("session_id"),
        seq=int(data.get("seq", 0)),
        updated_at=datetime.fromisoformat(raw_updated) if raw_updated else None,
    )


def set_signal(
    name: str,
    value: str,
    *,
    session_ref: str | None = None,
    cwd: Path | None = None,
    project_id: str | None = None,
    agent_tool: bool = False,
) -> tuple[SignalState, str | None]:
    """Set a named board state (``team signal NAME VALUE``); returns (state, prev).
    The fleet's own signals (``fleet-paused``) are set by the fleet and its operator, never
    by an agent's tool: a command its sandbox's broker runs, or its MCP ``signal`` tool
    (``agent_tool``; review r10 of #113, finding 8).

    Names and values are single tokens by contract — that is exactly what
    makes the emitted ``signal`` event's text decodable into structured
    payload fields with zero substring matching (#23). The pipe event and
    the current-state blob commit in ONE transaction, then the event is
    read back per the #20 contract, so ``team verify <seq>`` works on
    signal receipts like any other write.
    """
    _require_enabled()
    _DELIVERY.set(None)  # FIRST: a refused signal must not leave the last write's receipt readable
    _validate_signal(name, value)  # before any store is opened or board resolved
    if (brokered() or agent_tool) and name.startswith(_FLEET_SIGNAL_PREFIX):
        from aisquare.services.store_broker import OutOfScope

        raise OutOfScope(
            f"signal {name!r} is the fleet's own: an agent's tool, its sandbox's commands "
            "included, may read it, not set it",
            kind="fleet",
        )
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        if name.startswith(_FLEET_SIGNAL_PREFIX):
            _refuse_the_fleets_signal(store, name, session)
        # A caller that names the project by ID resolves the board id-addressed,
        # never through cwd — `AISQUARE_TEAM_HUB` redirects cwd resolution to one
        # hub project, so `fleet shutdown -P b` cleared project A's pause and
        # reported B (review of #121, round 8). `_board_of` also skips
        # `ensure_project`, so a forgotten project's tombstone is not revived.
        board = (
            _board_of(store, project_id)
            if project_id is not None
            else _board(store, session, cwd, write=True)
        )
        state, prev, event = _write_signal(store, board, session, name, value)
    _record_delivery(event, board)  # the receipt for this write; `state.seq` is already the row's
    return state, prev


def _refuse_the_fleets_signal(store: ContextStore, name: str, session: TeamSession | None) -> None:
    """The fleet's own signal (``fleet-paused``) stops every manager's agents: not one of
    several managers' to set, nor its agent's (``managers.refuse_a_persons``)."""
    writer = session.id if session is not None else None
    row = managers_service.one_of_several(store, writer)
    row = row or managers_service.bossman_acting(store, writer)
    if row is not None:
        managers_service.refuse_a_persons(
            store, row.project_id, f"setting the signal {name}", writer
        )


def set_signals_in(
    store: ContextStore,
    signals: Sequence[tuple[str, str]],
    value: str,
    *,
    session_ref: str | None = None,
) -> None:
    """:func:`set_signal` of each (project id, name) of ``signals`` to ``value``, through a
    store the CALLER holds open, in ONE transaction: every one is set, or none is.

    For a write to many boards — a project's pause, one signal on each board it lives on,
    and ``fleet shutdown`` clearing every confirmed project's — which used to open a
    connection a signal through :func:`set_signal` (connect, WAL switch, migrations each
    time; review of #203, round 4), and committed each on its own: a store error part-way
    (``database is locked`` while many agents' hooks write) left the project paused on the
    boards before it and not on the rest, and ``fleet pause`` ended in a traceback (review
    of #259, round 34, 5/10). Same validation, of every one before anything is written;
    ``session_ref`` is ``--as``, resolved as :func:`set_signal` resolves it. No delivery
    receipt is published, because the caller is not the ``team signal`` command and there
    is nobody to hand it to — and the receipt of an EARLIER write in this process is
    cleared, so nothing reads it as this one's (round 5 of #203). Returns nothing: its
    callers read nothing.
    """
    _require_enabled()
    for _, name in signals:
        _validate_signal(name, value)
    _DELIVERY.set(None)
    session = _resolve_session(store, session_ref)
    _write_signals(
        store, [(_board_of(store, board), name) for board, name in signals], session, value
    )


def _validate_signal(name: str, value: str) -> None:
    """Names and values are single tokens by contract (#23); refused before any write."""
    if not _SIGNAL_NAME.fullmatch(name):
        raise ValueError(
            f"signal name {name!r} must be a lowercase token "
            "([a-z0-9._-], starting alphanumeric, max 64)"
        )
    if not _SIGNAL_VALUE.fullmatch(value):
        raise ValueError(f"signal value {value!r} must be a single token (no whitespace)")


def _write_signal(
    store: ContextStore,
    board: _Board,
    session: TeamSession | None,
    name: str,
    value: str,
) -> tuple[SignalState, str | None, TeamEvent]:
    """The one write behind :func:`set_signal`: :func:`_write_signals` of one."""
    return _write_signals(store, [(board, name)], session, value)[0]


def _write_signals(
    store: ContextStore,
    signals: Sequence[tuple[_Board, str]],
    session: TeamSession | None,
    value: str,
) -> list[tuple[SignalState, str | None, TeamEvent]]:
    """Set each (board, name) of ``signals`` to ``value`` in one transaction
    (``ContextStore.add_signal_events``): each one's state, the value it replaced, and its
    event.

    Validation is the CALLER's, before it opens or resolves anything:
    ``_board`` runs ``ensure_project``, which revives a forgotten project's
    tombstone, so a signal that was going to be refused used to register the
    directory first (review of the fold).
    """
    now = _now()
    by = session.id if session else None
    priors: list[str | None] = []
    writes: list[tuple[TeamEvent, str, dict[str, Any]]] = []
    for board, name in signals:
        key = _signal_key(board.id, name)
        prior = store.get_meta(key)
        prev = _signal_state(name, prior).value if prior is not None else None
        text = f"{name}: {value}" if prev is None else f"{name}: {value} (was {prev})"
        event = TeamEvent(
            id=new_event_id(),
            project_id=board.id,
            session_id=by,
            kind="signal",
            text=text,
            created_at=now,
        )
        priors.append(prev)
        writes.append(
            (event, key, {"value": value, "session_id": by, "updated_at": now.isoformat()})
        )
    events = store.add_signal_events(writes)
    return [
        (
            SignalState(name=name, value=value, set_by=by, seq=event.seq, updated_at=now),
            prev,
            event,
        )
        for (_, name), prev, event in zip(signals, priors, events, strict=True)
    ]


def read_signal(
    name: str,
    *,
    session_ref: str | None = None,
    cwd: Path | None = None,
    project_id: str | None = None,
) -> SignalState | None:
    """The current value of one named board state (``team signal NAME``)."""
    _require_enabled()
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        board = (
            _board_of(store, project_id) if project_id is not None else _board(store, session, cwd)
        )
        return _read_signal(store, board.id, name)


def board_signals_in(
    store: ContextStore, *, unreadable: list[tuple[str, str]] | None = None
) -> dict[tuple[str, str], SignalState]:
    """Every board's named states, by (board id, name), through a store the CALLER holds open
    (see :func:`set_signals_in`): one read of them all, for a caller that looks a name up on
    whichever boards hold it. A fleet project's pause is named for its project on each board
    (``harness.pause_signal``), so the boards it is on are those that hold it by that name
    (``fleet._pause_where_on``).

    A state whose blob does not parse is left out, and its (board id, name) added to
    ``unreadable`` when the caller gives one, to say whose it was. Read with the rest, one
    malformed blob on any board raised for every caller: ``fleet resume`` of any project
    ended in a traceback, and ``fleet shutdown --all`` confirmed no project down (review of
    #259, round 32, 6/9)."""
    _require_enabled()
    states: dict[tuple[str, str], SignalState] = {}
    for key, blob in store.list_meta(_SIGNALS).items():
        board, _, name = key.removeprefix(_SIGNALS).partition("/")
        try:
            states[(board, name)] = _signal_state(name, blob)
        except (ValueError, TypeError, AttributeError):  # not JSON, not an object, a bad field
            if unreadable is not None:
                unreadable.append((board, name))
    return states


def _read_signal(store: ContextStore, project_id: str, name: str) -> SignalState | None:
    blob = store.get_meta(_signal_key(project_id, name))
    return _signal_state(name, blob) if blob is not None else None


def list_signals(*, session_ref: str | None = None, cwd: Path | None = None) -> list[SignalState]:
    """Every named state on this board (``team signals``), sorted by name."""
    _require_enabled()
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        board = _board(store, session, cwd)
        prefix = _signal_key(board.id, "")
        return [
            _signal_state(key.removeprefix(prefix), blob)
            for key, blob in store.list_meta(prefix).items()
        ]


def set_role(role: str, session_ref: str, cwd: Path | None = None) -> TeamSession:
    """Set the role of a session (``team role``)."""
    _require_enabled()
    # A write like any other: reset the delivery state (last_delivery's
    # invariant) — it stays None because no pipe event is emitted, so the
    # CLI prints no receipt for it.
    _DELIVERY.set(None)
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        if session is None:
            raise KeyError(session_ref)
        return store.update_session(session.id, role=role)


class StandbyRefused(ValueError):
    """``team standby`` asked of what it cannot hold: a session that is not a manager."""


@dataclass(frozen=True)
class StandbyChange:
    """What ``team standby`` did: the session, and its standby now (``None`` when off)."""

    session: TeamSession
    standby: Standby | None
    was: bool


def set_standby(session_ref: str, *, on: bool) -> StandbyChange:
    """``team standby`` (R12): a manager waiting on its person is not woken by watch's routine
    lines, nor (under a ``schedule``, ``services.manager_seat``) by routine news, until its
    person's next prompt or ``--off``, with tasks in flight or not (#551); everything urgent
    still wakes it (:func:`held_in_standby`, :func:`pending_wake`). ``--off`` ends it."""
    _require_enabled()
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        if session is None:
            raise KeyError(session_ref)
        was = store.get_meta(STANDBY_META + session.id) is not None
        if not on:
            store.delete_meta(STANDBY_META + session.id)
            # Its last turn may have ended on a question to its person: watch would put it back
            # at its next look. Off holds until its next turn (#145's reopen).
            store.set_meta(STANDBY_OFF_META + session.id, _now().isoformat())
            return StandbyChange(session, None, was)
        store.delete_meta(STANDBY_OFF_META + session.id)
        if session.role != MANAGER_ROLE:
            raise StandbyRefused(
                f"standby is a manager's: {short_id(session.id)} is a {session.role}, and "
                "nothing wakes it but notes addressed to it"
            )
        return StandbyChange(session, begin_standby(store, session, why="explicit"), was)


def set_focus(text: str, session_ref: str, cwd: Path | None = None) -> TeamSession:
    """Announce what a session is working on right now (``team focus``)."""
    _require_enabled()
    _DELIVERY.set(None)
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        if session is None:
            raise KeyError(session_ref)
        updated = store.update_session(session.id, focus=text)
        event = _emit(store, updated.project_id, "focus", text, session_id=updated.id)
        board = _board_of(store, updated.project_id)
    _record_delivery(event, board)
    return updated


_ROUTED: ContextVar[list[str] | None] = ContextVar("aisquare_routed", default=None)
"""The parent projects a board write routed something to (P2-W6), whose managers are
nudged once the write is committed (:func:`_flush_routed`)."""


def _route_up(store: ContextStore, event: TeamEvent) -> None:
    """Inside a board write: send ``event`` up to its group's parent when the group's rules
    say so (``services.parent``), and remember whom to wake. Never costs the write."""
    from aisquare.services import parent as parent_service  # lazy: it imports this module

    try:
        woken = parent_service.route_up(store, event)
    except Exception:  # routing is an extra; the member's own write stands
        return
    if woken:
        _ROUTED.set([*(_ROUTED.get() or []), *woken])


def _flush_routed() -> None:
    """Nudge the parent managers this call's writes routed to; outside the store session,
    as every nudge is. Debounced like any other (5 s)."""
    woken = _ROUTED.get() or []
    _ROUTED.set(None)
    for project_id in dict.fromkeys(woken):
        _nudge_manager(project_id, reason="routed", board=project_id)


def add_note(
    text: str,
    *,
    session_ref: str | None = None,
    task_ref: str | None = None,
    to_role: str | None = None,
    kind: str = "note",
    cwd: Path | None = None,
    board_id: str | None = None,
    project_id: str | None = None,
    manager: str | None = None,
    passed_on: bool = False,
) -> TeamEvent:
    """Put a note/decision/question/result on the team pipe.

    ``passed_on``: it is what Bossman tells a manager, whose word it is said in it
    (``services.bossman``); it posts nothing else.

    ``manager``: the one of several whose board it goes on, for a caller that knows (its row);
    left out, ``services.managers.addressed`` says.

    ``board_id`` names the board outright, whoever writes and from wherever: ``fleet tell``'s
    note to an agent goes to the board the agent reads (``fleet._board_of_row``), not the
    teller's. ``project_id`` is the same, by the project whose board it is (review of #240,
    finding 8: a busy agent's note lands on its own board); ``board_id`` wins when both are
    given. Everything else that can pick a board can pick another one, so with either the
    session still says who filed the note, and no longer where; ``_board_of`` as in
    :func:`set_signal`.
    """
    _require_enabled()
    _DELIVERY.set(None)
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        named = board_id if board_id is not None else project_id
        board = (
            _board_of(store, named)
            if named is not None
            else _board(store, session, cwd, write=True)
        )
        task_id: str | None = None
        if task_ref is not None:
            task = find_task(store, task_ref, board.id)
            if task is None:
                raise KeyError(task_ref)
            if task.project_id != board.id:
                # Same contamination --needs rejects: a foreign board's task
                # attached to this board's event would render as a broken
                # ref for every reader here.
                _out_of_board(f"--task {task_ref}: that task belongs to another project's board")
            task_id = task.id
        writer = session.id if session else None
        managers_service.refuse_note(
            store, board.id, to_role, writer, text=text, passed_on=passed_on
        )
        by_name = managers_service.by_name(store, board.id, to_role, writer)
        if by_name is not None:
            to_role, manager = by_name[0], manager or by_name[1]
        to_role = managers_service.as_named(store, board.id, to_role)
        names_one = _addressed_to_manager(to_role) or managers_service.names_a_manager(
            store, board.id, to_role
        )
        wakes = kind in ("result", "question") or names_one
        fleet = _nudge_target(store, writer, board.id, cwd) if wakes else board.id
        event = _emit(
            store,
            board.id,
            kind,
            text,
            session_id=writer,
            task_id=task_id,
            to_role=to_role,
            meta=_manager_stamp(store, kind, writer, to_role, fleet),
            manager=manager,
        )
        answers = managers_service.note_came(store, event)
        _route_up(store, event)
        to = (to_role or "").strip().lower()
        named = (
            _scheduled_manager_named(store, board.id, to)
            if to
            and to != MANAGER_ROLE
            and (kind == "question" or (kind == "note" and writer is None))
            else None
        )
    stored = _record_delivery(event, board)
    if named is not None and not (kind == "question" and named == fleet):
        # Named by its session id or its own name, a scheduled manager in another fleet on a
        # hub, or the one a person's note names: urgent for it (`_urgent`), and woken now.
        _nudge_manager(named, reason=f"{kind}_to_manager", board=board.id)
    if kind in ("result", "question"):
        _nudge_manager(fleet, reason=kind, board=board.id)
    elif names_one:
        # §7.3 path 2 lists `note --to manager` among the writes that wake a
        # waiting manager, and only the KIND was consulted here: a note
        # addressed to the manager reached a waiting one on no path at all —
        # 'note' is not a MANAGER_WAKE_KIND either, so its Stop hook did not
        # deliver it and it sat past the cursor until some unrelated event.
        _nudge_manager(fleet, reason=f"{kind}_to_manager", board=board.id)
    if answers:
        _wake_the_answered(board.id)
    if (to_role or "").strip().lower() == BOSSMAN:
        _wake_bossman(board.id)
    _wake_the_named(event)
    _flush_routed()
    return stored


def unheard(event: TeamEvent) -> str | None:
    """Why nobody reads the post ``event``, just written, and whom to write to instead
    (``managers.unheard``), or why the agent it names reads it only later (:func:`past_the_limit`);
    ``None`` where someone does, or where it cannot be told."""
    if event.to_role is None:
        return None
    with suppress(Exception), store_session() as store:
        why = managers_service.unheard(store, event)
        if why is not None:
            return why
        for row in _named_by(store, event):
            if past_the_limit(store, row):
                later = "it reads this with its next prompt"
                if not speaks_for_a_person(store, event):
                    return f"{row.label} has had all its wakes of this hour: {later}"
                said = f"{row.label} has had {pair_limit()} notes from you in three hours: {later}"
                project = store.get_project(row.project_id)
                me = store.get_session(row.session_id or "")
                if project is None or me is None:
                    return said
                say = f'{project_service.fleet_command("tell", project, row.label)} "…"'
                when = "now" if me.state == "waiting" else "once its turn is over"
                return f"{said}. Only if it cannot wait: `{say}` reaches it {when}"
    return None


class Brief(NamedTuple):
    """A task contract as ``task add`` builds it (P1 WS-4, #281): the detail, with the rules
    files it cites appended, and the ``[team] brief_blocks`` it lacks."""

    detail: str
    missing_blocks: list[str]


class BriefRefused(ValueError):
    """``task add`` will not add this contract: a rules file it cites does not exist, or
    ``[team] brief_strict`` and a block is missing. The message says which."""


def build_brief(detail: str, *, rules: Sequence[str] = (), cwd: Path | None = None) -> Brief:
    """The contract ``task add`` stores: ``detail``, then ``Rules: .aisquare/rules/<name>.md,
    …`` for each of ``rules``, checked against ``[team] brief_blocks`` (P1 WS-4, #281).

    A brief that pastes its scripts and rule text rides every later request of the manager
    that wrote it; one that cites them by path does not. ``rules`` are names (``testing``)
    or paths (``.aisquare/rules/testing.md``), looked up under the project's principal
    checkout (:func:`rules_dir`), so a worktree cites what the manager wrote. A missing one
    refuses (:class:`BriefRefused`), named. A block is present when ``<label>:`` appears in
    the detail, in any case; a missing one is returned to be warned about, and refuses under
    ``[team] brief_strict``.
    """
    settings = load_config().team
    root = workspace.find_project_root(cwd or Path.cwd())
    root = workspace.worktree_principal(root) or root
    cited: list[str] = []
    for given in (part.strip() for name in rules for part in name.split(",")):
        if not given:
            continue
        name = Path(given).name
        name = name if name.endswith(".md") else f"{name}.md"
        if not (rules_dir(root) / name).is_file():
            raise BriefRefused(f"--rules {given}: no rules file at {rules_dir(root) / name}")
        if (cited_as := f".aisquare/rules/{name}") not in cited:
            cited.append(cited_as)
    text = detail.rstrip()
    if cited:
        text = f"{text}\n\nRules: {', '.join(cited)}" if text else f"Rules: {', '.join(cited)}"
    missing = [
        block
        for block in settings.brief_blocks
        if not re.search(rf"(?im)\b{re.escape(block)}\s*:", text)
    ]
    if missing and settings.brief_strict:
        raise BriefRefused(
            "the contract has no "
            + ", ".join(f"{block}:" for block in missing)
            + " block ([team] brief_strict is on; brief_blocks lists them)"
        )
    return Brief(text, missing)


def add_task(
    title: str,
    *,
    key: str | None = None,
    detail: str | None = None,
    role: str | None = None,
    needs: list[str] | None = None,
    session_ref: str | None = None,
    cwd: Path | None = None,
    project: str | None = None,
    origin: str | None = None,
    manager: str | None = None,
) -> tuple[TeamTask, bool]:
    """Add a shared task; idempotent on its key while the task holding it is open
    (re-adding returns it). A done or dropped holder is superseded: the re-add is a
    new task, and :func:`last_supersedes` names the old one.

    ``manager``: on whose board, of several managers (MM1): one's, by name, or the project
    board (``project``). Left out, it is its adder's manager's, and a person's is on the project
    board, for a manager to take or a person to hand on (:func:`move_task`). A title is one task
    on each board: two managers may each have a "Write the tests".

    ``needs`` are task refs (prefixes fine) this task depends on; ``task
    next`` will not hand it out until they are resolved.

    ``project`` and ``origin`` are a parent manager's delegation (P2-W6, #199): the task goes
    on ``project``'s board, a member of a group whose parent is the writer's board, and
    ``origin`` is the task on that parent board it was delegated from, which its status
    changes route up to (``services.parent``). ``ValueError`` names what does not fit.
    From a sandboxed parent manager's broker, only to a member it launched with
    (:func:`_brokered_member`), as its launch's own session when it names none, and logged
    (:func:`_log_delegation`).
    """
    _require_enabled()
    _DELIVERY.set(None)
    _SUPERSEDES.set(None)
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        managers_service.refuse_bossman(store, "adding a task", session.id if session else None)
        _refuse_as_signed(store, session, title, detail)
        if project is not None and session is None and brokered():
            session = _delegating_session(store, project)
        board = _board(store, session, cwd, write=True)
        origin_task: TeamTask | None = None
        if origin is not None:
            origin_task = find_task(store, origin, board.id)
            if origin_task is None or origin_task.project_id != board.id:
                raise ValueError(f"--origin {origin}: no such task on this board ({board.name})")
        delegator = board.id if project is not None else None
        if project is not None:
            board = _delegated_board(store, project, board)
        elif origin_task is not None:
            raise ValueError("--origin goes with --project: the member the task is delegated to")
        resolved_needs: list[str] = []
        for ref in needs or []:
            needed = find_task(store, ref, board.id)
            if needed is None:
                raise KeyError(ref)
            if needed.project_id != board.id:
                # A cross-project need would count as unmet forever (readiness
                # only sees this project's statuses) — starve, silently.
                _out_of_board(f"--needs {ref}: that task belongs to another project's board")
            if needed.id not in resolved_needs:
                resolved_needs.append(needed.id)
        owner = _whose_new_task(store, board.id, session, manager)
        derived = key or task_key(title)
        legacy = _legacy_task_key(title)
        if key is None and legacy not in (derived, "task"):
            # A title with non-ASCII words keyed differently before #270. The task added
            # then under this very title is this one, so the re-add stays idempotent; the
            # old key alone is not enough, as two titles shared it (`Fix вход`, `Fix тесты`).
            stored = store.team_tasks(board.id)
            if any(task.key == legacy and task.title == title for task in stored):
                derived = legacy
        now = _now()
        candidate = derived
        supersedes: TeamTask | None = None
        suffix = 1
        while True:
            task, created = store.upsert_task(
                TeamTask(
                    id=new_task_id(),
                    project_id=board.id,
                    key=candidate,
                    title=title,
                    detail=detail,
                    role=role,
                    needs=resolved_needs,
                    created_by=session.id if session else None,
                    created_at=now,
                    updated_at=now,
                    manager=owner,
                )
            )
            if created:
                break
            if owner is not None and task.manager not in (None, owner):
                # Another manager's of the same title: this one's is its own (MM1).
                suffix += 1
                candidate = f"{derived}--{suffix}"
                continue
            # A holder is this task's when an explicit `--key` was given, which says "this
            # task, whatever the title" along its whole chain (`--key nightly` stays
            # idempotent after a re-add, review of #469, r3), or when its title is this one.
            # Not `--key ship--2` on another title, nor a title whose first 64 slug
            # characters are this one's (tester on #469). Only such a holder is named as
            # superseded. The first key still answers for an open holder whatever its title,
            # as it always did.
            same = key is not None or _same_title(task.title, title)
            if (same or candidate == derived) and task.status not in CLOSED_STATUSES:
                break
            # The key's holder is dropped or done: re-adding this title must not stay
            # stuck behind a closed task forever (#2), so it gets a new key and a fresh
            # number, naming what it supersedes instead of silently shadowing it. `--`,
            # which no title's key holds (`task_key` and `_legacy_task_key` collapse runs
            # of `-`): `release-checklist-2` is the key of "Release checklist 2", and a
            # re-add keyed so answered with that task, or took it for this title's (#469).
            if same:
                supersedes = task
            suffix += 1
            candidate = f"{derived}--{suffix}"
        if created and supersedes is not None:
            # A chain of terminal keys can end in a genuine open duplicate (an earlier
            # superseded candidate, then a later one still in play) — that is the
            # idempotent-duplicate case, not a supersede, so nothing is reported.
            _SUPERSEDES.set(supersedes)
        event = None
        if created:
            if origin_task is not None:
                store.set_task_origin(task.id, origin_task.id, origin_task.project_id)
            event = _emit(
                store,
                board.id,
                "task_added",
                task.title,
                session_id=session.id if session else None,
                task_id=task.id,
                to_role=task.role,
                # A parent's delegation names the parent board its session is on, which
                # the member's board has no row of (review r37 of #113, Q5).
                meta=_delegation_meta(delegator, origin_task),
            )
    delegated = project is not None and brokered()
    if event is not None:
        _record_delivery(event, board)
        if delegated:
            _log_delegation(task, board, session, origin_task, event.seq)
        return task, created
    # Idempotent duplicate: nothing new hit the pipe, but the caller still
    # gets a truthful receipt — the existing row, read back fresh.
    with store_session() as store:
        fresh = store.get_task(task.id)
    if fresh is None or fresh.project_id != board.id:
        raise DeliveryUnconfirmedError(task.id, board.name)
    _DELIVERY.set(
        Delivery(seq=None, board_id=board.id, board_name=board.name, warning=board.warning)
    )
    if delegated:
        _log_delegation(fresh, board, session, origin_task, None)
    return fresh, created


def _delegation_meta(parent: str | None, origin: TeamTask | None) -> dict[str, object] | None:
    """A delegated task's ``task_added`` details: the parent board it came from, and the
    origin task there when it names one; ``None`` for a task added on its own board."""
    if parent is None:
        return None
    return {"from": parent, **({"origin": origin.id} if origin is not None else {})}


def board_project(ref: str) -> ProjectInfo:
    """The project ``board --project <ref>`` shows: the pointer a parent manager's routed line
    gives (P2-W6). For a command a sandboxed agent's broker runs, only its launch's own board
    or a member's it may read (:func:`_brokered_member`); for any other, whichever project
    ``ref`` names (``services.fleet.resolve_project``, and its ``NoSuchProject``)."""
    from aisquare.services.store_broker import own_board

    own = own_board()
    if own is None:
        from aisquare.services import fleet as fleet_service  # lazy: fleet imports the store

        return fleet_service.resolve_project(ref)
    with store_session() as store:
        member = _brokered_member(store, ref, own)
        if member.id == own:
            return member
        sessions = _launch_sessions(store)
    from aisquare.services.store_broker import record_admission

    record_admission(
        f"board --project {ref}: read {member.codename or member.id} ({member.id}), a member "
        f"of a group board {own} parents" + (f", for session {sessions[0]}" if sessions else "")
    )
    return member


def _brokered_member(store: ContextStore, ref: str, own: str) -> ProjectInfo:
    """The project ``--project <ref>`` names for a command a sandboxed agent's broker runs:
    its launch's own board ``own``, or a member of a group that board parents both as the
    store has it now and as it had it when the launch started (``store_broker.own_members``):
    a parent manager reads a member's board and delegates to it from its sandbox, as it does
    from any other shell, and nothing past those (review r37 of #113, Q5). Only those
    projects are looked among, so a refusal names no other board, nor says whether ``ref``
    names one. :class:`~aisquare.services.store_broker.OutOfScope` for anything else, saying
    why; :class:`AmbiguousIdError` for a ref that names several of them."""
    from aisquare.services import parent as parent_service  # lazy: it imports this module
    from aisquare.services.store_broker import OutOfScope, own_members

    at_launch = own_members()
    now = {member.id for member in parent_service.members_parented_by(store, own)}
    looked_among = {own, *now, *at_launch}
    # A ref UTF-8 cannot hold (a lone surrogate: a shell's byte that is not UTF-8) is no
    # project's name, and the store cannot be asked it: refused as any stranger is (#74).
    named = store.find_projects(ref) if _utf8(ref) else []
    found = [project for project in named if project.id in looked_among]
    if len(found) > 1:
        raise AmbiguousIdError(ref)
    if not found:
        raise OutOfScope(
            f"--project {ref}: names no member of a group this agent's board parents; a "
            "command from its sandbox reads and delegates to its own board and its members' "
            "alone, and the human who runs this fleet names a group's parent"
        )
    member = found[0]
    if member.id == own or (member.id in now and member.id in at_launch):
        return member
    if member.id in at_launch:
        raise OutOfScope(
            f"--project {ref}: no longer a member of a group this agent's board parents, as "
            "it was when this agent launched; a command from its sandbox reads and delegates "
            "to a member still in the group alone"
        )
    raise OutOfScope(
        f"--project {ref}: joined a group this agent's board parents after this agent "
        "launched; a command from its sandbox reads and delegates to the members it launched "
        "with alone, so to this one after its next launch (a restart)"
    )


def _utf8(text: str) -> bool:
    """Whether UTF-8 can hold ``text``: it has no lone surrogate."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _delegating_session(store: ContextStore, ref: str) -> TeamSession:
    """The session a parent manager's delegation from its sandbox is attributed to when it
    names none (``--as``): its launch's own, the one its routed lines and briefing need not
    name (review r37 of #113, Q5). ``ValueError`` while it has none."""
    own = _launch_sessions(store)
    session = store.get_session(own[0]) if own else None
    if session is None:
        raise ValueError(
            f"--project {ref}: this agent has no session of its own yet (its first hook has not "
            "run), and a task it delegates from its sandbox is its own session's"
        )
    return session


def _log_delegation(
    task: TeamTask,
    member: _Board,
    session: TeamSession | None,
    origin: TeamTask | None,
    seq: int | None,
) -> None:
    """The line in the brokers' log a sandboxed parent manager's delegation leaves
    (``store_broker.record_admission``): the task, the member's board, the launch's own
    board and session, and the origin."""
    from aisquare.services.store_broker import own_board, record_admission

    added = f"added at seq {seq}" if seq is not None else "already open, not added again"
    origin_said = f", from {task_label(origin)}" if origin is not None else ""
    record_admission(
        f"task add {task_label(task)} on {member.name} ({member.id}) from board "
        f"{own_board()}{origin_said} as session {session.id if session else '-'}: {added}: "
        f"{task.title[:200]}"
    )


def _delegated_board(store: ContextStore, ref: str, parent: _Board) -> _Board:
    """The board of the member ``ref`` names, which the writer's board must parent; for a
    command a sandboxed agent's broker runs, one of its launch's members too
    (:func:`_brokered_member`)."""
    from aisquare.services import parent as parent_service  # lazy: it imports this module
    from aisquare.services.store_broker import own_board

    own = own_board()
    if own is not None:
        found = [_brokered_member(store, ref, own)]
    else:  # a ref UTF-8 cannot hold names no project, and the store cannot be asked it
        found = store.find_projects(ref) if _utf8(ref) else []
    if len(found) != 1:
        raise ValueError(
            f"--project {ref}: {'no such project' if not found else 'more than one project'}"
        )
    member = found[0]
    over = parent_service.parent_of(store, member.id)
    if over is None or over.project.id != parent.id:
        # A group's parent is the operator's to name: from an agent's sandbox, whose broker
        # runs no configuration, said without the command it would refuse (SMOKE12, F1).
        how = (
            "the human who runs this fleet names a group's parent"
            if brokered()
            else f"`{prog.word()} project group parent <group> <project>` names a group's parent"
        )
        raise ValueError(
            f"--project {ref}: not a member of a group this board ({parent.name}) parents; {how}"
        )
    return _board_of(store, member.id)


def _whose_new_task(
    store: ContextStore, board_id: str, session: TeamSession | None, manager: str | None
) -> str | None:
    """The board a new task goes on, of several managers', by name; ``None`` in a project with
    one. An agent adds to its own manager's or to the project board, never to another's."""
    opened = {one.name for one in store.board_managers(board_id)}
    row = (
        managers_service.acting(store, session.id if session is not None else None)
        if opened
        else None
    )
    own = row.manager if row is not None and row.manager in opened else None
    if manager is None or not opened:
        if manager not in (None, managers_service.MANAGER) and not opened:
            raise ValueError(f"--manager {manager}: this project has one manager")
        if not opened:
            return None
        if own is None and (row is None or row.manager is not None):
            return managers_service.PROJECT_BOARD  # a person's, or its manager's board is closed
        return own
    if manager in ("project", managers_service.PROJECT_BOARD):
        return managers_service.PROJECT_BOARD
    if manager not in opened:
        raise ValueError(f"--manager {manager}: there is {', '.join(sorted(opened))}")
    if own is not None and manager != own and row is not None:
        raise managers_service.NotYours(
            f"{managers_service.who(row)}, and may add tasks to the board of {own!r} or the "
            "project's: "
            f"propose it to {manager} on the project board"
        )
    return manager


def move_task(ref: str, *, to: str, session_ref: str | None = None) -> TeamTask:
    """Put a task on another of several managers' boards (``task move``, MM1): ``to`` is a
    manager's name, which it wakes, or ``project``, the board they share, which wakes nobody.

    A person moves any. A manager, or its agent, moves its own to the project board and takes
    one from there, and gives none to another (MM0, D), but to one a person split off it, whose
    part of the work they are; and that one takes none once it wraps up. One being worked on is
    finished or released first: its agent is its manager's, and the new one could not reach it."""
    _require_enabled()
    _DELIVERY.set(None)
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        task = _task_to_change(store, ref, lambda: _caller_board_id(store, session, None), session)
        opened = [one.name for one in store.board_managers(task.project_id)]
        if not opened:
            raise ValueError("this project has one manager: every task is on its board")
        board = managers_service.PROJECT_BOARD if to == "project" else to
        if board != managers_service.PROJECT_BOARD and board not in opened:
            raise ValueError(f"no manager is called {to!r}: there is {', '.join(opened)}")
        row = managers_service.acting(store, session.id if session is not None else None)
        own = row.manager if row is not None else None
        split = {one.name: one for one in store.board_managers(task.project_id)}.get(board)
        its_part = split is not None and split.split_from == own
        if row is not None and its_part and split is not None and split.wrapping_since is not None:
            raise managers_service.NotYours(
                f"{board} is wrapping up: only a person gives it more to do"
            )
        if (
            row is not None
            and own in opened
            and not its_part
            and board not in (own, managers_service.PROJECT_BOARD)
        ):
            raise managers_service.NotYours(
                f"{managers_service.who(row)}: a manager gives no task to another. Move it to the "
                f"project board, and ask {to} to take it"
            )
        if task.status in CLOSED_STATUSES:
            raise ValueError(f"{task_label(task)} is {task.status}: only an open task is moved")
        if task.status == "doing" and task.manager not in (None, board):
            raise ValueError(
                f"{task_label(task)} is being worked on: finish or release it, then move it"
            )
        if task.manager == board:
            return task
        moved = store.set_task_manager(task.id, board)
        shared = board == managers_service.PROJECT_BOARD
        writer = session.id if session is not None else None
        fleet = _nudge_target(store, writer, moved.project_id, task=moved)
        event = _emit(
            store,
            moved.project_id,
            "note",
            f"{task_label(moved)} {moved.title}: "
            + ("on the project board now" if shared else f"{board}'s now"),
            session_id=writer,
            task_id=moved.id,
            to_role=None if shared else board,
            manager=board,
        )
        found = _board_of(store, moved.project_id)
    _record_delivery(event, found)
    if not shared:
        _nudge_manager(fleet, reason="task_moved", board=found.id)
    return moved


def list_tasks(
    status: TaskStatus | None = None, cwd: Path | None = None, *, manager: str | None = None
) -> list[TeamTask]:
    """The project's shared tasks, optionally filtered by status. ``manager``: those on one of
    several managers' boards (``managers.view``); an agent's own by default."""
    _require_enabled()
    with store_session() as store:
        board_id = _project(store, cwd).id
        boards = managers_service.view(store, board_id, manager)
        return _on_boards(store, boards, [], list_tasks_in(store, board_id, status=status))[1]


def list_tasks_in(
    store: ContextStore, board_id: str, *, status: TaskStatus | None = None
) -> list[TeamTask]:
    """:func:`list_tasks` of ``board_id`` through a store the CALLER holds open: Remote's
    Tasks tab, which finds the board it shows in that store first (``remote_server``'s
    ``tasks_payload``). The caller has refused a board that is off, as :func:`list_tasks`
    does, before it looked the board up."""
    return store.team_tasks(board_id, status=status)


def show_task(ref: str, *, session_ref: str | None = None, cwd: Path | None = None) -> TeamTask:
    """One task in full. Raises ``KeyError`` if nothing matches.

    A task in review that a session opens is one it checks, as :func:`next_task` records
    (MS1 round 3): a tell typed into a tester's pane leaves no line on the board, and the
    tester's first step is to read the task."""
    _require_enabled()
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        task = _own_task(store, ref, lambda: _caller_board_id(store, session, cwd))
        if session is not None and task.status == "review":
            _note_checking(store, session, task)
        return task


#: Which event kind puts a task into each status. The lookup below is keyed on
#: the task's CURRENT status rather than on "does a task_blocked exist for this
#: task", and that is the whole stale-note defence: nothing deletes an event, so
#: a task blocked yesterday and claimed today still HAS its task_blocked. Asking
#: what produced the status it is in now cannot go stale, and needs nothing
#: cleared on claim — which is what the first version of this task's contract
#: proposed and would have duplicated state that already exists.
#:
#: ``doing`` and ``dropped`` are deliberately absent: a claim carries no note,
#: and nothing asked for the dropped case. An unmapped status renders nothing.
STATUS_EVENT_KIND = {
    "blocked": "task_blocked",
    "done": "task_done",
    "todo": "task_reopened",
}
"""status → the kind of the board line that put a task there, whose text after the title is
why (:func:`stopped_because`; ``watch.shown_why`` says it as the line is said)."""


def stopped_because(task: TeamTask) -> str | None:
    """The note attached to whatever put ``task`` in its current status.

    A READ, not a new column. `task block --reason`, `task reopen --reason` and
    `task done --note` all persist their note as an event whose text is
    ``"<title> — <note>"``; none of them was readable through `task show`, so
    one join answers for all three.

    Returns ``None`` rather than an empty string when no note was given, because
    the event text is then the title alone and a caller must be able to tell
    "none given" from "given and empty".

    FAILS OPEN. This is decoration on a read command: a store that cannot be
    queried, or an event shaped differently by some future writer, costs the
    note and never the exit code.
    """
    kind = STATUS_EVENT_KIND.get(task.status)
    if kind is None:
        return None
    try:
        with store_session() as store:
            events = store.filtered_events(task.project_id, kind=kind, task_id=task.id, limit=1)
    except Exception:
        return None
    if not events:
        return None
    prefix = f"{task.title} — "
    text = events[-1].text
    return text[len(prefix) :] if text.startswith(prefix) else None


def task_history(task: TeamTask, *, limit: int = 200) -> list[TeamEvent]:
    """Every event that names ``task``, oldest first, the newest ``limit`` of them: what the
    board's reader shows under a task (B2). A read, as :func:`stopped_because` is, and it fails
    open the same way: a store that cannot be read costs the history, never the board."""
    try:
        with store_session() as store:
            return store.filtered_events(task.project_id, task_id=task.id, limit=limit)
    except Exception:
        return []


def last_feedback(task: TeamTask) -> str | None:
    """The reason given at the task's newest ``task reopen``, whatever its status now (#74).

    :func:`stopped_because` answers for the CURRENT status only, which is right for
    ``task show`` and wrong for a claim: a reopened task is ``doing`` once claimed, and
    the reason it bounced was gone exactly when the coder picking it up needed it.
    ``None`` when it was never reopened, or reopened with no reason. Fails open, as
    :func:`stopped_because` does: a claim never fails for its decoration.
    """
    try:
        with store_session() as store:
            events = store.filtered_events(
                task.project_id, kind="task_reopened", task_id=task.id, limit=1
            )
    except Exception:
        return None
    if not events:
        return None
    prefix = f"{task.title} — "
    text = events[-1].text
    return text[len(prefix) :] if text.startswith(prefix) else None


def _claimed(store: ContextStore, task_id: str, session: TeamSession | None) -> TeamTask:
    """The task ``session`` has just claimed: one on the project board is its manager's from
    here on, and so is the news of it (``managers.takes``)."""
    task = store.get_task(task_id)
    assert task is not None  # just claimed
    taken = managers_service.takes(store, task, session.id if session is not None else None)
    if taken is None:
        return task
    return store.set_task_manager(task.id, taken, only_from=task.manager)


def claim_task(ref: str, *, session_ref: str | None = None) -> TeamTask:
    """Atomically claim a task; exactly one concurrent claimer wins.

    Raises :class:`ClaimLostError` when the task is already claimed (with a
    live lease) and ``KeyError`` when the ref matches nothing.
    """
    _require_enabled()
    _DELIVERY.set(None)
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        task = _task_to_change(store, ref, lambda: _caller_board_id(store, session, None), session)
        claimant = session.id if session else "cli"
        lease = _now() + timedelta(minutes=orchestrator.lease_minutes())
        if not store.claim_task(task.id, claimant, lease):
            current = store.get_task(task.id)
            assert current is not None  # it existed a moment ago
            raise ClaimLostError(current)
        claimed = _claimed(store, task.id, session)
        event = _emit(
            store,
            claimed.project_id,
            "task_claimed",
            claimed.title,
            session_id=session.id if session else None,
            task_id=claimed.id,
        )
        board = _board_of(store, claimed.project_id)
    _record_delivery(event, board)
    return claimed


def _finish_task(
    ref: str,
    status: TaskStatus,
    kind: str,
    *,
    note: str | None = None,
    session_ref: str | None = None,
    wakes: bool = True,
    cwd: Path | _Nowhere | None = None,
    merged: bool = False,
) -> tuple[TeamTask, _Board, str]:
    """Set the task's status with its event; the board, and the project whose manager the
    write wakes (:func:`_nudge_target`): for a writer with no row the task's own row's, else
    the one whose root holds ``cwd``. Asked before the write, as a closing status retires the
    rows spawned for the task. ``wakes=False``, for a status that wakes nobody (``drop``):
    the board's, with no lookup, as :func:`add_note` does for its quiet kinds (review of
    #259, round 25, 9/10). ``merged`` (AR1): its work is merged, a manager's or a person's word,
    which marks the agents on it to be retired (``services.retire``)."""
    from aisquare.services import retire  # lazy: it imports the fleet's services

    _DELIVERY.set(None)
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        task = _task_to_change(store, ref, lambda: _caller_board_id(store, session, None), session)
        if merged:
            retire.refuse_unless_its_to_say(store, session)
        manager = (
            _nudge_target(store, session.id if session else None, task.project_id, cwd, task=task)
            if wakes
            else task.project_id
        )
        _refuse_as_signed(store, session, note)
        if status == "done":
            # The evidence gate (docs/work-briefs.md): a task linked to a requirement needs
            # a fresh pass from it for each, and the check's briefs are compared again in
            # the status write's own transaction. A task no brief links is not gated.
            from aisquare.services import briefs as briefs_service  # lazy: it imports this

            read = briefs_service.gate(store, task)
            updated = store.complete_task_if_unchanged(task.id, read)
        else:
            updated = managers_service.in_the_open(store, store.set_task_status(task.id, status))
        if status in CLOSED_STATUSES:
            # Rule 3 of the fleet-row section: the rows spawned for this task
            # have nothing left to be told about it.
            store.retire_fleet_assignments(updated.id)
        text = updated.title if note is None else f"{updated.title} — {note}"
        event = _emit(
            store,
            updated.project_id,
            kind,
            text,
            session_id=session.id if session else None,
            task_id=updated.id,
            meta={**(_launch_meta(session) or {}), "merged": True}
            if merged
            else _launch_meta(session),
        )
        if merged:
            retire.note_merged(store, updated, session.id if session else None)
        _route_up(store, event)
        board = _board_of(store, updated.project_id)
        waiting = (
            managers_service.waiting_on(store, updated, event) if status in CLOSED_STATUSES else {}
        )
        boards = {one.name: one for one in store.board_managers(updated.project_id)}
        if status in CLOSED_STATUSES:
            for project_id in {one.project_id for one in boards.values()}:
                managers_service.settle(store, project_id, _now())
    _record_delivery(event, board)
    for name, tasks in waiting.items():
        _tell_the_waiting(updated, boards[name], tasks)
    return updated, board, manager


def _tell_the_waiting(done: TeamTask, theirs: ManagerBoard, tasks: list[TeamTask]) -> None:
    """One line on ``theirs``, the board of a manager that the news of it does not reach, that
    ``done``, which its ``tasks`` needed, is closed (MM1). Never raises: the task is closed
    either way."""
    needing = ", ".join(f"#{task.number}" if task.number else task.id for task in tasks)
    which = f"#{done.number}" if done.number else done.id
    with suppress(Exception):
        watch_event(
            theirs.board_id,
            f"{which} is {done.status} ({done.title}): {needing} on your board needed it",
            project_id=theirs.project_id,
            to=managers_service.for_one(theirs.name),
        )
        _nudge_manager(theirs.project_id, reason="needed_task_closed", board=theirs.board_id)


def _launch_meta(session: TeamSession | None) -> dict[str, object] | None:
    """What a task's event says of the launch it was written in, when it names no session:
    the agent it ran under (``usage_stats.run_agent``): its launch's (``AISQUARE_LAUNCH_AGENT``,
    which a launch exports to its tools' shells, and in whose environment its broker runs
    each call it is handed), or the agent whose tool shell it is (its
    ``AgentCapabilities.tool_shell_env``), started by hand. A Codex agent's ``aisquare task
    done`` with no ``--as`` was a person's at the shell to the usage counts, so a day of
    Codex's alone shipped a task done (tester-42b on #42; owner, 2026-10-27; review r29 of
    #113, m2); ``ContextStore.fleet_activity`` gives it that agent. ``None`` for one that
    names its session (whose agent it is) and for a person's, run under no agent."""
    if session is not None:
        return None
    from aisquare.services.usage_stats import run_agent

    agent = run_agent()
    return {LAUNCH_AGENT_META: agent} if agent else None


def finish_task(
    ref: str,
    *,
    note: str | None = None,
    session_ref: str | None = None,
    cwd: Path | _Nowhere | None = None,
    merged: bool = False,
) -> TeamTask:
    """Mark a task done (``task done``). ``cwd`` is the writer's directory, which picks the
    manager a writer with no row wakes (:func:`_nudge_target`): the phone's is the project's
    root, as for its note, not the directory Remote runs in, and :data:`NOWHERE` when it
    names no project. ``merged``: a manager or a person says its work is merged; its agents are
    marked, and ``retire.retire_merged_agents`` ends the parked ones (AR1)."""
    _require_enabled()
    task, board, manager = _finish_task(
        ref, "done", "task_done", note=note, session_ref=session_ref, cwd=cwd, merged=merged
    )
    _nudge_manager(manager, reason="task_done", board=board.id)
    _flush_routed()
    return task


def review_task(ref: str, *, note: str | None = None, session_ref: str | None = None) -> TeamTask:
    """Send a task to review — done coding, awaiting verification (``task review``)."""
    _require_enabled()
    task, board, manager = _finish_task(
        ref, "review", "task_review", note=note, session_ref=session_ref
    )
    _nudge_manager(manager, reason="task_review", board=board.id)
    _flush_routed()
    return task


def reopen_task(ref: str, *, reason: str, session_ref: str | None = None) -> TeamTask:
    """Send a task back to the pool with feedback (``task reopen``).

    The reason lands on the pipe as a task-linked event, so whoever picks the
    task up next (usually its previous owner's loop) sees the feedback.
    """
    _require_enabled()
    _DELIVERY.set(None)
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        task = _task_to_change(store, ref, lambda: _caller_board_id(store, session, None), session)
        _refuse_as_signed(store, session, reason)
        manager = _nudge_target(store, session.id if session else None, task.project_id, task=task)
        reopened = managers_service.in_the_open(store, store.reopen_task(task.id))
        event = _emit(
            store,
            reopened.project_id,
            "task_reopened",
            f"{reopened.title} — {reason}",
            session_id=session.id if session else None,
            task_id=reopened.id,
        )
        _route_up(store, event)
        board = _board_of(store, reopened.project_id)
    _record_delivery(event, board)
    _nudge_manager(manager, reason="task_reopened", board=board.id)
    _flush_routed()
    return reopened


def next_task(
    *,
    role: str | None = None,
    status: TaskStatus = "todo",
    claim: bool = False,
    session_ref: str | None = None,
    cwd: Path | None = None,
    task_ref: str | None = None,
) -> TeamTask | None:
    """The oldest pickable task for a role — the heart of a looped session.

    With ``claim`` (only valid for ``todo``), the returned task is atomically
    claimed; a race with another looper simply moves on to the next task. ``task_ref``
    (``--task``: a board number or an id) returns that task when it is in ``status`` and
    ready, and nothing else (#129 a): a tester spawned for one review takes that one.
    """
    _require_enabled()
    _DELIVERY.set(None)
    if claim and status != "todo":
        raise ValueError("--claim only applies to todo tasks")
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        if claim:
            writer = session.id if session is not None else None
            managers_service.refuse_bossman(store, "taking a task", writer)
        board = _board(store, session, cwd, write=claim)
        claimant = session.id if session else "cli"
        lease = _now() + timedelta(minutes=orchestrator.lease_minutes())
        event = None
        # The task this session was spawned for comes first — through the same
        # query and predicate as every other candidate. Oldest-first is right for
        # a looper picking from a pool; it was wrong for an agent the manager
        # started FOR a task: that one took whatever was oldest, and two spawned
        # together raced for the same one while their own sat idle.
        row = _fleet_row_hint(store, session, claim=claim)
        prefer = row.task_id if row is not None else None
        only = None
        if task_ref is not None:
            named = find_task(store, task_ref, board.id)
            if named is None:
                raise KeyError(task_ref)
            only = named.id
        seat = managers_service.seat_of(store, session.id if session is not None else None)
        # One it names may be on the project board, which it is then taken from.
        pool = None if seat is None else seat.works if only is None else seat.reads
        picked: TeamTask | None = None
        while True:
            task = store.next_task(
                board.id, role=role, status=status, prefer=prefer, only=only, managers=pool
            )
            if task is None or not claim:
                picked = task
                break
            if store.claim_task(task.id, claimant, lease):
                claimed = _claimed(store, task.id, session)
                event = _emit(
                    store,
                    claimed.project_id,
                    "task_claimed",
                    claimed.title,
                    session_id=session.id if session else None,
                    task_id=claimed.id,
                )
                picked = claimed
                break
            # Lost the race for this one — the next loop iteration sees the
            # following todo task (the winner's claim moved this one to doing).
        if picked is not None and session is not None and status == "review":
            _note_checking(store, session, picked)
    if event is not None:
        _record_delivery(event, board)
    return picked


def _note_checking(store: ContextStore, session: TeamSession, task: TeamTask) -> None:
    """Record that ``session`` checks ``task``: what it was handed or opened to check is its
    task on a ``relevant`` board (MS1 round 2), and it never claims it. Never at the cost of
    the command that asked for the task."""
    try:
        store.note_checking(session.id, task.id)
    except sqlite3.Error as exc:
        _log.warning("could not note what %s checks: %s", short_id(session.id), exc)


def block_task(ref: str, *, reason: str, session_ref: str | None = None) -> TeamTask:
    """Mark a task blocked, with the reason on the pipe (``task block``)."""
    _require_enabled()
    task, board, manager = _finish_task(
        ref, "blocked", "task_blocked", note=reason, session_ref=session_ref
    )
    _nudge_manager(manager, reason="task_blocked", board=board.id)
    _flush_routed()
    return task


def drop_task(ref: str, *, session_ref: str | None = None) -> TeamTask:
    """Drop a task that is no longer worth doing (``task drop``)."""
    _require_enabled()
    task, _, _ = _finish_task(ref, "dropped", "task_dropped", session_ref=session_ref, wakes=False)
    _flush_routed()
    return task


def release_task(ref: str, *, session_ref: str | None = None) -> TeamTask:
    """Give a claimed task back to the pool (``task release``)."""
    _require_enabled()
    _DELIVERY.set(None)
    with store_session() as store:
        session = _resolve_session(store, session_ref)
        task = _task_to_change(store, ref, lambda: _caller_board_id(store, session, None), session)
        released = store.release_task(task.id)
        event = _emit(
            store,
            released.project_id,
            "task_released",
            released.title,
            session_id=session.id if session else None,
            task_id=released.id,
        )
        board = _board_of(store, released.project_id)
    _record_delivery(event, board)
    return released


# --- hook integration ---------------------------------------------------------


def _shared_row_banner(
    known: TeamSession | None, transcript_path: str | None, now: datetime
) -> str:
    """Warn when a SECOND live agent is occupying one session row.

    ``team_session.transcript_path`` is the only per-agent value the row carries,
    and ``upsert_session`` overwrites it last-writer-wins
    (``transcript_path = COALESCE(excluded.transcript_path, transcript_path)``).
    So two agents handed the same ``session_id`` merge into one identity leaving
    no trace: the board lists one teammate, both agents read the same short id as
    their own, and every event either writes is stamped with it.

    That is not cosmetic. Attribution becomes unrecoverable -- in one observed
    shift it sent teammates to the wrong agent three times for follow-up on
    findings the other had made. And while ``claim_task`` is genuinely atomic (a
    live lease cannot be stolen), the board renders ``[doing @<id>]``, which the
    twin reads as "I claimed this" -- so the claim protocol's whole purpose,
    letting a teammate see a task is taken, stops applying between exactly the two
    agents that most need separating.

    WARN, NEVER REASSIGN. The CLI cannot know which occupant is "real", and
    guessing would be worse than reporting. This is the same posture ``_board``
    already takes on a cwd that disagrees with the session's board: a warning,
    never a reroute.

    Silent unless BOTH transcripts are known and the row is FRESH. A differing
    transcript on a stale row is an ordinary resume (same id, new conversation),
    not a collision, and warning on it would train people to ignore the banner.
    """
    if known is None or not transcript_path or not known.transcript_path:
        return ""
    if known.transcript_path == transcript_path:
        return ""
    if now - known.last_seen_at > _STALE_AFTER:
        return ""
    return (
        "<aisquare-session-collision>\n"
        f"WARNING: session {short_id(known.id)} is being written by TWO live agents.\n"
        "This row was last heartbeat from a different transcript, within the freshness\n"
        "window, so another agent is acting as this same board identity right now.\n"
        f"  stored : {known.transcript_path}\n"
        f"  yours  : {transcript_path}\n"
        "CONSEQUENCES while this holds: notes and task claims from both agents are\n"
        "recorded under this one id and cannot be told apart afterwards; a task shown\n"
        "as claimed by you may have been claimed by the other agent. Coordinate in\n"
        "prose and state which agent you are -- the claim protocol cannot arbitrate\n"
        "between you. Nothing has been reassigned or rerouted.\n"
        "</aisquare-session-collision>\n\n"
    )


def _transcript_to_keep(known: TeamSession | None, transcript_path: str | None) -> str | None:
    """The transcript a session start records: the one reported, unless the row already names
    a transcript ON DISK and the reported one is not (P0-W3b).

    Measured by P0-W0 on Claude Code 2.1.309 and 2.1.223: ``claude --resume <path>`` under
    another ``CLAUDE_CONFIG_DIR`` — every resumed ``fleet switch`` and usage-limit hand-over —
    hands ``SessionStart`` a path under the NEW account's ``projects/`` that is never created;
    the records keep going to the original file, and ``UserPromptSubmit`` hands that one.
    Recorded, the missing path raised :func:`_shared_row_banner` at every prompt, and the next
    restart or switch found no file to resume and started fresh. Two paths that both exist
    are two transcripts, and recorded as before: the banner is for them.
    """
    if known is None or not known.transcript_path or not transcript_path:
        return transcript_path
    if transcript_path == known.transcript_path or Path(transcript_path).is_file():
        return transcript_path
    return known.transcript_path if Path(known.transcript_path).is_file() else transcript_path


def _heals(session: TeamSession, transcript_path: str | None) -> bool:
    """Whether a hook's ``transcript_path`` should replace the row's: the row names none (an
    agent whose start names no transcript: Kimi Code 2.9.0's names it only at its turn's
    end), or the row's is not on disk and the hook's is (:func:`_transcript_to_keep`'s other
    half)."""
    recorded = session.transcript_path
    if not transcript_path or transcript_path == recorded:
        return False
    if not recorded:
        return True
    return not Path(recorded).is_file() and Path(transcript_path).is_file()


def hook_transcript(session_id: str, transcript_path: str | None) -> bool:
    """Point the board session at the transcript a hook other than its start and its prompts
    named (Kimi Code's ``Stop``), where :func:`_heals` says to: what Remote's Transcript tab,
    its needs-you scan and ``metrics ledger`` read. Nothing else of the row is touched
    (``set_transcript_path``). Whether it was written; ``False`` for no such session."""
    if not transcript_path:
        return False
    with store_session() as store:
        session = store.get_session(session_id)
        if session is None or not _heals(session, transcript_path):
            return False
        store.set_transcript_path(session.id, transcript_path)
    return True


def _briefing_events(
    store: ContextStore, project_id: str, session: TeamSession | None = None
) -> list[TeamEvent]:
    """The recent updates an agent is briefed with: the board's last :data:`_BOARD_EVENTS`
    that are an agent's to read, :data:`HUMAN_BOARD_KINDS` left out in the query.

    Read unfiltered, the five were whatever came last — and after the owner had asked
    the captain about the board a few times, that was five audit lines carrying the
    owner's words, with the decisions and results pushed out (review of #240, finding 11).
    ``session``'s board context (:func:`_board_reading`) applies: ``none`` reads none, so a
    reviewer meant to judge a change cold is not briefed with the others' verdicts first.
    """
    reads, relevant = (True, None) if session is None else _board_reading(store, session)
    if not reads:
        return []
    return store.recent_events(
        project_id,
        exclude_kinds=HUMAN_BOARD_KINDS,
        relevant=relevant,
        managers=managers_service.reads(store, session.id) if session is not None else None,
        limit=_BOARD_EVENTS,
    )


def _board_reading(store: ContextStore, session: TeamSession) -> tuple[bool, Relevance | None]:
    """``(whether session reads the board's events at all, what it keeps of them)`` by its
    board context (``AISQUARE_BOARD_CONTEXT``, P1 WS-2, #279).

    ``all``: every event, as before. ``none``: none — no recent updates at start, and a delta
    of nothing but the notes addressed to it (NW1), the cursor still moving; its assignment,
    tasks, protocol and cycle stay.
    ``relevant``, the coder's and the tester's default (MS1, #179): events on the tasks it
    claimed, was assigned, was handed or opened to check, was sent a line on or named in a line
    to it, or has written of; those addressed to its role, its label or its session's id;
    those whose text names its label or one of those tasks while it is open; decisions; and
    what a manager or a person says to everyone. A task added for its role only while that
    task is open. Chosen in the query, so forty others cannot hide one. A manager reads
    everything, whatever the variable says: the board is its job. Bossman reads what is
    addressed to it, whatever the variable says.
    """
    context = orchestrator.board_context()
    if session.role == BOSSMAN:
        # Not each manager's news: it asks for that when its person does.
        names = (BOSSMAN, *sorted(session_ids(session.id)))
        return True, Relevance(names=names, decisions=False)
    if context == "all" or session.role == MANAGER_ROLE:
        return True, None
    if context == "none":
        return False, None
    board = store.team_tasks(session.project_id)
    # The window's row, else the one bound to the session: a Stop or a prompt asked from
    # outside its window still reads as that agent.
    named = _hook_named_row(store) or store.fleet_agent_for_session(session.id)
    # Its fleet label too: `fleet tell` files a note to the label, which the session row's
    # own `label` (`team join --label`) is not (sync #365).
    row_label = named.label if named is not None else ""
    labels = {name for name in (session.label or "", row_label) if name}
    ids = session_ids(session.id)
    tasks = {t.id for t in board if t.claimed_by == session.id}
    tasks |= store.tasks_acted_on(
        session.project_id, session.id, since=session.started_at, names=labels | ids
    )
    # A tester or a reviewer checks a task it never claims (MS1 round 2): `task next` and
    # `task show` record it.
    tasks |= set(store.checking(session.id))
    if named is not None and named.task_id:
        tasks.add(named.task_id)
    return True, Relevance(
        task_ids=tuple(sorted(tasks)),
        names=tuple(sorted({session.role, *labels, *ids} - {""})),
        # A label that is only its role's word ("tester") is in half of what anyone writes.
        labels=tuple(
            sorted(name for name in labels if base_role(name) not in harness.ROLE_PROFILES)
        ),
        numbers=tuple(
            t.number
            for t in board
            if t.id in tasks and t.number is not None and t.status in _OPEN_TASKS
        ),
        to_all=True,
        adds_while_open=True,
    )


#: What Claude Code keeps of a hook's output, in characters; it cuts the rest (see
#: :class:`StopDecision`).
HOOK_OUTPUT_CAP = 10_000

#: The most a whole session start may be (:func:`hook_size`), preferences, board, persona and
#: requirements together. Past :data:`HOOK_OUTPUT_CAP` Claude Code shows a 2 KB preview and a
#: file's path in place of ALL of it: a manager's pack could be 20,000 characters, and 37 of 52
#: manager starts lost their open tasks, protocol and cycle that way (RM1, 2026-12-18). The
#: difference is for what joins the parts and the line ending the hook prints after them.
START_CAP: Final = 9_600


def hook_size(text: str) -> int:
    """What ``text`` costs of a hook's output, as :data:`HOOK_OUTPUT_CAP` may count it: its
    UTF-8 bytes. Claude Code does not say whether it counts characters or bytes, and bytes are
    never the fewer."""
    return len(text.encode("utf-8", "surrogatepass"))


def _lines_size(lines: Iterable[str]) -> int:
    """:func:`hook_size` of ``lines``, each with the newline that joins it to the next."""
    return sum(hook_size(line) + 1 for line in lines)


class _Cuttable(NamedTuple):
    """A list of a session start that gives way when the whole would pass :data:`START_CAP`."""

    head: str
    lines: Sequence[str]
    rest: str
    """What the last line names after ``… N more``: the command that shows the rest."""
    rank: int
    """Who takes the room first, the lowest: the order they are SHOWN in is the caller's."""
    more: int = 0
    """How many the caller left out itself."""

    def pointer(self, dropped: int) -> list[str]:
        left = self.more + dropped
        return [f"  … {left} more{self.rest}"] if left else []

    def least(self) -> int:
        return _lines_size([self.head, *self.pointer(len(self.lines))])


def _fit(lists: Sequence[_Cuttable], room: int) -> list[str]:
    """``lists`` in at most ``room``, in the order given: each line whole, and a list that does
    not fit ends by saying how many it left out and the command that shows them. Every list's
    head and that last line are set aside first, so none goes without a word."""
    spare = room - sum(one.least() for one in lists)
    shown: dict[int, list[str]] = {}
    for index, one in sorted(enumerate(lists), key=lambda item: item[1].rank):
        whole = [one.head, *one.lines, *one.pointer(0)]
        if _lines_size(whole) <= spare + one.least():
            kept = whole
        else:
            kept = [one.head]
            left = spare
            for line in one.lines:
                left -= _lines_size([line])
                if left < 0:
                    break
                kept.append(line)
            kept += one.pointer(len(one.lines) - len(kept) + 1)
        spare -= _lines_size(kept) - one.least()
        shown[index] = kept
    return [line for index in range(len(lists)) for line in shown[index]]


#: How much of a task's title, or of a session's focus, one line of a session start shows:
#: ``task show`` has the title whole. Longer than any title a person or a manager writes.
_LINE_TEXT: Final = 240


def _line_text(text: str) -> str:
    return text if len(text) <= _LINE_TEXT else text[: _LINE_TEXT - 1].rstrip() + "…"


def hook_session_start(
    session_id: str,
    cwd: Path | None,
    source: str | None,
    *,
    transcript_path: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    agent: str = "claude-code",
    native_session_id: str | None = None,
    account: str | None = None,
    reserve: int = 0,
    at_rest: bool = False,
) -> str:
    """Register this session with the orchestrator and return the board injection.

    Silent (returns ``""``) unless the orchestrator is enabled and this project has
    been activated — or the session was launched with ``AISQUARE_ROLE``,
    which activates it. With ``[projects] capture`` off, silent too in a project
    nobody added, role or not: ``launch`` adds its own (``team on``), a fleet spawn its.

    Silent in a SOLO session too (:func:`_solo`): an active project — which starting
    aisquare's MCP server makes one — with no role, no fleet row, no open task and no
    other live session has nobody to coordinate with, and the board and protocol rode
    every one of its requests. It is ON the board all the same, so the next session to
    start sees it, and is marked unbriefed (:func:`_unbriefed`): its first prompt after
    a team forms brings the board (:func:`hook_prompt_heartbeat`).
    """
    if not orchestrator.team_enabled():
        return ""
    with store_session() as store:
        project = orchestrator.team_project(cwd)
        if not project_service.tracked(store, project):
            return ""  # capture is off and nobody added it: no session row, no board (#139)
        role = orchestrator.env_role()
        if not store.team_active(project.id) and role is None:
            return ""
        known = store.get_session(session_id)
        # Read before anything is written: it decides whether there is a team at all.
        solo = _solo(store, project.id, session_id, role=role, known=known)
        # Only now, for the session row below: captured before the board was asked, every
        # session start in any directory took the store's write lock for nothing (review of
        # #259, round 18).
        project_service.capture(store, project)
        now = _now()
        asked_persona, persona_note, named = _asked_persona(store, project.id)
        # The account the session runs on: its fleet row's first (P2-W7), else the reported
        # path's, even where the transcript recorded is the original file
        # (`_transcript_to_keep`), unless the agent's own hook named it (an agent whose
        # transcript path names no account).
        account = account or session_account(transcript_path, agent, named)
        transcript_path = _transcript_to_keep(known, transcript_path)
        # Computed before upsert_session(), which overwrites transcript_path.
        collision = _shared_row_banner(known, transcript_path, now)
        # Self-reported by the payload — validated before it can reach any
        # other session's injected context.
        model = harness.clean_model_id(model)
        effort = harness.clean_effort(effort)
        adapter = recorded_adapter(agent)
        # At its prompt, and nothing fires before its first one: the row's
        # `working` was the column's default, so `fleet ls` read a fresh Claude Code
        # agent as working for as long as it sat there, `fleet tell` filed a note
        # instead of typing, and the nudge passed over a fresh manager (SMOKE2 on
        # 2.1.300). A compaction comes mid-turn as often as not, and keeps it. In
        # the statement that opens the session, which the fleet types a spawn's
        # prompt at once on: written at this hook's end, it overwrote the `working`
        # of a first prompt submitted meanwhile (review r4 of #113, finding 9). An agent whose
        # hook says that it is at rest (`AgentEvent.at_rest`) waits after it.
        at_its_prompt = at_rest or (
            source != _COMPACT_SOURCE
            and adapter is not None
            and (
                adapter.capabilities.starts_at_its_prompt
                # Kimi Code's resumed session starts at launch, at rest; its new one with
                # its first prompt, which is working.
                or (adapter.capabilities.resumes_at_its_prompt and source == _RESUME_SOURCE)
            )
        )
        session = store.upsert_session(
            TeamSession(
                id=session_id,
                agent=agent,
                native_session_id=native_session_id or session_id,
                project_id=project.id,
                role=role or (known.role if known else "unassigned"),
                started_at=now,
                last_seen_at=now,
                cursor=store.latest_seq(project.id),
                state="waiting" if at_its_prompt else "working",
                transcript_path=transcript_path,
                account=account,
                model=model,
                effort=effort,
                # Recorded as ASKED, loadable or not (§3.7): this pane's fleet row
                # persona, else the variable (§4.7, P20); asking for none keeps what
                # the session row already holds (the store's COALESCE).
                persona=asked_persona,
            )
        )
        if role is not None and known is not None and known.role != role:
            session = store.update_session(session.id, role=role)
        session = agent_sessions.adopt_local_session(store, session)
        # Which process runs this session: its own MCP server proves itself against it
        # (``mcp_host``), and writes as this row. Every start records it, a /clear's and a
        # fork's new id included, so the record follows the session the process serves now.
        mcp_host.register(store, project.id, session.id, agent=agent, transcript=transcript_path)
        # A session that just started, cleared or resumed sits at its prompt until something
        # is typed (#32, L1): an agent at its prompt (`at_its_prompt`, Claude Code's) reads
        # `waiting` from the upsert itself, the statement the fleet types a spawn's prompt on
        # at once and every other role's `fleet tell` types on (#123): written again here, it
        # overwrote the `working` of a first prompt submitted meanwhile (review r4 of #113,
        # finding 9). An agent whose start fires with its first prompt (Codex's) is working
        # then, and stays so.
        rests = adapter is not None and adapter.capabilities.starts_at_its_prompt
        if rests and _take_quiet_compaction(store, session, source):
            # The compaction the quiet compaction typed into a manager waiting at its prompt
            # ran no turn (P1 WS-4, #281): left at `working`, the manager was one no nudge
            # reached. Every other start reads as the upsert above set it. An agent whose
            # start comes with a prompt (Codex's: its `compact` start fires with the next turn,
            # which is working) is acknowledged by its transcript instead
            # (`quiet_compact.check`).
            store.touch_session(session.id, state="waiting")
            session = store.get_session(session.id) or session
        if solo:
            store.set_meta(_unbriefed(session.id), "1")
            return collision
        if known is not None:
            store.delete_meta(_unbriefed(session.id))
        if experimental.captain_role(base_role(session.role)):
            # Bound like every fleet row (rule 1 of the fleet-row section), or a
            # `/clear` left the row on the ended id and `say` waited on a session that
            # would never answer. The captain has no task, so there is nothing to brief.
            _assignment(store, session.id, project.id, named=named)
            _settle_owed_persona(store, session)  # this start briefs the persona itself
            named_as = _names_line(store, session) or ""
            reserve += _names_over(named_as)
            # The captain's own briefing (T2, 13121): it has no shell, so no `aisquare
            # task …` protocol lines, and the home board's captain_action lines are the
            # OWNER's audit, not the captain's context.
            room = START_CAP - reserve - hook_size(collision)
            briefed = _captain_briefing(project, session, persona_note, room=room)
            return collision + _with_names(store, session, named_as, briefed)
        # Before the board is read below: the assignment may move this agent's
        # claims onto its new id, and a board read first still named the old one.
        # ``source`` plays no part — see rule 1 of the fleet-row section. The row the window
        # names was read once, above, for the persona, the assignment and the cycle's project.
        assigned = _assignment(store, session.id, project.id, named=named)
        store.renew_leases(session.id, now + timedelta(minutes=orchestrator.lease_minutes()))
        if known is None:
            began = source in (None, "startup")
            session = _behind_notes_to_its_row(store, session, began=began)
        _settle_owed_persona(store, session)  # this start briefs the persona itself
        named_as = _names_line(store, session) or ""
        reserve += _names_over(named_as)
        fleet = _cycle_project(store, project, cwd, session.id, named=named)
        if session.role == BOSSMAN:
            room = START_CAP - reserve - hook_size(collision)
            pack = _bossmans_pack(
                store, project, session, persona_note=persona_note, fleet=fleet, cwd=cwd, room=room
            )
            return collision + _with_names(store, session, named_as, pack)
        if base_role(session.role) == MANAGER_ROLE:
            # Every source: a compaction, a restart and a resume all start from this, not
            # from the board a new manager then re-read in full (P1 WS-4, #281).
            pack = _start_pack(
                store,
                project,
                session,
                assigned=assigned,
                persona_note=persona_note,
                fleet=fleet,
                cwd=cwd,
                room=START_CAP - reserve - hook_size(collision),
                named=named,
            )
            return collision + _with_names(store, session, named_as, pack)
        # Presence is board state, not feed traffic: /clear cycles, resumes and
        # ephemeral `claude -p` children would otherwise spam join/left pairs.
        sessions, tasks = _own_board(store, project.id, session, named)
        events = _briefing_events(store, project.id, session)
        authors = _authors_of(store, project.id, events, sessions)
        links = _link_marks(project.id, store)
        standing = standing_by(store, sessions)

        def rendered_within(room: int) -> str:
            return collision + _render_board(
                project,
                sessions,
                tasks,
                events,
                me=session,
                assigned=assigned,
                briefing=True,
                persona_note=persona_note,
                cwd=cwd,
                labels=lambda: slot_labels_via(store),
                fleet=fleet,
                links=links,
                authors=authors,
                standing=standing,
                room=room,
            )

        # ``reserve`` is what the caller puts before the board. The requirements of the task
        # it holds come before the board's lists, which give way to them (:func:`_fit`), and
        # take no more than what the board must say leaves: given a fixed share, they took a
        # busy board's session start past the cap (review of #341).
        room = START_CAP - reserve - hook_size(collision)
        shown = rendered_within(room)
        linked = _requirements_block(store, session, assigned, room)
        if not linked:
            return _with_names(store, session, named_as, shown)
        if hook_size(shown) + hook_size(linked) > room + hook_size(collision):
            shown = rendered_within(room - hook_size(linked))
            left = room + hook_size(collision) - hook_size(shown)
            if hook_size(linked) > left:
                linked = _requirements_block(store, session, assigned, left)
        return _with_names(store, session, named_as, shown) + linked


# --- what the person calls their agents (NT1) ---------------------------------------------
#
# Dressing, never behaviour: ONE line, the same start around it whatever the names are, and
# nothing in the default ones. The words are ``core.role_names.agent_line``'s.

_NAMES_ROOM: Final = 360
"""What the line may take past :data:`START_CAP`, of the room :data:`HOOK_OUTPUT_CAP` leaves
over it, so that it takes none from the rest of a start: every theme's is shorter. A longer one,
of long names a person typed in a script of several bytes a letter, takes the excess from the
lists."""


def _names_told(session_id: str) -> str:
    """The ``team_meta`` key of the line ``session_id`` was last told: a digest of it, so that no
    name a person picked is in the store."""
    return f"names_told:{session_id}"


def _names_digest(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()[:16]


def _names_line(store: ContextStore, session: TeamSession) -> str | None:
    """What ``session`` is told of the names its person picked, ``""`` in the plain ones, and
    ``None`` where the settings could not be read. With the label of the row it is recorded on,
    which its person reads the name of (*Kid 1*): asked after :func:`_assignment`, which moves the
    row onto this session. And beside every live agent's label, as the app's rows are, so that
    both say the same name. NEVER raises: it is part of every start."""
    try:
        picked = load_config().called
        if not picked.names:
            return ""
        label = board_name(session, fleet_labels(store, [session]))
        picked = picked.among(agent.label for agent in store.live_fleet_agents())
        return role_names.agent_line(base_role(session.role), picked, label)
    except Exception:
        _log.debug("could not read what session %s is called", session.id, exc_info=True)
        return None


def _names_over(line: str) -> int:
    """What ``line`` takes from the room of the start it is in."""
    return max(0, _lines_size([line]) - _NAMES_ROOM) if line else 0


def _with_names(store: ContextStore, session: TeamSession, line: str, start: str) -> str:
    """``start``, a session's first injection, with ``line`` under the one saying who it is, and
    every other line as it was. In the plain names it is ``start``: a session resumed after it
    was told other ones hears of that with its next message (:func:`_owed_names`)."""
    if not line:
        return start
    before, tag, block = start.partition("<aisquare-team>\n")
    who, newline, rest = block.partition("\n")
    if not newline:
        return start
    try:
        store.set_meta(_names_told(session.id), _names_digest(line))
    except Exception:  # told again with its next message, which is no harm
        _log.debug("could not record what session %s is called", session.id, exc_info=True)
    return f"{before}{tag}{who}\n{line}\n{rest}"


def _owed_names(store: ContextStore, session: TeamSession) -> str:
    """The line for a session told another one, or none, since its person changed the names: once,
    with the message that prompted this, so a change wakes nobody. Back in the plain names it is
    told so. Only after the write that settles it held, as a persona owed is
    (:func:`_owed_persona_briefing`), and NEVER raises."""
    line = _names_line(store, session)
    if line is None:
        return ""
    try:
        key = _names_told(session.id)
        told, now = store.get_meta(key) or "", _names_digest(line) if line else ""
        if told == now:
            return ""
        if line:
            store.set_meta(key, now)
        else:
            store.delete_meta(key)
        return f"rlx: {line or role_names.BACK_TO_PLAIN}\n"
    except Exception:
        _log.debug("could not tell session %s what it is called", session.id, exc_info=True)
        return ""


def _own_board(
    store: ContextStore, board_id: str, me: TeamSession, named: FleetAgent | None
) -> tuple[list[TeamSession], list[TeamTask]]:
    """The sessions and tasks ``me`` is briefed with: the board's; for an agent of one of
    several managers, those of that manager's own agents, the managers', and the tasks on its
    board and the project's (MM1). ``named``: the row its window names, where it is known."""
    sessions = store.team_sessions(board_id)
    tasks = store.team_tasks(board_id)
    seat = managers_service.seat_of(store, me.id, row=named)
    if seat is None or not seat.others:
        return sessions, tasks
    theirs = {
        row.session_id
        for row in store.live_fleet_agents()
        if row.session_id and not row.is_manager and not seat.sees(row.manager)
    }
    return (
        [session for session in sessions if session.id == me.id or session.id not in theirs],
        [task for task in tasks if seat.sees(task.manager)],
    )


def _requirements_block(
    store: ContextStore, session: TeamSession, assigned: Assignment | None, room: int
) -> str:
    """The requirements linked to this session's task, for its session start
    (``briefs.session_requirements``), in at most ``room`` (:func:`hook_size`). Fails open on its
    own, as :func:`_assignment` does: an unreadable brief costs this block, never the
    board above it."""
    try:
        from aisquare.services import briefs as briefs_service  # lazy: it imports this

        budget = min(briefs_service.REQUIREMENTS_BUDGET, room)
        if budget <= 0:
            return ""
        block = briefs_service.session_requirements(
            store, session, assigned.task if assigned is not None else None, budget=budget
        )
        if hook_size(block) > room:  # ``budget`` is characters, the cap perhaps bytes
            budget = budget * room // hook_size(block)
            block = briefs_service.session_requirements(
                store, session, assigned.task if assigned is not None else None, budget=budget
            )
        return block if hook_size(block) <= room else ""
    except Exception:
        return ""


#: The task states that are work someone may pick up or is doing: a board holding one is
#: a team to coordinate with, whoever else is on it.
_OPEN_TASKS: frozenset[TaskStatus] = frozenset({"todo", "doing", "review", "blocked"})


def _unbriefed(session_id: str) -> str:
    """The ``team_meta`` key that marks a session on the board that has not been shown the
    board and protocol: it was solo when it came (:func:`_solo`). Removed when the board
    is rendered for it, and when it ends."""
    return f"unbriefed:{session_id}"


#: The roles that make no session a member by themselves: none chosen, and #303's plain
#: ``agent`` run by hand (``aisquare launch agent``), which the owner decided is solo
#: when it is alone on the board (2026-10-24). A fleet-spawned one is a member by its
#: fleet row, and one launched with a persona by its persona.
_NO_ROLE = frozenset({"unassigned", harness.PLAIN_ROLE})


def member_by_env(role: str | None) -> bool:
    """Whether a session is a team member by how it was started, before any board is
    read: a role that is a role (not :data:`_NO_ROLE`), a fleet row, or a persona. The one
    rule for the hooks (:func:`_solo`) and the MCP server's instructions
    (``mcp_server._serves_a_team``), which told a persona-only session apart (#45, n1)."""
    if role is not None and base_role(role) not in _NO_ROLE:
        return True
    return orchestrator.env_fleet_agent() is not None or orchestrator.env_persona() is not None


def _solo(
    store: ContextStore,
    project_id: str,
    session_id: str,
    *,
    role: str | None,
    known: TeamSession | None,
) -> bool:
    """Whether a session starting on this board has nobody to coordinate with: no role
    (in its environment or on its row), no fleet row, no persona asked, and no team
    on the board (:func:`_has_team`; decision seq 435 of #4).

    A role (a manager, a ``launch``-ed coder) or a fleet row is a team member by being
    one, and is briefed as it always was (:func:`member_by_env`). A hand-run plain
    ``agent`` is not, by itself (:data:`_NO_ROLE`). Fail-open: a read that fails is a
    team, so the session gets today's board.
    """
    if member_by_env(role):
        return False
    if known is not None and base_role(known.role) not in _NO_ROLE:
        return False
    try:
        return not _has_team(store, project_id, session_id)
    except Exception:
        _log.debug("could not tell whether session %s has a team", session_id, exc_info=True)
        return False


def _has_team(store: ContextStore, project_id: str, session_id: str | None) -> bool:
    """Whether a session with no role and no fleet row has a team on this board: an open
    task, a live fleet agent, or a live session (seen within :data:`_STALE_AFTER`, not
    ended) other than the caller's own row. Three reads on indexed columns.

    ``session_id`` is the caller's row where it is known: the hooks, and an MCP server that
    has proved which session it is the own server of (``mcp_host``, option B of
    docs/plans/mcp-own-row.md). Where it is not, ANY live session is a team: the MCP server
    starts alongside SessionStart and may do so before that hook writes the row, or may be
    a remote teammate's, and the board is the fail-safe answer. A session restarting beside
    its own not-yet-ended previous row reads as a team for that reason.

    Every live ``mcp:`` row counts, which is why a session's own server must not write one:
    a remote teammate over ``aisquare serve`` writes one, and no row tells the two apart.
    A server that proves it is a session's own writes as that session instead, and the
    row it would have written never exists. One that cannot prove it (an older server, a
    session whose hooks never ran on this board, a named client, a ``serve`` started from a
    shell) writes the ``mcp:`` row, and the board counts it until it goes stale (owner
    decision of 2026-10-24: the hard rule comes before the trim).
    """
    if store.has_team_task_in(project_id, _OPEN_TASKS):
        return True
    if store.fleet_agents(project_id, live_only=True):
        return True
    seen = store.team_sessions_seen_since(project_id, _now() - _STALE_AFTER)
    return any(other.id != session_id and other.ended_at is None for other in seen)


def board_has_team(store: ContextStore, project_id: str, *, host: str | None = None) -> bool:
    """:func:`_has_team` for a caller that is not a session yet (the MCP server, started by
    its client): its own row is not known, so any live session counts, unless the server
    has proved which session it is the own server of (``host``, its id)."""
    return _has_team(store, project_id, host)


def hook_prompt_heartbeat(
    session_id: str,
    cwd: Path | None,
    *,
    transcript_path: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    agent: str = "claude-code",
    native_session_id: str | None = None,
    account: str | None = None,
) -> str:
    """Heartbeat on prompt submit; returns the teammate delta to inject (or '').

    A session unknown to the orchestrator but prompting inside an *active* project
    joins right here (the orchestrator may have been activated after it started) and
    receives the full board + protocol instead of a delta — unless it is solo
    (:func:`_solo`): then it joins unbriefed and silent, as at session start. An
    unbriefed session gets nothing until a team forms around it, and then the full
    board, once.

    Every prompt stamps the session's ``prompted_at`` and takes its fleet row's first
    message (``store.mark_prompted``, P0-W1a): the acknowledgement ``fleet spawn``,
    ``restart`` and ``switch`` wait for, and a typed delivery asks before it presses Enter
    again. The row is the window's own (``AISQUARE_FLEET_AGENT``), else the one bound to the
    session. One indexed update, no tmux call. Not for a solo (unbriefed) session's prompt:
    no fleet row is ever solo (:func:`member_by_env`), and only a fleet row's or a manager's
    ``prompted_at`` is ever read (a tell's and a nudge's acknowledgement, the listing's
    take), so the stamp there was a write no reader could reach (review of #404).
    """
    if not orchestrator.team_enabled():
        return ""
    with store_session() as store:
        session = store.get_session(session_id)
        if session is None:
            project = orchestrator.team_project(cwd)
            if not project_service.tracked(store, project):
                return ""  # as at session start: nothing on a board nobody added
            role = orchestrator.env_role()
            if not store.team_active(project.id) and role is None:
                return ""
            solo = _solo(store, project.id, session_id, role=role, known=None)
            # Only now, as at session start: before the board was asked, every prompt of a
            # session on no board took the store's write lock again, for a directory
            # `capture_prompt` had captured already (review of #259, round 19).
            project_service.capture(store, project)
            now = _now()
            # The persona as a session start asks it, and briefed below as there: this is
            # the session's first injection. Without it, an agent launched with --persona
            # before its project was tracked or the team was on ran without its persona
            # block until a /clear (review of #201, R1-F3). Read before the row is written,
            # for its account (P2-W7) as for the binding.
            asked_persona, persona_note, named = _asked_persona(store, project.id)
            session = store.upsert_session(
                TeamSession(
                    id=session_id,
                    agent=agent,
                    native_session_id=native_session_id or session_id,
                    project_id=project.id,
                    role=role or "unassigned",
                    started_at=now,
                    last_seen_at=now,
                    cursor=store.latest_seq(project.id),
                    transcript_path=transcript_path,
                    account=account or session_account(transcript_path, agent, named),
                    model=harness.clean_model_id(model),
                    effort=harness.clean_effort(effort),
                    persona=asked_persona,
                    prompted_at=now,
                )
            )
            session = agent_sessions.adopt_local_session(store, session)
            mcp_host.register(  # as at session start
                store, project.id, session.id, agent=agent, transcript=transcript_path
            )
            if solo:
                store.set_meta(_unbriefed(session.id), "1")
                return ""
            store.mark_prompted(session.id, now, agent_id=orchestrator.env_fleet_agent())
            # This door binds a fleet row too (an agent that started before the
            # orchestrator was switched on) — and does so BEFORE the tasks are
            # read: computed as an argument, the claim it moved was rendered
            # under its old holder on this very board (review of #135). Read above.
            assigned = _assignment(store, session.id, project.id, named=named)
            store.renew_leases(session.id, now + timedelta(minutes=orchestrator.lease_minutes()))
            _settle_owed_persona(store, session)  # this injection briefs the persona itself
            sessions, tasks = _own_board(store, project.id, session, named)
            events = _briefing_events(store, project.id, session)
            named_as = _names_line(store, session) or ""
            board = _render_board(
                project,
                sessions,
                tasks,
                events,
                me=session,
                assigned=assigned,
                briefing=True,
                persona_note=persona_note,
                authors=_authors_of(store, project.id, events, sessions),
                labels=lambda: slot_labels_via(store),
                fleet=_cycle_project(store, project, cwd, session.id, named=named),
                cwd=cwd,
                standing=standing_by(store, sessions),
                manager=managers_service.name_of(
                    named or store.fleet_agent_for_session(session.id)
                ),
                room=START_CAP - _names_over(named_as),
            )
            return _with_names(store, session, named_as, board)
        session = agent_sessions.adopt_local_session(store, session)
        # What this turn runs with, where the start said nothing of it (Codex's effort).
        store.set_session_model(
            session.id, harness.clean_model_id(model), harness.clean_effort(effort)
        )
        # Same check as session_start, on the path that actually runs every turn.
        # It must survive the empty-delta early return below: a collision warning
        # that only rides along with unrelated teammate traffic would go unseen for
        # exactly as long as the two agents were quiet, which is when the
        # interleaved claims do their damage.
        if _heals(session, transcript_path):
            # A row that recorded a transcript which never appeared, this prompt's being
            # the one on disk (P0-W3b, a row written before `_transcript_to_keep`): pointed
            # at it, so the next restart resumes it and no banner reads it as a second agent.
            assert transcript_path is not None  # `_heals` says so
            store.set_transcript_path(session.id, transcript_path)
            session = session.model_copy(update={"transcript_path": transcript_path})
        collision = _shared_row_banner(session, transcript_path, _now())
        if store.get_meta(_unbriefed(session.id)) is not None:
            return collision + _brief_when_a_team_forms(store, session, cwd)
        # The fleet-row bind the start hook could not make is tried again here,
        # and the briefing it was owed comes with it (rule 2, second half).
        late = _late_assignment(store, session)
        briefing = "\n".join(_assignment_lines(late, session)) + "\n" if late is not None else ""
        # What `persona attach` owed an agent that was busy is handed over here, to it alone.
        briefing += _owed_persona_briefing(store, session)
        # And what its person calls it, once after each change of theirs (NT1).
        briefing += _owed_names(store, session)
        lease = _now() + timedelta(minutes=orchestrator.lease_minutes())
        store.renew_leases(session.id, lease)
        store.mark_prompted(session.id, _now(), agent_id=orchestrator.env_fleet_agent())
        # The board's newest seq, read BEFORE the delta: with nothing to deliver the
        # cursor moves there, past the rows the query left out. Read first, it cannot
        # pass an event the delta did not see — whatever is written after has a later seq.
        newest = store.latest_seq(session.project_id)
        # Bells, notification lines and the captain's audit are for the human, not
        # teammate context — left out IN the query, so the limit counts what is
        # delivered: dropped after it, a run of audit lines was the whole page, prompt
        # after prompt, with a coder's result behind it (review of #240, finding 11).
        reads, relevant = _board_reading(store, session)
        page = _delta_page(store, session)
        you, names = _known_as(store, session)
        if not reads:
            # A note addressed to it is no board update: it is handed that and nothing else, as
            # at its turn's end. Left out, the note was behind the cursor and never read (NW1).
            relevant = Relevance(names=tuple(sorted(names)), decisions=False)
        events = store.events_since(
            session.project_id,
            session.cursor,
            exclude_session=session.id,
            exclude_kinds=HUMAN_BOARD_KINDS,
            include_kinds=() if reads else NOTE_KINDS,
            exclude_actor=session.id,
            relevant=relevant,
            managers=managers_service.reads(store, session.id),
            closed_boards=False,
            limit=page * 3 + 1,
        )
        if not events or not orchestrator.delta_enabled():
            # Nothing delivered is still something read: the cursor moves past it, the
            # left-out rows included, rather than stay in front of them for every later
            # prompt to scan again.
            read_to = events[-1].seq if events else newest
            cursor = read_to if read_to > session.cursor else None
            store.touch_session(session.id, cursor=cursor, state="working")
            return collision + briefing
        truncated = len(events) > page
        shown = events[:page]
        authors = _authors_of(store, session.project_id, shown)
        board = _board_of(store, session.project_id).name
        # One read, and only when a line names a task: this runs on every prompt.
        numbers = store.task_numbers(session.project_id) if any(e.task_id for e in shown) else {}
        if page != _DELTA_LIMIT:
            shown, truncated = _within_budget(shown, truncated, authors, board, numbers)
        store.touch_session(session.id, cursor=shown[-1].seq, state="working")
        delta = _render_delta(shown, authors, truncated=truncated, board=board, numbers=numbers)
        if session.role != MANAGER_ROLE and any(_is_note_to(event, names) for event in shown):
            delta += "\n" + _who_it_is(session, you)
        return collision + briefing + delta


def _delta_page(store: ContextStore, session: TeamSession) -> int:
    """How many lines ``session``'s delta shows: :data:`SCHEDULED_DELTA_LIMIT` for a scheduled
    manager (:func:`schedule_of`), :data:`_DELTA_LIMIT` for everyone else, as always."""
    if session.role == MANAGER_ROLE and schedule_of(store, session) is not None:
        return SCHEDULED_DELTA_LIMIT
    return _DELTA_LIMIT


def _within_budget(
    shown: list[TeamEvent],
    truncated: bool,
    authors: Mapping[str, str],
    board: str,
    numbers: Mapping[str, int],
) -> tuple[list[TeamEvent], bool]:
    """``shown`` less the lines past :data:`_SCHEDULED_DELTA_BUDGET`, and whether any wait: they
    stay past the cursor, for the next page."""
    while len(shown) > 1:
        delta = _render_delta(shown, authors, truncated=truncated, board=board, numbers=numbers)
        if len(delta) <= _SCHEDULED_DELTA_BUDGET:
            break
        shown, truncated = shown[:-1], True
    return shown, truncated


def _brief_when_a_team_forms(store: ContextStore, session: TeamSession, cwd: Path | None) -> str:
    """An unbriefed session's prompt: nothing while it is still solo, the full board and
    protocol, once, when a team has formed around it. Its cursor moves to the head of
    the pipe either way, so what happened while it was alone is not replayed as a delta.
    Fail-open: a read that fails is a team, so the board comes."""
    lease = _now() + timedelta(minutes=orchestrator.lease_minutes())
    store.renew_leases(session.id, lease)
    head = store.latest_seq(session.project_id)
    try:
        alone = not _has_team(store, session.project_id, session.id)
    except Exception:
        _log.debug("could not tell whether session %s has a team", session.id, exc_info=True)
        alone = False
    store.touch_session(session.id, cursor=head, state="working")
    if alone:
        return ""
    store.delete_meta(_unbriefed(session.id))
    project = store.get_project(session.project_id) or orchestrator.team_project(cwd)
    named = _hook_named_row(store)
    assigned = _assignment(store, session.id, session.project_id, named=named)
    sessions = store.team_sessions(session.project_id)
    events = _briefing_events(store, session.project_id)
    named_as = _names_line(store, session) or ""
    board = _render_board(
        project,
        sessions,
        store.team_tasks(session.project_id),
        events,
        me=session,
        assigned=assigned,
        authors=_authors_of(store, session.project_id, events, sessions),
        labels=lambda: slot_labels_via(store),
        fleet=_cycle_project(store, project, cwd, session.id, named=named),
        standing=standing_by(store, sessions),
        room=START_CAP - _names_over(named_as),
    )
    return _with_names(store, session, named_as, board)


def hook_stop(
    session_id: str,
    cwd: Path | None,
    *,
    stop_hook_active: bool = False,
    model: str | None = None,
    effort: str | None = None,
) -> StopDecision | None:
    """The session finished its turn: it is now waiting for input.

    Also renews claim leases — the end of a long agentic turn is exactly when
    a lease is at its oldest.

    A MANAGER may not get to wait (docs/plans/fleet-tui.md §7.3). When teammates
    put decisions on the board since its cursor — see :data:`MANAGER_WAKE_KINDS`
    — the returned :class:`StopDecision` keeps it going with the delta as the
    reason, its cursor advances past what it was shown, and the row says
    ``working``. Three guards keep that from becoming a loop: ``stop_hook_active``
    (Claude Code is already continuing on a stop hook, so this turn's news waits
    for the next prompt's delta or a nudge — nothing is lost, only deferred), the
    hourly cap in ``[fleet] max_continuations_per_hour``, and the cursor itself,
    which is why the same events can never wake it twice.

    Every other role is handed the NOTES ADDRESSED TO IT at the end of its turn (P0-W2,
    #276; ``[fleet] deliver_notes_at_turn_end``, on by default): a note to its label or
    its role (``note --to``, ``fleet tell`` to a busy agent) past its cursor keeps it going
    with the same delta its next prompt would carry, under the same three guards. A note
    sent while it worked used to wait for a prompt that might never come. Nothing else
    keeps it going: the rest of the board rides along with an addressed note, and waits
    for the next prompt otherwise. One that ``stop_hook_active`` held back wakes it, where the
    note is to it alone (:func:`wake_for_notes`).

    The wake-up is an extra on top of the contract, so it fails open on its own:
    the row is marked waiting first, then :class:`ManagerWakeupError` carries the
    cause to the CLI's cost line.

    A session a hand-over has marked (:data:`HANDOVER_STATE`) keeps the mark and
    is not kept going: ``/exit`` has been typed into it, and the turn ending is
    only what that ``/exit`` waits behind.
    """
    if not orchestrator.team_enabled():
        return None
    with store_session() as store:
        session = store.get_session(session_id)
        if session is None:
            return None
        store.renew_leases(session.id, _now() + timedelta(minutes=orchestrator.lease_minutes()))
        # The model and effort the turn ran with, as its stop reports them (Codex's rollout).
        store.set_session_model(
            session.id, harness.clean_model_id(model), harness.clean_effort(effort)
        )
        _forget_network_failure(store, session.id)  # a turn ended well (NR1)
        _found_by_a_turn(store, session.id)
        if session.state == HANDOVER_STATE:
            # `fleet switch`, or `fleet restart` of a running agent, marked it and typed
            # `/exit`, which an agent mid-turn runs once the turn is over. `waiting`
            # written here (or a manager's wake-up writing `working`) replaced the mark,
            # so the `SessionEnd` that followed released the claims the replacement was
            # to inherit, and a listing ended the row under the hand-over (review of
            # #163, round 2). A manager woken here would take its news down with it:
            # the events stay past its cursor, for whatever comes back.
            return None
        failure: Exception | None = None
        deferred: str | None = None
        manager: str | None = None
        held: FleetAgent | None = None
        if session.role == MANAGER_ROLE:
            try:
                decision = _manager_wakeup(store, session, stop_hook_active=stop_hook_active)
                if decision is None and (
                    stop_hook_active
                    or schedule_of(store, session) is not None
                    or wakes_used_up(store, session.id, _now())
                ):
                    # A scheduled manager's turn ends with routine news held, too: the nudge
                    # records it for the tickers, after the prompt that began the turn. And one
                    # whose hour has no more turns to keep going on is woken as one at rest is.
                    deferred = _deferred_wake_reason(store, session)
                    if deferred is not None:
                        manager = _own_manager_row(store, session)
            except Exception as exc:  # waiting is the contract; the wake-up is the extra
                failure = exc
            else:
                if decision is not None:
                    return decision
        else:
            try:
                handed = _turn_end_delivery(store, session, stop_hook_active=stop_hook_active)
            except Exception as exc:  # waiting is the contract; the delivery is the extra
                failure = TurnEndDeliveryError(exc)
            else:
                if handed is not None:
                    return handed
        # Over a hand-over's mark the store keeps the mark: this can be the turn
        # of an agent `fleet switch` is exiting, whose SessionEnd must still park
        # the claims (review of the #205 fold, round 1).
        store.touch_session(session.id, state="waiting")
        # A turn ended, and only a prompt starts one: the first message was taken even if its
        # UserPromptSubmit could not record it (P0-W1a; review of #330, round 1).
        store.take_first_prompt(
            _now(), session_id=session.id, agent_id=orchestrator.env_fleet_agent()
        )
        if session.role != MANAGER_ROLE and failure is None:
            with suppress(Exception):
                row = store.fleet_agent_for_session(session.id)
                held = row if row is not None and _note_waiting(store, row) else None
    if held is not None:
        # A note that came during a turn this hook itself began (`stop_hook_active`): nothing
        # else will read it, as this agent now waits. After the row says so, as for a manager.
        wake_for_notes(held)
    if deferred is not None and manager is not None:
        # After the row says waiting, never before: nudge_manager refuses every
        # other state. Outside the `with` too — it opens its own connection.
        _nudge_manager(manager, reason=deferred, board=session.project_id)
    if isinstance(failure, TurnEndDeliveryError):
        raise failure
    if failure is not None:
        raise ManagerWakeupError(failure)
    return None


def _turn_end_delivery(
    store: ContextStore, me: TeamSession, *, stop_hook_active: bool
) -> StopDecision | None:
    """Keep a non-manager going on the notes addressed to it, or ``None`` to let it wait.

    Addressed means the note's ``--to`` names the session's role (or the role its seat is
    numbered from: ``coder2`` is a ``coder``), or the label of the fleet row the session runs
    in, which is what ``fleet tell`` files a note to. The decision is the manager's
    (:func:`_wakeup`): the delta its next prompt would carry, its cursor moved past it,
    ``stop_hook_active`` and ``[fleet] max_continuations_per_hour`` holding it to one turn and
    a cap. ``[fleet] deliver_notes_at_turn_end = false`` turns it off."""
    if not deliver_notes_at_turn_end():
        return None
    you, to = _known_as(store, me)

    def addressed(event: TeamEvent) -> bool:
        return _is_note_to(event, to)

    # Its board context, as its prompt's delta reads the board (P1 WS-2): `relevant` keeps
    # its tasks, what is addressed to it and decisions. `none` reads no board at all, but a
    # note addressed to it is no board update: it is handed that and nothing else, or a
    # `fleet tell` to a busy cold reviewer never reached it (sync #365, W2's check).
    reads, relevant = _board_reading(store, me)
    if not reads:
        # Asked IN the query, before its LIMIT: kept after it, a note behind a page of
        # others never reached a cold reviewer, whose prompts read no board at all (review
        # of #365, round 2).
        relevant = Relevance(names=tuple(sorted(to)), decisions=False)
    return _wakeup(
        store,
        me,
        stop_hook_active=stop_hook_active,
        wakes=addressed,
        relevant=relevant,
        keep=None if reads else addressed,
        act=f"{_who_it_is(me, you)} Act on it, then carry on with your cycle.",
    )


def _known_as(store: ContextStore, me: TeamSession) -> tuple[str, frozenset[str]]:
    """What ``me`` is called, and every name a note's ``--to`` may address it by: its role, the
    role its seat is numbered from, its labels, and its session's id."""
    row = store.fleet_agent_for_session(me.id)
    label = row.label if row is not None else ""
    names = {me.role, base_role(me.role), me.label or "", label} | session_ids(me.id)
    to = frozenset(name.strip().lower() for name in names if name.strip())
    return label or me.role, to


def _is_note_to(event: TeamEvent, names: Collection[str]) -> bool:
    return event.kind in NOTE_KINDS and (event.to_role or "").strip().lower() in names


def _who_it_is(me: TeamSession, you: str) -> str:
    """Tells ``me`` who it is: its briefing names its session and its role, not the label a
    ``fleet tell`` addresses, and live (P0-W2) a coder read "→ busy-head" as someone else's note
    and left it."""
    both = you if me.role == BOSSMAN else f"{you} or to {base_role(me.role)}"
    return f"You are {you}: what is addressed to {both} is addressed to you."


def deliver_notes_at_turn_end() -> bool:
    """``[fleet] deliver_notes_at_turn_end``; a config that will not load keeps the default."""
    try:
        return load_config().fleet.deliver_notes_at_turn_end
    except Exception:
        return FleetSettings().deliver_notes_at_turn_end


def _own_manager_row(store: ContextStore, session: TeamSession) -> str | None:
    """The project of the live ``manager`` row of ``session`` itself, the one its deferred wake
    types into (``fleet.nudge_manager``), in whichever project it is: under a hub, not the
    board's. ``None`` for a manager no row holds, launched by hand, or a numbered seat: its
    deferred news waits for its next prompt. Asked as any writer is (:func:`_nudge_target`),
    a manager with no row woke the one manager that reads the board, another project's, and
    typed its wake into that pane (review of #259, round 26, 7/11).
    """
    row = store.fleet_agent_for_session(session.id)
    return row.project_id if row is not None and row.is_manager else None


def continuation_key(session_id: str, when: datetime) -> str:
    """The ``team_meta`` key counting a manager's continuations in the UTC hour of ``when``."""
    return f"continuations:{session_id}:{when.astimezone(UTC).strftime('%Y-%m-%dT%H')}"


def continuation_cap() -> int:
    """``[fleet] max_continuations_per_hour`` — a default like every other one (§3.10).

    A config that will not load costs the customisation, never the wake-up:
    the same fail-open shape as ``services.fleet.settings``.
    """
    try:
        return load_config().fleet.max_continuations_per_hour
    except Exception:
        return FleetSettings().max_continuations_per_hour


def _count(raw: str | None) -> int:
    try:
        return int(raw or 0)
    except ValueError:
        return 0


def _wake_candidates(
    store: ContextStore,
    me: TeamSession,
    relevant: Relevance | None = None,
    *,
    limit: int = _DELTA_LIMIT * 3 + 1,
    seat: managers_service.Seat | EllipsisType | None = ...,
) -> list[TeamEvent]:
    """The board since a manager's cursor, exactly as its next prompt would read it.

    One function so the wake-up and the deferral below can never disagree about
    the window they are judging — same source, same exclusions, same limit as
    :func:`hook_prompt_heartbeat`. Bells, notification lines and the captain's audit
    (:data:`HUMAN_BOARD_KINDS`) are for the human, not teammate context, and are left
    out IN the query: a Stop that wakes nobody moves no cursor, so dropped after the
    LIMIT, a run of audit lines was the whole page at every Stop, and the result behind
    it woke nobody until something else was written (review of #240, finding 11).
    ``relevant`` is ``me``'s board context (:func:`_board_reading`), applied in the query
    as the prompt's delta applies it: a manager reads everything. ``limit``: a scheduled
    manager's delta reads a longer page (:data:`SCHEDULED_DELTA_LIMIT`). In a project with
    several managers, the boards ``me`` reads alone (``seat``, asked for when left out).
    """
    if isinstance(seat, EllipsisType):
        seat = managers_service.seat_of(store, me.id)
    return store.events_since(
        me.project_id,
        me.cursor,
        exclude_session=me.id,
        exclude_kinds=HUMAN_BOARD_KINDS,
        exclude_actor=me.id,
        relevant=relevant,
        managers=seat.reads if seat is not None else None,
        closed_boards=False,
        limit=limit,
    )


def wake_pending(store: ContextStore, me: TeamSession) -> bool:
    """Whether news a manager wakes for now is past its cursor, unread (:func:`pending_wake`):
    what every nudge is due for, a write's own and one owed since a write tmux refused
    (``services.fleet.deliver_owed_nudge``). Every write that nudges is one of these events,
    so a write that is not (its own result, an echo, a line standby holds) wakes nobody."""
    return pending_wake(store, me).now is not None


def _deferred_wake_reason(store: ContextStore, me: TeamSession) -> str | None:
    """The kind of the first wake event a ``stop_hook_active`` Stop left undelivered.

    ``None`` when nothing wake-worthy is pending, or when deltas are muted (the
    nudge's whole payload is the delta the next prompt injects, so a nudge with
    that door shut is noise).

    Why this exists: ``stop_hook_active`` defers this turn's news to "the next
    prompt's delta or a nudge", and neither was scheduled. The Stop that ends a
    stop-hook continuation is *precisely* the Stop Claude Code marks
    ``stop_hook_active``, so "the next Stop will deliver it" is not true of the
    next Stop; and the write-time nudges of those events were already refused
    while the manager was working. At the end of a burst — every coder finished
    — no further board write is coming to nudge it, and the manager parks as
    waiting with unseen ``question``/``task_done`` events past its cursor. That
    is a stalled fleet, not a deferral, so the deferral schedules its own
    delivery: path 2's nudge, from the manager's own process, which produces the
    ``UserPromptSubmit`` the delta rides on. Bounded by construction — the
    prompt's delta advances the cursor, and the nudge is debounced and refused
    for any state but ``waiting``.
    """
    if not orchestrator.delta_enabled():
        return None
    pending = pending_wake(store, me)
    if pending.now is not None:
        return f"deferred:{pending.now.kind}"
    # A scheduled manager's routine news, not due yet: the nudge records it for the tickers
    # to send once it is (`services.fleet._nudge`), the news it woke for read or not.
    return "held: routine news" if pending.held else None


def _manager_wakeup(
    store: ContextStore, me: TeamSession, *, stop_hook_active: bool
) -> StopDecision | None:
    """Keep a manager going on fresh board decisions (:func:`manager_wakes`), or ``None``.
    A scheduled one (:func:`schedule_of`) only on what wakes it now (:func:`pending_wake`),
    shown with its delta's page (:data:`SCHEDULED_DELTA_LIMIT`)."""
    if schedule_of(store, me) is not None:
        if pending_wake(store, me).now is None:
            return None
        return _wakeup(
            store,
            me,
            stop_hook_active=stop_hook_active,
            wakes=lambda _event: True,
            page=SCHEDULED_DELTA_LIMIT,
        )
    standby = standby_of(store, me)
    seat = managers_service.seat_of(store, me.id)
    return _wakeup(
        store,
        me,
        stop_hook_active=stop_hook_active,
        wakes=lambda e: manager_wakes(store, e, me, standby, seat),
    )


def _wakeup(
    store: ContextStore,
    me: TeamSession,
    *,
    stop_hook_active: bool,
    wakes: Callable[[TeamEvent], bool],
    act: str | None = None,
    relevant: Relevance | None = None,
    keep: Callable[[TeamEvent], bool] | None = None,
    page: int = _DELTA_LIMIT,
) -> StopDecision | None:
    """Keep ``me`` going on the board since its cursor when an event there ``wakes`` it, or
    ``None`` to let it wait: the manager's wake-up (§7.3) and every other role's turn-end
    delivery (P0-W2) alike. ``act`` is the reason's last instruction (the manager's, by
    default). ``relevant`` and ``keep`` are ``me``'s board context, as its prompt's delta
    reads it (P1 WS-2): ``relevant`` in the query, ``keep`` on what it returned.

    Reads the delta as :func:`hook_prompt_heartbeat` does — same source, same
    exclusions, same limit, the same board context (``relevant``) — because the reason IS
    that delta, delivered a turn early. One exception, ``keep``: an agent whose board
    context is ``none`` reads no delta at all, and its turn end hands it only the notes
    addressed to it (sync #365). Muted deltas (``AISQUARE_TEAM_DELTA=0``) mute this too:
    it is the same injection through a different door.

    Order of the writes matters. The hourly counter is bumped BEFORE the cursor
    moves and the row flips to ``working``: a lost increment costs one of thirty
    continuations, while a moved cursor with no continuation printed would cost
    the events themselves.
    """
    if stop_hook_active or not orchestrator.delta_enabled():
        return None
    events = _wake_candidates(store, me, relevant, limit=page * 3 + 1)
    if keep is not None:
        events = [event for event in events if keep(event)]
    if not any(wakes(event) for event in events):
        return None
    key = continuation_key(me.id, _now())
    used = _count(store.get_meta(key))
    if used >= continuation_cap():
        return None
    truncated = len(events) > page
    shown = events[:page]
    authors = _authors_of(store, me.project_id, shown)
    board = _board_of(store, me.project_id).name
    numbers = store.task_numbers(me.project_id) if any(e.task_id for e in shown) else {}
    store.set_meta(key, str(used + 1))
    store.touch_session(me.id, cursor=shown[-1].seq, state="working")
    return StopDecision(
        reason=_render_wakeup(
            shown, authors, truncated=truncated, board=board, numbers=numbers, act=act
        ),
        cursor=shown[-1].seq,
        since=me.cursor,
    )


#: Claude Code ``notification_type`` values that mean A HUMAN IS NEEDED: a
#: permission prompt, an MCP elicitation (a form or a URL to visit), a sub-agent
#: asking its user. These ring the bell (``attention``); nothing else does.
ATTENTION_NOTIFICATIONS: frozenset[str] = frozenset(
    {
        "permission_prompt",
        "elicitation_dialog",
        "elicitation_url_dialog",
        "agent_needs_input",
    }
)

#: Types that are ROUTINE and change nothing on the board: the idle notice
#: ("Claude is waiting for your input", sent ~60 s into every pause — 164 of the
#: 183 bells measured in #153) and the housekeeping of elicitations closing.
QUIET_NOTIFICATIONS: frozenset[str] = frozenset(
    {"idle_prompt", "elicitation_complete", "elicitation_response"}
)

#: The idle notice's text, which identifies it when Claude Code sent no type (a
#: version before ``notification_type`` existed). It is the one text that matters:
#: without it every old-style notification rang the bell, as before #153.
_IDLE_MESSAGE = "waiting for your input"


NEW_SETTINGS = "new_settings"
"""An agent's ``notification_type`` for a project's settings that came after the person's yes: it
needs them, with nothing on its screen to answer."""
UNCHECKED = "unchecked"
"""And for an agent whose commands rlx no longer checks, which it cannot reach either."""
NO_DIALOG = (NEW_SETTINGS, UNCHECKED)
IN_ITS_WINDOW = "permission_prompt"
"""Claude Code's for a question that it has drawn in its window. Its other notices may come while
the window shows the plain input box."""


def is_idle_notice(notification_type: str | None, message: str | None) -> bool:
    """Whether a notification is Claude Code's idle notice: the agent has sat at its prompt for
    a minute, a safe point to move it before its limit (F2 of #400) as a turn end is."""
    if notification_type:
        return notification_type == "idle_prompt"
    return _IDLE_MESSAGE in (message or "").lower()


def classify_notification(notification_type: str | None, message: str | None) -> str:
    """``attention`` · ``quiet`` · ``notice`` — what a Claude Code notification means for the board.

    By ``notification_type`` first (#153): the documented values are sorted
    above, and an UNKNOWN type is a ``notice`` — a feed line, never a bell,
    because the cost of a false bell (every agent reading as stuck, the real
    prompt lost in the noise) is the defect this exists to end, and the cost of
    a missed bell on a brand-new type is one feed line the operator can read.
    Without a type — older Claude Code — the message decides: the idle notice
    is quiet, and everything else, a permission or browser request included,
    keeps the pre-#153 behaviour (attention), so an old install loses nothing.
    """
    if notification_type:
        if notification_type in ATTENTION_NOTIFICATIONS or notification_type in NO_DIALOG:
            return "attention"
        if notification_type in QUIET_NOTIFICATIONS:
            return "quiet"
        return "notice"
    return "quiet" if _IDLE_MESSAGE in (message or "").lower() else "attention"


def hook_notification(
    session_id: str,
    cwd: Path | None,
    message: str | None,
    *,
    notification_type: str | None = None,
    over: Callable[[ContextStore], bool] | None = None,
) -> None:
    """A Claude Code notification: ring the bell only for what needs a human (#153).

    ``attention`` (a permission prompt, an elicitation, a sub-agent asking) flips
    the row to ``attention``; the feed event is emitted only on the transition
    INTO it — Claude re-notifies while parked, and a per-notice event floods the
    feed with lines nobody can act on twice. ``quiet`` (the idle notice) changes
    nothing at all: the agent has finished a turn and is ``waiting``, which the
    board already says, and it was these — nine bells in ten — that made the
    bell meaningless. ``notice`` (``auth_success``, the quota auto-resume
    family, a sub-agent finishing, an unknown type) is a feed line for the
    human board, no state change — and, like the bell, never part of an agent's
    delta or a manager's wake-up (:data:`HUMAN_BOARD_KINDS`).

    ``over`` says, in the one write transaction that flips the row, whether the turn that asked
    has ended: then nothing is written (``services.agent_events``, for an agent whose hooks land
    out of order).
    """
    if not orchestrator.team_enabled():
        return
    kind = classify_notification(notification_type, message)
    if kind == "quiet":
        return
    with store_session() as store:
        session = store.get_session(session_id)
        if session is None:
            return
        if kind == "notice":
            _emit(
                store,
                session.project_id,
                "notice",
                message or notification_type or "notification",
                session_id=session.id,
            )
            return
        if session.state == HANDOVER_STATE:
            # A prompt that came up in a pane a hand-over is closing: nobody is to
            # answer it, and `attention` written over the mark had the `SessionEnd`
            # that follows release the claims the replacement was to inherit (review
            # of #163, round 2) — as `hook_stop` and `hook_stop_failure` keep it too.
            return
        with nullcontext() if over is None else store.transaction():
            asks = not (over is not None and over(store)) and store.mark_attention(session.id)
        if asks:
            _emit(
                store,
                session.project_id,
                "attention",
                message or "needs your attention",
                session_id=session.id,
                meta={"about": notification_type}
                if notification_type in (*NO_DIALOG, IN_ITS_WINDOW)
                else None,
            )


def without_a_dialog(event: TeamEvent | None) -> tuple[str, str] | None:
    """What an ``attention`` ``event`` that no dialog is up for is about (:data:`NO_DIALOG`), and
    what it says; ``None`` for any other."""
    about = (event.meta or {}).get("about") if event is not None else None
    if event is None or event.kind != "attention" or about not in NO_DIALOG:
        return None
    return str(about), event.text


NET_WAIT: Final = "net-wait:"
"""``team_meta`` ``net-wait:<session id>``: the session's newest turn failed on the network
(``netcheck.network_failure``) and no turn has ended well since (NR1): its line, how many
failures that line folds, and the continues ``services.net_back`` typed for it
(:class:`NetWait`). Written by :func:`hook_stop_failure`; gone at the session's next good Stop
(:func:`hook_stop`), at a failure that is not the network's, and with the agent's row."""
NET_FOLD_WINDOW: Final = timedelta(hours=1)
"""How long after an agent's last network failure the next one is folded into the same line:
without it, an outage would write one line for every retry that fails."""
NET_COUNT_META: Final = "network_failures"
"""A folded ``turn_failed`` line's ``meta``: how many failures it stands for."""
NET_STATE: Final = "net-state"
"""``team_meta``: the network tick's record of the outage (``services.net_back.NetRecord``, as
JSON: ``net_back.STATE_KEY``). A good turn reads only its ``open`` flag here, so the Stop hook
imports ``services.net_back`` only while an outage is open, and loads nothing more on every
other turn (``tests/test_remote_stays_off_the_hook_path.py``)."""


@dataclass(frozen=True)
class NetWait:
    """What :data:`NET_WAIT` keeps for one session: the ``turn_failed`` line's ``seq``, how many
    failures it folds (``count``), the count the last continue was typed at (``told``, 0 for
    none), how many continues were typed or their Enter pressed again for the line (``tries``),
    and whether the last continue may sit in the agent's box unsent (``boxed``: taken before
    its paste, kept while tmux did not answer in time or its Enter did not go through), which
    rlx then sends with an Enter, never typing it again; ``held_since``, the first of the looks
    in a row that found that box not ready for its Enter (a dialog, a busy pane, someone
    typing); ``taken_at``, when a ticker took the continue to type it, cleared once its typing
    is over (another ticker leaves it alone meanwhile). A new failure folded into the line
    clears them all: that continue went."""

    seq: int
    count: int = 1
    told: int = 0
    tries: int = 0
    boxed: bool = False
    held_since: datetime | None = None
    taken_at: datetime | None = None

    def dumps(self) -> str:
        return json.dumps(
            {
                "seq": self.seq,
                "count": self.count,
                "told": self.told,
                "tries": self.tries,
                "boxed": self.boxed,
                "held_since": _iso_or_none(self.held_since),
                "taken_at": _iso_or_none(self.taken_at),
            },
            sort_keys=True,
        )

    @classmethod
    def loads(cls, raw: str | None) -> NetWait | None:
        """The mark ``raw`` holds; ``None`` for none, or one that does not read."""
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return cls(
                int(data["seq"]),
                int(data.get("count", 1)),
                int(data.get("told", 0)),
                int(data.get("tries", 0)),
                bool(data.get("boxed", False)),
                _datetime_or_none(data.get("held_since")),
                _datetime_or_none(data.get("taken_at")),
            )
        except (ValueError, TypeError, KeyError):
            return None


def _iso_or_none(when: datetime | None) -> str | None:
    return None if when is None else when.isoformat()


def _datetime_or_none(raw: object) -> datetime | None:
    return None if raw is None else datetime.fromisoformat(str(raw))


def _record_network_failure(store: ContextStore, session: TeamSession, line: str) -> None:
    """Write a network failure's ``turn_failed`` line, folded into the session's last one when
    that was the network's too, within :data:`NET_FOLD_WINDOW` and with no good turn between
    (its :data:`NET_WAIT` mark stands): the line then says how many times, and takes this
    failure's text and time, which keeps the fleet's failed-turn read finding it after the
    session's last hook. Then the mark, for ``services.net_back``."""
    key = NET_WAIT + session.id
    now = _now()
    wait = NetWait.loads(store.get_meta(key))
    folded = store.get_event_by_seq(wait.seq) if wait is not None else None
    if (
        wait is not None
        and folded is not None
        and folded.kind == "turn_failed"
        and now - folded.created_at < NET_FOLD_WINDOW
    ):
        count = wait.count + 1
        meta = {**(folded.meta or {}), NET_COUNT_META: count}
        store.fold_team_event(folded.seq, text=f"{line} ({count} times)", created_at=now, meta=meta)
        wait = NetWait(folded.seq, count, wait.told, wait.tries)
    else:
        event = _emit(
            store,
            session.project_id,
            "turn_failed",
            line,
            session_id=session.id,
            meta={NET_COUNT_META: 1},
        )
        assert event.seq is not None  # the store's read-back stamps it
        wait = NetWait(event.seq)
    store.set_meta(key, wait.dumps())


def _found_by_a_turn(store: ContextStore, session_id: str) -> None:
    """A turn ended well: its agent's API answered, which an open outage counts as that host
    found (``services.net_back.found_by_a_turn``). One read while no outage is open, and no
    import of ``services.net_back`` (:data:`NET_STATE`)."""
    if not _outage_open(store.get_meta(NET_STATE)):
        return
    from aisquare.services import net_back  # it imports this module

    net_back.found_by_a_turn(store, session_id)


def _outage_open(raw: str | None) -> bool:
    """Whether :data:`NET_STATE`'s record says an outage is open: its ``open`` flag, which a
    record without one is. One that does not read is no outage, as ``NetRecord.loads`` has it."""
    if not raw:
        return False
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    return isinstance(data, dict) and bool(data.get("open", True))


def _forget_network_failure(store: ContextStore, session_id: str) -> None:
    """The session's turn ended well, or failed on something else: no network failure of it
    waits (:data:`NET_WAIT`). One read when there is none."""
    key = NET_WAIT + session_id
    if store.get_meta(key):
        store.delete_meta(key)


@dataclass(frozen=True)
class TurnFailure:
    """What :func:`hook_stop_failure` recorded: the session, the error, and — for a
    usage limit — what the message said about the reset."""

    session: TeamSession
    error: str
    notice: claude_accounts_core.LimitNotice | None
    already_limited: bool = False
    """The row was ``limited`` before this hook fired: Claude Code re-fires
    ``StopFailure`` for the same window, and a second firing must start no second
    hand-over (review of #205, second round)."""

    @property
    def limited(self) -> bool:
        return self.error == "rate_limit"


def hook_stop_failure(
    session_id: str,
    *,
    error: str | None,
    message: str | None,
    details: str | None,
    notice: claude_accounts_core.LimitNotice | None = None,
    handing_over: bool = False,
) -> TurnFailure | None:
    """The turn ended on an API error — Claude Code's ``StopFailure`` (#146).

    ``rate_limit`` is the one that matters: a subscription's allowance ran out
    (``You've hit your session limit · resets 12:30am (America/Toronto)``, the
    text the hook hands over as ``last_assistant_message``), or an API key was
    throttled. Either way the agent can do nothing until something changes, so
    the row is parked as ``limited`` with the reset time the message named
    (``core.claude_accounts.parse_limit_notice``; ``None`` when it named none),
    a ``limited`` event goes on the feed ON THE TRANSITION only — Claude Code
    can fire the hook again for the same window — and a waiting manager is
    nudged (§7.3 path 2), the event kind being a wake kind for its own Stop.

    Every other error (``overloaded``, ``authentication_failed``,
    ``billing_error``…) ends the turn like a Stop would — the row says
    ``waiting``, unless ``fleet switch`` has marked it :data:`HANDOVER_STATE` —
    with a ``turn_failed`` feed line naming it, so the board does not show a
    session as mid-turn for thirty minutes because its turn died. Kimi refusing a
    model it retired (``claude_kimi.retired_fix``: ``k3``) adds the model to pick.

    A failure that was the network's (``netcheck.network_failure``: the API's name not found,
    no route, the connection refused or lost; a request timed out while rlx's own check of its
    API's host finds the network down, ``net_back.found_down``, whose line then says so:
    ``netcheck.FOUND_DOWN``) is folded into the session's last such line while
    no turn has ended well since and its last one is under :data:`NET_FOLD_WINDOW` old: one line
    with a count, not a line a failure (NR1). It leaves the session's :data:`NET_WAIT` mark,
    which ``services.net_back`` reads to pick the agent back up once the API can be found.

    ``handing_over`` is the hook's decision (``services.hooks.turn_failed``) that the
    automatic hand-over will move this agent: the ``limited`` line then says so
    (:data:`HANDING_OVER_SAID`) instead of naming ``fleet switch``, and no manager is
    nudged — one limit, one switch (#277). A hand-over that then fails says so with
    ``handover_failed`` (:func:`hook_handover_failed`), which does wake it.
    """
    if not orchestrator.team_enabled():
        return None
    kind = (error or "unknown").strip() or "unknown"
    text = (message or details or kind).strip()
    line = f"{kind}: {text}"
    if kind != "rate_limit" and netcheck.timed_out(line):
        from aisquare.services import net_back  # lazy: net_back imports this module

        if net_back.found_down(session_id):  # its lookups bounded, outside the store's session
            line = f"{line} {netcheck.FOUND_DOWN}"
    network = kind != "rate_limit" and netcheck.network_failure(line)
    with store_session() as store:
        session = store.get_session(session_id)
        if session is None:
            return None
        if not network:
            _forget_network_failure(store, session.id)
        if kind != "rate_limit":
            # Not over a hand-over's mark either (the `rate_limit` branch below
            # keeps it too): an `overloaded` landing while `fleet switch` waits
            # for the `/exit` wrote `waiting` over it, and the SessionEnd that
            # follows released the claims the replacement was to inherit
            # (review of #205, fourth round). The feed line still goes out.
            if session.state != HANDOVER_STATE:
                store.touch_session(session.id, state="waiting")
            if network:  # after the touch: the line's time is later than the session's last hook
                _record_network_failure(store, session, line)
            else:
                # Kimi refusing a model it retired (K3's): the line names the one to pick.
                from aisquare.core.agent_adapters import claude_kimi

                fix = claude_kimi.retired_fix(text)
                said = line + (f" — {fix}" if fix else "")
                _emit(store, session.project_id, "turn_failed", said, session_id=session.id)
                with suppress(Exception):
                    _hold_for_notes(store, session.id)
            refreshed = store.get_session(session.id) or session
            return TurnFailure(refreshed, kind, None)
        if notice is None:
            # Claude Code's own text; an agent that read its limit elsewhere (Codex,
            # from the end of its rollout: `core.codex_accounts`) hands the notice in.
            notice = claude_accounts_core.parse_limit_notice(message, now=_now())
        # A row `fleet switch` has marked HANDOVER_STATE is already handled: a
        # re-fire during the hand-over must neither start a second worker nor
        # write `limited` over the mark — its SessionEnd would then release the
        # claims the resume was to inherit (review of #205, third round).
        already_limited = session.state in ("limited", HANDOVER_STATE)
        if session.state != HANDOVER_STATE:
            store.mark_limited(session.id, notice.resets_at if notice is not None else None)
        # The session's row in whichever project it is: under AISQUARE_TEAM_HUB the session
        # is on the hub's board and its row in its spawn's project, and asked by the board,
        # the line named no command and the agent by its short id (review of #259, round 23).
        agent = store.fleet_agent_for_session(session.id)
        label = agent.label if agent is not None else (session.label or short_id(session.id))
        manager: str | None = None
        if not already_limited:
            # The row just read names the manager's project (`_nudge_target`'s rule); asked
            # again there, the same row was read twice (review of #259, round 25, 8/10).
            manager = (
                None
                if handing_over
                else agent.project_id
                if agent is not None
                else _nudge_target(store, None, session.project_id)
            )
            _emit(
                store,
                session.project_id,
                LIMITED_HANDING_OVER if handing_over else "limited",
                _limited_text(
                    label,
                    text,
                    notice,
                    project=store.get_project(agent.project_id) if agent is not None else None,
                    handing_over=handing_over,
                ),
                session_id=session.id,
                meta=_fleet_stamp(agent),
            )
        refreshed = store.get_session(session.id) or session
    if manager is not None:  # not already limited, and no hand-over coming
        # After the row says limited, never before, and outside the `with`
        # (it opens its own connection): path 2 types into a WAITING manager;
        # a working one reads the event on its next delta or its own Stop. The manager of
        # the agent's own project, whose row is beside the agent's (`_nudge_target`).
        _nudge_manager(manager, reason=f"{label} hit its usage limit", board=session.project_id)
    return TurnFailure(refreshed, kind, notice, already_limited=already_limited)


PERSON = "you"
"""What a board VIEW calls the owner, the author of a line no session wrote (a note from the
CLI, asq or the phone): the word the app uses for the person (#140). Only people read asq's
board and ``board -w``."""

OWNER = "owner"
"""The owner, in ``aisquare board``'s text (#140): agents run that command too, and would read
"you note: …" as their own. The agent-facing lines keep ``cli``."""

RLX_AUTHOR = "rlx"
"""The author of a line rlx wrote on its own, with no session and no person behind it: the
batch line of the agents it brought back (PK1, ``services.revive``). Never the owner's: they
did not write it."""

RLX_ACTORS = frozenset({"revive"})
"""The :attr:`TeamEvent.actor` of a line rlx writes on its own (``revive.ACTOR``)."""


def written_by_rlx(event: TeamEvent) -> bool:
    """Whether rlx wrote ``event`` on its own (:data:`RLX_ACTORS`): named :data:`RLX_AUTHOR`."""
    return event.session_id is None and event.actor in RLX_ACTORS


def board_name(session: TeamSession, fleet_labels: Mapping[str, str] | None = None) -> str:
    """The name asq's left pane shows for ``session``'s agent (#140): its fleet row's label
    (``fleet_labels``, :func:`fleet_labels`, as a ``fleet relabel`` left it, and kept once the
    agent has ended), else the label the session recorded, else its role: the manager's row has
    no label, and the pane shows "manager"."""
    return (fleet_labels or {}).get(session.id) or session.label or session.role


def fleet_labels(store: ContextStore, sessions: Sequence[TeamSession]) -> dict[str, str]:
    """Each session's fleet row's label, by session id, LIVE OR ENDED (#140): what the left pane
    shows for its agent, as a ``fleet relabel`` left it.

    An agent that has ended keeps the name of the newest row recorded against it, and a
    session a ``/clear`` or a hand-over left keeps the name of the row that moved on from it
    (``fleet_labels_for_sessions``). The session itself records no label (the hooks write
    none), so a lookup of the live rows alone named an ended agent by its role: a stopped
    agent's whole history was renamed on an open board, a restarted one's earlier round read
    "coder", and so did the session before a ``/clear`` (tester-rlx-board, #140). A row a
    relabel retired (``~login-fix``, :data:`~aisquare.core.store.RETIRED_LABEL`) is named by the
    label it had; the board tells it apart from the agent that took the label by the time each
    started (``cli.board_names``).

    One read in the board's own store session. A read that fails costs the names, never the
    board: each session falls back to its own label, else its role."""
    try:
        found = store.fleet_labels_for_sessions([session.id for session in sessions])
    except Exception as exc:
        _log.warning(
            "the board's names read the labels the sessions started under: their fleet rows "
            "could not be read (%s: %s)",
            type(exc).__name__,
            exc,
        )
        return {}
    return {sid: label.removeprefix(RETIRED_LABEL) for sid, label in found.items()}


def fleet_switches(store: ContextStore, sessions: list[TeamSession]) -> dict[str, str]:
    """The ``fleet switch`` that moves each ``limited`` session's agent, by session id: the
    project and label of its own live fleet row, in whichever project that is.

    Not the board's project: under ``AISQUARE_TEAM_HUB`` the board is the hub's, every
    session on it is a fleet agent of some other project, and ``fleet switch --project
    <hub> <label>`` answered "no live agent" (review of #259, round 22). The row is the one
    the store records against the session (``fleet_agent_for_session``), the lookup the
    ``limited`` feed line and the hand-over make too. A session with no live row, or whose
    row's project is gone, has none. Read through the board's own store session
    (:func:`board_read`), and only when a live session is limited. A read that fails
    costs the commands, never the board — logged, as
    :func:`_cycle_project` does: swallowed silently, a store or schema regression took the
    switch off every limited chip with nothing anywhere saying so (round 23).
    """
    limited = [s.id for s in sessions if s.ended_at is None and s.state == "limited"]
    if not limited:
        return {}
    switches: dict[str, str] = {}
    try:
        for session_id in limited:
            agent = store.fleet_agent_for_session(session_id)
            project = store.get_project(agent.project_id) if agent is not None else None
            if agent is not None and project is not None:
                switches[session_id] = project_service.fleet_command("switch", project, agent.label)
    except Exception as exc:
        _log.warning(
            "the fleet rows of %d limited session(s) could not be read, so their chips name "
            "no fleet switch (%s: %s)",
            len(limited),
            type(exc).__name__,
            exc,
        )
        return {}
    return switches


def _limited_text(
    label: str,
    message: str,
    notice: claude_accounts_core.LimitNotice | None,
    *,
    project: ProjectInfo | None,
    handing_over: bool = False,
) -> str:
    """The feed line: what stopped, when it lifts, and the one command that moves it — for a
    fleet agent, whose ``project`` the command names (review of #259, round 21). With the
    automatic hand-over coming (``handing_over``), no command: the fleet moves it (#277)."""
    if notice is None:
        head = f"{label} is rate limited: {message}"
    else:
        from aisquare.core.agent_adapters import claude_ergo, claude_kimi

        head = f"{label} hit its {notice.window} limit"
        if notice.window == claude_ergo.THROTTLED:
            # An Ergo slot's Bedrock throttle: busy, or a per-minute quota, never a plan spent.
            head = f"{label} is throttled: {claude_ergo.BUSY}"
        elif notice.window == claude_kimi.MONTHLY:
            # A Kimi plan's month, which ends with its billing cycle: Kimi's message names no
            # date, so the line says the cycle, then the latest it can be (a reading's reset,
            # else the bound the limit mark keeps: `claude_kimi.WINDOW_BOUNDS`).
            head += f" · {claude_kimi.BILLING_CYCLE}"
            if notice.resets_at is not None:
                latest = claude_accounts_core.format_reset(notice.resets_at, now=_now())
                head += f", {latest} at the latest"
        elif notice.resets_at is not None:
            # The one formatter (#152; review of #205, finding 9).
            head += f" · resets {claude_accounts_core.format_reset(notice.resets_at, now=_now())}"
    if handing_over:
        head += f' — {HANDING_OVER_SAID} (`on_limit = "switch"`)'
    elif project is not None:
        head += (
            f" — `{project_service.fleet_command('switch', project, label)}` moves it to the "
            "account with the most headroom (or wait for the reset)"
        )
    return head


def handover_failed(session: TeamSession, last: TeamEvent | None) -> bool:
    """Whether a failed usage-limit hand-over needs the person (#104): ``session``'s agent is
    live and still at its limit, its own last line (``last``) is ``handover_failed``
    (:func:`hook_handover_failed`), and its limit names no reset to resume at.

    The owner's rule (2026-12-02): the bell and the needs-you lane flag only what rlx failed
    at and a person must act on; waiting is never a need. A parked agent with a reset resumes
    by itself then, whatever stopped the hand-over (no account with room, its cool-down, or an
    error), so only one with no reset known is a need (the hub's ruling (a), #6683).

    A later line of its own (a move, a resumed turn), another state (``switching``, back at
    work) or its end clears it. The needs-you mark (``fleet``'s listing,
    ``FleetAgentStatus.handover_failed``) and the board's needs-you lane both read it through
    :func:`handover_failures`."""
    if (
        session.ended_at is not None
        or session.state != "limited"
        or last is None
        or last.session_id != session.id
        or last.kind != "handover_failed"
    ):
        return False
    return session.limit_resets_at is None  # with a reset, it waits: no need (ruling (a))


def handover_failures(store: ContextStore, sessions: Iterable[TeamSession]) -> frozenset[str]:
    """The ids of ``sessions`` that :func:`handover_failed` names, each judged by its own
    newest line in the store, not by the lines a board's feed still holds: the one set the ●
    (``fleet``'s listing) and the needs-you lane (:func:`board_read`) both read (#104). Only a
    live limited session with no reset is read, one indexed query each; the rest need none."""
    return frozenset(
        session.id
        for session in sessions
        if session.ended_at is None
        and session.state == "limited"
        and session.limit_resets_at is None
        and handover_failed(session, _newest_line(store, session))
    )


def _newest_line(store: ContextStore, session: TeamSession) -> TeamEvent | None:
    """``session``'s newest line on its board, the captain's audit left out as the feed
    leaves it out."""
    newest = store.filtered_events(
        session.project_id, session_id=session.id, exclude_kinds=CAPTAIN_AUDIT_KINDS, limit=1
    )
    return newest[-1] if newest else None


def handover_failed_said(label: str) -> str:
    """The one thing the person can do about :func:`handover_failed`, in the feed's words for
    its line (``watch``: 🚫 "could not be moved"): short enough that the lane draws its row
    whole at 100 columns (its Move is in the agent's view)."""
    return f"{label} couldn't be moved: open it to move it"


def hook_handover_failed(
    project_id: str, text: str, *, session_id: str | None = None, label: str | None = None
) -> None:
    """The automatic hand-over could not move a limited agent: a ``handover_failed`` event
    (a wake kind) naming ``fleet switch`` or the reset, and a waiting manager nudged, as a
    ``limited`` line nudged it before the hand-over took that over (#277)."""
    if not orchestrator.team_enabled():
        return
    with store_session() as store:
        session = store.get_session(session_id) if session_id is not None else None
        agent = store.fleet_agent_for_session(session_id) if session_id is not None else None
        _emit(
            store,
            project_id,
            "handover_failed",
            text,
            session_id=session_id,
            meta=_fleet_stamp(agent),
        )
        manager = (
            agent.project_id
            if agent is not None
            else _nudge_target(store, None, session.project_id if session else project_id)
        )
    if manager is not None:
        who = label or (short_id(session_id) if session_id else "an agent")
        _nudge_manager(manager, reason=f"{who}: usage-limit hand-over failed", board=project_id)


def hook_note(project_id: str, text: str, *, session_id: str | None = None) -> None:
    """A plain feed note from a hook — what a hand-over decided, and why (#146)."""
    if not orchestrator.team_enabled():
        return
    with store_session() as store:
        _emit(store, project_id, "note", text, session_id=session_id)


def watch_event(
    board_id: str,
    text: str,
    *,
    urgent: bool = True,
    project_id: str | None = None,
    to: managers_service.Address | None = None,
) -> None:
    """``aisquare watch``'s one line for a project with new items (P2-W2, #284): kind
    ``watch``, addressed to the manager, so it wakes it (:func:`wake_class`) and a working
    manager is handed it at its turn's end. Counts and a path, never an excerpt. ``urgent``
    (``meta``) says whether a manager in standby is woken for it (:func:`held_in_standby`);
    ``project_id``, the fleet whose items they are, which fleet's manager on a hub it is for
    (:func:`_for_its_fleet`); ``to``, which of several managers."""
    if not orchestrator.team_enabled():
        return
    meta: dict[str, object] = {"urgent": urgent}
    if project_id is not None:
        meta[manager_seat.EVENT_PROJECT] = project_id
    to = to or managers_service.Address(MANAGER_ROLE)
    with store_session() as store:
        _emit(
            store,
            board_id,
            "watch",
            text,
            to_role=to.to_role,
            meta={**meta, **to.meta},
            manager=to.manager,
        )


def hook_notice(project_id: str, text: str, *, session_id: str | None = None) -> None:
    """A human-only feed line from a worker (:data:`HUMAN_BOARD_KINDS`): no agent is briefed
    with it or woken by it."""
    if not orchestrator.team_enabled():
        return
    with store_session() as store:
        _emit(store, project_id, "notice", text, session_id=session_id)


# --- the quiet compaction's mark (P1 WS-4, #281) ------------------------------------------
#
# ``services.quiet_compact`` types ``/compact`` into a quiet manager. A slash command runs no
# turn, so nothing says it was taken but the compaction's own SessionStart (source
# ``compact``): the worker leaves a mark under ``compact:<session>`` before it types, and
# that SessionStart acknowledges it. The mark is also the cooldown's clock. Refusals are kept
# under ``compact-refused:<session>``, the newest one, for `team_meta` readers and tests.

QUIET_COMPACT_ACK: Final = timedelta(minutes=10)
"""How long after the mark a ``compact`` SessionStart is taken as the quiet compaction's:
past it, a compaction is Claude Code's own (auto or idle), and the row keeps what its turn
said."""


class QuietMark(NamedTuple):
    """When the quiet compaction typed ``/compact`` into a manager, and when its compaction
    started, if it has."""

    typed_at: datetime
    acked_at: datetime | None


def compact_mark_key(session_id: str) -> str:
    return f"compact:{session_id}"


def compact_refusal_key(session_id: str) -> str:
    return f"compact-refused:{session_id}"


def compact_arm_key(session_id: str) -> str:
    """The token of the manager's latest Stop (``services.quiet_compact.arm``): a worker
    whose token it is no longer stands down."""
    return f"compact-armed:{session_id}"


def read_quiet_mark(store: ContextStore, session_id: str) -> QuietMark | None:
    """The quiet compaction's mark on ``session_id``, or ``None`` (none, or unreadable)."""
    raw = store.get_meta(compact_mark_key(session_id))
    if not raw:
        return None
    try:
        data = json.loads(raw)
        typed = datetime.fromisoformat(data["typed_at"])
        acked = datetime.fromisoformat(data["acked_at"]) if data.get("acked_at") else None
    except (ValueError, KeyError, TypeError):
        return None
    return QuietMark(typed, acked)


def write_quiet_mark(store: ContextStore, session_id: str, mark: QuietMark) -> None:
    store.set_meta(
        compact_mark_key(session_id),
        json.dumps(
            {
                "typed_at": mark.typed_at.isoformat(),
                "acked_at": mark.acked_at.isoformat() if mark.acked_at else None,
            }
        ),
    )


def _take_quiet_compaction(store: ContextStore, session: TeamSession, source: str | None) -> bool:
    """Whether this SessionStart is the compaction the quiet compaction typed: a ``compact``
    start of a session whose mark is unacknowledged and under :data:`QUIET_COMPACT_ACK` old.
    It is acknowledged here, once."""
    if source != _COMPACT_SOURCE:
        return False
    mark = read_quiet_mark(store, session.id)
    now = _now()
    if mark is None or mark.acked_at is not None or now - mark.typed_at > QUIET_COMPACT_ACK:
        return False
    write_quiet_mark(store, session.id, mark._replace(acked_at=now))
    return True


def hook_before_limit(project_id: str, text: str, *, session_id: str | None = None) -> None:
    """``[accounts] before_limit = "warn"``'s line (:data:`BEFORE_LIMIT_KIND`): an agent's
    account is over the line and another has room. Nobody is woken (F2 of #400)."""
    if not orchestrator.team_enabled():
        return
    with store_session() as store:
        _emit(store, project_id, BEFORE_LIMIT_KIND, text, session_id=session_id)


def fleet_paused(store: ContextStore, agent: FleetAgent) -> bool:
    """Whether ``fleet pause`` holds ``agent``'s project: its ``fleet-paused`` signal is on, on
    the board the row reads (``FleetAgent.board``), by the project's name there
    (``harness.pause_signal``) — under a hub, the hub's board, where its manager reads it.
    A signal that does not parse reads as paused: a move nobody can check is not made."""
    board = agent.board or agent.project_id
    try:
        state = _read_signal(store, board, harness.pause_signal(agent.project_id, board))
    except (ValueError, TypeError, AttributeError):
        return True
    return state is not None and state.value == "on"


def hook_session_end(session_id: str, cwd: Path | None, *, reason: str | None = None) -> None:
    """Mark the session ended and release its claims — unless a fleet agent is only clearing.

    ``reason`` is Claude Code's. :data:`CLEAR_REASON` is a ``/clear``: the
    session id ends, the process does not, and this hook fires BEFORE the
    ``SessionStart`` of the id that follows. Releasing here put the agent's own
    task back in the pool for the length of that gap — a looper's ``task next
    --claim`` could take it, and the agent came back to "Claim it FIRST", or to a
    stop order for what was now a stranger's claim (review of #135, finding 1).
    So a clear from the process that holds a live fleet row's pane retires the
    presence only (rule 2 of the fleet-row section); the start hook that follows
    moves the claims to the new id with the row, in one transaction — or the
    first prompt after it does, should tmux not answer the start hook. Anything
    else — an exit, a logout, a reason this version does not know, a nested
    child clearing ITS session — releases, as every end always did.

    Unless the end lands after its row has moved on (:func:`_a_late_end`, HM3). A pause, by
    hand or for the home's move, says the agent's claims are kept, and a hand-over's are
    the replacement's. Both end the row before the process they stopped has always fired
    this hook. A window killed outright, or a hook slower than the exit, landed after the
    hand-over's mark was taken back and released every ``doing`` claim as "session
    ended" (the owner's move, 2026-12-03: three agents' claims). An end that lands after
    the fleet stopped its row, from a process the fleet started for that session, parks
    the claims, as that stop left them; one the person resumed by hand still releases.
    One from a process the row no longer runs, its session resumed in a new one, changes
    nothing.
    """
    if not orchestrator.team_enabled():
        return
    with store_session() as store:
        session = store.get_session(session_id)
        if session is None:
            return
        late = _a_late_end(store, session)
        if late == "predecessor":
            return
        store.delete_meta(_unbriefed(session.id))
        # No "left" feed event either way — the board's session panel is the
        # presence view. Released claims are real work signals and do go out;
        # a clear releases nothing, so it says nothing.
        if reason == CLEAR_REASON and _clearing_its_own_pane(store, session):
            store.end_session(session.id, release_claims=False)
        elif session.state == HANDOVER_STATE and _handing_over_a_fleet_row(store, session):
            # A hand-over (``fleet switch``): the agent starts again on another
            # account moments from now — the SAME id resumed, or a fresh one
            # that takes the claims over — so they wait for it exactly as a
            # /clear parks them. ``switch`` releases them itself should the
            # replacement never start (review of #205, finding 6).
            store.end_session(session.id, release_claims=False)
        elif late == "parked":
            # The fleet stopped its row before this hook ran, and that stop dealt with
            # the claims: kept for the resume or the replacement, as under the mark, or
            # released by a plain stop. A real end gives them back on its own path:
            # `fleet stop` (a paused agent's too), a reap, a hand-over whose replacement
            # never started (`fleet._abandon_handover`).
            store.end_session(session.id, release_claims=False)
        else:
            released = _release_session(store, session, why="session ended")
            if released.unannounced:
                # The one path with no report to ride on — a hook, whose stderr
                # goes to Claude Code's hook log — and the one that runs most
                # often (every graceful /exit). Silently dropping the value the
                # class was built to carry left the manager treating released
                # work as held with nothing anywhere saying why (round 8 of
                # #203). Said where the hook can say it.
                print(
                    f"rlx: session {session.id} released {len(released.tasks)} task(s) back "
                    f"to the board but could not announce {', '.join(released.unannounced)} "
                    f"({released.reason}) — the manager will not see them come free until it "
                    "lists the pool",
                    file=sys.stderr,
                )


@dataclass(frozen=True)
class Released:
    """What a session release did: the claims returned, and any the board was not told about.

    The release is COMMITTED before its ``task_released`` events are written,
    so a failed event must not read as "nothing was released" — `stop` used to
    report an empty release over tasks already back on the board (review of the
    fold). But the event is how the manager learns the work is free
    (``events_since`` / ``terminal_events``), so a failed one is not swallowed
    either: it is named here, for the caller to report (review of #203,
    round 5). ``reason`` is the first failure's text.
    """

    tasks: list[TeamTask]
    unannounced: list[str] = field(default_factory=list)
    reason: str | None = None


def _release_session(store: ContextStore, session: TeamSession, *, why: str) -> Released:
    """Return ``session``'s ``doing`` claims to the pool, ending its presence
    unless that already happened, and say so on the board (``task_released``)."""
    if session.ended_at is None:
        released = store.end_session(session.id, release_claims=True)
    else:
        released = store.release_claims(session.id)
    unannounced: list[str] = []
    reason: str | None = None
    for task in released:
        try:
            _emit(
                store,
                session.project_id,
                "task_released",
                f"{task.title} ({why})",
                session_id=session.id,
                task_id=task.id,
            )
        except sqlite3.Error as exc:  # the store refusing the event; a code fault still raises
            unannounced.append(task.id)
            reason = reason or f"{type(exc).__name__}: {exc}"
    return Released(released, unannounced, reason)


def release_agent_claims(store: ContextStore, agent: FleetAgent, *, why: str) -> Released:
    """A fleet row that has just ENDED holds nothing: release the claims of the
    session bound to it, and retire that presence if it is still up.

    For ``fleet stop`` and ``fleet reap``, once the pane is verifiably dead or
    gone. An agent's own ``SessionEnd`` hook releases on a clean exit; a killed
    process fires none, and a ``/clear`` parks the claims on the id it ended
    for the start hook that follows (rule 2) — so a stop that landed in that
    gap, or on a row whose start hook could not adopt, left them on a dead id
    with nothing to come back for them until the lease ran out (review of
    #135, second round, finding 5). ``why`` is the board's word for it.
    """
    if agent.session_id is None:
        return Released([])
    session = store.get_session(agent.session_id)
    if session is None:
        return Released([])
    return _release_session(store, session, why=why)


# --- maintenance --------------------------------------------------------------


@dataclass(frozen=True)
class PrunedSession:
    """One ghost session retired by a prune pass."""

    id: str
    role: str
    idle_minutes: int
    released: int  # its in-flight (doing) claims that went back to the pool


@dataclass(frozen=True)
class PruneReport:
    """The outcome of a :func:`prune_sessions` pass."""

    pruned: list[PrunedSession]
    released_total: int
    threshold_minutes: int
    dry_run: bool

    @property
    def changed(self) -> bool:
        return bool(self.pruned)


def _is_its(store: ContextStore, session: TeamSession, only: managers_service.Own) -> bool:
    """Whether ``session`` is one ``only`` acts on: an agent of its, or one no fleet started."""
    row = store.last_fleet_agent_for_session(session.id)
    return row is None or only.has(row)


def prune_sessions(
    older_than_minutes: int | None = None,
    *,
    dry_run: bool = False,
    keep: str | None = None,
    release_claims: bool = False,
    cwd: Path | None = None,
) -> PruneReport:
    """Retire ghost sessions — live rows with no heartbeat past the threshold.

    A session stays registered until its Claude Code process fires the end
    hook; a killed loop, a crashed terminal, or an MCP server that never says
    goodbye lingers on the board as ``(stale)`` indefinitely. This ends those
    rows so the board reflects who is actually present.

    **Presence and claims are retired on different clocks (#49).** The row goes
    at ``threshold``; a session's in-progress CLAIMS are only returned to the
    pool once it has been silent for ``_CLAIM_ORPHAN_AFTER`` — because for an
    agent, thirty minutes of silence is usually one long tool call, and a claim
    released under a working agent hands its lane to a second one. Passing
    ``release_claims=True`` orphans claims at the presence threshold instead,
    for callers that know the sessions are dead.

    Data-safe by construction: only session presence and orphaned CLAIMS
    change; tasks, notes and events are untouched.
    ``dry_run`` reports what would go without ending anything. ``keep`` spares
    one session (id prefix); a still-warm session is spared automatically (it
    is not past the threshold), and so is one on standby (:func:`standing_by`,
    RA10): a manager waiting on its person is quiet by design, and present. A
    ghost whose standby mark outlived it is no standby: its session or its fleet
    row ended, or its pane is gone, or, started by hand, the process its
    ``team standby`` ran under ended (or, where none could be told, it has been
    quiet a day), and it goes as any ghost does.
    """
    _require_enabled()
    _DELIVERY.set(None)
    threshold = (
        timedelta(minutes=older_than_minutes) if older_than_minutes is not None else _STALE_AFTER
    )
    # Claims wait for the longer clock unless the caller asserts these sessions
    # are dead. `max` rather than a bare constant so an explicit --older-than
    # ABOVE the claim clock still governs: the operator saying "six hours"
    # should not have claims released at four.
    claim_threshold = threshold if release_claims else max(_CLAIM_ORPHAN_AFTER, threshold)
    now = _now()
    pruned: list[PrunedSession] = []
    emitted: list[TeamEvent] = []
    released_total = 0
    with store_session() as store:
        project = _project(store, cwd)
        spare = _resolve_session(store, keep, acting=False) if keep else None
        spare_id = spare.id if spare else None
        sessions = store.team_sessions(project.id)
        only = managers_service.own_agents(store)
        if only is not None:  # another manager's agents are its own to retire (MM1)
            sessions = [each for each in sessions if _is_its(store, each, only)]
        standing = standing_by(store, sessions, now=now, quiet_after=threshold)
        for session in sessions:
            if session.ended_at is not None or session.id in (spare_id, *standing):
                continue
            idle = now - session.last_seen_at
            if idle <= threshold:
                continue
            orphan_claims = idle > claim_threshold
            released = 0
            if not dry_run:
                released_tasks = store.end_session(session.id, release_claims=orphan_claims)
                # Its unbriefed mark is KEPT: a prune ends by idleness, so the session may be
                # alive, and its next turn revives the row (a Stop as much as a prompt). With
                # the mark gone it was never briefed once a team formed (final delta review,
                # m2), at any idle age: a session idle overnight may still be alive (the
                # closing review's m2 undid #50 n7's 4-hour bound). The accepted cost: a
                # crashed session's mark stays until `forget` or a purge (_purge_team_meta).
                # end_session reports what it FOUND claimed either way, so only
                # count them as released when they actually were — otherwise
                # the summary claims to have freed work that is still held.
                released = len(released_tasks) if orphan_claims else 0
                if orphan_claims:
                    for task in released_tasks:
                        emitted.append(
                            _emit(
                                store,
                                project.id,
                                "task_released",
                                f"{task.title} (session pruned)",
                                session_id=session.id,
                                task_id=task.id,
                            )
                        )
            pruned.append(
                PrunedSession(
                    id=session.id,
                    role=session.role,
                    idle_minutes=int(idle.total_seconds() // 60),
                    released=released,
                )
            )
            released_total += released
        summary = None
        if pruned and not dry_run:
            summary = _emit(
                store,
                project.id,
                "sessions_pruned",
                f"retired {len(pruned)} ghost session(s); released "
                f"{released_total} orphaned claim(s) back to the pool",
            )
            emitted.append(summary)
        board = _board_named(store, project)
    if summary is not None:
        # Every event in the batch committed in its OWN transaction, so a
        # mid-batch death can lose earlier release events while later ones
        # (and the summary) landed — confirming only the tail would report
        # "roll-call clean" over missing releases. Read back the whole batch.
        with store_session() as fresh:
            for event in emitted:
                stored = fresh.get_event(event.id)
                if stored is None or stored.project_id != board.id:
                    raise DeliveryUnconfirmedError(event.id, board.name)
        _record_delivery(summary, board)
    return PruneReport(
        pruned=pruned,
        released_total=released_total,
        threshold_minutes=int(threshold.total_seconds() // 60),
        dry_run=dry_run,
    )


# --- rendering ----------------------------------------------------------------


def minutes_text(minutes: int) -> str:
    """Whole minutes as the board writes an age: ``12m``, ``3h05m``. The one copy of the
    rule: ``asq team prune`` and ``asq remote needs`` write theirs with it, and each had a
    copy of its own to keep in step by hand."""
    return f"{minutes}m" if minutes < 60 else f"{minutes // 60}h{minutes % 60:02d}m"


def age_text(when: datetime, now: datetime) -> str:
    """How long before ``now`` ``when`` was, as the board writes it (:func:`minutes_text`)."""
    return minutes_text(max(0, int((now - when).total_seconds() // 60)))


def _link_marks(project_id: str, store: ContextStore | None = None) -> dict[str, str]:
    """The board's linked-task marks (``parent.link_marks``); none when it cannot be read."""
    from aisquare.services import parent as parent_service  # lazy: it imports this module

    try:
        if store is not None:
            return parent_service.link_marks(store, project_id)
        with store_session() as opened:
            return parent_service.link_marks(opened, project_id)
    except Exception:
        return {}


def render_board(
    project: ProjectInfo,
    sessions: list[TeamSession],
    tasks: list[TeamTask],
    events: list[TeamEvent],
    *,
    names: Mapping[str, str] | None = None,
) -> str:
    """The board without the protocol contract. With ``names``
    (``cli.board_names.read_board_names``), what ``aisquare board`` prints: each session named
    as asq's left pane names its agent (#140) — for a person, a text board of its own
    (:func:`_human_board`, B1 #14); for an agent (:func:`read_by_an_agent`), the
    ``<aisquare-team>`` block it always read there, byte for byte. Without ``names``, as an
    agent reads it through MCP: the same block, each session by its short id and role, which
    ``--as`` takes."""
    from aisquare.services import claude_accounts as accounts_service  # lazy: no import cycle

    if names is not None and not read_by_an_agent():
        return _human_board(
            project,
            sessions,
            tasks,
            events,
            names=names,
            labels=accounts_service.slot_labels,
            links=_link_marks(project.id),
            standing=_standing(sessions),
            whose=_whose(project, sessions),
        )
    return _render_board(
        project,
        sessions,
        tasks,
        events,
        me=None,
        labels=accounts_service.slot_labels,
        links=_link_marks(project.id),
        names=names,
        standing=_standing(sessions),
        whose=_whose(project, sessions),
    )


def _whose(
    project: ProjectInfo, sessions: Sequence[TeamSession]
) -> Mapping[str, str | None] | None:
    """Each session's manager (``managers.of_sessions``), ``None`` where the board says nobody's:
    in a project with one, or when the store cannot be read."""
    try:
        return managers_service.of_sessions(project.id, [session.id for session in sessions])
    except Exception:
        _log.debug("could not read whose the board's agents are", exc_info=True)
        return None


def _its_manager(session: TeamSession, whose: Mapping[str, str | None] | None) -> str:
    """``manager docs``, for an agent of one of several managers; nothing for a manager, nor for
    who talks to all of them."""
    if not whose or base_role(session.role) in (managers_service.MANAGER, BOSSMAN):
        return ""
    name = whose.get(session.id, "")
    return "no manager" if name is None else f"manager {name}" if name else ""


def _standing(sessions: Sequence[TeamSession]) -> frozenset[str]:
    """:func:`standing_by` for a board read without a store session; none when the store
    cannot be read, so a board that read its sessions still prints. No store opens while every
    live session is fresh."""
    now = _now()
    if all(present(session, now) for session in sessions if session.ended_at is None):
        return frozenset()
    try:
        with store_session() as store:
            return standing_by(store, sessions, now=now)
    except Exception:
        _log.debug("could not read the board's standby marks", exc_info=True)
        return frozenset()


def words_at_a_shell(as_session: str | None, *texts: str | None) -> AbstractContextManager[None]:
    """``texts`` as the words of whoever runs this command: a person's own
    (``core.prompt_origin.persons_words``), unless an agent runs it or it is run as a session
    (``--as``)."""
    from aisquare.core import prompt_origin  # lazy, as read_by_an_agent's

    by_an_agent = as_session is not None or read_by_an_agent()
    return prompt_origin.persons_words(*(() if by_an_agent else texts))


def read_by_an_agent() -> bool:
    """Whether what this process prints is read by an agent: a command a sandboxed agent's
    broker runs for it (:func:`brokered`), or one run inside an agent — a fleet window, a
    process Claude Code started, a Codex tool shell (``core.prompt_origin.origin_sender``, the
    rule a ``fleet tell``'s origin is told by). The protocol sends agents to ``aisquare
    board``, and what they read there stays the ``<aisquare-team>`` block (B1 #14)."""
    from aisquare.core import prompt_origin  # lazy: read once per board command

    return brokered() or prompt_origin.origin_sender() != prompt_origin.HUMAN


#: A session's state in words, as the boards a person reads write it: the text board here,
#: and beside the sidebar's mark in the TUI's team block (``cli.watch.state_chip``).
STATE_WORDS: Final = {
    "working": "working",
    "waiting": "waiting for input",
    "attention": "NEEDS YOU",
    "limited": "limited",
    "switching": "switching accounts",
}
#: A task's status as the human board words it.
_HUMAN_STATUS: Final = {
    "todo": "to do",
    "doing": "doing",
    "review": "in review",
    "blocked": "blocked",
    "done": "done",
}
#: The widest a name column grows on the human board: a longer name pushes its row only.
_HUMAN_NAME_CELLS: Final = 24


def _padded(text: str, cells: int) -> str:
    """``text`` padded to ``cells`` terminal cells: a name with an emoji or a wide character
    in it takes two cells a character, where ``str.ljust`` counts one."""
    from rich.cells import cell_len  # lazy: a person's board alone measures, never a hook

    return text + " " * max(0, cells - cell_len(text))


def _off_ladder(session: TeamSession) -> bool:
    """Whether ``session``'s model is off its role's ladder and none the owner chose (#16)."""
    if not session.model:
        return False
    role = base_role(session.role)
    if not harness.model_mismatch(role, session.model, agent=session.agent):
        return False
    return bool(
        harness.model_mismatch(
            role,
            session.model,
            agent=session.agent,
            chosen=model_memory.chosen_models(session),
        )
    )


def _human_board(
    project: ProjectInfo,
    sessions: list[TeamSession],
    tasks: list[TeamTask],
    events: list[TeamEvent],
    *,
    names: Mapping[str, str],
    labels: Mapping[int, str] | Callable[[], Mapping[int, str]] | None,
    links: Mapping[str, str] | None,
    standing: Collection[str] = frozenset(),
    whose: Mapping[str, str | None] | None = None,
) -> str:
    """``aisquare board`` for a person (B1 #14): a title, then the team, the open tasks and the
    recent updates, each a section under a plain heading, in columns — no ``<aisquare-team>``
    block, which is how an agent's board is fenced in its prompt.

    One row per agent: its name (``names``), its state in words, its account once several are
    in play, its model, its persona, how long ago it was seen (``(stale)`` past
    :data:`_STALE_AFTER`, ``(on standby)`` for one in ``standing``, :func:`standing_by`) and its
    focus. A task by its
    number, its status in words, its title, who has it, what it waits on and its link mark.
    With several managers (``whose``, :func:`_whose`), each task and agent also says whose it is.
    An update by its time, dated when it is not today's (``core.event_time``), then the line the
    agents' text writes for it, named (:func:`event_line`); a text of several lines keeps them,
    under the first.
    """
    from rich.cells import cell_len  # lazy: a person's board alone measures, never a hook

    now = _now()
    numbers = {t.id: t.number for t in tasks if t.number is not None}
    lines = [f"{PRODUCT_NAME} board — {project.root.name or project.id}", ""]
    live = [s for s in sessions if s.ended_at is None]
    accounts = len({s.account for s in live if s.account})
    if callable(labels):
        labels = labels() if accounts > 1 else None
    if live:
        lines.append(f"team — {len(live)} live")
        shown = {s.id: names.get(s.id) or board_name(s) for s in live}
        name_cells = min(_HUMAN_NAME_CELLS, max(cell_len(name) for name in shown.values()))
        state_cells = max(cell_len(STATE_WORDS.get(s.state, s.state)) for s in live)
        for session in live:
            its = _its_manager(session, whose)
            facts: list[str] = [its] if its else []
            label = account_label(session.account, labels)
            if label and accounts > 1:
                facts.append(label)
            if session.model:
                facts.append(
                    f"{session.model} ⚠ off-ladder" if _off_ladder(session) else session.model
                )
            if session.persona:
                facts.append(f"persona {session.persona}")
            seen = f"{age_text(session.last_seen_at, now)} ago"
            if not present(session, now, standing):
                seen += f" {STALE_MARK}"
            elif session.id in standing:
                seen += f" {STANDBY_MARK}"
            facts.append(seen)
            if session.focus:
                facts.append(f"focus: {' '.join(session.focus.split())}")
            state = STATE_WORDS.get(session.state, session.state)
            lines.append(
                f"  {_padded(shown[session.id], name_cells)}  {_padded(state, state_cells)}  "
                + " · ".join(facts)
            )
    else:
        lines.append("team — nobody live right now")
    open_tasks = [t for t in tasks if t.status in ("todo", "doing", "review", "blocked")]
    if tasks:
        counts = " · ".join(
            f"{sum(1 for t in tasks if t.status == status)} {_HUMAN_STATUS[status]}"
            for status in ("todo", "doing", "review", "blocked", "done")
            if any(t.status == status for t in tasks)
        )
        lines += ["", f"tasks — {counts}"]
        statuses = {t.id: t.status for t in tasks}
        listed = open_tasks[:_BOARD_TASKS]
        marks = [f"#{t.number}" if t.number is not None else t.id for t in listed]
        mark_cells = max((len(mark) for mark in marks), default=0)
        status_cells = max((len(_HUMAN_STATUS[t.status]) for t in listed), default=0)
        owners = [managers_service.whose(t.manager) if whose is not None else "" for t in listed]
        owner_cells = max((len(owner) for owner in owners), default=0)
        for task, mark, owner in zip(listed, marks, owners, strict=True):
            row = f"  {mark:<{mark_cells}}  {_HUMAN_STATUS[task.status]:<{status_cells}}  "
            if owner_cells:
                row += f"{owner:<{owner_cells}}  "
            row += task.title
            if task.claimed_by:
                row += f" — {names.get(task.claimed_by) or short_id(task.claimed_by)}"
            waiting = unmet_needs(task, statuses)
            if waiting:
                row += " ⧗ waits on " + ", ".join(
                    f"#{numbers[need]}" if need in numbers else need[-8:] for need in waiting
                )
            if links and task.id in links:
                row += f" {links[task.id]}"
            lines.append(row)
        if len(open_tasks) > _BOARD_TASKS:
            # A person's: the command at a shell, as every hint a person reads (R13a).
            more = prog.shell_advice(f" — `{prog.word()} task list`")
            lines.append(f"  … {len(open_tasks) - _BOARD_TASKS} more{more}")
    if events:
        lines += ["", "recent updates"]
        roles = {s.id: s.role for s in sessions}
        stamps = [event_time.stamp(event.created_at, now=now) for event in events]
        stamp_cells = max(len(stamp) for stamp in stamps)
        under = " " * (2 + stamp_cells + 2)
        for event, stamp in zip(events, stamps, strict=True):
            first, *rest = event_line(event, roles, numbers, names).split("\n")
            lines.append(f"  {stamp:>{stamp_cells}}  {first}")
            lines.extend(f"{under}{line}" for line in rest)
    return "\n".join(lines)


def _render_board(
    project: ProjectInfo,
    sessions: list[TeamSession],
    tasks: list[TeamTask],
    events: list[TeamEvent],
    *,
    me: TeamSession | None,
    assigned: Assignment | None = None,
    briefing: bool = False,
    persona_note: str | None = None,
    labels: Mapping[int, str] | Callable[[], Mapping[int, str]] | None = None,
    fleet: ProjectInfo | None = None,
    cwd: Path | None = None,
    links: Mapping[str, str] | None = None,
    names: Mapping[str, str] | None = None,
    authors: Mapping[str, str] | None = None,
    standing: Collection[str] = frozenset(),
    room: int = START_CAP,
    manager: str | None = None,
    whose: Mapping[str, str | None] | None = None,
) -> str:
    """The board as an agent reads it, and for ``me`` the protocol and its role's cycle, whose
    fleet commands name ``fleet`` (:func:`_cycle_project`). ``briefing`` is a session's first
    injection's alone — SessionStart's, or the prompt's that joins a session the board did not
    know (review of #201, R1-F3): it adds ``me``'s persona after the role cycle. Never on the
    board command, never on a later prompt, so no factual surface carries persona text
    (§3.1).
    ``persona_note`` is the one line saying why no attached persona was read. ``cwd`` is the
    session's directory, whose project's layer the persona comes from when ``fleet`` is
    ``None``. ``standing``: the sessions on standby (:func:`standing_by`), marked
    ``(on standby)`` where a quiet one is ``(stale)``. ``me``'s is at most ``room``
    (:func:`hook_size`): its assignment, the protocol and its cycle whole, then its persona,
    then the lists, each saying what it left out (:func:`_fit`). ``manager``: what ``me`` is
    called, when it is a manager of another name than the first's (its state file is by it).
    ``whose``: as for :func:`_human_board`. ``authors``: who wrote each event, for ``me``
    (:func:`_authors_of`)."""
    now = _now()
    numbers = {t.id: t.number for t in tasks if t.number is not None}
    lines = ["<aisquare-team>"]
    if me is not None:
        lines.append(
            f"You are team session {short_id(me.id)} (role: {me.role}) in "
            f"project {project.root.name or project.id}."
        )
        if assigned is not None:
            lines += _assignment_lines(assigned, me)
    live = [s for s in sessions if s.ended_at is None]
    accounts = len({s.account for s in live if s.account})
    if callable(labels):
        # Read only when a label is shown, as `watch` does: every SessionStart
        # read them — a store read and a directory scan — for a board on one
        # account, which prints none (review of the #205 fold, round 1).
        labels = labels() if accounts > 1 else None
    own_task = me is not None and _works_its_own(assigned, me)
    lists: list[_Cuttable] = []
    board_command = f" — `{prog.word()} board`"
    if live:
        rows: list[str] = []
        for session in live:
            stale = not present(session, now, standing)
            named = names.get(session.id) if names is not None else None
            parts = [f"  - {named}" if named else f"  - {short_id(session.id)} {session.role}"]
            if me is not None and session.id == me.id:
                parts.append("(you)")
            its = _its_manager(session, whose)
            if its:
                parts.append(f"({its})")
            label = account_label(session.account, labels)
            # Only worth the noise once several accounts are actually in play.
            if label and accounts > 1:
                parts.append(f"[{label}]")
            if session.model:
                parts.append(f"[{session.model}]")
                # base_role: a seat rides its role's ladder, so `coder1` on a
                # model outside the coder ladder is flagged like `coder` is.
                mismatch = harness.model_mismatch(
                    base_role(session.role), session.model, agent=session.agent
                )
                if mismatch:
                    # A model the owner chose for it (the pick, its spawn's args, its role's
                    # settings) is on no ladder and off none: asked only for a session off
                    # its role's ladder (#16, review of #441).
                    mismatch = harness.model_mismatch(
                        base_role(session.role),
                        session.model,
                        agent=session.agent,
                        chosen=model_memory.chosen_models(session),
                    )
                if mismatch:
                    parts.append("⚠ off-ladder")
            if session.persona:
                parts.append(f"persona:{session.persona}")
            if session.focus:
                focus = session.focus if me is None else _line_text(session.focus)
                parts.append(f"— focus: {focus}")
            parts.append(f"— {age_text(session.last_seen_at, now)} ago")
            if stale:
                parts.append(STALE_MARK)
            elif session.id in standing:
                parts.append(STANDBY_MARK)
            rows.append(" ".join(parts))
        if not own_task:
            lists.append(_Cuttable("sessions:", rows, board_command, rank=3))
    open_tasks = [t for t in tasks if t.status in ("todo", "doing", "review", "blocked")]
    if tasks:
        counts = ", ".join(
            f"{sum(1 for t in tasks if t.status == status)} {status}"
            for status in ("todo", "doing", "review", "blocked", "done")
            if any(t.status == status for t in tasks)
        )
        rows = []
        statuses = {t.id: t.status for t in tasks}
        for task in open_tasks[:_BOARD_TASKS]:
            holder = task.claimed_by
            claim = f" @{(names or {}).get(holder) or short_id(holder)}" if holder else ""
            waiting = unmet_needs(task, statuses)
            waits = (
                " ⧗ waits on "
                + ", ".join(
                    f"#{numbers[need]}" if need in numbers else need[-8:] for need in waiting
                )
                if waiting
                else ""
            )
            link = f" {links[task.id]}" if links and task.id in links else ""
            title = task.title if me is None else _line_text(task.title)
            owner = managers_service.whose(task.manager) if whose is not None else ""
            title = f"({owner}) {title}" if owner else title
            rows.append(f"  - {task_label(task)} [{task.status}{claim}] {title}{waits}{link}")
        more = max(len(open_tasks) - _BOARD_TASKS, 0)
        listed = f"`{prog.word()} task list`"
        if own_task:
            others = len(open_tasks) - 1
            lines.append(
                f"Other open tasks: {others} ({listed}). Teammates: `{prog.word()} board`."
            )
        else:
            lists.append(_Cuttable(f"tasks ({counts}):", rows, f" — {listed}", rank=1, more=more))
    if events:
        if me is None:  # the human board keeps every event's full text
            roles = {s.id: s.role for s in sessions}
            rows = [f"  - {event_line(event, roles, numbers, names)}" for event in events]
        else:
            authors = authors if authors is not None else authors_of(sessions)
            rows = [f"  - {short_line(event, authors, numbers)}" for event in events]
        lists.append(_Cuttable("recent updates:", rows, board_command, rank=2))
    if me is None:  # what `aisquare board` prints is no hook's: nothing of it is cut
        for one in lists:
            lines += [one.head, *one.lines, *one.pointer(0)]
        return "\n".join([*lines, "</aisquare-team>"])
    lead = _lead(sessions)
    tail = _protocol_lines(me, assigned=assigned, fleet=fleet, lead=lead, manager=manager)
    # The newline before the closing tag is no line's own, so counting it is the margin's.
    room -= _lines_size([*lines, *tail, "</aisquare-team>"])
    if briefing:
        persona = _persona_lines(
            me, persona_note, fleet, cwd, room=room - sum(one.least() for one in lists)
        )
        room -= _lines_size(persona)
        tail += persona
    return "\n".join([*lines, *_fit(lists, room), *tail, "</aisquare-team>"])


#: What of the board reaches an agent by itself, by its board context
#: (``AISQUARE_BOARD_CONTEXT``): what its protocol says of it, so none waits for a line that
#: will not come.
_REACHES: Final = {
    "all": "Teammates' updates reach you with each prompt, one line each (#seq …)",
    "relevant": (
        "Updates that concern you (your tasks, your name, decisions, what everyone is told) "
        "reach you with each prompt, one line each (#seq …)"
    ),
    "none": "Only notes sent to you reach you (#seq …), so you judge the change cold",
}
#: The roles that check what others wrote, receipts included: 17% of testers and 7% of
#: reviewers ran it, 1% of coders, no manager (MS1, 80 and 11 sessions).
_CHECK_RECEIPTS: Final = frozenset({"tester", "runner", "reviewer", "validator"})


def _protocol_lines(
    me: TeamSession,
    *,
    assigned: Assignment | None,
    fleet: ProjectInfo | None,
    lead: str = MANAGER_ROLE,
    manager: str | None = None,
) -> list[str]:
    """The protocol and ``me``'s role cycle: what a board (:func:`_render_board`) and a
    manager's start pack (:func:`_start_pack`) always say whole.

    Each rule once (MS1, #179): how to claim and finish is the cycle's to say, so the protocol
    says it only to a role with none (a plain agent, a session with no role). ``lead`` is whom
    a worker's questions and plans go to (:func:`_lead`)."""
    rlx = prog.word()
    sid = short_id(me.id)
    role = base_role(me.role)
    task = assigned.task if assigned is not None else None
    cycle = _role_cycle(me, fleet, task, lead=lead, manager=manager)
    reads = "all" if role == MANAGER_ROLE else orchestrator.board_context()
    lines = [
        f"Protocol: {_REACHES[reads]}; `{rlx} team show <seq>` prints one whole, `{rlx} board` "
        "the full board.",
        f'Share decisions and results: `{rlx} note "…" --as {sid}`, with `--task <n>` and '
        "`--to <label or role>` where they apply: that is how it reaches who needs it.",
    ]
    if not cycle:
        lines.append(
            f"Tasks are shared: claim before working (`{rlx} task claim <id> --as {sid}`), finish "
            f"with `{rlx} task done <id> --as {sid}`."
        )
    if role not in (MANAGER_ROLE, "planner"):  # whose cycles say it where they say `task add`
        lines.append(
            f"Re-adding an open task (`{rlx} task add`) changes nothing; a done or dropped one's "
            "title adds a new task."
        )
    if role in _CHECK_RECEIPTS:
        lines.append(f"Every ✓ prints a receipt (seq N): `{rlx} team verify <seq>` re-checks it.")
    return [*lines, *cycle]


def _lead(sessions: Iterable[TeamSession]) -> str:
    """Whom a worker's questions and plans go to: the manager, or a planner on a board that has
    one and no manager. Every worker was told "the planner"; in two weeks of fleets no note went
    to one, and 757 to the manager (MS1)."""
    roles = {base_role(session.role) for session in sessions if session.ended_at is None}
    return "planner" if "planner" in roles and MANAGER_ROLE not in roles else MANAGER_ROLE


def _persona_lines(
    me: TeamSession,
    persona_note: str | None,
    fleet: ProjectInfo | None,
    cwd: Path | None,
    *,
    room: int,
) -> list[str]:
    """A briefing's persona, in at most ``room`` (:func:`hook_size`): a body that does not fit
    ends with the command that prints it whole, then its closing tag and guard sentence, which
    always stay. A person writes a persona as long as they like."""
    lines: list[str] = []
    if me.persona:
        # The session's own project, whose layer the persona was checked against
        # at spawn and launch: the cycle's (its fleet row's, else its directory's
        # when registered), else the project ``cwd`` is in, asked only here: one git
        # call, which a session with no persona, or one whose cycle names its
        # project, never pays. Never the board's, the hub's under one (review of
        # #201, F1 and F6).
        lines = _persona_briefing(me.persona, fleet if fleet is not None else cwd)
        room -= _lines_size([persona_note]) if persona_note else 0
        if _lines_size(lines) > room and len(lines) > 3:
            opening, *body, closing, guard = lines
            rest = f"… the rest of it: `{prog.word()} persona show {me.persona}`"
            room -= _lines_size([opening, rest, closing, guard])
            kept: list[str] = []
            for line in body:
                room -= _lines_size([line])
                if room < 0:
                    break
                kept.append(line)
            lines = [opening, *kept, rest, closing, guard]
    if persona_note:
        lines.append(persona_note)
    return lines


# --- the manager's start pack (P1 WS-4, #281) ---------------------------------------------

_STATE_LEAST: Final = 600
"""What the pack sets aside for the state file before the open tasks take the room: its first
lines are the goal."""
_STATE_CLIP: Final = harness.STATE_FILE_MAX
"""How much of the state file the pack quotes, the length the manager cycle asks it to keep
(one number, review of #361); the rest is a pointer to the file."""
_RULES_CLIP: Final = 1_500
"""How much of the pack the rules index may take: one line per file, never its content."""
_PACK_QUESTIONS: Final = 5
"""How many unanswered questions the pack names, the newest."""
_QUESTION_LOOKBACK: Final = 200
"""How many of the board's latest events the unanswered questions are read from."""


def rules_dir(root: Path) -> Path:
    """A project's rules files: ``.aisquare/rules/*.md`` under its root, which a task
    contract cites by path (``task add --rules``) and the start pack indexes."""
    return root / ".aisquare" / "rules"


def _state_lines(
    project_id: str, now: datetime, room: int = START_CAP, manager: str | None = None
) -> list[str]:
    """The pack's resume section: ``project_id``'s manager's state file, clipped to ``room``
    (:func:`hook_size`) and :data:`_STATE_CLIP`, with its age; or where to write one; or why it
    was not read. Read through ``paths.read_manager_state``, below the home with no link
    followed, a regular file of a bounded size or nothing: a sandboxed manager may write its
    directory, and this runs outside any sandbox (#78 reopen). What it would not read is never
    quoted."""
    path = paths.manager_state_file(project_id, manager)
    try:
        read = paths.read_manager_state(project_id, manager)
    except FileNotFoundError:
        return [f"Resume: no state file yet: write one at {path} before you stop."]
    except OSError as exc:
        why = exc.strerror or type(exc).__name__
        return [
            f"Resume: your state file {path} was not read ({why}): write it there again, a "
            f"plain file of at most {harness.STATE_FILE_MAX:,} chars, before you stop."
        ]
    text = read.data.decode("utf-8", errors="replace").strip()
    written = datetime.fromtimestamp(read.info.st_mtime, tz=UTC)
    head = f"Resume: your state file {path} (written {age_text(written, now)} ago):"
    kept = text[:_STATE_CLIP].rstrip()
    if kept == text and _lines_size([head, text]) <= room:
        return [head, text or "(empty)"]

    def clipped(text: str) -> list[str]:
        return [
            head,
            text,
            f"… clipped at {len(text):,} chars; the rest is in {path}",
        ]

    over = _lines_size(clipped(kept)) - room
    if over > 0:
        # Cut in bytes, for what `room` counts; a character the cut halves is dropped.
        data = kept.encode("utf-8", "surrogatepass")
        kept = data[: max(len(data) - over, 0)].decode("utf-8", "ignore").rstrip()
    return clipped(kept)


def _rules_lists(root: Path) -> list[_Cuttable]:
    """The pack's rules index: ``.aisquare/rules/<name>.md — <first line>``, never content."""
    try:
        files = sorted(rules_dir(root).glob("*.md"))
    except OSError:
        files = []
    if not files:
        return []
    lines = []
    for path in files:
        try:
            first = next(
                (
                    ln.strip().lstrip("#").strip()
                    for ln in path.open(encoding="utf-8")
                    if ln.strip()
                ),
                "",
            )
        except (OSError, UnicodeDecodeError):
            first = ""
        lines.append(f"  - .aisquare/rules/{path.name}" + (f" — {first[:120]}" if first else ""))
    within = len(lines)
    while within and _lines_size(lines[:within]) > _RULES_CLIP:
        within -= 1
    return [
        _Cuttable(
            "rules (cite by path; read one when a task needs it):",
            lines[:within],
            f" in {rules_dir(root)}",
            rank=3,
            more=len(lines) - within,
        )
    ]


def _parent_briefing(store: ContextStore, project_id: str) -> list[str]:
    """A parent manager's block in its start pack (P2-W6, #199): its groups, members and
    the delegation verbs, at most 600 chars; nothing for a project that parents none."""
    from aisquare.services import parent as parent_service

    try:
        return parent_service.briefing(store, project_id)
    except Exception:  # the pack goes out without it
        return []


def _unanswered(events: Sequence[TeamEvent], authors: Mapping[str, str]) -> list[TeamEvent]:
    """The newest :data:`_PACK_QUESTIONS` questions nobody has answered: no later event is
    addressed to the asker (its label or role), and the asker has not written again since."""
    answered: set[str] = set()  # authors since addressed, or who wrote again
    open_: list[TeamEvent] = []
    for event in sorted(events, key=lambda e: e.seq, reverse=True):
        author = event.session_id or ""
        if event.kind == "question" and author not in answered and len(open_) < _PACK_QUESTIONS:
            open_.append(event)
        if author:
            answered.add(author)
        addressed = (event.to_role or "").strip().lower()
        if addressed:
            answered.update(sid for sid, n in authors.items() if n.strip().lower() == addressed)
    return sorted(open_, key=lambda e: e.seq)


def _start_pack(
    store: ContextStore,
    project: ProjectInfo,
    me: TeamSession,
    *,
    assigned: Assignment | None,
    persona_note: str | None,
    fleet: ProjectInfo | None,
    cwd: Path | None,
    room: int = START_CAP,
    named: FleetAgent | None = None,
) -> str:
    """A manager's context at every SessionStart, in place of the plain board: at most ``room``
    (:func:`hook_size`), what :data:`START_CAP` leaves it (P1 WS-4, #281). It was 20,000
    characters, twice what Claude Code shows of a hook's output, so a full pack reached a
    manager as a 2 KB preview (RM1).

    In the order a manager needs them, what is said whole first: its assignment, the protocol
    and its cycle; its group, when it parents one; how many wake events wait past its cursor;
    its persona. Then what gives way, each saying how much was left out and the command that
    shows it (:func:`_fit`): the newest unanswered questions, EVERY open task as one line (the
    board stops at :data:`_BOARD_TASKS`), the live agents with their task and account, and the
    project's ``.aisquare/rules/*.md`` by path and first line. Last, its state file
    (:func:`paths.manager_state_file`) in the room left, :data:`_STATE_LEAST` of it at least:
    the one part the manager can read whole with one command.

    One of several managers (``services.managers``) is told so first, with its brief, and shown
    its own tasks and agents and what is on the project board. ``named``: the row its window
    names.
    """
    now = _now()
    home = fleet or project
    row = named or store.fleet_agent_for_session(me.id)
    seat = managers_service.seat_of(store, me.id, row=row)
    name = managers_service.name_of(row)
    tasks = store.team_tasks(project.id)
    sessions = store.team_sessions(project.id)
    agents = store.fleet_agents(home.id, live_only=True)
    if seat is not None:
        tasks = [task for task in tasks if seat.sees(task.manager)]
        agents = [agent for agent in agents if seat.sees(agent.manager)]
    numbers = {t.id: t.number for t in tasks if t.number is not None}
    labels = {a.session_id: a.label for a in agents if a.session_id}
    authors = {**_authors_of(store, project.id, None, sessions), **labels}
    pack = [
        "<aisquare-team>",
        f"You are team session {short_id(me.id)} (role: {me.role}) in "
        f"project {project.root.name or project.id}. This is your start pack: your state, "
        "every open item and the rules, in place of the board.",
    ]
    if assigned is not None:
        pack += _assignment_lines(assigned, me)
    if seat is not None and seat.others:
        pack += _several_lines(store, home, me, seat)
    pack += _wrapping_lines(store, home.id, me, name)
    cycle = _protocol_lines(me, assigned=assigned, fleet=fleet, manager=name)
    pack += cycle
    pack += _parent_briefing(store, home.id)
    pack.append(_pending_line(store, project, me))
    lists = [
        *(_shared_lists(store, project, authors, numbers) if seat and seat.others else ()),
        *_question_lists(store, project, authors, numbers, seat.reads if seat else None),
        *_task_lists(tasks, numbers, labels, _link_marks(project.id, store)),
        *_agent_lists(home, me, agents, sessions, numbers),
        *_rules_lists(home.root),
    ]
    least = _STATE_LEAST + sum(one.least() for one in lists)
    for words in harness.GIVES_WAY:
        # Full to the last line that gives way: first goes the one on what rlx does by itself.
        # Its own line only: a brief may quote the same question.
        if _lines_size([*pack, "</aisquare-team>"]) + least > room:
            gone = [line for line in cycle if words in line]
            pack = [line for line in pack if line not in gone]
    room -= _lines_size([*pack, "</aisquare-team>"])
    persona = _persona_lines(
        me,
        persona_note,
        fleet,
        cwd,
        room=room - least,
    )
    room -= _lines_size(persona)
    shown = _fit(lists, room - _STATE_LEAST)
    state = _state_lines(home.id, now, room - _lines_size(shown), name)
    return "\n".join([*pack, *persona, *shown, *state, "</aisquare-team>"])


def _bossmans_pack(
    store: ContextStore,
    project: ProjectInfo,
    me: TeamSession,
    *,
    persona_note: str | None,
    fleet: ProjectInfo | None,
    cwd: Path | None,
    room: int = START_CAP,
) -> str:
    """Bossman's context at every SessionStart (``services.bossman``), in at most ``room``: the
    managers it talks to, with what each works on and has running, its cycle, and the open tasks
    by whose they are. Of the board's news it is given none: it asks when its person does."""
    home = fleet or project
    boards = store.manager_boards(home.id)
    agents = store.fleet_agents(home.id, live_only=True)
    live = {s.id: s for s in store.team_sessions(project.id) if s.ended_at is None}
    tasks = [task for task in store.team_tasks(project.id) if task.status not in CLOSED_STATUSES]
    managers = []
    for board in boards:
        seat = next((a for a in agents if managers_service.name_of(a) == board.name), None)
        session = live.get(seat.session_id or "") if seat is not None else None
        up = "not running" if seat is None else session.state if session is not None else "starting"
        its = ", ".join(a.label for a in agents if a.manager == board.name and not a.is_manager)
        count = sum(task.manager == board.name for task in tasks)
        managers.append(
            f"  - {board.name}: {board.work or 'what no other manager has'} · {up} · "
            f"{count} open task{'' if count == 1 else 's'} · agents: {its or 'none'}"
            + (" · wraps up" if board.wrapping_since is not None else "")
        )
    pack = [
        "<aisquare-team>",
        f"You are {BOSSMAN} (team session {short_id(me.id)}) in project "
        f"{project.root.name or project.id}: you talk to its managers for the person who writes "
        "to you.",
        "The managers, all equal, and what each works on:",
        *managers,
        *_role_cycle(me, fleet),
    ]
    labels = {a.session_id: a.label for a in agents if a.session_id}
    lines = []
    for task in tasks:
        holder = (
            f" @{labels.get(task.claimed_by) or short_id(task.claimed_by)}"
            if (task.claimed_by)
            else ""
        )
        whose = managers_service.whose(task.manager)
        ref = f"#{task.number}" if task.number is not None else task.id
        lines.append(
            f"  - {ref} [{task.status}{holder}] {task.title}" + (f" ({whose})" * bool(whose))
        )
    listed = _Cuttable("open tasks:", lines, f" — `{prog.word()} task list`", rank=0)
    room -= _lines_size([*pack, "</aisquare-team>"])
    persona = _persona_lines(me, persona_note, fleet, cwd, room=room - listed.least())
    shown = _fit([listed], room - _lines_size(persona)) if lines else ["open tasks: none"]
    return "\n".join([*pack, *persona, *shown, "</aisquare-team>"])


def _wrapping_lines(
    store: ContextStore, project_id: str, me: TeamSession, name: str | None
) -> list[str]:
    """What a manager that a person told to wrap up is told of it at each start (MM1)."""
    mine = next((b for b in store.manager_boards(project_id) if b.name == name), None)
    if mine is None or mine.wrapping_since is None:
        return []
    from aisquare.services import wrap_up  # lazy: it imports this module

    return wrap_up.start_pack_lines(store, mine, me.id)


def _several_lines(
    store: ContextStore, project: ProjectInfo, me: TeamSession, seat: managers_service.Seat
) -> list[str]:
    """What one of several managers is told of the others, and of what is its own (MM1)."""
    rlx = prog.word()
    sid = short_id(me.id)
    others = ", ".join(seat.others)
    said = [
        f"You are {seat.name}, one of {len(seat.others) + 1} managers of this project, all equal "
        f"(the {'others' if len(seat.others) > 1 else 'other'}: {others}). Your tasks and agents "
        "are yours alone, and so are theirs: never stop, restart or give work to another "
        "manager's agent, nor take its tasks. Ask that manager.",
        f'Reach one: `{rlx} note "…" --to <name> --as {sid}`; all: `--to managers`. What you post '
        "with `--to` nobody stays on your own board. A task on the project board is no one's "
        "until a person or a manager takes it.",
    ]
    mine = next((b for b in store.manager_boards(project.id) if b.name == seat.name), None)
    brief = mine.brief if mine is not None else None
    if brief:
        shown = _first_part(brief)
        said.append(f"Your part, as the person who added you put it: {shown}")
        if shown != brief:
            rest = project_service.fleet_command("brief", project, seat.name)
            said.append(f"That is only the first part of it: `{rest}` prints it all.")
    link = managers_service.split_link(project, mine) if mine is not None else None
    if link is not None:
        said.append(f"{link}.")
    return said


_BRIEF_SHOWN: Final = 1_500
"""How much of its brief a manager's start pack shows, by :func:`hook_size`: the pack has its
open items and its state to show too, and the whole is one command away (``fleet brief``)."""


def _first_part(brief: str) -> str:
    """``brief``, or its first :data:`_BRIEF_SHOWN`, cut at the end of a line or a word."""
    if hook_size(brief) <= _BRIEF_SHOWN:
        return brief
    room = brief.encode("utf-8", "surrogatepass")[:_BRIEF_SHOWN].decode("utf-8", "ignore")
    cut = next((at for mark in ("\n", " ") if (at := room.rfind(mark)) > len(room) // 2), None)
    return room[:cut].rstrip() + " …"


_SHARED_DECISIONS: Final = 12
"""How many of the project board's decisions a manager's start pack shows, the newest."""


def _shared_lists(
    store: ContextStore,
    project: ProjectInfo,
    authors: Mapping[str, str],
    numbers: Mapping[str, int],
) -> list[_Cuttable]:
    """The start pack's decisions of the board several managers share (MM1): what holds for the
    whole project is said there once, and each of them starts with it."""
    shared = managers_service.PROJECT_BOARD
    found = store.filtered_events(
        project.id, kind="decision", managers=(shared,), limit=_SHARED_DECISIONS
    )
    lines = [
        f"  - {short_line(event, authors, numbers)}" for event in found if event.manager == shared
    ]
    if not lines:
        return []
    more = f" — `{prog.word()} team log --kind decision`"
    return [_Cuttable("decisions for the whole project (the project board):", lines, more, rank=0)]


def _question_lists(
    store: ContextStore,
    project: ProjectInfo,
    authors: Mapping[str, str],
    numbers: Mapping[str, int],
    managers: Collection[str] | None = None,
) -> list[_Cuttable]:
    """The start pack's unanswered questions: the first to take its room."""
    asked = _unanswered(
        store.recent_events(
            project.id,
            exclude_kinds=HUMAN_BOARD_KINDS,
            managers=managers,
            limit=_QUESTION_LOOKBACK,
        ),
        authors,
    )
    if not asked:
        return []
    lines = [f"  - {short_line(event, authors, numbers)}" for event in asked]
    return [_Cuttable("unanswered questions:", lines, f" — `{prog.word()} board`", rank=0)]


def _pending_line(store: ContextStore, project: ProjectInfo, me: TeamSession) -> str:
    """How many wake events wait past the manager's cursor."""
    standby = standby_of(store, me)
    seat = managers_service.seat_of(store, me.id)
    pending = sum(
        manager_wakes(store, event, me, standby, seat)
        for event in store.events_since(
            project.id,
            me.cursor,
            exclude_session=me.id,
            managers=seat.reads if seat is not None else None,
            closed_boards=False,
            limit=500,
        )
    )
    return f"wake events pending past your cursor: {pending}"


def _agent_lists(
    home: ProjectInfo,
    me: TeamSession,
    agents: Sequence[FleetAgent],
    sessions: Sequence[TeamSession],
    numbers: Mapping[str, int],
) -> list[_Cuttable]:
    """The start pack's live agents, one line each, with their task and account."""
    live = {s.id: s for s in sessions if s.ended_at is None}
    lines = []
    for agent in agents:
        if agent.session_id == me.id:
            continue
        session = live.get(agent.session_id or "")
        state = session.state if session is not None else "starting"
        number = numbers.get(agent.task_id) if agent.task_id else None
        on = f" #{number}" if number is not None else ""
        slot = f" [account {agent.account_slot}]" if agent.account_slot is not None else ""
        lines.append(f"  - {agent.label} {agent.role} {state}{on}{slot}")
    if not lines:
        return []
    listed = project_service.fleet_command("ls", home)
    return [_Cuttable("live agents:", lines, f" — `{listed}`", rank=2)]


def _task_lists(
    tasks: Sequence[TeamTask],
    numbers: Mapping[str, int],
    labels: Mapping[str, str],
    links: Mapping[str, str] | None = None,
) -> list[_Cuttable]:
    """Every open task, one line each, ``#n [status @label] title ⧗ needs #m``: what takes the
    start pack's room first."""
    statuses = {t.id: t.status for t in tasks}
    open_tasks = [t for t in tasks if t.status in ("todo", "doing", "review", "blocked")]
    if not open_tasks:
        return [_Cuttable("open tasks: none", [], "", rank=1)]
    lines = []
    for task in open_tasks:
        holder = ""
        if task.claimed_by:
            holder = f" @{labels.get(task.claimed_by) or short_id(task.claimed_by)}"
        waiting = unmet_needs(task, statuses)
        waits = (
            " ⧗ needs " + ", ".join(f"#{numbers[n]}" if n in numbers else n[-8:] for n in waiting)
            if waiting
            else ""
        )
        link = f" {links[task.id]}" if links and task.id in links else ""
        title = _line_text(task.title)
        lines.append(f"  - {task_label(task)} [{task.status}{holder}] {title}{waits}{link}")
    return [
        _Cuttable(
            f"open tasks ({len(open_tasks)} of {len(tasks)}):",
            lines,
            f" open tasks — `{prog.word()} task list`",
            rank=1,
        )
    ]


# --- the fleet row: which SESSION is which AGENT ---------------------------------------
#
# ``fleet spawn --task`` records the task on a ``fleet_agent`` row and exports
# ``AISQUARE_FLEET_AGENT`` — the row's id — onto the agent's tmux window. The
# session-start hook reads it, joins the session to its row and briefs the agent
# on the task the row was spawned for (``_assignment_lines``); ``task next`` puts
# that task first. Three rules, written once here, that the whole section keeps:
#
# 1. THE ROW BELONGS TO A PROCESS, NOT TO A SESSION ID. Claude Code mints a new
#    session id for a ``/clear`` and keeps the process; a nested ``claude -p``
#    started from the agent's shell is a new process that inherits the same
#    variable. The name alone therefore proves nothing. What does: Claude Code
#    hands every hook the pid of the process that fired it (``CLAUDE_PID``), and
#    tmux knows the pid at the root of the row's pane (``#{pane_pid}``);
#    ``launch`` execs the agent, so for the pane's own agent the two are equal
#    and for a child they never are (``orchestrator.env_agent_pid``, measured
#    across a ``/clear`` on 2.1.272). A row bound to another session id is
#    ADOPTED — rebound, its claims moved — only by the pane's process, whatever
#    ``SessionStart`` source the caller reports: ``startup``, ``resume``, ``fork``
#    and ``compact`` are all things a child can say, and a source allowlist let
#    one take its parent's row and task (review of #135, finding 4). A row that
#    cannot be checked — no ``CLAUDE_PID``, tmux not answering — stays with the
#    session it has; only an UNBOUND row binds on first arrival then, because a
#    binary that could not be started on a chosen id has nothing better.
#    An agent that hands its hooks no pid of its own (Codex, whose ``CLAUDE_PID``
#    is whoever started the tmux server's: ``AgentCapabilities.pid_env``) is told
#    apart the other way round: Codex sets ``CODEX_THREAD_ID`` in the shells its
#    tools run in and never in its own hooks (``tool_shell_env``, measured on
#    0.162.1), so a hook that finds it is a nested ``codex exec``'s, and one that
#    does not is the agent ``launch`` started in the pane — a ``/clear`` (which
#    fires no ``SessionEnd`` for the thread it leaves), a ``/resume`` to an
#    earlier thread, the first start of a fresh hand-over's replacement.
# 2. A /CLEAR KEEPS THE CLAIMS. Claude Code fires ``SessionEnd(reason=clear)``
#    for the old id BEFORE ``SessionStart(source=clear)`` for the new one, so
#    the end hook — when the pane's process is the one clearing — retires the
#    presence and leaves the claims where they are, and the start hook moves
#    them onto the new id together with the row, in one transaction. A looper's
#    ``task next --claim`` in the gap finds the task still ``doing`` under a live
#    lease. Every other end releases, as it always did (finding 1). The hand-off
#    proves the process twice, in two hook processes; when tmux fails the second
#    proof the claims sit on the ended id, so the bind is TRIED AGAIN at every
#    prompt of a session under a fleet window that no row is bound to
#    (``_late_assignment``), and a row that ENDS — ``fleet stop``, ``fleet
#    reap`` — releases whatever its session still holds (``release_agent_claims``):
#    parked claims never outlive the row they were parked for (second round,
#    finding 5).
# 3. AN ASSIGNMENT ENDS WITH ITS TASK. Once the task is done or dropped the rows
#    spawned for it forget it (``retire_fleet_assignments``, from ``_finish_task``
#    and, for rows that predate the rule, from the briefing itself): a later
#    session start is not briefed on finished work, and a reopened task claimed
#    by someone else is not read as an order to stand down (finding 5).
# 4. THE ROW IS FOUND WHATEVER THE BOARD. Under ``AISQUARE_TEAM_HUB`` a session is
#    on the hub's board and its row in the project it was spawned into, so no
#    lookup of a row filters by the board (docs/fleet.md, "Under a hub: one
#    board, many fleet projects"). Filtered, a hub agent's ``SessionEnd`` found no
#    row, and its hand-over or ``/clear`` released the claims its next id was to
#    inherit (review of #259, round 24, 1/6). Only a task is the board's.
#
# Two doors read the row: the briefing — the session-start hook, and the
# heartbeat's first-prompt board for a session that arrived before the
# orchestrator was switched on, which binds too — and ``task next``. Both fail
# open: an unreadable row costs the assignment block or the preference, never
# the board and never the work loop.


def _named_fleet_row(store: ContextStore) -> FleetAgent | None:
    """The live fleet row ``AISQUARE_FLEET_AGENT`` names, in whichever project it is; free
    to raise.

    The variable names a row; it does not prove the reader IS that row's agent
    (rule 1). Binding on the name goes through :func:`_adopt`; ``task next``
    reads it for the order alone (:func:`_fleet_row_hint`). A GLOB on the id, so a hook
    reads it once (:func:`_hook_named_row`) and hands it to the assignment and the cycle's
    project, which each read it again (review of #259, round 23).
    """
    agent_id = orchestrator.env_fleet_agent()
    if agent_id is None:
        return None
    try:
        agent = store.get_fleet_agent(agent_id)
    except AmbiguousIdError:
        return None
    if agent is None or agent.ended_at is not None:
        return None
    return agent


def _hook_named_row(store: ContextStore) -> FleetAgent | None:
    """:func:`_named_fleet_row` for a hook, fail-open: a row that cannot be read costs the
    assignment and the cycle's project, never the board, and is logged."""
    try:
        return _named_fleet_row(store)
    except Exception as exc:
        _log.warning(
            "the fleet row AISQUARE_FLEET_AGENT names could not be read, so this session "
            "has none (%s: %s)",
            type(exc).__name__,
            exc,
        )
        return None


def _fleet_row(
    store: ContextStore,
    session_id: str,
    *,
    named: FleetAgent | None,
    allow_unbound: bool,
) -> FleetAgent | None:
    """The live fleet row for a session: the ONE lookup both doors make, free to raise.

    The row ``AISQUARE_FLEET_AGENT`` names (:func:`_named_fleet_row`), when it
    records this session; otherwise the row bound to the session, if any. In any project:
    under a hub the session's board is another (rule 4). With
    ``allow_unbound`` the named row is returned whoever it records, because that
    is how a session comes to be bound: the briefing hands it to :func:`_adopt`,
    which decides. Nothing else may take it on the name alone.

    The briefing and ``task next`` each spelled this lookup out, with different
    rules on purpose. Three review rounds of #116 running, a guard landed in one
    copy and not the other: the session-identity check, the ended-row check,
    the fail-open ``try`` (review of #116). With one lookup, the next guard has
    one place to go.

    ``named`` is what :func:`_named_fleet_row` read, whatever its project: a hook reads it
    once for the assignment and the cycle's project both.
    """
    if named is not None and (allow_unbound or named.session_id == session_id):
        return named
    return store.fleet_agent_for_session(session_id)


def _fleet_row_for(
    store: ContextStore, session_id: str, *, named: FleetAgent | EllipsisType | None = ...
) -> FleetAgent | None:
    """The live fleet row a session *is* — the row already bound to that session.

    The name in the environment is accepted only when the row it names records
    this very session; otherwise the row bound to the session, if any
    (:func:`_fleet_row`). So a session that never went through the hook —
    ``task next --as coder-1`` from the manager's shell, say — still resolves the
    same row as the pane itself, and a nested child, which inherits the variable,
    resolves nothing (its ``task next`` claimed its parent's task through the
    name alone in review round 2 of #116). Fail-open: which task comes first is
    a preference, and an unreadable row must not take ``task next`` down with it
    — but it is logged: swallowed silently, a regression here (a renamed store
    method, a migrated column) put every spawned agent back on oldest-first with
    nothing anywhere saying the preference had stopped working (review of #116,
    round 5). ``named`` is the row a hook has read already (:func:`_hook_named_row`); left
    out, it is read here.
    """
    try:
        if named is ...:
            named = _named_fleet_row(store)
        return _fleet_row(store, session_id, named=named, allow_unbound=False)
    except Exception as exc:
        _log.warning(
            "the fleet row of session %s could not be read, so it has none (%s: %s)",
            session_id,
            type(exc).__name__,
            exc,
        )
        return None


def _fleet_row_hint(
    store: ContextStore, session: TeamSession | None, *, claim: bool
) -> FleetAgent | None:
    """The row whose task ``task next`` should put first — for the ORDER, never for a claim.

    A session bound to a row is that row. Without one — no session at all (the
    plain ``task next --status review`` of a cycle typed by hand), or a session
    no row is bound to (an MCP server's virtual ``mcp:`` session, whose process
    is the agent's own child; a session whose own server acts as it is the
    session, and bound as any other) — the window's variable still says which row this
    process works under, and for the order that is enough: the worst a misread
    costs is a nested child being shown its parent's task first, which it may
    not claim anyway. Two testers spawned for two review tasks were both handed
    the older one, because the cycle passed no session and nothing else was
    consulted (review of #135, finding 11). A CLAIM is not taken on the name
    alone: that is identity, and the variable is inherited, so it keeps needing
    a session the row is bound to. The row is found in any project (rule 4): the
    board is asked for the task, by ``store.next_task``, which prefers it among the
    board's own.
    """
    if session is not None:
        row = _fleet_row_for(store, session.id)
        if row is not None:
            return row
    if claim:
        return None
    try:
        return _named_fleet_row(store)
    except Exception as exc:  # the order is a preference: logged, as in _fleet_row_for
        _log.warning(
            "the fleet row AISQUARE_FLEET_AGENT names could not be read, so task next "
            "hands out the oldest task first (%s: %s)",
            type(exc).__name__,
            exc,
        )
        return None


def _pane_holds(agent: FleetAgent, session_agent: str | None) -> bool | None:
    """Whether the process running this hook is the one in ``agent``'s pane (rule 1).

    ``session_agent`` is the agent whose hook this is (the session's ``agent``), and
    the question is put in its terms: its pid, read from the variable it hands its hooks
    (``AgentCapabilities.pid_env``) and compared with the pane's; or, for an agent that
    marks its tools' shells instead (``tool_shell_env``), whether this hook runs under
    one (``agent_sessions.own_process``). A session of another agent than the row's is
    never the pane's own: a ``codex exec`` a Claude Code agent's tool runs carries no
    ``CODEX_THREAD_ID`` and the window's ``AISQUARE_FLEET_AGENT``, and took the row and
    its claims as Codex's own process (review r2 of #113, finding 1).

    ``None`` when it cannot be told: neither (a binary that exports no pid), a tmux
    that does not answer, a pane that is already gone, or a row no launch record places.
    Callers treat that as "not proven" — a bound row is not adopted on a guess, because
    the guess that was wrong here handed a parent's task to its child. The row's pane and
    its agent are the ones its launch record holds (``services.fleet.resolve_place``, the
    one resolver every tmux question about a row goes through), never the row's
    ``pane_id``, ``socket_path`` or ``agent``, which an agent's sandbox writes; the
    fleet's own server factory asks it, so a test's fake tmux is seen. Imported here
    because ``services.fleet`` imports this module the same lazy way.
    """
    from aisquare.services import fleet as fleet_service

    placement = fleet_service.resolve_place(agent)
    if not isinstance(placement, fleet_service.Placed):
        return None
    if (session_agent or DEFAULT_AGENT) != (placement.agent.agent or DEFAULT_AGENT):
        return False
    adapter = recorded_adapter(session_agent)
    if adapter is not None and adapter.capabilities.pid_env is None:
        return agent_sessions.own_process(adapter)
    pid = orchestrator.env_agent_pid(adapter.capabilities.pid_env if adapter else None)
    if pid is None:
        return None
    try:
        pane_pid = placement.pane.pid()
    except TmuxError:
        return None
    if pane_pid is None:
        return None
    return pane_pid == pid


def _adopt(store: ContextStore, agent: FleetAgent, session_id: str) -> bool:
    """Bind ``agent``'s row to ``session_id``; ``False`` when this session may not have it.

    The pane's own process always may (a ``/clear``, a compaction, a resume —
    whatever the source says); any other process never may; and when it cannot
    be told, only a row nobody is bound to yet is taken, on first arrival. The
    row and the claims of the session it leaves move in one store transaction
    (``adopt_fleet_agent_session``), which also refuses a row that ended, or was
    bound by somebody else, between the read and the write — ``fleet stop`` and
    this hook are different processes.
    """
    session = store.get_session(session_id)
    holds = _pane_holds(agent, session.agent if session is not None else None)
    if holds is False or (holds is None and agent.session_id is not None):
        return False
    lease = _now() + timedelta(minutes=orchestrator.lease_minutes())
    if not store.adopt_fleet_agent_session(agent.id, agent.session_id, session_id, lease):
        return False
    # The row's launch record takes the session this hook was handed (`core.launch_seal`):
    # what a replay resumes, never the session row an agent's sandbox can write.
    with suppress(Exception):
        launch_seal.adopted(agent.id, session_id)
    return True


def _handing_over_a_fleet_row(store: ContextStore, session: TeamSession) -> bool:
    """Whether ``session`` is a live fleet row's — the premise of parking its claims for the
    replacement. Fail-open towards RELEASING, like :func:`_clearing_its_own_pane`. The row
    in any project (rule 4): asked by the session's board, a hub agent had none."""
    try:
        return _fleet_row_for(store, session.id) is not None
    except Exception:
        return False


def _a_late_end(
    store: ContextStore, session: TeamSession
) -> Literal["parked", "predecessor"] | None:
    """What a ``SessionEnd`` is that landed after its row moved on (HM3), else ``None``.

    ``parked``: the row recorded against the session has ended, the fleet stopped it
    (``ended_by`` ``stopped``), paused it (``FleetAgent.paused_at``), or holds the
    hand-over's mark on its session, and the process ending runs in a window the fleet
    started for this session (:func:`_window_row_of`): the one it stopped, or an earlier
    one of the same session. A session the person runs again by hand once its row has
    ended (``claude --resume <id>``, ``claude -c`` in its worktree) carries no such
    window, and its end is theirs: it releases, as it did before HM3. Parked there, a
    claim it took stayed ``doing`` on an ended session that prune skips and nothing
    shows (review of #792, MAJOR 1). Each such end has dealt with the claims itself, in
    the store session that ended the row: a pause, by hand or for the home's move, keeps
    them; a hand-over (``fleet switch``, the restart of a running agent) keeps them for
    its replacement, the same id resumed or a fresh one that takes them over, and gives
    them back when none starts (``fleet._abandon_handover``); a plain ``fleet stop``
    released them. ``restart`` takes its mark back before it starts the replacement, so
    a late end in that gap is told by the row alone. A row a listing found ``died`` is
    not the fleet's doing, and its process's end still releases.

    ``predecessor``: the row is live on this id again, a resume that kept it, and the
    process running this hook is proven another than the one in its pane: its pid
    (:func:`_pane_holds`), or its window, which names an earlier row of this session
    (:func:`_from_an_earlier_window`). It is the end of the process that resume
    replaced, and the live session is not its to end.

    A window opened from other files of rlx (HM1) names a row that these do not have. Its
    process's end is ``parked`` while a restart that closes it holds the hand-over's mark, and a
    real end at any other time.

    Fail-open towards RELEASING, as the rest of this section: a row that cannot be read,
    or a process that cannot be told (tmux not answering, no window named), is an end
    like any other.
    """
    try:
        row = store.fleet_agent_of_session(session.id)
        if row is None:
            return None
        if row.ended_at is None:
            if _from_an_earlier_window(store, row, session.id):
                return "predecessor"
            return "predecessor" if _pane_holds(row, session.agent) is False else None
        if session.state == HANDOVER_STATE and _window_of_other_files(store):
            return "parked"
        if _window_row_of(store, session.id) is None:
            return None  # not a process the fleet started for this session: a real end
        if (
            row.ended_by == "stopped"
            or row.paused_at is not None
            or session.state == HANDOVER_STATE
        ):
            return "parked"
    except Exception:
        return None
    return None


def _from_an_earlier_window(store: ContextStore, live: FleetAgent, session_id: str) -> bool:
    """Whether this hook's window names an ENDED row of ``session_id`` other than ``live``.

    ``AISQUARE_FLEET_AGENT`` is the row a window was started for, and every process in it
    inherits it: the agent and its hooks. A resume starts a new row in a new window on the
    same session, so a hook that names the earlier row runs in the window that row had,
    the process the resume replaced. Asked first because it costs no tmux, and because it
    is the one proof an agent that hands its hooks no pid has (Codex: its hooks run
    outside any tool shell in either process, so :func:`_pane_holds` says ``True`` of
    both). Never read as a claim to a row (rule 1): it only spares a live session an end
    that is not its own, at worst until the row's own end releases."""
    earlier = _window_row_of(store, session_id)
    return earlier is not None and earlier.id != live.id and earlier.ended_at is not None


def _window_of_other_files(store: ContextStore) -> bool:
    """Whether this hook's window names a fleet row that these files of rlx do not have: it was
    opened from others, before the person went on from these (``home_mark.Mark.put_back``)."""
    named = orchestrator.env_fleet_agent()
    return named is not None and store.get_fleet_agent(named) is None


def _window_row_of(store: ContextStore, session_id: str) -> FleetAgent | None:
    """The fleet row this hook's window names (``AISQUARE_FLEET_AGENT``), when it is one
    recorded against ``session_id``, live or ended; else ``None``.

    Every window the fleet starts carries its row's id, and every process in it inherits
    it, the agent's hooks included: so a hook that names a row of its own session runs in
    a process the fleet started for that session. ANY row of it, not only the newest: a
    restart that resumes the session gives the agent a new row, and the process it
    stopped still names the earlier one. A process the person started by hand names none,
    or another session's row when it runs under another agent's window. The variable
    names a row; it does not prove the reader is that row's agent (rule 1), and it is
    read here only to tell an end the fleet caused from one it did not."""
    named = orchestrator.env_fleet_agent()
    if named is None:
        return None
    row = store.get_fleet_agent(named)
    return row if row is not None and row.session_id == session_id else None


def _clearing_its_own_pane(store: ContextStore, session: TeamSession) -> bool:
    """Whether ``session`` is a live fleet row's, ended by the process in that row's pane.

    The premise of rule 2: only then will the id that follows be able to adopt
    the row and the claims kept for it. A nested child clearing its own session
    is not (its pid is not the pane's), nor is a binary without ``CLAUDE_PID``,
    and both release as before. Fail-open towards RELEASING: an unreadable row
    must not leave claims parked on an id nothing will come back for. The row in any
    project, as for a hand-over (rule 4).
    """
    try:
        row = _fleet_row_for(store, session.id)
        return row is not None and _pane_holds(row, session.agent) is True
    except Exception:
        return False


class Assignment(NamedTuple):
    """The task a session was spawned for, with what the briefing has to decide on.

    ``mine`` — this session holds the claim — is the answer to "is this MY work
    in flight?", which the task alone cannot give across a ``/clear`` until the
    claim has been moved (rule 2). ``waiting_on`` is the unmet needs of a
    ``todo`` task; ``holder_gone`` says a ``doing`` task's holder is somebody
    else whose lease has run out. Both were missing, and the briefing told an
    agent to claim a task ``task next`` would have refused, and to stand down
    from one ``task claim`` would have handed it (review of #135, finding 12).
    """

    task: TeamTask
    mine: bool
    waiting_on: list[str]
    holder_gone: bool


def _assignment(
    store: ContextStore, session_id: str, project_id: str, *, named: FleetAgent | None
) -> Assignment | None:
    """The task this session was spawned for, joining the session to its fleet row.

    ``fleet spawn --task`` recorded the task on the ``fleet_agent`` row and named
    the label and branch after it, and set ``AISQUARE_FLEET_AGENT`` on the window
    — and that was where it stopped: the session inside received the generic
    board and its role's standing cycle, whose ``task next`` hands out the
    OLDEST ready task. A coder spawned for task B took task A; two coders
    spawned together raced for the same one; the manager ended up posting
    "you are coder-x, run task show …" notes by hand (observed 2026-09-10).

    Fail-open throughout: an unreadable row, a tmux that will not answer, a
    task that will not parse — each costs the assignment block, never the board.
    ``named`` is the row the window's variable names (:func:`_hook_named_row`).
    """
    try:
        return _resolve_assignment(store, session_id, project_id, named)
    except Exception:
        return None


_READS_ON = "reads-on:"


def reads_on(row_id: str, previous: str | None, *, back: str | None = None) -> None:
    """The agent of ``row_id`` takes the place of the one that ran as ``previous``, in a session
    of its own: what that one had not read of the notes to their label is its to read. And it is
    the agent of the row ``back``, started again: where that one ended before its session began,
    what it was to read is still unread. Never raises."""
    with suppress(Exception), store_session() as store:
        session = store.get_session(previous) if previous is not None else None
        left = store.get_meta(f"{_READS_ON}{back}") if back is not None else None
        read = [session.cursor] if session is not None else []
        if left is not None:
            read.append(int(left))
        if read:
            store.set_meta(f"{_READS_ON}{row_id}", str(min(read)))


def _behind_notes_to_its_row(
    store: ContextStore, session: TeamSession, *, began: bool
) -> TeamSession:
    """``session``, a new one, with its cursor before the notes to its fleet row's label
    filed since the row was spawned, so its first prompt's delta carries them; where it took
    another's place, those that one had not read (:func:`reads_on`), and ``began`` or not: the
    copy of a conversation says that it was resumed.

    A new session's cursor starts at the board's newest event, and a note to its label
    filed before its start was behind it: a ``fleet tell`` into a pane whose session had
    not started, a ``fleet spawn`` prompt its folder-trust dialog kept from being typed.
    No delta carried it, and the start's board showed it only while it was one of the
    last few events. Only this row's: a label is reused once its agent ends, and a
    ``/clear``'s session (not a new start) read what came before. The first is read
    oldest-first from the board's start, addressed to the label in the query: a window
    of the newest notes since the spawn lost the earliest on a busy board, the spawn's
    own prompt among them (review r4 of #113, finding 11). Fail-open: the cursor stays
    where it was.
    """
    try:
        row = store.fleet_agent_for_session(session.id)
        if row is None:
            return session
        read = store.get_meta(f"{_READS_ON}{row.id}")
        if read is None and not began:
            return session
        store.delete_meta(f"{_READS_ON}{row.id}")
        notes = store.filtered_events(
            session.project_id,
            since_iso=None if read is not None else row.created_at.isoformat(),
            since_seq=int(read or 0),
            kind="note",
            to_role=row.label,
            limit=1,
        )
        first = notes[0].seq if notes else None
        if first is None or first > session.cursor:
            return session
        store.touch_session(session.id, cursor=first - 1)
        return store.get_session(session.id) or session
    except Exception:
        return session


def _late_assignment(store: ContextStore, session: TeamSession) -> Assignment | None:
    """The bind a session's start hook could not make, tried again at a prompt.

    Only for a session under a fleet window (``AISQUARE_FLEET_AGENT`` set) that
    no row is yet bound to — a bound session costs two indexed reads here and
    is never re-briefed, and a session outside the fleet has no row to try
    for. A ``/clear``'s hand-off needs the pane's process proven twice, at the
    end hook and at the start hook that follows, in two processes; tmux not
    answering the second time left the row bound to the ended id and its
    claims parked there, with nothing coming back for either until the lease
    ran out (review of #135, second round, finding 5). The prompt is the next
    thing an agent does after a clear, so the bind lands a prompt late at
    worst, and the ASSIGNED TO YOU block it was owed comes with it. A child
    that inherited the variable pays one ``display-message`` per prompt to be
    refused, exactly as it is at its start.

    The named row is read once and handed to both lookups: read again for the
    assignment, every prompt of every fleet agent paid for two GLOB lookups on its id
    (review of #259, round 24, 6/6). With no live row named, nothing can be bound here:
    a row of the session's own is bound already, and no other is taken.
    """
    if orchestrator.env_fleet_agent() is None:
        return None
    named = _hook_named_row(store)
    if named is None or _fleet_row_for(store, session.id, named=named) is not None:
        return None
    return _assignment(store, session.id, session.project_id, named=named)


def _resolve_assignment(
    store: ContextStore, session_id: str, project_id: str, named: FleetAgent | None
) -> Assignment | None:
    """The body of :func:`_assignment`, free to raise; the rules are the section's.

    The row is found, and adopted, in any project; only its task is asked of the board,
    ``project_id`` (rule 4). With the row filtered by the board, a hub agent's ``/clear`` was
    never adopted: the row stayed bound to the ended id, and every lookup by the new one
    missed it, the usage-limit hand-over's and the board chip's included (review of #259,
    round 24, 5/6).
    """
    agent = _fleet_row(store, session_id, named=named, allow_unbound=True)
    if agent is None:
        return None
    if agent.session_id != session_id and not _adopt(store, agent, session_id):
        # The name in the environment is a row this session may not have
        # (rule 1) — but the session may be bound to a row of its OWN, and
        # `task next` (`_fleet_row_for`) reads that row for the order. The
        # two doors read the same row now; this one used to give up here and
        # the agent lost its ASSIGNED TO YOU block while `task next` still put
        # its task first (round 8 of #203). The same lookup, bound rows only.
        agent = _fleet_row(store, session_id, named=named, allow_unbound=False)
        if agent is None:
            return None
    if agent.task_id is None:
        return None
    task = store.get_task(agent.task_id)
    if task is None:
        return None
    if task.status in CLOSED_STATUSES:
        # Rule 3, for a row that was spawned before the rule existed or whose
        # task was closed by a path that did not know the row.
        store.retire_fleet_assignments(task.id)
        return None
    if task.project_id != project_id:
        return None  # another board's task: this session would be told of work it cannot see
    # ``claimed_by is None`` is NOT this session's: an untouched ``todo`` task
    # read as work in flight told the agent to carry on, and it never claimed
    # it — the pool handed it to somebody else (review of #116, round 3).
    mine = task.claimed_by is not None and task.claimed_by == session_id
    waiting_on = unmet_needs(task, store.task_statuses(project_id)) if task.status == "todo" else []
    expired = task.claim_expires_at is not None and task.claim_expires_at < _now()
    return Assignment(task, mine, waiting_on, task.status == "doing" and not mine and expired)


#: Roles whose job is to VERIFY a task in review rather than to work it: exactly
#: the roles whose standing cycle pulls from the review pool, pinned both ways
#: against the harness by ``test_every_verifying_role_is_known_to_the_assignment``.
#: ``ui-tester`` was missing, so the browser verifier spawned for a ``[review]``
#: task was told it was there for the rework — to edit and re-submit someone
#: else's work, against its own lane rule (review of the fourth version).
_VERIFYING_ROLES = frozenset({"tester", "runner", "reviewer", "ui-tester"})

#: Roles that GATE the assembled deliverable once, before handoff — the roles
#: whose standing cycle's verdict is a ``GATE:`` note, pinned by the same test.
#: They neither work a task nor verify one, so no state of the task they were
#: spawned for gives them anything to claim or a per-task verdict to render.
#: The validator sat in the verifying set, and a ``[review]`` assignment sent it
#: to "the verdict your standing cycle below describes" — a cycle that describes
#: no verdict on a task; outside both sets it would be handed a coder's claim or
#: rework (review of #116, round 5).
_GATING_ROLES = frozenset({"validator"})


def _assignment_lines(
    assignment: Assignment, me: TeamSession, *, as_ref: str | None = None
) -> list[str]:
    """What the agent is told about the task it was spawned for — by state and role.
    Its commands act ``--as`` ``as_ref``, ``me``'s short id unless one is given (a
    kickoff's label: :func:`kickoff_prompt`).

    Written per state, not per the coder's cycle: the manager spawns a tester
    once a task reaches review, and that tester's assignment is a ``[review]``
    task it must verify — and NOTHING else is its to touch: a ``[todo]`` task,
    the one it reopened included, is a coder's to claim, and a verifier told to
    claim it raced the coder for the rework (finding 12). A coder spawned at
    ``[review]`` is there for the rework, and was being handed the stop order
    meant for a bystander (reviews of the first two versions of #116). The
    validator is told one thing in every state: the task is the context for its
    GATE, never work or a verdict of its own (round 5).

    ``mine`` — this session IS the one holding the task, across a ``/clear``
    that renamed it — is read INSIDE each state, not ahead of them. Read ahead,
    it answered for states it had no answer for: an agent that put its own task
    up for review and then cleared was told to "carry on … `task review` when it
    is finished", for work already sitting with a verifier.

    Every instruction is one the commands would honour: "claim it" only when
    ``task next`` would hand it out (its needs done) and ``task claim`` would
    accept it (unclaimed, or held on a lease that has run out); the stop order
    only for the one case that earns it — a teammate live on the task right now.
    """
    task = assignment.task
    mine = assignment.mine
    sid = as_ref or short_id(me.id)
    rlx = prog.word()
    verifier = base_role(me.role) in _VERIFYING_ROLES
    head = f"ASSIGNED TO YOU: {task.id} [{task.status}] {_line_text(task.title)}"
    if base_role(me.role) in _GATING_ROLES:
        return [
            head,
            "You gate the assembled deliverable, not this task: it is not yours to claim, work or "
            f"verify on its own. `{rlx} task show {task.id}` is the context you were spawned with; "
            "your verdict is the GATE note your standing cycle describes.",
        ]
    if verifier and task.status != "review":
        return [
            head,
            f"It is {task.status}, not in review: nothing for you to verify yet, and not yours to "
            "claim. Take review work with your standing cycle; `task next` hands you this one "
            "first the moment it is back in review.",
        ]
    if task.status == "todo":
        if assignment.waiting_on:
            waits = ", ".join(need[-8:] for need in assignment.waiting_on)
            return [
                head,
                f"It waits on {waits}: do not claim it yet; `task next` would not hand it out "
                "either. Take pool work with your standing cycle; it comes to you first the moment "
                "what it needs is done.",
            ]
        return [
            head,
            # The claim prints the whole contract. Told to run `task show` as well, 77% of coders
            # read it twice (MS1).
            f"Claim it FIRST: `{rlx} task claim {task.id} --as {sid}`. That prints its contract; "
            "work it to review/done. Only when it is finished does `task next` apply.",
        ]
    if task.status == "doing" and mine:
        return [
            head,
            "You are the one working it: a clear or resume does not hand it back. Carry on "
            f"(`{rlx} task show {task.id}` has the contract), then "
            f"`{rlx} task review {task.id} --as {sid}` when it is finished.",
        ]
    if task.status == "doing" and assignment.holder_gone:
        holder = short_id(task.claimed_by) if task.claimed_by else "its holder"
        return [
            head,
            f"{holder} went silent and the lease on it has run out, so it is yours to take: "
            f"`{rlx} task claim {task.id} --as {sid}` prints its contract. Work it to review/done.",
        ]
    if task.status == "review":
        if verifier:
            # No command for the verdict here: the roles differ on it (a
            # tester's `task done`/`task reopen`, a reviewer's PR review), and
            # this block used to name `task next --status review` for all of
            # them — which the validator's cycle, a one-shot GATE note, never
            # ran (review of the fourth version; the validator has its own
            # block now). `task show` is common to every verifier; the standing
            # cycle below carries the verdict.
            return [
                head,
                "It awaits your verification: start there, not with the pool. "
                f"`{rlx} task show {task.id}` has its acceptance criteria; your standing cycle "
                "has the verdict.",
            ]
        if mine:
            return [
                head,
                "You put it up for review: it is a verifier's now, not yours to redo. Take pool "
                "work with your standing cycle; if it comes back reopened, it comes back to you.",
            ]
        return [
            head,
            # Each command whole on its line: one cut at a line break reads as two
            # (`rlx task` alone), to an agent and to the test that holds every command
            # this text names to the broker's list (SMOKE12, F1).
            f"It is in review and you were spawned for the rework: `{rlx} task show {task.id}` "
            "carries the verdict. Address what it names, then "
            f"`{rlx} task review {task.id} --as {sid}` again. Do not take pool work first.",
        ]
    if task.status == "blocked":
        return [
            head,
            f"It is blocked: `{rlx} task show {task.id}` names why. Clear that and claim it "
            f"(`{rlx} task claim {task.id} --as {sid}`); if you cannot, say so: "
            f'`{rlx} note "…" --kind question --to manager --as {sid}`.',
        ]
    # ``doing``, somebody else's, on a live lease: the one case that earns a stop.
    holder = f" by {short_id(task.claimed_by)}" if task.claimed_by else ""
    return [
        head,
        f"It is already {task.status}{holder}. Do not take another task on your own: ask the "
        f'manager, `{rlx} note "…" --kind question --to manager --as {sid}`.',
    ]


def _works_its_own(assigned: Assignment | None, me: TeamSession) -> bool:
    """Whether ``me`` was spawned for a task that is its to work or verify now, so its start
    leaves out the lists work is picked from (MS1, #179): such agents used another listed task
    in 7 of 165 sessions, agents without one in 80 of 179. The states in which
    :func:`_assignment_lines` sends it to the pool are none of these, and a gate and a browser
    tester keep the lists: too few were seen to say."""
    if assigned is None or base_role(me.role) not in ("coder", "tester", "runner", "reviewer"):
        return False
    status = assigned.task.status
    if base_role(me.role) in _VERIFYING_ROLES:
        return status == "review"
    if status == "todo":
        return not assigned.waiting_on
    return not (status == "review" and assigned.mine)


def kickoff_prompt(
    task: TeamTask,
    *,
    role: str,
    label: str,
    session_id: str | None,
    statuses: Mapping[str, str],
) -> str:
    """The first message of an agent spawned for ``task`` (P0-W1a, #122): ``You are
    <label>.``, then the lines its ASSIGNED TO YOU block carries (:func:`_assignment_lines`),
    worked out as the block works them out at its session start (:func:`_resolve_assignment`),
    so the kickoff and the block never disagree. A context block starts no turn; this does.
    ``statuses`` are the board's task statuses, for what a ``todo`` task still waits on.

    Its commands act ``--as`` the session's short id, or, built before the session exists
    (``session_id`` ``None``: an agent whose native id is known only once it starts, as
    Codex's is), ``--as`` the whole label, which resolves to that agent's session when the
    command runs (:func:`_session_named`). Never the label cut to a short id: a task's
    agent's label is ``coder-<task>``, and ``--as coder-01`` named nothing (SMOKE12, F4)."""
    now = _now()
    me = TeamSession(
        id=session_id or label,
        project_id=task.project_id,
        role=role,
        started_at=now,
        last_seen_at=now,
    )
    mine = task.claimed_by is not None and task.claimed_by == session_id
    waiting_on = unmet_needs(task, statuses) if task.status == "todo" else []
    expired = task.claim_expires_at is not None and task.claim_expires_at < now
    assignment = Assignment(task, mine, waiting_on, task.status == "doing" and not mine and expired)
    lines = _assignment_lines(assignment, me, as_ref=None if session_id else label)
    return "\n".join([f"You are {label}.", *lines])


def _has_parent(project_id: str) -> bool:
    """Whether ``project_id``'s group has a parent manager (P2-W6): its manager asks the
    parent before the human. A store that cannot be read says no."""
    from aisquare.services import parent as parent_service  # lazy: it imports this module

    try:
        with store_session() as store:
            return parent_service.parent_of(store, project_id) is not None
    except Exception:
        return False


def _role_cycle(
    me: TeamSession,
    project: ProjectInfo | None,
    task: TeamTask | None = None,
    *,
    lead: str = MANAGER_ROLE,
    manager: str | None = None,
) -> list[str]:
    """The standing work cycle for a role — injected so nobody has to paste it.

    The cycles themselves live in :mod:`aisquare.core.harness` (one source of
    truth for the whole harness: profiles, ladders, and briefings).

    Keyed on :func:`base_role`, so a numbered seat (``coder1``) receives its
    role's cycle. Without that a seat got an empty briefing — the one thing the
    seat's own comment in ``cli/launch.py`` promises it does not lose.

    Its fleet commands name ``project``, the session's fleet project
    (:func:`_cycle_project`), through ``project_service.fleet_command``. With none, they
    name a ``<project>`` placeholder, and a line above the cycle says to fill it in. Never
    bare: alone, a fleet command acts on the active project, the machine-wide pin before
    the working directory (round 21 of the review of #259), and a bare one came back for
    every hand-launched session under a hub (round 23). A manager's pause is its project's on
    the session's board (:func:`harness.pause_signal`). A session whose project could not be
    told gets a placeholder for that too, and a line says how to fill it in. Told the bare
    name, under a hub the hub project's own pause, a manager kept spawning in the project the
    human then named while ``fleet pause`` paused that one (review of #259, round 27, 6/7).
    """
    # The task it was spawned for, as the board numbers it — bare, never `#12`: in a shell a
    # word that starts with `#` begins a comment, and `--task #12 --as …` ran as `--task`
    # alone (review of #338). A tester's cycle verifies that one and stops (#129 a).
    spawned_for = None if task is None else (task.id if task.number is None else str(task.number))
    state_file = str(_cycle_state_file(project, me.project_id, manager))
    escalate = base_role(me.role) == MANAGER_ROLE and _has_parent(
        project.id if project else me.project_id
    )
    if project is not None:
        return harness.role_cycle(
            base_role(me.role),
            short_id(me.id),
            fleet=lambda verb: project_service.fleet_command(verb, project),
            paused=harness.pause_signal(project.id, me.project_id),
            task=spawned_for,
            state_file=state_file,
            escalate_to_parent=escalate,
            agent=me.agent,
            lead=lead,
        )
    cycle = harness.role_cycle(
        base_role(me.role),
        short_id(me.id),
        task=spawned_for,
        state_file=state_file,
        escalate_to_parent=escalate,
        agent=me.agent,
        lead=lead,
        fleet=lambda verb: prog.words("fleet", verb, "--project") + f" {_NO_CYCLE_PROJECT}",
        paused=_NO_CYCLE_PAUSE,
    )
    if not any(_NO_CYCLE_PROJECT in line for line in cycle):
        return cycle
    adapter = recorded_adapter(me.agent)
    # A session whose tools run sandboxed is told no command its broker refuses: listing
    # the projects reads the whole machine's, not its own (SMOKE12, F1).
    names = (
        "the human who runs this fleet can name it: no command run from this agent's "
        "sandbox lists the projects"
        if adapter is not None and adapter.capabilities.sandboxes_tools
        else f"`{prog.word()} project list` names them"
    )
    told = [
        f"The fleet commands below name {_NO_CYCLE_PROJECT}: this session's own project "
        f"could not be told, so put in the codename of the one they are for ({names})."
    ]
    if any(_NO_CYCLE_PAUSE in line for line in cycle):
        told.append(
            f"Its pause is `{_NO_CYCLE_PAUSE}`: that project's ID, not its codename, in lower "
            "case with `_` as `-` (`prj_ab12` → "
            f"`{harness.pause_signal('prj_ab12', me.project_id)}`); `{harness.PAUSE_SIGNAL}` "
            f"alone when it is this board's own project ({me.project_id})."
        )
    return [*told, *cycle]


def _cycle_state_file(
    project: ProjectInfo | None, board_id: str, manager: str | None = None
) -> Path:
    """The state file a cycle names (:func:`harness.role_cycle`'s ``state_file``, a manager's
    alone keeping one): its fleet project's (:func:`_cycle_project`), else its board's
    (``board_id``). Under a hub, one manager per project; ``manager``, which of several."""
    return paths.manager_state_file(project.id if project else board_id, manager)


def own_state_dir(role: str | None, cwd: Path, fleet_agent: str | None) -> Path | None:
    """The directory of the state file the cycle of a session of ``role`` started in ``cwd``
    hands it to keep (:func:`_cycle_state_file`), for a manager, whose cycle alone names one;
    ``None`` for every other role. Its project is the one its cycle names
    (:func:`_cycle_project`): the live fleet row ``fleet_agent`` names (the launch's
    ``AISQUARE_FLEET_AGENT``), whichever project it is in; else, under a hub, its directory's
    registered project; else its board's (``orchestrator.team_project``). The one path in
    the store a launch lets the sandbox of an agent that sandboxes its tools write beside its
    broker's own (``services.store_broker.own_state_dir``), whatever the agent: so a
    sandboxed manager rewrites its state file on its first attempt, as an unsandboxed one
    does (SMOKE13, N1), and nothing else in the store. Fail-open as the cycle is: a row that
    cannot be read names the board's; ``None`` when the board itself cannot be told, which
    costs the agent that one write, never its launch."""
    if role is None or base_role(role) != MANAGER_ROLE:
        return None
    try:
        board = orchestrator.team_project(cwd)
    except Exception as exc:
        _log.warning(
            "the board of a manager launched in %s could not be told, so its sandbox may "
            "not write its state file (%s: %s)",
            cwd,
            type(exc).__name__,
            exc,
        )
        return None
    project: ProjectInfo | None = board
    named: FleetAgent | None = None
    with suppress(Exception), store_session() as store:
        if fleet_agent:
            with suppress(AmbiguousIdError):
                row = store.get_fleet_agent(fleet_agent)
                named = row if row is not None and row.ended_at is None else None
        project = _cycle_project(store, board, cwd, None, named=named)
    return _cycle_state_file(project, board.id, managers_service.name_of(named)).parent


_NO_CYCLE_PROJECT = "<project>"
"""What a cycle's fleet commands name when :func:`_cycle_project` has no project."""
_NO_CYCLE_PAUSE = f"{harness.PAUSE_SIGNAL}.<project id>"
"""The pause a cycle names when :func:`_cycle_project` has no project: that project's on a
board it does not own (:func:`harness.pause_signal`)."""


def _cycle_project(
    store: ContextStore,
    board: ProjectInfo,
    cwd: Path | None,
    session_id: str | None,
    *,
    named: FleetAgent | None,
) -> ProjectInfo | None:
    """The project a session's cycle names in its fleet commands: its fleet row's.

    Not the board's. Under ``AISQUARE_TEAM_HUB`` the board is the hub's, and ``fleet
    spawn`` sets the hub on every window it starts, while each row is in its own project.
    Named by the board, a manager's cycle spawned its coders in the hub's directory, and
    its ``stop``, ``tell`` and ``switch`` found no live agent there (review of #259, round
    22). The row is the one ``AISQUARE_FLEET_AGENT`` names, whatever project it is in: a
    child that inherited the variable runs in the same project. The hook read it already,
    for the assignment, and hands it over as ``named``: read here too, a session start paid
    for the same GLOB lookup twice (round 23). Without one, it is the row the store records
    against the session (``fleet_agent_for_session``), the lookup the hand-over and the
    board's chip make; a launch, which has no session yet, has ``session_id`` ``None`` and
    only the row it names (:func:`own_state_dir`). Its project is read stored, codename
    and all.

    A session with no live row is named by the board when no hub is set: the board is then
    its directory's project. Read stored too: the board ``orchestrator.team_project`` builds
    carries no codename, so every cycle named its project by its raw id, unlike ``fleet
    ls``, the sidebar and every receipt (round 22). Under a hub it is the project of its
    ``cwd``, the hub aside (``orchestrator.directory_project``), when that is registered:
    left bare, the commands of a manager the human launched in ``/work/app`` acted on
    whichever project another shell had pinned, and spawned its coders there (round 23).
    A directory with no registration has ``None``. Fail-open, like the assignment: a read
    that fails costs the project, never the board, and is logged. Every read, the stored
    board's too: outside the guard, a ``get_project`` that raised took the session's whole
    ``<aisquare-team>`` injection with it (round 23). Without a hub the board, as it is, is
    still this session's project; under one, no project is.
    """
    hub = orchestrator.team_hub() is not None
    try:
        agent = named
        if agent is None and session_id is not None:
            agent = store.fleet_agent_for_session(session_id)
        if agent is not None:
            return store.get_project(agent.project_id)
        if hub:
            return store.get_project(orchestrator.directory_project(cwd).id)
        return store.get_project(board.id) or board
    except Exception as exc:
        _log.warning(
            "the project of session %s's cycle could not be read, so it names %s (%s: %s)",
            short_id(session_id) if session_id is not None else "(a launch)",
            "no project" if hub else "the board's",
            type(exc).__name__,
            exc,
        )
        return None if hub else board


def _captain_briefing(
    project: ProjectInfo, me: TeamSession, persona_note: str | None, *, room: int = START_CAP
) -> str:
    """The captain's session-start block: who it is, its only hands, its cycle, its persona,
    in at most ``room`` (:func:`hook_size`)."""
    lines = [
        "<aisquare-team>",
        f"You are the captain (team session {short_id(me.id)}): the owner's agent across every "
        "project, working from the home board.",
        "Your only hands are the captain tools (mcp__captain__*) — no shell and no files; "
        "what you cannot do through them, you ask the owner or a project's manager to do.",
        *_role_cycle(me, project),
    ]
    room -= _lines_size([*lines, "</aisquare-team>"])
    lines += _persona_lines(me, persona_note, project, None, room=room)
    return "\n".join([*lines, "</aisquare-team>"])


def _persona_briefing(
    name: str, where: ProjectInfo | Path | None, *, without: str = "launched without it"
) -> list[str]:
    """The persona block for a session start (docs/plans/spawn-personas.md §3.2), from the
    layers of ``where``: a project, or a directory of one (``personas.project_root``).

    NEVER raises: a raise here loses the whole team block, role cycle and lane
    rule included (``harness._lane_rule``'s docstring). A persona removed or
    broken since launch — or anything else going wrong — is one line saying so,
    and the session runs without it. ``without`` ends that line for the caller
    that is not a launch (:func:`_owed_persona_briefing`). Imported here, not at
    module level, so a session with no persona pays nothing for the persona code.
    """
    try:
        from aisquare.core import personas

        return personas.briefing(personas.resolve(name, personas.project_root(where)))
    except Exception as exc:
        reason = getattr(exc, "rule", None) or f"{type(exc).__name__}: {exc}"
        return [f'persona "{name}": {reason} — {without}']


def _asked_persona(
    store: ContextStore, project_id: str
) -> tuple[str | None, str | None, FleetAgent | None]:
    """The persona a session start asks for (docs/plans/spawn-personas.md §4.7).

    The persona on the ``fleet_agent`` row ``AISQUARE_FLEET_AGENT`` names, when
    that row carries one: it is the latest recorded intent. ``fleet spawn`` writes
    its ``--persona`` there and ``persona attach`` replaces it, while
    ``AISQUARE_PERSONA`` only holds what the process was launched with. So an
    attachment survives a ``/clear`` or a restart even for an agent spawned with
    ``--persona``. Otherwise ``AISQUARE_PERSONA``, which is all a hand-typed
    launch with no fleet row has. ``None`` asks for nothing, and the session row
    keeps whatever it recorded before.

    Returns ``(persona, note, named)``: ``named`` is the row the window names, in whichever
    project (:func:`_named_fleet_row`), read here once for the persona, the assignment and
    the cycle's project alike (review of #259, round 23), ``None`` when it could not be read
    (as :func:`_hook_named_row` gives it). Only a row of THIS project gives its persona.
    Fail-open, but never silently: a row that cannot be
    read costs only the row, never the team block. It is logged with its traceback,
    and ``note`` is the one briefing line that tells the agent it started without
    an attached persona. The note names the exception class, never a value.
    """
    try:
        named = _named_fleet_row(store)
    except Exception as exc:
        _log.warning(
            "session start: fleet row %s for project %s could not be read; "
            "falling back to AISQUARE_PERSONA",
            orchestrator.env_fleet_agent(),
            project_id,
            exc_info=True,
        )
        note = (
            f"persona: the fleet row could not be read ({type(exc).__name__}) "
            "— started without an attached persona"
        )
        return orchestrator.env_persona(), note, None
    # The row is this board's when its project is, or when its spawn recorded this board
    # (``fleet_agent.board``): under ``AISQUARE_TEAM_HUB`` every seat is in its own
    # project and on the hub's board, and comparing the project alone dropped every
    # attached persona at the next start (review of #201, F2).
    if named is not None and project_id in (named.project_id, named.board) and named.persona:
        return named.persona, None, named
    return orchestrator.env_persona(), None, named


# --- a persona attached to a BUSY agent: owed, then handed over by its own prompt --------
#
# ``fleet.attach_persona`` types its briefing into an agent that is waiting. For one it
# cannot type into, it may put nothing of the persona on the board: a note carried the
# fenced body into every other session's delta, ``aisquare board`` and the next
# teammate's briefing (review of #240, finding 7). So the briefing is OWED to that one
# agent: a ``team_meta`` marker under its fleet row's id, which the agent's own
# ``UserPromptSubmit`` hook turns into the preface and the block the typed path pastes,
# once. A session start briefs the row's persona itself, and settles the marker. No
# table and no column: the marker is a key like the nudge debounce and the continuation
# counters, and ``team_meta`` has no delete, so settled is an empty value.

_OWED = "owed"
"""A marker's value while the briefing is owed, and ``owed:<persona>`` when the
attachment replaced that persona."""

_ATTACHED_WITHOUT = "attached to you without its briefing"
"""How :func:`_persona_briefing`'s one line ends when an owed persona cannot be loaded."""


def persona_attached_preface(name: str, replaced: str | None) -> str:
    """The line an agent reads above an attached persona's block, on either path: typed
    into a waiting agent (``fleet.attach_persona``), or handed to a busy one by its own
    next prompt (:func:`_owed_persona_briefing`)."""
    tail = f"; it replaces {replaced}" if replaced else ""
    return f"rlx: the operator attached persona {name} to you — it applies from now on{tail}"


def _persona_owed_key(agent_id: str) -> str:
    return f"persona_owed:{agent_id}"


def owe_persona_briefing(store: ContextStore, agent_id: str, *, replaced: str | None) -> None:
    """Record that the agent of fleet row ``agent_id`` has yet to be given its persona's
    briefing, because it could not be typed. ``replaced`` is the persona the attachment
    replaced, for the preface. The persona itself is not recorded: the row holds it, and
    what is handed over is the row's persona at that moment."""
    store.set_meta(_persona_owed_key(agent_id), f"{_OWED}:{replaced}" if replaced else _OWED)


def settle_persona_briefing(
    store: ContextStore, agent_id: str, *, replaced: str | None
) -> str | None:
    """Forget what fleet row ``agent_id`` is owed, if anything: it is about to be typed
    the briefing, or owed it afresh.

    Returns the persona the next preface says is replaced, as the AGENT knows it:
    ``replaced`` (the row's) when nothing was owed, else the one the owed briefing would
    have replaced, since that briefing never reached the agent. Skeptic attached over
    mentor while the agent was busy, then careful: the agent still runs as mentor and
    has never been told of skeptic.
    """
    key = _persona_owed_key(agent_id)
    value = store.get_meta(key)
    if not value:
        return replaced
    store.set_meta(key, "")
    return value.partition(":")[2] or None


class _OwedPersona(NamedTuple):
    """A standing marker, and the row it stands under: the session's own."""

    key: str
    row: FleetAgent
    replaced: str | None


def _owed_persona(store: ContextStore, session: TeamSession) -> _OwedPersona | None:
    """What ``session``'s OWN fleet row is owed, or ``None``; free to raise.

    Outside a fleet window nothing is read at all. Inside one, the window's variable is
    the row's id, so a row that is owed nothing costs one indexed read of ``team_meta``
    and never the row. Only a standing marker pays for the row, and then the variable
    alone is not enough: the agent's child processes inherit it (rule 1 of the fleet-row
    section above), so the marker is honoured only for the session the row is bound to.
    A nested ``claude -p`` is handed nothing, and uses nothing up.
    """
    agent_id = orchestrator.env_fleet_agent()
    if agent_id is None:
        return None
    key = _persona_owed_key(agent_id)
    value = store.get_meta(key)
    if not value:
        return None
    row = _fleet_row(store, session.id, named=None, allow_unbound=False)
    if row is None or row.id != agent_id:
        return None
    return _OwedPersona(key, row, value.partition(":")[2] or None)


def _owed_persona_briefing(store: ContextStore, session: TeamSession) -> str:
    """The briefing ``session``'s own fleet row is owed, handed over ONCE; else ``""``.

    The preface the typed path uses, then the block of the row's CURRENT persona: two
    attaches while the agent was busy deliver the later one. A persona that no longer
    loads is the one line saying so, without the preface. The marker is settled before
    the text is returned, and the text is returned only if that write held, so a store
    that refuses it costs this prompt the briefing instead of repeating it on every one.

    NEVER raises, and says what it swallowed (a hook's stderr is its log): this runs on
    every prompt of every fleet agent, and a failure here may cost the briefing, never
    the delta, the collision banner or the late assignment it is returned with.
    """
    try:
        owed = _owed_persona(store, session)
        if owed is None:
            return ""
        lines: list[str] = []
        name = owed.row.persona
        if name:
            # The row's own project, as attach resolved it; the session's is the board's,
            # the hub's under one (review of #201, F1). A row whose project is gone: the
            # project its directory is in.
            where = store.get_project(owed.row.project_id) or owed.row.cwd
            lines = _persona_briefing(name, where, without=_ATTACHED_WITHOUT)
            if len(lines) > 1:  # the block; a single line is why it could not be loaded
                replaced = owed.replaced if owed.replaced != name else None
                lines = [persona_attached_preface(name, replaced), *lines]
        store.set_meta(owed.key, "")
        return "\n".join(lines) + "\n" if lines else ""
    except Exception as exc:
        _log.warning(
            "the persona briefing owed to fleet row %s could not be handed to session %s, "
            "so this prompt goes without it (%s: %s)",
            orchestrator.env_fleet_agent(),
            session.id,
            type(exc).__name__,
            exc,
        )
        return ""


def _settle_owed_persona(store: ContextStore, session: TeamSession) -> None:
    """A session start briefs its fleet row's persona itself: nothing is owed after it.

    Called once the start has bound the session to its row, because only the row's own
    session settles (:func:`_owed_persona`). Never raises: an unsettled marker costs a
    second copy of the block at the next prompt, and a raise here would cost the board.
    """
    try:
        owed = _owed_persona(store, session)
        if owed is not None:
            store.set_meta(owed.key, "")
    except Exception as exc:
        _log.warning(
            "the persona briefing owed to fleet row %s could not be settled at the start of "
            "session %s, so its next prompt may carry the block again (%s: %s)",
            orchestrator.env_fleet_agent(),
            session.id,
            type(exc).__name__,
            exc,
        )


def event_line(
    event: TeamEvent,
    roles: dict[str, str],
    numbers: Mapping[str, int] | None = None,
    names: Mapping[str, str] | None = None,
) -> str:
    """``583dc9a8 (manager) added → coder: [#12 tsk_…] title``; ``numbers`` is the board's
    task id → number (``store.task_numbers``), so the task reads as the board shows it. With
    ``names`` (``cli.board_names``), a person's board: ``manager added → coder: …``, and
    :data:`OWNER` for a line no session wrote (#140)."""
    if written_by_rlx(event):
        who = RLX_AUTHOR
    elif names is not None:
        who = (
            (names.get(event.session_id) or short_id(event.session_id))
            if event.session_id
            else OWNER
        )
    else:
        who = (
            f"{short_id(event.session_id)} ({roles.get(event.session_id, '?')})"
            if event.session_id
            else "cli"
        )
    target = f" → {event.to_role}" if event.to_role else ""
    number = (numbers or {}).get(event.task_id) if event.task_id else None
    task = ""
    if event.task_id:
        task = f" [#{number} {event.task_id}]" if number is not None else f" [{event.task_id}]"
    kind = event.kind.replace("task_", "")
    return f"{who} {kind}{target}:{task} {event.text}"


#: How much of an event's first line an agent-facing line shows (P1 WS-2, #279): the rest
#: is one command away (``aisquare team show <seq>``), and an injected line is carried by
#: every later request until compaction.
SHORT_TEXT = 160
#: The same of a note that opens with what a person said through Bossman: a "not before" of theirs
#: is not cut off.
PERSONS_TEXT = 280


def short_line(
    event: TeamEvent, authors: Mapping[str, str], numbers: Mapping[str, int] | None = None
) -> str:
    """``#812 coder-auth review #12: PR #300 ready … → rlx team show 812`` — one event
    as an agent reads it (P1 WS-2, #279): its seq, who wrote it (``authors``: a session id →
    its label, else its role; ``cli`` for none), the kind, the addressee, the task's board
    number (its id when it has none), and the first line of the text up to
    :data:`SHORT_TEXT` characters (:data:`PERSONS_TEXT` of a person's words through Bossman).
    Anything more is marked, with the command that prints it.
    The human board (``rlx board``) keeps full text (:func:`event_line`)."""
    who = authors.get(event.session_id, "?") if event.session_id else "cli"
    target = f" → {event.to_role}" if event.to_role else ""
    number = (numbers or {}).get(event.task_id) if event.task_id else None
    task = f" #{number}" if number is not None else (f" {event.task_id}" if event.task_id else "")
    first, _, rest = event.text.strip().partition("\n")
    first = first.rstrip()
    most = PERSONS_TEXT if managers_service.opens_with_a_persons(first) else SHORT_TEXT
    more = bool(rest.strip()) or len(first) > most
    text = first[:most].rstrip() if len(first) > most else first
    pointer = f" … → {prog.word()} team show {event.seq}" if more else ""
    return f"#{event.seq} {who} {event.kind.replace('task_', '')}{target}{task}: {text}{pointer}"


def authors_of(sessions: Sequence[TeamSession]) -> dict[str, str]:
    """Session id → how :func:`short_line` names its author: its label, else its role."""
    return {s.id: s.label or s.role for s in sessions}


def _authors_of(
    store: ContextStore,
    board_id: str,
    events: Sequence[TeamEvent] | None,
    sessions: Sequence[TeamSession] | None = None,
) -> dict[str, str]:
    """:func:`authors_of` for the lines of ``events`` (``None``: of any). Each of several managers
    has the role "manager": where the board has them, a line names who wrote it by its label in
    the list, as ``rlx board`` does (:func:`fleet_labels`)."""
    sessions = store.team_sessions(board_id) if sessions is None else sessions
    authors = authors_of(sessions)
    if len(store.board_managers(board_id)) < 2:
        return authors
    wrote = {event.session_id for event in events} if events is not None else set(authors)
    return authors | fleet_labels(store, [one for one in sessions if one.id in wrote])


def _render_delta(
    events: list[TeamEvent],
    authors: Mapping[str, str],
    *,
    truncated: bool,
    board: str,
    numbers: Mapping[str, int] | None = None,
) -> str:
    """The per-prompt delta: one :func:`short_line` per event. The board is named once, in
    the block's header: one delta reads one board (fix 5 of the fleet-board card,
    tsk_01m3k89bkhpj, put it on every line)."""
    count = f"{len(events)}{'+' if truncated else ''}"
    lines = [
        f'<aisquare-team-delta board="{board}">',
        f"{count} teammate update(s) since your last prompt:",
        *(f"- {short_line(event, authors, numbers)}" for event in events),
    ]
    if truncated:
        lines.append(f"… more waiting — run `{prog.word()} board` for the full picture.")
    lines.append("</aisquare-team-delta>")
    return "\n".join(lines)


#: What one Stop reason may cost in the hook's OUTPUT — the thing Claude Code caps
#: at 10,000 characters. Set below the cap because the reason travels inside
#: ``{"decision":"block","reason":…}``: a reason that goes over does not lose its
#: tail, it loses the closing quote and brace, and then Claude Code parses nothing
#: at all and the wake-up is silently gone.
_WAKEUP_REASON_BUDGET = 8_000

#: The most one rendered event line may cost. Each is a :func:`short_line` now, its text
#: cut at :data:`SHORT_TEXT` with ``aisquare team show <seq>`` naming the rest, so this
#: clips only what a line in a non-Latin script costs once JSON escapes it: every event
#: the reason shows has to stay legible, because ``_manager_wakeup`` advances the cursor
#: past all of them.
_WAKEUP_LINE_BUDGET = 400
#: The same of a line that opens with what a person said through Bossman: :data:`PERSONS_TEXT`
#: characters, their words in any script (``bossman.with_its_persons_word``), and the pointer.
_PERSONS_LINE_BUDGET = 540


def output_cost(text: str) -> int:
    """What ``text`` costs in the hook's JSON output, escaping included.

    Measured rather than assumed: ``cli/hook.py`` prints the decision through
    ``json.dumps``, whose default escaping turns every non-ASCII character into
    ``\\uXXXX`` (six characters) and every quote or newline into two. A budget
    counted in raw characters therefore bounds nothing at all for a note written
    in a non-Latin script — 1,700 such characters already exceed the cap on their
    own. The ``- 2`` drops the quotes ``json.dumps`` puts around a string.
    """
    return len(json.dumps(text)) - 2


def _clip(text: str, budget: int) -> str:
    """``text`` costing at most ``budget`` characters of hook output.

    An ellipsis rather than a silent truncation: the manager is being asked to
    act on this line, so "there was more here" is part of what it needs.

    Halving rather than one proportional guess, because the relationship between
    characters and output cost depends on the characters: ASCII text needs one
    pass, and the loop terminates because ``keep`` strictly decreases (at most
    ~log2(budget) passes, each encoding at most ``budget`` characters).
    """
    if output_cost(text) <= budget:
        return text
    keep = budget
    while keep > 1 and output_cost(_shorten(text, keep)) > budget:
        keep //= 2
    return _shorten(text, keep)


def _shorten(text: str, keep: int) -> str:
    """``text`` cut to ``keep`` characters with the cut marked, or unchanged."""
    if len(text) <= keep:
        return text
    return text[: max(keep - 1, 0)].rstrip() + "…"


#: What the mark a clip leaves behind costs on its own — the floor for a line's
#: share, because a line clipped to less than this still costs this.
_ELLIPSIS_COST = output_cost("…")


def _render_wakeup(
    events: list[TeamEvent],
    authors: Mapping[str, str],
    *,
    truncated: bool,
    board: str,
    numbers: Mapping[str, int] | None = None,
    act: str | None = None,
) -> str:
    """The Stop reason: the delta in the same lines the prompt hook would have used,
    framed as the instruction Claude Code continues the turn with (``act``: the manager's
    by default, an agent's own for a note handed over at its turn's end).

    Bounded in OUTPUT COST, not only in events (:class:`StopDecision` says what
    going over costs). Each event line gets a share derived from the remaining
    budget and the number of events, so raising ``_DELTA_LIMIT`` clips lines
    harder instead of overflowing, and no event the cursor consumed is ever
    dropped from the reason — ``_manager_wakeup`` advances past every event it
    shows, so a dropped line is a lost board update.

    The sum is under budget by arithmetic: the head and frame are paid for first,
    and each of the ``n`` lines costs at most ``share`` plus the four characters
    of ``"- "`` and its newline. That holds while the share stays above
    :data:`_ELLIPSIS_COST` — a clipped line cannot cost less than the mark it
    ends with — which is every event count up to roughly 700. ``_DELTA_LIMIT`` is
    10; the test beside this renders at both counts, so the margin is measured
    rather than assumed.
    """
    count = f"{len(events)}{'+' if truncated else ''}"
    head = (
        f"{count} board update(s) from your fleet arrived while you were finishing this turn "
        f"(board {board}):"
    )
    act = act or "Act on what needs the manager — reopen, re-spec, spawn, report."
    more = f"… more waiting — run `{prog.word()} board` for the full picture."
    frame = [
        *([more] if truncated else []),
        f"{act} {WAKEUP_CLOSE}",
    ]
    spent = output_cost(head) + sum(output_cost(line) + 2 for line in frame)
    share = max((_WAKEUP_REASON_BUDGET - spent) // max(len(events), 1) - 4, _ELLIPSIS_COST)
    lines = [head]
    for event in events:
        theirs = managers_service.opens_with_a_persons(event.text.strip())
        most = _PERSONS_LINE_BUDGET if theirs else _WAKEUP_LINE_BUDGET
        lines.append(f"- {_clip(short_line(event, authors, numbers), min(most, share))}")
    lines += frame
    return "\n".join(lines)
