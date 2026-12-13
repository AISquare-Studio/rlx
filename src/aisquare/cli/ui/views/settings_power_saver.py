"""App settings ▸ User preferences ▸ *Power saver* (PS1, the owner's ask): keep rlx to a CPU and a
memory budget while a person needs the machine (a call, a shared screen).

Built of the settings' kit (``cli.ui.settings_kit``): its :class:`Section`, a
:class:`SettingRow` for the switch (``[power_saver] enabled``, the kit's compact Switch) and one
for each slider. On, the two sliders show under it, the CPU limit and the memory limit, each a
percentage, with what it comes to on this machine on a status line under it (``about 3.5 of
14 cores``), said again as the slider moves; then the live line, ``rlx now: 18% CPU · 9%
memory``, read every few seconds while it shows; and the one short line that it is best
effort (``services.power_saver.BEST_EFFORT``). On Linux the switch's row says on a status line
under it, off as on, before anything is lowered, that what it lowers stays at nice 19 until
it ends (``services.power_saver.before_on_said``).

What each setting does is the page's panel's (SU2, ``settings_kit.HelpPanel``): each row's
``help`` (:data:`SWITCH_ABOUT`, :data:`CPU_ABOUT`, :data:`MEMORY_ABOUT`: why it is best
effort) and the section's ``about``. Only what is so now is drawn here. What rlx does with them is
``services.power_saver``'s.

Saved as everything here is (M5, ``cli.ui.save_model``): the switch at once; a slider once it
rests, :data:`SAVE_AFTER` seconds after its last step, so holding → keeps one change, not one a
step; ctrl+z takes either back, and takes the first change ever made to one back to not set,
so it follows the system default again (CF1). A limit the file holds off its range or its step
was put on the nearest one as it was read, and a line under the sliders says so (never silent)
until a slider saves a value of its own.

The tray's *Power saver* item and ``rlx power-saver on|off`` turn the same switch; the section
follows the file while it shows (:data:`FILE_EVERY`, off the UI thread), so a switch turned
there shows here, unless a change of the person's here is not saved yet. The bottom bar's
toggle in this rlx (QT1) tells the section as it saves (``FleetApp.on_power_saver_toggled``,
:meth:`PowerSaverSection.follow_power_saver`), so the switch moves with the click, not up to
:data:`FILE_EVERY` later (SF1).
"""

from __future__ import annotations

import functools
import sys
from collections.abc import Callable

from rich.cells import cell_len
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.timer import Timer
from textual.widgets import Static, Switch
from textual.worker import Worker, WorkerState

from aisquare.cli.ui.power_saver_mark import PowerSaverShown
from aisquare.cli.ui.save_model import page_of
from aisquare.cli.ui.settings_kit import Note, Section, SettingRow
from aisquare.cli.ui.ticks import while_running
from aisquare.cli.ui.widgets.slider import Slider
from aisquare.core.config import POWER_SAVER_RANGES, AppConfig, Key, PowerSaverSettings
from aisquare.core.version import PRODUCT_NAME
from aisquare.services import power_saver
from aisquare.services import settings as settings_service

TITLE = ("Power saver", f"keep {PRODUCT_NAME} light while you need the machine")
LABEL = f"Limit {PRODUCT_NAME}'s CPU and memory"
"""The switch's words: what it does, under the section's title (the manager's review). Off,
the section is this one row: its title's words say what it is for."""
SWITCH_ABOUT = (
    f"Agents run at background priority; spawns and test runs wait while {PRODUCT_NAME} is "
    "over a limit."
)
"""What the switch does: the settings' panel's words for its row (SU2), as for each slider's."""
CPU_LABEL = "CPU limit"
MEMORY_LABEL = "Memory limit"
CPU_ABOUT = "Over it, spawns and test runs wait. Work already running finishes its current step."
MEMORY_ABOUT = (
    "Over it, spawns and test runs wait; an idle agent is paused, the only way to free memory."
)
"""What each limit does, with why it is best effort (:data:`power_saver.BEST_EFFORT`, the
short line under the sliders): each fits the panel's two lines at 80x24."""
READING = f"{PRODUCT_NAME} now: reading…"
NO_FLEET = "No agents on Windows: nothing to hold back."
"""The live line's place on Windows, where rlx runs no agents: what is so, one short line
(SU2), as Linux's before-on line is."""

