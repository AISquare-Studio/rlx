"""The star engine's part in asq (ST1): the four good moments, wired to the app's own events,
and the ask that follows one when every rule allows it.

``services.star`` keeps the state, asks ``gh`` and says when rlx may ask; this decides when to
look, from what the app already sees:

- **a win** (``star.WIN``): the fleet's frame read (``FleetApp._paint_fleet``) counts the tasks
  that reached done on any board since the frame before, in the read's own store session; one
  more done, with ``star.WINS_BEFORE_ASK`` since rlx first saw this home, is a win.
- **rlx updated** (``star.UPDATED``): the start after an update, said by UP1's note (asq's
  ``RESTART_AFTER_UPDATE``) or by ``star.json``'s release being another; asked once the screen
  has shown no toast for ``star.AFTER_NOTE_SECONDS`` (that note, the one-click update's word on
  the agents it kept, any other), never beside one. Not at all when that word was a warning or
  an error, or when toasts still show :data:`QUIET_WAIT_AT_MOST` after the update was said.
- **a calm moment** (``star.CALM``): the frame where every agent is at rest (:data:`AT_REST`:
  waiting, or exited) after one worked, no need waits, and this run has seen
  ``star.CALM_AFTER_WORK`` of agent work. An agent at a usage limit, paused, lost or unknown is
  no calm: it is not done.
- **the 5th day** (``star.DAYS``): the open on the 5th distinct day rlx was opened, once the 2
  minutes after the open have passed.

At a good moment, :meth:`StarAsk.consider` reads the rules (``star.why_not``) with what only the
app knows (asked already this run, a need waiting, a dialog open, the time since the open);
then, off the UI thread, ``star.json``'s rules and ``gh`` (``star.ready_to_ask``); then the
app's rules once more, and the ask shows: its own card in the corner (SC1, ``cli.ui.star_card``),
or, on a screen too narrow or too short for it, ST1's toast (``toasts.show_ask``). Its Star
button stars rlx off the UI thread (``star.star_clicked``) and says what it did, in the card
or as a toast; Not now, ``✕`` or the time running out rests it (``star.snooze_ask``).
``star.json`` is read and written on thread workers only.

Never a need (RELAX): it touches no bell, no needs-you mark, no phone push, nothing but the
card or the toast. Off (App settings ▸ Display), it never asks and never asks ``gh``, and the
frame reads nothing of the board for it; each open is still recorded in ``star.json``, so the
5th day counts once it is turned on.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from textual.screen import ModalScreen

from aisquare.cli.ui import star_card, toasts
from aisquare.core.version import __version__
from aisquare.services import needs as needs_model
from aisquare.services import star

if TYPE_CHECKING:
    from textual.app import App

    from aisquare.core.store import ContextStore
    from aisquare.models import FleetAgentStatus

STAR_WORKER = "star-ask"
"""The thread worker that asks ``gh``, or stars rlx, or records the open."""

FRAME_GAP_AT_MOST = timedelta(seconds=30)
"""The most agent work one frame counts: a frame late by a suspended laptop is no half hour of
work."""

NOTE_LOOK_SECONDS = 1.0
"""How often the update's ask looks whether the update's note has gone."""

NOTE_SHOWS_WITHIN = 5.0
"""How long the update's ask waits for the note to show at all: ``notify`` posts it, and a
timer's callback can run before the app has taken the message in. Not seen by then, it is gone
(or never came) and the ask follows."""

QUIET_WAIT_AT_MOST = 60.0
"""How long, from when the update was said, the update's ask waits for the screen to show no
toast: toasts still showing then, it does not ask for this update."""

OUTCOME_SECONDS = 8.0
"""How long a click's thanks stays; the address, which a person may copy, 20."""

AT_REST = frozenset({"waiting", "exited"})
"""The rows of a calm moment: an agent done for now. ``limited`` (a usage limit), ``paused``,
``lost``, ``unknown``, ``attention`` and ``working`` are not at rest."""


def tasks_done_since(since: datetime) -> int:
    """How many tasks reached done on any board since ``since``: a win's count, read on the
    worker that asks ``gh``, never on the UI thread."""
    from aisquare.core.store import store_session

    with store_session() as store:
        return len(store.task_events(since, star._now(), ("task_done",)))


def first_board_event() -> datetime | None:
    """When this home's oldest board event was written, or ``None``: how long rlx has known it."""
    from aisquare.core.store import store_session

    try:
        with store_session() as store:
            return store.first_event_at()
    except Exception:
        return None


def setting_on_in_file() -> bool:
    """``[ui] ask_for_star`` as the file says now, for a switch turned in another asq; on when
    the file cannot be read, as the app's own copy then decides."""
    from aisquare.core.config import load_config

    try:
        return load_config().ui.ask_for_star
    except Exception:
        return True


