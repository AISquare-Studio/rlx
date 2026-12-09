"""App settings ▸ User preferences ▸ *Power saver* (PS1, the owner's ask): keep rlx to a CPU and a
memory budget while a person needs the machine (a call, a shared screen).

A switch (``[power_saver] enabled``). On, two sliders show under it, the CPU limit and the memory
limit, each saying what it comes to on this machine (``25% · about 3.5 of 14 cores``); then the
live line, ``rlx now: 18% CPU · 9% memory``, read every few seconds while it shows; and the
honest note that it is best effort (``services.power_saver.BEST_EFFORT``). What rlx does with
them is ``services.power_saver``'s.

Saved as everything here is (M5, ``cli.ui.save_model``): the switch at once; a slider once it
rests, :data:`SAVE_AFTER` seconds after its last step, so holding → keeps one change, not one a
step; ctrl+z takes either back. A limit the file holds off its range or its step was put on the
nearest one as it was read, and a line under the sliders says so (never silent) until a slider
saves a value of its own.

The tray's *Power saver* item and ``rlx power-saver on|off`` turn the same switch; the page shows
what the file holds each time it is opened (App settings re-reads it).
"""

from __future__ import annotations

import functools
import sys
from collections.abc import Callable

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.timer import Timer
from textual.widgets import Label, Static, Switch
from textual.worker import Worker, WorkerState

from aisquare.cli.ui.power_saver_mark import PowerSaverShown
from aisquare.cli.ui.save_model import page_of
from aisquare.cli.ui.ticks import while_running
from aisquare.cli.ui.widgets.slider import Slider
from aisquare.core.config import POWER_SAVER_RANGES, AppConfig, PowerSaverSettings
from aisquare.core.version import PRODUCT_NAME
from aisquare.services import power_saver
from aisquare.services import settings as settings_service

TITLE = ("Power saver", f"keep {PRODUCT_NAME} light while you need the machine")
LABEL = f"Limit {PRODUCT_NAME}'s CPU and memory"
"""The switch's words: what it does, under the section's title (the manager's review). Off,
the section is this one row: its title's words say what it is for."""
CPU_LABEL = "CPU limit"
MEMORY_LABEL = "Memory limit"
READING = f"{PRODUCT_NAME} now: reading…"
NO_FLEET = f"{PRODUCT_NAME} runs no agents on Windows: there is nothing here to hold back."

SWITCH = "power-saver-enabled"
LIMITS = "power-saver-limits"
CPU = "power-saver-cpu"
MEMORY = "power-saver-memory"
NOW_LINE = "power-saver-now"
NOTE = "power-saver-note"
CLAMPED = "power-saver-clamped"

MACHINE_WORKER = "settings-power-saver-machine"
NOW_WORKER = "settings-power-saver-now"
"""The reads of the machine's size and of rlx's share now: ones an Update waits out
(``ui.app._waited_reads``)."""

SAVE_AFTER = 0.6
"""Seconds a slider rests before its value is saved: one change for a run of steps."""

SLIDERS = {CPU: "cpu_percent", MEMORY: "memory_percent"}
"""Each slider's ``[power_saver]`` key."""
SAID = {"cpu_percent": "the CPU limit", "memory_percent": "the memory limit"}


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


