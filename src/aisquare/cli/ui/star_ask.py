"""The star engine's part in asq (ST1): the four good moments, wired to the app's own events,
and the ask that follows one when every rule allows it.

``services.star`` keeps the state, asks ``gh`` and says when rlx may ask; this decides when to
look, from what the app already sees:

- **a win** (``star.WIN``): the fleet's frame read (``FleetApp._paint_fleet``) counts the tasks
  that reached done on any board since the frame before, in the read's own store session; one
  more done, with ``star.WINS_BEFORE_ASK`` since rlx first saw this home, is a win.
- **rlx updated** (``star.UPDATED``): the start after an update, said by UP1's note (asq's
  ``RESTART_AFTER_UPDATE``) or by ``star.json``'s release being another; asked
  ``star.AFTER_NOTE_SECONDS`` after that note has gone, never beside it.
- **a calm moment** (``star.CALM``): the frame where no agent works any more, no need waits, and
  this run has seen ``star.CALM_AFTER_WORK`` of agent work.
- **the 5th day** (``star.DAYS``): the open on the 5th distinct day rlx was opened, once the 2
  minutes after the open have passed.

At a good moment, :meth:`StarAsk.consider` reads the rules (``star.why_not``) with what only the
app knows (asked already this run, a need waiting, a dialog open, the time since the open);
then ``gh`` is asked off the UI thread (``star.ready_to_ask``); then the rules once more, and the
ask shows (``toasts.show_ask``). Its button stars rlx off the UI thread (``star.star_clicked``) and
says what it did; ``✕`` or the time running out rests it (``star.snooze_ask``).

Never a need (RELAX): it touches no bell, no needs-you mark, no phone push, nothing but the
toast. Off (App settings ▸ Display), it reads nothing and asks ``gh`` nothing.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from textual.screen import ModalScreen

from aisquare.cli.ui import toasts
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

OUTCOME_SECONDS = 8.0
"""How long a click's thanks stays; the address, which a person may copy, 20."""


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
        """An ask showed in this run: no other will."""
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
        self.outcome_said: Callable[[str, float], object] = self._thank
        """How a click's outcome is said (a toast); tests may watch it."""

    # --- the open -------------------------------------------------------------------------

    def star_opened(self) -> None:
        """At the app's start, after its first frame: the open recorded off the UI thread
        (``star.opened``), then the 5th day's look and the update's, as they fall."""
        self.opened_at = star._now()
        if not toasts.CALM:
            return  # stock toasts have no button: never asked
        self._off_ui(self._record_open)

    def _record_open(self) -> None:
        known = first_board_event()
        fifth, updated = star.opened(__version__, known)
        starred = star.load_state().starred
        self._on_ui(self._star_opened, fifth, updated, starred)

    def _star_opened(self, fifth: bool, updated: bool, starred: bool) -> None:
        self.ready, self.starred = True, starred
        if starred:
            return
        if updated:
            self.star_updated()
        if fifth:
            wait = timedelta(0) if star.load_state().no_start_wait else star.START_WAIT
            due = max(wait - self._since_open(), timedelta(0)).total_seconds() + 1.0
            self.app.set_timer(due, lambda: self.consider(star.DAYS))

    def star_updated(self, note: str | None = None) -> None:
        """rlx was updated: UP1's ``note`` was shown (or the release in ``star.json`` changed).
        The ask comes ``star.AFTER_NOTE_SECONDS`` after the note has gone, once however both
        say it."""
        if note is not None:
            self._note = note
        if self._update_due:
            return
        self._update_due = True
        self._note_since = time.monotonic()
        self.app.set_timer(NOTE_LOOK_SECONDS, self._after_note)

    def _after_note(self) -> None:
        """Look again while the note shows, or has yet to; once it has gone, the ask's wait."""
        note = self._note
        if note is not None:
            if any(n.message == note for n in self.app._notifications):
                self._note_seen = True
                self.app.set_timer(NOTE_LOOK_SECONDS, self._after_note)
                return
            waited = time.monotonic() - self._note_since
            if not self._note_seen and waited < NOTE_SHOWS_WITHIN:
                self.app.set_timer(NOTE_LOOK_SECONDS, self._after_note)
                return
        self.app.set_timer(star.AFTER_NOTE_SECONDS, lambda: self.consider(star.UPDATED))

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
        the agents stopped working after enough work; the work counted."""
        now = star._now()
        working = any_working(agents.values())
        if self._last_frame is not None and self._was_working:
            self.work += min(max(now - self._last_frame, timedelta(0)), FRAME_GAP_AT_MOST)
        calm = self._was_working and not working and self.work >= star.CALM_AFTER_WORK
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

    def star_why_not(self, trigger: star.Trigger) -> list[str]:
        """Why rlx may not ask now, at ``trigger``: ``star.why_not`` with the app's moment."""
        return star.why_not(
            star.load_state(),
            setting_on=self._setting_on(),
            silenced=bool(getattr(self.app, "silenced", False)),
            moment=self.moment(trigger),
            terminal=star._terminal(),
        )

    def consider(self, trigger: star.Trigger) -> None:
        """A good moment: when every rule allows, ``gh`` is asked off the UI thread, and the ask
        shows if it says rlx is not starred, or cannot tell."""
        if not self.ready or self.starred or self.asked or self.looking or not toasts.CALM:
            return
        if self.star_why_not(trigger):
            return
        self.looking = True
        self._off_ui(lambda: self._star_look(trigger))

    def _star_look(self, trigger: star.Trigger) -> None:
        ok = False
        try:
            ok = setting_on_in_file() and star.ready_to_ask(trigger, tasks_done_since)
        finally:  # whatever happened, the look is over
            self._on_ui(self._star_looked, trigger, ok)

    def _star_looked(self, trigger: star.Trigger, ok: bool) -> None:
        self.looking = False
        if not ok:
            self.starred = star.load_state().starred
            return
        if self.asked or self.star_why_not(trigger):
            return  # a need, a dialog or a switch came meanwhile: the next good moment asks
        self.asked = True
        star.record_ask()
        toasts.show_ask(
            self.app,
            star.WORDS[trigger],
            button=star.BUTTON,
            pressed=self.star_pressed,
            closed=star.snooze_ask,
            timeout=star.ASK_SECONDS,
        )

    def star_pressed(self) -> None:
        """The button: rlx starred through ``gh``, or its page opened, off the UI thread."""
        self.starred = True  # asks no more in this run, whatever the outcome
        self._off_ui(self._star_it)

    def _star_it(self) -> None:
        outcome = star.star_clicked()
        seconds = 20.0 if outcome == "address" else OUTCOME_SECONDS
        self._on_ui(self.outcome_said, star.OUTCOME_SAID[outcome], seconds)

    def _thank(self, said: str, seconds: float) -> None:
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