TITLE_ID = "power-saver-title"
SWITCH_ROW = "power-saver-switch-row"
SWITCH = "power-saver-enabled"
LIMITS = "power-saver-limits"
CPU = "power-saver-cpu"
MEMORY = "power-saver-memory"
CPU_HELP = "power-saver-cpu-help"
MEMORY_HELP = "power-saver-memory-help"
NOW_LINE = "power-saver-now"
NOTE = "power-saver-note"
BEFORE_ON = "power-saver-before-on"
CLAMPED = "power-saver-clamped"
CPU_UNREAD = "a share of this machine's cores"
MEMORY_UNREAD = "a share of this machine's memory"
"""A status line's words before the machine's size is read."""

MACHINE_WORKER = "settings-power-saver-machine"
NOW_WORKER = "settings-power-saver-now"
FILE_WORKER = "settings-power-saver-file"
"""The reads of the machine's size, of rlx's share now, and of ``[power_saver]`` in the file:
ones an Update waits out (``ui.app._waited_reads``)."""
FILE_EVERY = 2.0
"""Seconds between the section's reads of the file while it shows."""

SAVE_AFTER = 0.6
"""Seconds a slider rests before its value is saved: one change for a run of steps."""

SLIDERS = {CPU: "cpu_percent", MEMORY: "memory_percent"}
"""Each slider's ``[power_saver]`` key."""
SAID = {"cpu_percent": "the CPU limit", "memory_percent": "the memory limit"}


def limit_percent(value: int) -> str:
    """A limit on its slider: ``25%``. What it comes to here is its row's status line."""
    return f"{value}%"


def _percent_width() -> int:
    """The cells the widest limit takes on either slider: the two tracks one length."""
    return max(
        cell_len(limit_percent(end))
        for found in POWER_SAVER_RANGES.values()
        for end in (found.low, found.high)
    )


def now_line(found: power_saver.Now) -> str:
    """``rlx now: 18% CPU · 9% memory``, and what is over, when it is."""
    if found.usage is None:
        return f"{PRODUCT_NAME} now: not measured"
    line = f"{PRODUCT_NAME} now: {found.usage.said()}"
    if found.verdict.over:
        line += f" · over: {found.verdict.why(found.usage, found.settings)}"
    return line


def read_now() -> power_saver.Now:
    """Power saver as it stands, off the UI thread (``power_saver.now_reading``)."""
    return power_saver.now_reading()


class _FileRead:
    """A read of ``[power_saver]``, and how many saves there were here as it began."""

    def __init__(self, settings: PowerSaverSettings, saves: int) -> None:
        self.settings = settings
        self.saves = saves


def _file_read(saves: int) -> _FileRead:
    """``[power_saver]`` as the file holds it now (a worker's: never the UI thread)."""
    return _FileRead(settings_service.power_saver_settings(), saves)


