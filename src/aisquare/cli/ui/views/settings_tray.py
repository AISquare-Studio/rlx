"""Settings' *Tray* (#34): the rlx service's menu bar / tray icon, on App settings ▸ User
preferences.

Four rows, each saved at once through ``core.config.save_config`` (the one writer) and taken
back by its page's ctrl+z (M5, ``cli.ui.save_model``):

- *Show rlx's icon in the menu bar* (the tray, on Linux) (``[tray] enabled``);
- *Icon*: rlx's backslash, or the whole r\\x mark;
- *Colour*: rlx's blue (the default), white, black, or, on macOS, *Match the menu bar* (a
  template, which macOS paints as its other menu bar icons);
- *Open rlx in*: the person's own terminal app, found on this machine and shown as ``Detected:
  <app>`` (``core.terminal_app``, #94, read in a thread as the page shows), or one named.

The running tray redraws at once as the icon or its colour changes, and *Open rlx* uses the
new terminal at its next click: the tray's process follows the file itself (``services.tray``,
#93). The switch the service follows within half a minute (``service_tray.TrayPart``): it starts
or stops the tray. App settings' Reset all re-reads the file under them
(:meth:`TrayToggle.reread`).

The icon shows only while rlx's service runs. When it does not, a line under the switch says so,
in plain words, with the one button that starts it (SV1: the owner's Mac had no tray after an
upgrade, its service stopped, and nothing here said why). Read each time the page shows, off the
UI thread; nothing rings, and nothing is said while it runs.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Label, Select, Static, Switch
from textual.worker import Worker, WorkerState

from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.save_model import SAVED_SECONDS, page_of
from aisquare.core import terminal_app
from aisquare.core.config import AppConfig, TraySettings, load_config, save_config
from aisquare.core.version import PRODUCT_NAME

_log = logging.getLogger(__name__)

TITLE = ("Tray", f"the {PRODUCT_NAME} service's icon")
ABOUT = (
    f"The {PRODUCT_NAME} service shows it while it runs, within half a minute of switching it "
    f"on: its menu opens {PRODUCT_NAME}, restarts it or quits it. macOS: the menu bar; Linux: "
    "the tray, where the desktop has one. A new icon or colour shows at once."
)
ICON_OPTIONS = (
    ("Backslash", "backslash"),
    ("r\\x mark", "mark"),
)
"""Short, so the select fits the tab at 80x24."""
MATCH_MENU_BAR = "Match the menu bar"
"""``auto``: a template, which macOS paints dark on a light menu bar and light on a dark one."""
COLOUR_OPTIONS = (
    (f"Default ({PRODUCT_NAME} blue)", "default"),
    ("White", "white"),
    ("Black", "black"),
)
"""The colours every OS draws; macOS adds :data:`MATCH_MENU_BAR` (:func:`colour_options`)."""
SHOW_LABEL = (
    f"Show {PRODUCT_NAME}'s icon in the {'menu bar' if sys.platform == 'darwin' else 'tray'}"
)
"""Where the icon goes on this OS: macOS's menu bar, Linux's tray."""
DEFAULT_TERMINAL = "Your default terminal"
"""*Open rlx in*'s first choice, the one that names no app: the line under the row says which
app it is (``Detected: <app>``), on a line of its own so that no name is cut. In the select's
23 cells, ``Detected: gnome-terminal`` showed as ``Detected:`` (tester of #94, round 3)."""
DETECTED_LINE = "tray-terminal-detected"
DETECT_WORKER = "settings-tray-detect"
"""The read of the person's terminal app: one Update and Uninstall wait out
(``ui.app._waited_reads``)."""
SERVICE_ROW = "tray-service"
SERVICE_LINE = "tray-service-line"
START_BUTTON = "tray-service-start"
SERVICE_WORKER = "settings-tray-service"
"""The group of the service row's workers: its read, and the start its button asks for."""
SERVICE_READ_WORKER = "settings-tray-service-read"
SERVICE_START_WORKER = "settings-tray-service-start"
"""Their names: a read Update and Uninstall wait out, and a start they refuse under
(``ui.app._waited_reads``, ``_writing_workers``)."""
NOT_RUNNING = f"{PRODUCT_NAME}'s service is not running, so its icon does not show."
STARTING = f"Starting {PRODUCT_NAME}'s service…"
START_LABEL = f"Start {PRODUCT_NAME}'s service"
STARTED = f"{PRODUCT_NAME}'s service runs: its icon shows within half a minute"


def not_started(why: str) -> str:
    """The row's line for a start that failed, in the row's words: ``why``, the start's own,
    already say it did not start (``service_host.not_started``), so the row says so once and
    goes on with the rest of them (review of #788, n1)."""
    from aisquare.services import service_host

    rest = service_host.not_started(why).removeprefix(service_host.NOT_STARTED)
    return f"{PRODUCT_NAME}'s service did not start{rest}"


MAC_TERMINALS = ("Terminal", "iTerm", "Ghostty", "WezTerm", "kitty", "Alacritty", "Warp")
"""Apps macOS can open rlx's ``.command`` in (``open -a``)."""
LINUX_TERMINALS = (
    "gnome-terminal",
    "konsole",
    "xfce4-terminal",
    "kitty",
    "alacritty",
    "foot",
    "wezterm",
    "xterm",
)


def colour_options(current: str, platform: str = sys.platform) -> list[tuple[str, str]]:
    """The *Colour* choices: :data:`COLOUR_OPTIONS`, and on macOS *Match the menu bar*. A
    Linux tray has no template, so it is not offered there; a file that names it anyway
    (written on a Mac) keeps it, said as macOS's, drawn in the default's blue
    (``services.tray_linux``)."""
    options = list(COLOUR_OPTIONS)
    if platform == "darwin":
        options.append((MATCH_MENU_BAR, "auto"))
    elif current == "auto":
        options.append((f"{MATCH_MENU_BAR} (Mac)", "auto"))
    return options


def terminal_options(current: str, platform: str = sys.platform) -> list[tuple[str, str]]:
    """The *Open rlx in* choices: the person's own first (the line under it says which app that
    is), then the common ones, and the one the file names when it is none of those (kept, not
    dropped)."""
    names = MAC_TERMINALS if platform == "darwin" else LINUX_TERMINALS
    options = [
        (DEFAULT_TERMINAL, ""),
        *((_label(name, platform), name) for name in names),
    ]
    if current and current not in names:
        options.append((current, current))
    return options


def _label(name: str, platform: str) -> str:
    """A Mac app by the name it goes by, as ``Detected:`` says it: iTerm2, whose bundle (what
    ``open -a`` takes, and the file keeps) is ``iTerm``."""
    app = terminal_app.mac_app(name) if platform == "darwin" else None
    return app.name if app is not None else name


SELECTS = {"tray-icon": "icon", "tray-colour": "colour", "tray-terminal": "terminal"}
"""Each select's ``[tray]`` key: its toast and ctrl+z say ``the tray's <key>``."""


class TrayToggle(Vertical):
    """The *Tray* section: a switch and three selects, each kept as it changes."""

    DEFAULT_CSS = """
    TrayToggle { height: auto; }
    TrayToggle #tray-service { height: auto; }
    TrayToggle #tray-service-line { width: 1fr; }
    TrayToggle #tray-service-start { min-width: 0; }
    """

    _shown: TraySettings = TraySettings()
    """What the file held as the rows were last set: what ctrl+z puts back."""

    def compose(self) -> ComposeResult:
        # Here, not at the top: App settings, which holds the form's format, mounts this.
        from aisquare.cli.ui.views.app_settings import section_title

        try:
            settings = load_config().tray
        except Exception:  # a broken config.toml: the form says so; the rows show defaults
            settings = TraySettings()
        self._shown = settings
        yield Static(section_title(*TITLE), id="tray-title", classes="section")
        with Horizontal(classes="row preference"):
            yield Label(SHOW_LABEL, classes="preference-label")
            yield Switch(settings.enabled, id="tray-enabled")
        service = Horizontal(id=SERVICE_ROW, classes="row")
        service.display = False  # until the read says it is not running
        with service:
            yield Static(Text(NOT_RUNNING), id=SERVICE_LINE, classes="about")
            yield GuardedButton(START_LABEL, id=START_BUTTON, compact=True)
        with Horizontal(classes="row preference"):
            # A row's plain label, as the captain's agent's: it gives the select its 26 columns
            # in the tab's 45 at 80x24, which a preference label's 32 would not.
            yield Label("Icon", id="tray-icon-label")
            yield Select(
                list(ICON_OPTIONS),
                value=settings.icon,
                allow_blank=False,
                id="tray-icon",
                compact=True,
            )
        with Horizontal(classes="row preference"):
            yield Label("Colour", id="tray-colour-label")
            yield Select(
                colour_options(settings.colour),
                value=settings.colour,
                allow_blank=False,
                id="tray-colour",
                compact=True,
            )
        with Horizontal(classes="row preference"):
            yield Label(f"Open {PRODUCT_NAME} in", id="tray-terminal-label")
            yield Select(
                terminal_options(settings.terminal),
                value=settings.terminal,
                allow_blank=False,
                id="tray-terminal",
                compact=True,
            )
        detected = Static("", id=DETECTED_LINE, classes="about")
        detected.display = False  # until the read says, and for nothing found
        yield detected
        yield Static(Text(ABOUT), id="tray-about", classes="about")

    def on_show(self) -> None:
        self.run_worker(
            detected_terminal,
            name=DETECT_WORKER,
            group=DETECT_WORKER,
            thread=True,
            exit_on_error=False,
        )
        if sys.platform != "win32":  # native Windows has no service of its own: no row
            self.run_worker(
                service_runs,
                name=SERVICE_READ_WORKER,
                group=SERVICE_WORKER,
                thread=True,
                exit_on_error=False,
            )

    @on(Button.Pressed, f"#{START_BUTTON}")
    def _start_the_service(self, event: Button.Pressed) -> None:
        event.stop()
        self.query_one(f"#{START_BUTTON}", Button).disabled = True
        self.query_one(f"#{SERVICE_LINE}", Static).update(Text(STARTING))
        self.run_worker(
            start_the_service,
            name=SERVICE_START_WORKER,
            group=SERVICE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _service_answered(self, event: Worker.StateChanged) -> None:
        """The row as the read or the start left it: hidden while the service runs; else the
        line, and the button to start it."""
        worker = event.worker
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR):
            return
        result = worker.result if event.state is WorkerState.SUCCESS else str(worker.error)
        row = self.query_one(f"#{SERVICE_ROW}", Horizontal)
        line = self.query_one(f"#{SERVICE_LINE}", Static)
        self.query_one(f"#{START_BUTTON}", Button).disabled = False
        if result is True:
            started = worker.name == SERVICE_START_WORKER and row.display
            row.display = False
            if started:
                self.app.notify(STARTED, timeout=SAVED_SECONDS, markup=False)
            return
        row.display = True
        if worker.name == SERVICE_START_WORKER:
            line.update(Text(not_started(result if isinstance(result, str) else "unknown")))
        else:
            line.update(Text(NOT_RUNNING))

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker.group == SERVICE_WORKER:
            event.stop()
            self._service_answered(event)
            return
        if event.worker.name != DETECT_WORKER:
            return
        event.stop()
        if event.state is not WorkerState.SUCCESS:
            return
        said = event.worker.result
        line = self.query_one(f"#{DETECTED_LINE}", Static)
        line.update(Text(said if isinstance(said, str) else ""))
        line.display = isinstance(said, str)

    def reread(self, config: AppConfig) -> None:
        """The form re-read the file (Reset all): the rows show what it holds."""
        settings = config.tray
        self._shown = settings
        with self.prevent(Switch.Changed, Select.Changed):
            self.query_one("#tray-enabled", Switch).value = settings.enabled
            self.query_one("#tray-icon", Select).value = settings.icon
            colour = self.query_one("#tray-colour", Select)
            colour.set_options(colour_options(settings.colour))
            colour.value = settings.colour
            terminal = self.query_one("#tray-terminal", Select)
            terminal.set_options(terminal_options(settings.terminal))
            terminal.value = settings.terminal

    def on_switch_changed(self, event: Switch.Changed) -> None:
        if event.switch.id != "tray-enabled":
            return
        event.stop()
        on = bool(event.value)
        self._keep_tray(
            f"the tray: {'on' if on else 'off'}",
            lambda settings: settings.model_copy(update={"enabled": on}),
        )

    def on_select_changed(self, event: Select.Changed) -> None:
        select_id = event.select.id or ""
        if select_id not in SELECTS:
            return
        event.stop()
        key = SELECTS[select_id]
        value = event.value if isinstance(event.value, str) else ""
        if getattr(self._shown, key) == value:
            return  # what the file holds already: the select's first Changed
        what = f"the tray's {key}"
        self._keep_tray(what, lambda settings: settings.model_copy(update={key: value}))

    def _keep_tray(self, what: str, change: Callable[[TraySettings], TraySettings]) -> None:
        before = self._shown
        problem = self._save_tray(change(before))
        if problem is not None:
            self.notify(problem, severity="error", timeout=8, markup=False)
            self._show_tray(before)
            return
        page = page_of(self)
        if page is not None:
            page.kept(what, lambda: self._put_tray_back(before))

    def _put_tray_back(self, settings: TraySettings) -> bool:
        """ctrl+z: the tray's settings as the file held them before, shown and saved."""
        problem = self._save_tray(settings)
        if problem is not None:
            self.notify(problem, severity="error", timeout=8, markup=False)
            return False
        self._show_tray(settings)
        return True

    def _show_tray(self, settings: TraySettings) -> None:
        with self.prevent(Switch.Changed, Select.Changed):
            self.query_one("#tray-enabled", Switch).value = settings.enabled
            self.query_one("#tray-icon", Select).value = settings.icon
            self.query_one("#tray-colour", Select).value = settings.colour
            self.query_one("#tray-terminal", Select).value = settings.terminal

    def _save_tray(self, settings: TraySettings) -> str | None:
        """Write ``[tray]``; why not, when the config would not take it."""
        try:
            config = load_config()
        except Exception as exc:  # a broken config.toml: say so, change nothing
            return f"config unreadable — the tray is left as it was: {exc}"
        config.tray = settings
        try:
            save_config(config)
        except OSError as exc:  # the operator's filesystem saying no
            return f"could not write the config — the tray is left as it was: {exc}"
        self._shown = settings
        return None


def service_runs() -> bool:
    """Whether rlx's service runs on this home (its record in the registry)."""
    from aisquare.services import service_host

    return service_host.running_service() is not None


def start_the_service() -> bool | str:
    """The row's button: the service started in the background, through the OS where it starts
    at login (``service_host.start_service``); ``True`` once it runs, else why not."""
    from aisquare.services import service_host

    try:
        service_host.start_service()
    except service_host.ServiceError as exc:
        return str(exc)
    return True


def detected_terminal() -> str | None:
    """``Detected: <app>`` for the person's terminal app (``core.terminal_app``), ``None`` when
    nothing names one or the read failed: then no line is shown under *Open rlx in*."""
    try:
        system = terminal_app.System.here()
        return terminal_app.described(terminal_app.detect(system=system), system)
    except Exception:  # an odd machine is a choice that names no app, never a broken page
        _log.warning("could not find the person's terminal app", exc_info=True)
        return None