def read_done(store: ContextStore, after: int) -> tuple[int, int]:
    """In the frame read's store session: the newest board event's number, and how many tasks
    reached done after event ``after`` (none when ``after`` is below 0, the first look, which
    only learns where to start)."""
    newest = store.newest_event_seq()
    if after < 0 or newest <= after:
        return newest, 0
    return newest, store.tasks_done_after(after)


def any_need(agents: Iterable[list[FleetAgentStatus]]) -> bool:
    """Whether anything waits on the person: the needs model's rows, project by project."""
    return any(needs_model.agent_needs(statuses) for statuses in agents)


def any_working(agents: Iterable[list[FleetAgentStatus]]) -> bool:
    """Whether any agent works now."""
    return any(status.state == "working" for statuses in agents for status in statuses)


def all_at_rest(agents: Iterable[list[FleetAgentStatus]]) -> bool:
    """Whether there are agents and every one is at rest (:data:`AT_REST`): a calm moment's
    fleet."""
    states = [status.state for statuses in agents for status in statuses]
    return bool(states) and all(state in AT_REST for state in states)


class StarAsk:
    """The star engine in one app run (``FleetApp(star=True)``, which ``run_ui`` passes; an app a
    test builds has none unless it asks)."""

    def __init__(self, app: App[Any]) -> None:
        self.app = app
        self.opened_at: datetime | None = None
        """When this run opened (``star._now``), for ``star.START_WAIT``."""
        self.ready = False
        """The open is recorded (:meth:`star_opened`): before it, no good moment is looked at."""
        self.starred = False
        """``star.json`` said starred at the open, or since: nothing more is read or asked."""
        self.asked = False
        """An ask was made in this run (counted, and shown unless a rule came as it was
        written): no other will."""
        self.looking = False
        """A look at ``gh`` runs: a good moment meanwhile waits for none."""
        self.done_seq: int | None = None
        """The newest board event the frame reads have seen; ``None`` before the first."""
        self.work = timedelta(0)
        """Agent work seen in this run: the time between frames while an agent worked."""
        self._last_frame: datetime | None = None
        self._was_working = False
        self._update_due = False
        self._note: str | None = None
        self._note_seen = False
        self._note_since = 0.0
        self._quiet_since: float | None = None
        self._reattach = "none"
        """The one-click update's word on the agents it kept (``FleetApp._reattached``):
        ``none`` (no such reopen), ``pending``, ``said``, or ``trouble`` (a warning or an error:
        no ask for this update)."""
        self.card: star_card.StarCard | None = None
        """The ask's card, once shown (SC1); ``None`` when the ask was the toast, or none."""
        self.outcome_said: Callable[[str, float], object] = self._thank
        """How a click's outcome is said (in the card, else a toast); tests may watch it."""

    # --- the open -------------------------------------------------------------------------

    def star_opened(self) -> None:
        """At the app's start, after its first frame: the open recorded off the UI thread
        (``star.opened``), then the 5th day's look and the update's, as they fall."""
        self.opened_at = star._now()
        if getattr(self.app, "after_update", False) and self._reattach == "none":
            self._reattach = "pending"  # the one-click update's reopen: its word is awaited
        if not toasts.CALM:
            return  # stock toasts have no button: never asked
        self._off_ui(self._record_open)

    def _record_open(self) -> None:
        known = first_board_event()
        fifth, updated = star.opened(__version__, known)
        state = star.load_state()
        self._on_ui(self._star_opened, fifth, updated, state.starred, state.no_start_wait)

    def _star_opened(self, fifth: bool, updated: bool, starred: bool, no_wait: bool) -> None:
        self.ready, self.starred = True, starred
        if starred:
            return
        if updated:
            self.star_updated()
        if fifth:
            wait = timedelta(0) if no_wait else star.START_WAIT
            due = max(wait - self._since_open(), timedelta(0)).total_seconds() + 1.0
            self.app.set_timer(due, lambda: self.consider(star.DAYS))

    def star_updated(self, note: str | None = None) -> None:
        """rlx was updated: UP1's ``note`` was shown (or the release in ``star.json`` changed).
        The ask comes once the screen has shown no toast for ``star.AFTER_NOTE_SECONDS``; once
        however both say it, in either order."""
        if note is not None:
            self._note = note
        if self._update_due:
            return
        self._update_due = True
        self._note_since = time.monotonic()
        self.app.set_timer(NOTE_LOOK_SECONDS, self._after_note)

    def reattach_said(self, trouble: bool) -> None:
        """The one-click update's reopen said what it found of the agents it kept
        (``FleetApp._reattached``); ``trouble``, a warning or an error: no ask for this
        update. Before or after :meth:`star_updated`, either order."""
        self._reattach = "trouble" if trouble else "said"

    def _after_note(self) -> None:
        """Look again each ``NOTE_LOOK_SECONDS`` until the screen has shown no toast for
        ``star.AFTER_NOTE_SECONDS``, then the ask. A reopen gone wrong, or toasts still showing
        :data:`QUIET_WAIT_AT_MOST` after the update was said: no ask for this update."""
        if self._reattach == "trouble" or self.asked or self.starred:
            return
        now = time.monotonic()
        if self._update_busy(now):
            return
        if self._quiet_since is None:
            self._quiet_since = now
        if now - self._quiet_since >= star.AFTER_NOTE_SECONDS:
            self.consider(star.UPDATED)
            return
        self.app.set_timer(NOTE_LOOK_SECONDS, self._after_note)

    def _update_busy(self, now: float) -> bool:
        """Whether the update's ask must wait (:meth:`_update_waits`). Busy, the look comes
        again, while :data:`QUIET_WAIT_AT_MOST` allows."""
        busy = self._update_waits(now)
        if busy:
            self._quiet_since = None
            if now - self._note_since < QUIET_WAIT_AT_MOST:
                self.app.set_timer(NOTE_LOOK_SECONDS, self._after_note)
        return busy

    def _update_waits(self, now: float) -> bool:
        """Whether the update's ask must wait, and nothing else: a toast shows, the reopen's
        word on the agents has yet to come, or UP1's note has yet to show (``notify`` posts it,
        and a timer can run before the app has taken it in)."""
        shown = [n.message for n in self.app._notifications]
        if self._note is not None and self._note in shown:
            self._note_seen = True
        return (
            bool(shown)
            or self._reattach == "pending"
            or (
                self._note is not None
                and not self._note_seen
                and now - self._note_since < NOTE_SHOWS_WITHIN
            )
        )

    # --- the frame ------------------------------------------------------------------------

    def done_after(self) -> int | None:
        """What the next frame read asks of the board: tasks done after this event (``-1``,
        the first look, only where to start), or ``None``, nothing, while no ask could follow."""
        if not self.ready or self.starred or self.asked or not self._setting_on():
            return None
        return -1 if self.done_seq is None else self.done_seq

    def star_frame(
        self,
        agents: dict[str, list[FleetAgentStatus]],
        board_seq: int | None = None,
        tasks_done: int = 0,
    ) -> None:
        """One painted frame: a win when a task reached done since the last; a calm moment when
        every agent came to rest (:data:`AT_REST`) after enough work; the work counted."""
        now = star._now()
        working = any_working(agents.values())
        if self._last_frame is not None and self._was_working:
            self.work += min(max(now - self._last_frame, timedelta(0)), FRAME_GAP_AT_MOST)
        rest = all_at_rest(agents.values())
        calm = self._was_working and rest and self.work >= star.CALM_AFTER_WORK
        self._last_frame, self._was_working = now, working
        if board_seq is not None:
            first = self.done_seq is None
            self.done_seq = board_seq
            if tasks_done > 0 and not first:
                self.consider(star.WIN)
                return
        if calm and not any_need(agents.values()):
            self.consider(star.CALM)

    # --- the ask --------------------------------------------------------------------------

    def _setting_on(self) -> bool:
        ui = getattr(self.app, "ui_shown", None)
        return bool(getattr(ui, "ask_for_star", True))

    def _whats_new_shown(self) -> bool:
        """Whether *What's new* opened by itself in this run (``cli.ui.whats_new``)."""
        return bool(getattr(getattr(self.app, "_whats_new", None), "shown", False))

    def _since_open(self) -> timedelta:
        return timedelta(0) if self.opened_at is None else star._now() - self.opened_at

    def moment(self, trigger: star.Trigger) -> star.Moment:
        """What the app knows now that ``star.json`` does not."""
        snapshot = getattr(self.app, "snapshot", None)
        agents = {} if snapshot is None else snapshot.agents
        return star.Moment(
            trigger,
            asked_this_run=self.asked,
            needs_you=any_need(agents.values()),
            dialog_open=isinstance(self.app.screen, ModalScreen),
            since_start=self._since_open(),
        )

    def star_why_not(self, trigger: star.Trigger, state: star.StarState) -> list[str]:
        """Why rlx may not ask now, at ``trigger``: ``star.why_not`` on ``state`` (read off the
        UI thread) with the app's moment."""
        return star.why_not(
            state,
            setting_on=self._setting_on(),
            silenced=bool(getattr(self.app, "silenced", False)),
            moment=self.moment(trigger),
            terminal=star._terminal(),
        )

    def consider(self, trigger: star.Trigger) -> None:
        """A good moment: off the UI thread, ``star.json``'s rules with the app's moment, then
        ``gh``; the ask shows if every rule still allows and ``gh`` says rlx is not starred, or
        cannot tell."""
        if not self.ready or self.starred or self.asked or self.looking or not toasts.CALM:
            return
        if not self._setting_on():
            return  # off: nothing read, nothing asked
        if trigger == star.UPDATED and self._whats_new_shown():
            return  # What's new opened for this update: one thing at a start is enough
        silenced = bool(getattr(self.app, "silenced", False))
        moment, terminal = self.moment(trigger), star._terminal()
        self.looking = True
        self._off_ui(lambda: self._star_look(trigger, silenced, moment, terminal))

    def _star_look(
        self, trigger: star.Trigger, silenced: bool, moment: star.Moment, terminal: str | None
    ) -> None:
        ok, state = False, None
        try:
            state = star.load_state()
            reasons = star.why_not(
                state, setting_on=True, silenced=silenced, moment=moment, terminal=terminal
            )
            if not reasons:
                ok = setting_on_in_file() and star.ready_to_ask(trigger, tasks_done_since)
                state = star.load_state()  # as the look left it
        finally:  # whatever happened, the look is over
            self._on_ui(self._star_looked, trigger, ok, state)

    def _star_looked(self, trigger: star.Trigger, ok: bool, state: star.StarState | None) -> None:
        self.looking = False
        if state is None:
            return
        if not ok:
            self.starred = state.starred
            return
        if self.asked or self.star_why_not(trigger, state):
            return  # a need, a dialog or a switch came meanwhile: the next good moment asks
        if trigger == star.UPDATED and (
            self._reattach == "trouble" or self._update_busy(time.monotonic())
        ):
            return  # a toast came meanwhile (the look waits again) or the reopen went wrong
        self.asked = True
        self._off_ui(lambda: self._record_ask(trigger))

    def _record_ask(self, trigger: star.Trigger) -> None:
        """Off the UI thread: the ask counted and rested in ``star.json`` (``star.record_ask``)
        before it shows. Shown first, with the write queued behind it, a quit right after could
        end the app before the write ran, and the next run asked again. Not written, it does
        not show at all."""
        if star.record_ask():
            self._on_ui(self._show_ask, trigger)

    def _show_ask(self, trigger: star.Trigger) -> None:
        """The ask, counted: the card, else ST1's toast. Should a need, a dialog, silence or
        the setting turned off have come while it was written, or for the update's ask a toast
        or the reopen's trouble, it does not show: counted and rested, as one closed. Read with
        :meth:`_update_waits`, not :meth:`_update_busy`: this ask is spent, and no look is to
        come again for it."""
        moment = self.moment(trigger)
        if (
            moment.needs_you
            or moment.dialog_open
            or not self._setting_on()
            or getattr(self.app, "silenced", False)
        ):
            return
        if trigger == star.UPDATED and (
            self._reattach == "trouble" or self._update_waits(time.monotonic())
        ):
            return
        self.card = star_card.show_card(
            self.app,
            trigger,
            pressed=self.star_pressed,
            closed=self._star_closed,
            timeout=star.ASK_SECONDS,
        )
        if self.card is not None:
            return
        toasts.show_ask(  # too narrow or too short a screen for the card: ST1's toast
            self.app,
            star.WORDS[trigger],
            button=star.BUTTON,
            pressed=self.star_pressed,
            closed=self._star_closed,
            timeout=star.ASK_SECONDS,
        )

    def _star_closed(self) -> None:
        """Not now, Escape, ``✕``, or the time ran out: rested ``star.SNOOZE``, written off the
        UI thread."""
        self._off_ui(star.snooze_ask)

    def star_pressed(self) -> None:
        """The button: rlx starred through ``gh``, or its page opened, off the UI thread."""
        self.starred = True  # asks no more in this run, whatever the outcome
        self._off_ui(self._star_it)

    def _star_it(self) -> None:
        outcome = star.star_clicked()
        seconds = 20.0 if outcome == "address" else OUTCOME_SECONDS
        self._on_ui(self.outcome_said, star.OUTCOME_SAID[outcome], seconds)

    def _thank(self, said: str, seconds: float) -> None:
        """The outcome said in place, in the card that asked; else (the toast asked, or the card
        has gone) as a toast."""
        card = self.card
        if card is not None and card.is_attached and not card.gone:
            card.show_card_outcome(said, seconds)
            return
        self.app.notify(said, severity="information", timeout=seconds, markup=False)

    # --- threads --------------------------------------------------------------------------

    def _off_ui(self, work: Callable[[], None]) -> None:
        self.app.run_worker(
            work, name=STAR_WORKER, group=STAR_WORKER, thread=True, exit_on_error=False
        )

    def _on_ui(self, then: Callable[..., object], *args: object) -> None:
        """``then(*args)`` on the UI thread; nothing once the app has gone."""
        with contextlib.suppress(RuntimeError):
            self.app.call_from_thread(then, *args)