class PowerSaverSection(Vertical):
    """The *Power saver* section: the switch, and under it while it is on the two sliders, the
    live line and the note."""

    DEFAULT_CSS = """
    PowerSaverSection { height: auto; }
    PowerSaverSection #power-saver-switch-row { margin-bottom: 0; }
    PowerSaverSection #power-saver-limits { height: auto; margin-top: 1; }
    PowerSaverSection #power-saver-clamped { color: $warning; margin-bottom: 1; }
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._shown = PowerSaverSettings()
        """What the file held as the controls were last set: what ctrl+z puts back."""
        self._machine = power_saver.Machine(None, None)
        self._save_timer: Timer | None = None
        self._pending: dict[str, int] = {}
        """Each slider's key → the value it rests at, not saved yet."""
        self._before: PowerSaverSettings | None = None
        """What the file held before the run of steps :attr:`_pending` holds: Undo's value."""
        self._now_timer: Timer | None = None
        self._file_timer: Timer | None = None
        self._saves = 0
        """Each save here counts one: a read of the file begun before it is stale."""
        self._showing = False
        """Between its Show and its Hide: the live line is read only then. App settings stays
        mounted behind another page, and the bottom bar's toggle shows power saver here from
        any page (SF1); its reads started on the hidden page (reviewer of SF1)."""

    # --- composing ----------------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        settings = settings_service.power_saver_settings()
        self._shown = settings
        yield Section(*TITLE, id=TITLE_ID)
        before = power_saver.before_on_said()
        yield SettingRow(
            LABEL,
            Switch(settings.enabled, id=SWITCH),
            help=SWITCH_ABOUT,
            # Linux: said while off, before anything is lowered: a warning before acting, so
            # state, drawn under the switch (SU2). The row's own line, so the row keeps the
            # kit's one blank line after it, as every row does.
            status=None if before is None else Static(Text(before), id=BEFORE_ON),
            id=SWITCH_ROW,
        )
        limits = Vertical(id=LIMITS)
        limits.display = settings.enabled
        width = _percent_width()
        with limits:
            for key, label, about, slider_id, help_id in (
                ("cpu_percent", CPU_LABEL, CPU_ABOUT, CPU, CPU_HELP),
                ("memory_percent", MEMORY_LABEL, MEMORY_ABOUT, MEMORY, MEMORY_HELP),
            ):
                found = POWER_SAVER_RANGES[key]
                value = getattr(settings, key)
                row = SettingRow(
                    label,
                    Slider(
                        value,
                        minimum=found.low,
                        maximum=found.high,
                        step=found.step,
                        formatter=limit_percent,
                        value_width=width,
                        id=slider_id,
                    ),
                    help=about,
                    # What it comes to on this machine, said again as it moves: state (SU2).
                    status=Static(Text(self._comes_to(key, value)), id=help_id),
                )
                row.display = settings.enabled  # hidden, Search settings lists it not
                yield row
            clamped = Note("\n".join(settings.clamp_lines()), id=CLAMPED)
            clamped.display = bool(settings.clamped)
            yield clamped
            yield Note(NO_FLEET if sys.platform == "win32" else READING, id=NOW_LINE)
            yield Note(power_saver.BEST_EFFORT, id=NOTE)

    def _comes_to(self, key: str, value: int) -> str:
        """What a limit comes to on this machine, its slider's status line."""
        if key == "cpu_percent":
            return self._machine.cores_of(value) or CPU_UNREAD
        return self._machine.memory_of(value) or MEMORY_UNREAD

    def _say_limits(self) -> None:
        """Each slider's status line, as its value now stands."""
        for slider_id, help_id in ((CPU, CPU_HELP), (MEMORY, MEMORY_HELP)):
            value = self.query_one(f"#{slider_id}", Slider).value
            words = self._comes_to(SLIDERS[slider_id], value)
            self.query_one(f"#{help_id}", Static).update(Text(words))

    def on_mount(self) -> None:
        self.run_worker(
            power_saver.this_machine,
            name=MACHINE_WORKER,
            group=MACHINE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    # --- the live line ------------------------------------------------------------------------

    def on_show(self) -> None:
        self._showing = True
        self._follow_now(self._shown.enabled)
        self._follow_file(True)

    def on_hide(self) -> None:
        self._showing = False
        self._follow_now(False)
        self._follow_file(False)

    def on_unmount(self) -> None:
        self._showing = False
        self._follow_now(False)
        self._follow_file(False)
        self._save_pending(leaving=True)

    # --- the file -----------------------------------------------------------------------------

    def _follow_file(self, on: bool) -> None:
        """``[power_saver]`` read every :data:`FILE_EVERY` while the section shows: the tray
        or ``rlx power-saver`` turning it on shows here."""
        if on:
            if self._file_timer is None:
                self._file_timer = self.set_interval(FILE_EVERY, self.read_power_saver_file)
        elif self._file_timer is not None:
            self._file_timer.stop()
            self._file_timer = None

    @while_running
    def read_power_saver_file(self) -> None:
        """The file's ``[power_saver]``, off the UI thread; one read at a time."""
        if any(w.name == FILE_WORKER and not w.is_finished for w in self.workers):
            return
        self.run_worker(
            functools.partial(_file_read, self._saves),
            name=FILE_WORKER,
            group=FILE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def follow_power_saver_file(self, settings: PowerSaverSettings, saves: int) -> None:
        """What a read of the file found, shown, unless it is stale: a save here since it
        began (``saves``), or a change here not saved yet."""
        if saves != self._saves or self._pending or settings == self._shown:
            return
        self._shown = settings
        self._show(settings)

    def follow_power_saver(self, settings: PowerSaverSettings) -> None:
        """Power saver as another control of this rlx just saved it (the bottom bar's toggle,
        QT1): shown at once, not at the next read of the file (:data:`FILE_EVERY`). A read of
        the file begun before it is stale. A slider resting at a value not saved yet stays
        where it rests, and saves as it would have (:meth:`_save_pending`); its Undo keeps the
        switch as the toggle left it, rather than turning power saver back the way it was
        before the slider moved (reviewer of SF1). Hidden (another page shows), the section
        starts no live line: :meth:`on_show` does, as it is shown again."""
        self._saves += 1
        if self._before is not None:
            self._before = self._before.model_copy(update={"enabled": settings.enabled})
        self._shown = settings
        self._show(settings.model_copy(update=self._pending) if self._pending else settings)
        page = page_of(self)
        if page is not None:  # a refusal said under the switch is about a value gone now
            page.accept(self.query_one(f"#{SWITCH}", Switch))

    def _follow_now(self, on: bool) -> None:
        """The live line read every :data:`~aisquare.services.power_saver.TICK_SECONDS` while
        power saver is on and the section shows; never on Windows, which runs no fleet."""
        if on and sys.platform != "win32":
            if self._now_timer is None:
                self._now_timer = self.set_interval(power_saver.TICK_SECONDS, self.read_now)
            self.read_now()
        elif self._now_timer is not None:
            self._now_timer.stop()
            self._now_timer = None

    @while_running
    def read_now(self) -> None:
        """rlx's share now, off the UI thread; one read at a time."""
        if any(w.name == NOW_WORKER and not w.is_finished for w in self.workers):
            return
        self.run_worker(
            read_now, name=NOW_WORKER, group=NOW_WORKER, thread=True, exit_on_error=False
        )

    @on(Worker.StateChanged)
    def _power_saver_read(self, event: Worker.StateChanged) -> None:
        worker = event.worker
        if worker.name not in (MACHINE_WORKER, NOW_WORKER, FILE_WORKER):
            return
        event.stop()
        if event.state is not WorkerState.SUCCESS:
            return
        result = worker.result
        if isinstance(result, power_saver.Machine):
            self._machine = result
            self._say_limits()
        elif isinstance(result, power_saver.Now):
            self.query_one(f"#{NOW_LINE}", Static).update(Text(now_line(result)))
        elif isinstance(result, _FileRead):
            self.follow_power_saver_file(result.settings, result.saves)

    # --- the switch ---------------------------------------------------------------------------

    @on(Switch.Changed, f"#{SWITCH}")
    def _power_saver_switched(self, event: Switch.Changed) -> None:
        event.stop()
        on = bool(event.value)
        before = self._shown
        held = settings_service.held_keys()  # an Undo of a first change unsets it (CF1)
        problem = self._keep_power_saver(lambda: settings_service.set_power_saver(on))
        if problem is not None:
            self._refused(event.switch, problem, before)
            return
        self._show(self._shown)
        page = page_of(self)
        if page is not None:
            added = settings_service.added_since(held)
            page.accept(event.switch)
            page.kept(
                f"power saver: {'on' if on else 'off'}",
                lambda: self._put_power_saver_back(before, added),
            )

    # --- the sliders --------------------------------------------------------------------------

    @on(Slider.Changed)
    def _limit_moved(self, event: Slider.Changed) -> None:
        key = SLIDERS.get(event.slider.id or "")
        if key is None:
            return
        event.stop()
        self._say_limits()
        if getattr(self._shown, key) == event.value and key not in self._pending:
            return  # what the file holds already
        if not self._pending:
            self._before = self._shown
        self._pending[key] = event.value
        if self._save_timer is not None:
            self._save_timer.stop()
        self._save_timer = self.set_timer(SAVE_AFTER, self._save_pending)

    def _save_pending(self, *, leaving: bool = False) -> None:
        """The sliders' resting values saved, one change for the run of steps. ``leaving``:
        the section is being taken down (the app quits, the page closes), its controls going
        with it, so it saves and shows nothing."""
        if self._save_timer is not None:
            self._save_timer.stop()
            self._save_timer = None
        pending, self._pending = self._pending, {}
        before = self._before or self._shown
        self._before = None
        if not pending:
            return
        held = None if leaving else settings_service.held_keys()  # for an Undo (CF1)
        for key, value in pending.items():
            problem = self._keep_power_saver(
                functools.partial(settings_service.set_power_saver_limit, key, value)
            )
            if problem is not None:
                if self.is_attached and not leaving:
                    self.notify(problem, severity="error", timeout=8, markup=False)
                    self._show(before)
                return
        if leaving or not self.is_attached:
            return  # saved as the page went: nobody left to tell
        self._show(self._shown)
        page = page_of(self)
        if page is not None:
            said = " and ".join(f"{SAID[key]}: {value}%" for key, value in pending.items())
            added = settings_service.added_since(held)
            page.kept(said, lambda: self._put_power_saver_back(before, added))

    # --- keeping and showing -----------------------------------------------------------------

    def _keep_power_saver(self, write: Callable[[], PowerSaverSettings]) -> str | None:
        """Run ``write`` (a writer of ``services.settings``) and keep what the file now holds;
        why not, when the config would not take it."""
        try:
            saved = write()
        except settings_service.NotTheOwners as exc:  # an asq in an agent's shell (PS1)
            return str(exc)
        except OSError as exc:  # the operator's filesystem saying no
            return f"could not write the config — power saver is left as it was: {exc}"
        except Exception as exc:  # a broken config.toml: said, nothing written
            return f"config unreadable — power saver is left as it was: {exc}"
        finally:
            self._saves += 1  # a read of the file begun before this is stale
        self._shown = saved
        return None

    def _put_power_saver_back(
        self, settings: PowerSaverSettings, unset: frozenset[Key] = frozenset()
    ) -> bool:
        """ctrl+z: power saver as the file held it before, saved and shown; a key the change
        set for the first time ever (``unset``) not set again, so it follows the default (CF1,
        ``services.settings.put_power_saver_back``)."""
        problem = self._keep_power_saver(
            functools.partial(settings_service.put_power_saver_back, settings, unset=unset)
        )
        if problem is not None:
            self.notify(problem, severity="error", timeout=8, markup=False)
            return False
        self._show(self._shown)
        return True

    def _refused(self, switch: Switch, why: str, before: PowerSaverSettings) -> None:
        page = page_of(self)
        if page is not None:
            page.refuse(switch, why)
        else:
            self.notify(why, severity="error", timeout=8, markup=False)
        self._show(before)

    def _show(self, settings: PowerSaverSettings) -> None:
        """The controls as ``settings`` say, none of them posting a change."""
        with self.prevent(Switch.Changed, Slider.Changed):
            self.query_one(f"#{SWITCH}", Switch).value = settings.enabled
            self.query_one(f"#{CPU}", Slider).value = settings.cpu_percent
            self.query_one(f"#{MEMORY}", Slider).value = settings.memory_percent
        self.query_one(f"#{LIMITS}", Vertical).display = settings.enabled
        for row in self.query_one(f"#{LIMITS}").query(SettingRow):
            row.display = settings.enabled  # Search settings lists a shown row only
        self._say_limits()
        clamped = self.query_one(f"#{CLAMPED}", Static)
        clamped.update(Text("\n".join(settings.clamp_lines())))
        clamped.display = bool(settings.clamped)
        self._follow_now(settings.enabled and self._showing)
        self.post_message(PowerSaverShown(settings))  # the sidebar's mark, now, not next frame

    def reread(self, config: AppConfig) -> None:
        """The form re-read the file (Reset all, a page opened again): what it holds now."""
        self._pending = {}
        if self._save_timer is not None:
            self._save_timer.stop()
            self._save_timer = None
        self._saves += 1  # a read of the file begun before this one is stale
        self._shown = config.power_saver
        self._show(self._shown)