class PowerSaverSection(Vertical):
    """The *Power saver* section: the switch, and under it while it is on the two sliders, the
    live line and the note."""

    DEFAULT_CSS = """
    PowerSaverSection { height: auto; }
    PowerSaverSection #power-saver-limits { height: auto; }
    PowerSaverSection .power-saver-label { width: 1fr; height: 1; margin-top: 1; }
    PowerSaverSection Slider { margin: 0; }
    PowerSaverSection #power-saver-now { margin-top: 1; margin-bottom: 0; }
    PowerSaverSection #power-saver-clamped { color: $warning; height: auto; margin-bottom: 1; }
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

    # --- composing ----------------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        # Here, not at the top: App settings, which holds the form's format, mounts this.
        from aisquare.cli.ui.views.app_settings import section_title

        settings = settings_service.power_saver_settings()
        self._shown = settings
        yield Static(section_title(*TITLE), id="power-saver-title", classes="section")
        with Horizontal(classes="row preference"):
            yield Label(LABEL, classes="preference-label")
            yield Switch(settings.enabled, id=SWITCH)
        limits = Vertical(id=LIMITS)
        limits.display = settings.enabled
        with limits:
            cpu, memory = POWER_SAVER_RANGES["cpu_percent"], POWER_SAVER_RANGES["memory_percent"]
            yield Label(CPU_LABEL, classes="power-saver-label")
            yield Slider(
                settings.cpu_percent,
                minimum=cpu.low,
                maximum=cpu.high,
                step=cpu.step,
                formatter=self._machine.cores_said,
                id=CPU,
                compact=True,
            )
            yield Label(MEMORY_LABEL, classes="power-saver-label")
            yield Slider(
                settings.memory_percent,
                minimum=memory.low,
                maximum=memory.high,
                step=memory.step,
                formatter=self._machine.memory_said,
                id=MEMORY,
                compact=True,
            )
            clamped = Static(Text("\n".join(settings.clamp_lines())), id=CLAMPED)
            clamped.display = bool(settings.clamped)
            yield clamped
            yield Static(
                Text(NO_FLEET if sys.platform == "win32" else READING),
                id=NOW_LINE,
                classes="about",
            )
            yield Static(Text(power_saver.BEST_EFFORT), id=NOTE, classes="about")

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
        self._follow_now(self._shown.enabled)

    def on_hide(self) -> None:
        self._follow_now(False)

    def on_unmount(self) -> None:
        self._follow_now(False)
        self._save_pending()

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
        if worker.name not in (MACHINE_WORKER, NOW_WORKER):
            return
        event.stop()
        if event.state is not WorkerState.SUCCESS:
            return
        result = worker.result
        if isinstance(result, power_saver.Machine):
            self._machine = result
            self._show_machine()
        elif isinstance(result, power_saver.Now):
            self.query_one(f"#{NOW_LINE}", Static).update(Text(now_line(result)))

    def _show_machine(self) -> None:
        """The sliders say what each limit comes to here, in columns of one width, so the two
        tracks are as long as each other."""
        cpu = self.query_one(f"#{CPU}", Slider)
        memory = self.query_one(f"#{MEMORY}", Slider)
        cpu.set_formatter(self._machine.cores_said)
        memory.set_formatter(self._machine.memory_said)
        width = max(cpu.value_width, memory.value_width)
        cpu.set_formatter(self._machine.cores_said, value_width=width)
        memory.set_formatter(self._machine.memory_said, value_width=width)

    # --- the switch ---------------------------------------------------------------------------

    @on(Switch.Changed, f"#{SWITCH}")
    def _power_saver_switched(self, event: Switch.Changed) -> None:
        event.stop()
        on = bool(event.value)
        before = self._shown
        problem = self._keep_power_saver(lambda: settings_service.set_power_saver(on))
        if problem is not None:
            self._refused(event.switch, problem, before)
            return
        self._show(self._shown)
        page = page_of(self)
        if page is not None:
            page.accept(event.switch)
            page.kept(
                f"power saver: {'on' if on else 'off'}",
                lambda: self._put_power_saver_back(before),
            )

    # --- the sliders --------------------------------------------------------------------------

    @on(Slider.Changed)
    def _limit_moved(self, event: Slider.Changed) -> None:
        key = SLIDERS.get(event.slider.id or "")
        if key is None:
            return
        event.stop()
        if getattr(self._shown, key) == event.value and key not in self._pending:
            return  # what the file holds already
        if not self._pending:
            self._before = self._shown
        self._pending[key] = event.value
        if self._save_timer is not None:
            self._save_timer.stop()
        self._save_timer = self.set_timer(SAVE_AFTER, self._save_pending)

    def _save_pending(self) -> None:
        """The sliders' resting values saved, one change for the run of steps."""
        if self._save_timer is not None:
            self._save_timer.stop()
            self._save_timer = None
        pending, self._pending = self._pending, {}
        before = self._before or self._shown
        self._before = None
        if not pending:
            return
        for key, value in pending.items():
            problem = self._keep_power_saver(
                functools.partial(settings_service.set_power_saver_limit, key, value)
            )
            if problem is not None:
                if self.is_attached:
                    self.notify(problem, severity="error", timeout=8, markup=False)
                    self._show(before)
                return
        if not self.is_attached:
            return  # saved as the page went: nobody left to tell
        self._show(self._shown)
        page = page_of(self)
        if page is not None:
            said = " and ".join(f"{SAID[key]}: {value}%" for key, value in pending.items())
            page.kept(said, lambda: self._put_power_saver_back(before))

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
        self._shown = saved
        return None

    def _put_power_saver_back(self, settings: PowerSaverSettings) -> bool:
        """ctrl+z: power saver as the file held it before, saved and shown."""

        def power_saver_as_before() -> PowerSaverSettings:
            settings_service.set_power_saver_limit("cpu_percent", settings.cpu_percent)
            settings_service.set_power_saver_limit("memory_percent", settings.memory_percent)
            return settings_service.set_power_saver(settings.enabled)

        problem = self._keep_power_saver(power_saver_as_before)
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
        clamped = self.query_one(f"#{CLAMPED}", Static)
        clamped.update(Text("\n".join(settings.clamp_lines())))
        clamped.display = bool(settings.clamped)
        self._follow_now(settings.enabled)
        self.post_message(PowerSaverShown(settings))  # the sidebar's mark, now, not next frame

    def reread(self, config: AppConfig) -> None:
        """The form re-read the file (Reset all, a page opened again): what it holds now."""
        self._pending = {}
        if self._save_timer is not None:
            self._save_timer.stop()
            self._save_timer = None
        self._shown = config.power_saver
        self._show(self._shown)
