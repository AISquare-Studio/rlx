"""``FleetApp`` — the two-pane shell, and ``run_ui`` which bare ``asq`` calls.

docs/plans/fleet-tui.md §4, §4.2, §4.3, §3.8. Left: the ``Sidebar``. Right: a
``ContentSwitcher`` over the views — Welcome and Doctor from the start, Onboard on
the first ``+``, Accounts on the first click of its section
(docs/plans/claude-accounts.md), one ``ProjectView`` / ``AgentView`` per
selection, created the first time it is asked for and kept (a view hosts a live
terminal pane; re-creating it on every click would restart that pane's render
loop). An agent's view is kept while its agent lives: once the agent has stopped or
left the fleet's list and its view is off screen, the view goes, its pane with it,
and opening the agent again builds it anew (#43, ``FleetApp._views_left``).

**The TUI holds no state that matters** (§2). Projects come from the store,
agents from the fleet service, both re-read every two seconds exactly as
``board -w`` does — in a thread, so the UI thread only paints what was read; the
last good frame is kept — and labelled stale — when the store cannot be read,
because the agents are unaffected by our trouble and a blank sidebar would say
otherwise.

**The app's keys belong to the sidebar** (§4.3). ``q`` ``t`` ``r`` ``?`` and the
palette are declared non-priority and refused by ``check_action`` unless focus
is in the sidebar (or nowhere yet) — not merely "unless a ``TerminalPane`` has
focus": the views mount ``Button``s, ``Select``s and ``Switch``es, none of which
consumes a letter key, so ``q`` in a half-filled form used to quit. ``?`` and
``ctrl+q`` are live wherever focus is but an agent's pane. Textual's
defaults that would steal keys from the agent are removed:
``inherit_bindings=False`` drops the priority ``ctrl+q`` and the ``ctrl+c`` "how
to quit" hint, and the command palette moves from ``ctrl+p`` to ``F1``. Claude
Code uses ctrl+c, ctrl+o, ctrl+r, ctrl+t, ctrl+b, ctrl+g, ctrl+v and shift+tab;
all of them must reach it.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import sqlite3
import sys
import threading
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, TypeVar

from rich.cells import cell_len
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult, ScreenStackError, SystemCommand, UnknownModeError
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.css.query import NoMatches
from textual.dom import DOMNode
from textual.geometry import Region
from textual.message import Message
from textual.notifications import Notification, Notify, SeverityLevel
from textual.screen import ModalScreen, Screen
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Button, ContentSwitcher, Footer, Static, TextArea
from textual.widgets._footer import FooterKey
from textual.worker import Worker, WorkerState, WorkType, active_worker, get_current_worker
from textual.worker_manager import WorkerManager

from aisquare.cli.ui import (
    icons,
    names,
    remote_workers,  # Remote's worker names alone: no Remote
)
from aisquare.cli.ui.attach import NewAccountRequested, ReturnTo
from aisquare.cli.ui.autosave import Autosave
from aisquare.cli.ui.board import BoardPanel, board_help
from aisquare.cli.ui.confirm_action import PAUSE as AGENT_PAUSE
from aisquare.cli.ui.confirm_action import RESTART, STOP, ConfirmActionScreen, ask_first
from aisquare.cli.ui.divider import Divider, floor_of
from aisquare.cli.ui.fresh import ConfirmFresh, FreshChoice, StartFresh
from aisquare.cli.ui.groups import (
    DropGroup,
    DropProject,
    GroupPicker,
    GroupProjects,
    MoveRow,
    OpenGroupMenu,
    RenameGroup,
    ToggleCollapse,
    TogglePin,
    UndoLayout,
)
from aisquare.cli.ui.manager_dialogs import (
    AddManager,
    AddManagerScreen,
    CarryOn,
    ManagerBoardWanted,
    NewManager,
    ProjectBoardWanted,
    StartAgain,
    StopChoice,
    StopGone,
    StopManagerScreen,
    cannot_write,
    counted,
)
from aisquare.cli.ui.managers import (
    MANAGER_ROLE,
    ManagerSeat,
    grouped,
    is_up,
    not_up,
    only_removes,
    running_of,
    seat_of,
    seats_of,
)
from aisquare.cli.ui.power_saver_mark import PowerSaverShown
from aisquare.cli.ui.project_menu import (
    ADD_MANAGER,
    COLLAPSE,
    DELETE,
    FRESH,
    MOVE_DOWN,
    MOVE_UP,
    PAUSE,
    PIN,
    REMOVE,
    RENAME,
    RESUME,
    SETTINGS,
    GroupMenu,
    ProjectMenu,
)
from aisquare.cli.ui.receiver import listen_for_ui, stop_listening_for_ui
from aisquare.cli.ui.save_model import UNDO_SAID
from aisquare.cli.ui.service_client import ServiceClient
from aisquare.cli.ui.share_ask import (
    ANSWER_WORKER,
    MADE_WORKER,
    SHARE_WORKER,
    MakerStarted,
    ShareAsk,
    ShareOfferOff,
)
from aisquare.cli.ui.sidebar import (
    ALIVE_STATES,
    CAPTAIN_READING,
    HEADROOM_DOT,
    KEYBOARD_STYLED,
    RED,
    SETTINGS_KEY,
    SILENCE_CRITICAL_SAID,
    SILENCE_OFF_SAID,
    SILENCE_ON_SAID,
    STATE_CHIP,
    AccountsSelected,
    AddProject,
    AgentHeadroom,
    AgentRow,
    AgentSelected,
    AppSettingsSelected,
    CaptainRequested,
    CloneProject,
    DoctorSelected,
    HomeRequested,
    OpenAgentMenu,
    OpenProjectMenu,
    PersonasSelected,
    PowerSaverToggled,
    ProjectCard,
    ProjectRenamed,
    ProjectSelected,
    RenameAgent,
    RenameProject,
    ResizeSidebar,
    ResourcesSelected,
    SettingsRow,
    SettingsSelected,
    Sidebar,
    SilenceToggled,
    SpawnAgent,
    StopAgent,
    ToggleActiveOnly,
    UpdateSelected,
    UsageStatsSelected,
    ViewSelected,
    YourWeekSelected,
    agent_name,
    group_name_refusal,
    power_saver_said,
    rename_refusal_words,
    status_line_text,
)
from aisquare.cli.ui.star_ask import STAR_WORKER, StarAsk, read_done
from aisquare.cli.ui.terminal import (
    EscapeToSidebar,
    InPlaceField,
    SelectionHost,
    TerminalPane,
    log_paste,
)
from aisquare.cli.ui.theme import (
    FADE_OPACITY,
    FADE_RELABELLED,
    HIGHLIGHT_TEXT_VARIABLE,
    HIGHLIGHT_VARIABLE,
    KEYBOARD_CLASS,
    NEEDS_YOU_FALLBACK,
    RLX_CSS,
    ThemePicker,
    needs_you_style,
    register_themes,
    restore_theme,
    theme_autosave,
    theme_variable_defaults,
)
from aisquare.cli.ui.ticks import while_running, whole
from aisquare.cli.ui.trust_notice import ProjectTrusted, TrustNotice
from aisquare.cli.ui.update import (
    CHECK_WORKER,
    PLAN_WORKER,
    PRESS_WORKER,
    REATTACH_WORKER,
    REFRESH_DEADLINE_SECONDS,
    REFRESH_WORKER,
    UpdateScreen,
)
from aisquare.cli.ui.views.accounts import (
    AccountsChanged,
    AccountsView,
    SignInAbandoned,
    SignInLanded,
    UsageRead,
    WelcomeRequested,
    enable_step,
    marks_shown,
    next_step,
)
from aisquare.cli.ui.views.agent import (
    PAUSE_WORKER,
    RESTART_WORKER,
    AgentRestarted,
    AgentView,
    RestartUnlisted,
    open_view,
    pausable,
    pause_question,
    restart_press,
    restart_question,
    said_held_restart,
    said_paused,
    start_pause,
    start_restart,
)
from aisquare.cli.ui.views.app_settings import AppSettingsView, UiSettingsChanged
from aisquare.cli.ui.views.doctor import (
    A_PROJECT,
    ASK_WORKER,
    DoctorRefreshed,
    DoctorView,
    ask_text,
    shown_name,
)
from aisquare.cli.ui.views.fleet_bulk import (
    BULK_WORKER,
    RESUME_VIA,
    BulkAsked,
    ConfirmBulk,
    agent_toast,
    applicable,
    ask_and_start_the_rest,
    may_not_start,
    report_toast,
)
from aisquare.cli.ui.views.project import ManagerTab, ProjectView
from aisquare.cli.ui.views.settings_captain import CaptainSwitched, RemoteSwitched
from aisquare.core import claude_accounts as accounts_core
from aisquare.core import (
    clipboard,
    experimental,
    feature_use,
    home_away,
    instances,
    netcheck,
    paths,
)
from aisquare.core import program as prog
from aisquare.core import sharing as usage_share_core
from aisquare.core.agent_adapters import adapters, get_adapter
from aisquare.core.config import SILENCE_ALL, PowerSaverSettings, Silence, UiSettings
from aisquare.core.console import stderr_console
from aisquare.core.feature_use import view_feature
from aisquare.core.store import ContextStore, store_session
from aisquare.core.terminal import mac_keyboard
from aisquare.core.tmux import TmuxServer
from aisquare.core.version import PRODUCT_NAME, release_name
from aisquare.core.workspace import project_id_for
from aisquare.models import (
    AccountsOverview,
    CheckStatus,
    ClaudeAccount,
    ClaudeAccountStatus,
    DoctorCheck,
    FleetAgent,
    FleetAgentStatus,
    FreshPlan,
    FreshReport,
    HeadroomSummary,
    ManagerBoard,
    ProjectForgetReport,
    ProjectGroup,
    ProjectInfo,
    ShipReport,
)
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import (
    diagnostics,
    first_run_mark,
    held_wakes,
    install_route,
    net_back,
    one_model,
    project_groups,
    questions,
    revive,
    service_host,
    teach_auto_mode,
)
from aisquare.services import fleet as fleet_service
from aisquare.services import fresh as fresh_service
from aisquare.services import lifecycle as lifecycle_service
from aisquare.services import managers as managers_service
from aisquare.services import project as project_service
from aisquare.services import settings as settings_service
from aisquare.services import updates as updates_service
from aisquare.services import usage_stats as usage_service
from aisquare.services import whats_new as whats_new_service
from aisquare.services import wrap_up as wrap_up_service

if TYPE_CHECKING:
    # Imported where each is first opened (#45, :func:`_opened`): here for annotations alone.
    from aisquare.cli.ui.remote_control import RemoteController  # loads only while on (#46)
    from aisquare.cli.ui.spawn import SpawnCompleted
    from aisquare.cli.ui.views import usage_sharing
    from aisquare.cli.ui.views.bossman import Left
    from aisquare.cli.ui.views.clone import RepoCloned
    from aisquare.cli.ui.views.onboard import OnboardFailed, ProjectOnboarded
    from aisquare.cli.ui.views.welcome import WelcomeView
    from aisquare.cli.ui.whats_new import WhatsNew

#: Views and dialogs imported where each is first opened, not at the start (#45): a TUI
#: that never opens Settings never loads them. :func:`_opened` asks for one by these.
STOP_MODULE = "aisquare.cli.ui.stop"
ONBOARD_MODULE = "aisquare.cli.ui.views.onboard"
SETTINGS_HUB_MODULE = "aisquare.cli.ui.views.settings_hub"
WELCOME_MODULE = "aisquare.cli.ui.views.welcome"
QUIT_MENU_MODULE = "aisquare.cli.ui.quit_menu"
STOPPED_BOARD_MODULE = "aisquare.cli.ui.stopped_board"


def _opened(module: str) -> bool:
    """Whether ``module``, one of the views and dialogs imported where it is first opened
    (#45), has been imported yet. Until it is, nothing of it can be on screen or running (no
    view, dialog or worker of it), so a look for one is skipped rather than importing it to
    find none: the two-second tick would load it for nothing."""
    return module in sys.modules


def _sharing_question_due() -> bool:
    """Whether the usage-sharing question is still to be asked: ``usage_sharing.Sharing``'s
    own ``consent_due``, read without importing that page, which comes with the question's
    dialog only when the question is due (#45)."""
    from aisquare.services import usage_share

    return usage_share.consent_due()


DoctorRunner = Callable[[], list[DoctorCheck]]
"""What the Doctor page runs: ``diagnostics.doctor`` in production, a stub in tests."""

AccountsReader = Callable[[], AccountsOverview]
"""What the Accounts page reads: ``claude_accounts.overview`` in production, a stub in tests."""

HeadroomReader = Callable[[Sequence[ClaudeAccount] | None], HeadroomSummary]
"""What the status line's count of the accounts reads, one agent's accounts at a time:
``claude_accounts.read_fleet_headroom`` (through the five-minute usage cache) in
production, a stub in tests."""

_AgentHeadroomRead = tuple[str | None, HeadroomSummary, bool, int]
"""One agent's accounts as the status line read them: the agent (``None`` before the first
accounts frame, the reader's own default, Claude Code's), the room left across them, whether
every enabled one needs a login, and how many are enabled."""

ReleaseCheck = Callable[[], updates_service.Offer | None]
"""What the ⬆ row asks whether a newer aisquare is out: ``updates.check_for_release`` in
production (PyPI at most once a day), a stub in tests."""

RestartCheck = Callable[[bool], bool]
"""What asq's start asks whether to say that the agents running from before an update need a
restart, told whether any runs: ``updates.restart_after_update`` in production (once per
update), a stub in tests."""

UPDATE_HAND_OFF = ("upgrade", "--one-click")
"""What the ⬆ dialog's *Restart & update* hands the terminal to, as Doctor's Update hands it
``upgrade --reopen``: no question, and asq back at once on the new version (``--one-click``).
Unpinned, as ``aisquare upgrade`` installs: a pinned receipt would hold every later ``uv tool
upgrade`` back (review of #301)."""

NO_PRESS_TO_TAKE = (
    "the update did not leave its record of the running agents, or it was over ten minutes "
    "old: none was looked at. Restart all brings back any that went"
)
"""The reopen's toast when there is no press to take (``updates.reattach_after_update``)."""

RESTART_AFTER_UPDATE = (
    "Restart the agents that were running before this update so their board commands can read "
    "files: Restart all… under Settings does every one, or use each agent's Restart, managers "
    "first. A restart resumes the agent's session"
)
"""What the first start after an update into 0.10.3 says once, when agents run that the release
before started (``updates.restart_after_update``): with no tree, a board command they run reads
no file they name until they are restarted. In words, never a command (R13). *Settings* by
its word alone: the person's set of marks may change while asq runs (IC1), and these
words are fixed at import.

"Managers first" is for restarting them one by one: each agent's refusal ends with its own
restart, whatever the order, but a manager names a file in its board commands most (a task's
details), so it can again soonest. *Restart all…* brings each project's manager back last
(``fleet.BulkPlan``, #38), and once it is done every agent reads files (UP1 review, NIT 1)."""


def _tray_row(offer: updates_service.Offer) -> str | None:
    """The ⬆ row's words for the tray extra's icon, when the offer is that alone (PL15)."""
    return offer.tray if offer.tray_only else None


_DoctorReport = tuple[Path | None, list[DoctorCheck]]
"""What the doctor worker hands back: the scope it ran for, and its checks."""

_DOCTOR_WORKER = "doctor"
FLEET_WORKER = "shell-fleet"
"""The thread worker that reads the sidebar's frame: the projects, their groups and every
project's agents (``FleetApp.refresh_data``)."""
FLEET_STALE_AFTER = 6.0
"""Seconds a fleet read may run — three ticks — before a tick says the frame shown is old.

A read that HANGS rather than fails (a store on a hung mount, a wedged tmux at 30 s a
call) raises nothing for the store-unreadable notice to say, and each tick only owes one
more read: the sidebar went silently stale (review of #272)."""
ACCOUNTS_WORKER = "shell-accounts"
"""The thread worker that reads the accounts' frame (``FleetApp.refresh_accounts``)."""
FOLDED_SWEEP_SECONDS = 30.0
"""How often, at most, a fleet read lists the projects a collapsed group folds away, so the rows of
panes that died there are ended (:func:`_read_fleet`'s ``sweep_folded``): a frame reads only
what it shows (#83), and the view left behind another no longer keeps its folded project read
(rlx#557). A read that fails does not count (:meth:`FleetApp._fleet_read`): the next one sweeps."""
POWER_SAVER_WORKER = "power-saver-tick"
"""The thread worker that takes power saver's tick where no rlx service hosts it (PS1,
``FleetApp._tick_power_saver``): its own, since a pause waits out its grace and a turn-off
resumes agents, never inside the frame's read."""
NET_WORKER = "net-back-tick"
"""The thread worker that takes the network tick where no rlx service hosts it (NR1,
``FleetApp._tick_net``): typing a waiting agent's continue takes seconds, never inside the
frame's read."""
FLUSH_WORKER = "flush-dns"
"""The thread worker that runs *Flush DNS* (NR1, ``FleetApp.action_flush_dns``): the system's
password prompt waits for the person."""
REVIVE_WORKER = "revive-look"
"""The thread worker that brings back the agents a signal rlx did not send ended, where no rlx
service hosts the look (PK1, ``FleetApp._look_for_killed``): a restart takes seconds, never
inside the frame's read."""
HEADROOM_WORKER = "sidebar-headroom"
"""The thread worker that reads the status line's headroom (``FleetApp.refresh_headroom``)."""
HOUSEKEEPING_SECONDS = 30.0
"""How often asq's housekeeping tick runs (:meth:`FleetApp._housekeeping`): Remote's auto-off,
the release check's hourly ask and the usage sweep, none of which has a timer of its own."""
USAGE_SWEEP_WORKER = "usage-sweep"
"""The worker that reads the agents' transcripts for the Usage & stats page's numbers
(``services.usage_stats.maybe_sweep``), off the UI thread, at most every ten minutes."""
USAGE_SWEEP_FIRST_SECONDS = 45.0
"""How long after start the first sweep waits: the first frame and the first reads go first."""
SHIP_FIRST_SECONDS = 60.0
"""How long after start the usage shipper first looks at whether a shipment is due."""
SHIP_CHECK_SECONDS = 300.0
"""How often after that: the shipment itself is due only every 6 h (``core.sharing``)."""
CONSENT_WORKER = "usage-share-consent"
"""The worker that records the answer to the sharing question (and ships, on a yes)."""
CONSENT_DUE_WORKER = "usage-share-consent-due"
"""The worker that reads whether the sharing question is still to be asked."""
HEADROOM_SECONDS = 60.0
"""How often the status line's headroom is re-read — never on the two-second tick. A read
goes to the network only for an account whose cached usage is over five minutes old."""
PROJECT_REMOVE_WORKER = "project-remove"
"""The thread worker a card's *Remove from fleet* forgets its project on (``project forget``)."""
PROJECT_CODENAME_WORKER = "project-codename"
"""The thread worker a card's rename gives the project its new codename and renames its tmux
session on (``services.fleet.follow_name``), once the nickname is written."""
PROJECT_FRESH_WORKER = "project-fresh"
"""The thread worker *Start fresh…* clears a project's board and fleet on (``project fresh``),
one a project at a time (:func:`_fresh_group`)."""
AGENT_RENAME_WORKER = "agent-relabel"
"""The thread worker an agent row's name field renames its agent on (``fleet relabel``)."""
SERVICE_START_WORKER = "shell-service-start"
"""The thread worker asq's start starts rlx's service on, when it is meant to run and none
does (``service_host.start_when_meant``, SV2): once per start, quietly."""

ServiceStart = Callable[[], service_host.AtStart]
"""What asq's start asks to start rlx's service when it is meant to run: ``service_host.
start_when_meant`` in production, never in an app a test builds unless the test passes one."""
WATCHER_WORKER = "shell-watcher-renewal"
"""The thread worker asq's start replaces a watcher of an older release on (``watch.renew``)."""
STOPPING_TOAST_CAP = 600.0
"""Seconds a stop made with no dialog keeps its ``stopping …`` toast at most: it is taken
down when the stop answers (``FleetApp._stopped_at_once``); this only bounds a toast whose
answer never comes."""
MANAGER_WORKER = "a-manager"
"""What a person asked of one of a project's several managers: its wrap-up, or its stop."""
MANAGER_LOOK_WORKER = "a-managers-rest"
"""What a manager still has, before the question its Stop asks."""
_Answer = TypeVar("_Answer")
TOAST_PLACES = 3
"""The places a refusal's toast names before it counts the rest: at 80x24 a longer list
pushed the toast's title and what to do off the screen."""
UNPUSHED_IN_THE_UI = "confirm the discard in Start fresh…, open again on it"
"""How the UI lets work found nowhere else go, where the CLI's refusal names its flag: the
dialog opens again on what the run found (``FleetApp._project_freshened``)."""


def _fresh_group(project_id: str) -> str:
    """The worker group of a project's Start fresh: one run of it at a time."""
    return f"{PROJECT_FRESH_WORKER}:{project_id}"


@dataclass(frozen=True)
class _ManagerAsk:
    """What waits for the answer of a worker ``FleetApp._of_a_manager`` started."""

    about: tuple[str, str, str]
    """The project, its manager and what is asked: not twice at once."""
    then: Callable[[Any], None]
    refused: str
    toast: Notification | None


@dataclass(frozen=True)
class _CodenameFollowed:
    """What a card's rename did to the codename (:data:`PROJECT_CODENAME_WORKER`)."""

    before: str | None
    """The codename the project had when its nickname was written."""
    after: ProjectInfo
    """The project as the store has it now."""
    notes: list[str]
    """What :func:`fleet.follow_name` could not do, or chose: a suffix, a name that gives none."""
    old_works: bool = True
    """Whether ``--project <before>`` names this project alone now (``old_codename_works``)."""


_QUIT_POLL = 0.1
"""Seconds between the looks a hand-over takes at the reads it waits out (``_exit_when_read``)."""
_HAND_OFF_PATIENCE = 10.0
"""Seconds a hand-over waits for the reads running before it names them and can be called off."""
_RESTORE_PATIENCE = 30.0
"""Seconds a Remote turned on again waits for the one still turning off before it gives up and
says so (``FleetApp._restore_after``). Each of stopping's steps is bounded, and the wait was
not: one that never ended parked its worker for good (review of #46, #3839)."""
_RESTORE_SLICE = 0.2
"""Seconds between that wait's looks at whether rlx is quitting or Remote was turned off again."""
_hand_off_clock: Callable[[], float] = time.monotonic
"""What a hand-over's wait is timed by: the injection point a test's own clock takes, so the
seconds its toast names are the test's, not a runner's (a slow one said 1 s for 0)."""

SIDEBAR_WIDTH_KEY = "sidebar_width"
"""The ``state.json`` key the navigator's width is remembered under (#137) — beside
``board_theme`` and ``active_project_id``; ``core.state_file`` is the file's one
reader and writer."""


def _doctor_report(result: object) -> _DoctorReport | None:
    """Unpack a doctor worker's tagged result; ``None`` when it carries no tag.

    The worker is ours (its identity is checked before this is called), so the
    shape holds — the check is here so a runner that ever forgets the scope tag
    paints nothing instead of raising inside a message handler.
    """
    if isinstance(result, tuple) and len(result) == 2:
        scope, checks = result
        if (scope is None or isinstance(scope, Path)) and isinstance(checks, list):
            return scope, list(checks)
    return None


UNDO_DEPTH = 50
"""How many layout gestures ``u`` can walk back in one session (#140)."""

SELECTED_KEY = "fleet.selected"
"""``ui_state`` key for what is open: ``project:<id>``, ``agent:<project>/<id>``, ``settings``
(the hub), ``app-settings``, ``accounts`` or ``doctor:<project or ''>`` (#144)."""
LAST_PROJECT_KEY = "fleet.last_project"
"""``ui_state`` key for the project last opened, or whose agent was: home is its Manager tab
(L1 of the UX audit). Apart from :data:`SELECTED_KEY`, which a Settings page overwrites."""


def selected_project(selection: str | None) -> str | None:
    """The project a :data:`SELECTED_KEY` value opens or sits in: ``project:<id>`` and
    ``agent:<project>/<id>``'s; ``None`` for a page that is no project's."""
    kind, _, ident = (selection or "").partition(":")
    if kind == "project":
        return ident or None
    if kind == "agent":
        return ident.partition("/")[0] or None
    return None


SHOW_CAPTURED_KEY = "fleet.show_captured"
ACTIVE_ONLY_KEY = "fleet.active_only"
"""``ui_state`` key for the sidebar's active-only filter (the header's ○/●, ``l``): ``"1"``
while only the projects with a live agent are listed, no row while every project is."""


def _legend_lines() -> tuple[Text, Text, Text]:
    """The status line as the ``?`` help shows it, drawn by the line's own function: one
    agent's accounts (``● Accounts: 3 · 58% left``), then two agents', the first two that have
    a mark, each with its own figure (``● Accounts: ✻3 58% >_1 70%``) and as their counts
    alone (``● Accounts: ✻3 >_1``), which is the line where the figures do not fit."""
    first, second = [each.binary for each in adapters() if each.mark is not None][:2]
    most = HeadroomSummary(level="good", percent_left=58.0, usable=3)
    other = [AgentHeadroom(second, HeadroomSummary(level="good", percent_left=70.0, usable=1))]
    figures = status_line_text(most, name=first, more=other)
    counts = status_line_text(most, name=first, more=other, width=figures.cell_len - 1)
    return status_line_text(most, name=first), figures, counts


def _binary_of(agent: str | None) -> str:
    """The word the status line names an agent's accounts by: its binary (``claude``,
    ``codex``); ``None`` is the headroom reader's default agent, Claude Code."""
    return get_adapter(agent or accounts_service.AGENT).binary


def _ui_state(key: str) -> str | None:
    """A remembered UI fact — ``None`` when there is none or the store cannot say."""
    try:
        with store_session() as store:
            return store.ui_state(key)
    except Exception:
        return None


def _opens_on_the_pick() -> bool:
    """Whether this start opens on Welcome's repo pick, a project listed or not: the home's
    first run (ON1, ``services.first_run_mark``), which ends here once an agent has run in the
    home. ``False`` when the store cannot say: home, as before."""
    try:
        with store_session() as store:
            return first_run_mark.opens_on_the_pick(store)
    except Exception:
        return False


def _remember_ui_state(key: str, value: str | None) -> None:
    """Every change is the save; a store that will not take it costs the memory, never the UI."""
    try:
        with store_session() as store:
            store.set_ui_state(key, value)
    except Exception:
        return


def _live_manager(status: FleetAgentStatus) -> bool:
    """A manager row that is running: neither ended nor exited, nor its pane lost."""
    agent = status.agent
    return (
        agent.role == "manager"
        and agent.ended_at is None
        and status.state
        not in (
            "exited",
            "lost",
        )
    )


@dataclass(frozen=True)
class FleetSnapshot:
    """One frame of what the sidebar shows — kept on the app so tests and views can read it."""

    projects: list[ProjectInfo]
    agents: dict[str, list[FleetAgentStatus]]
    notices: dict[str, str] = field(default_factory=dict)
    """Per project: why its agent rows are missing (a fleet call that failed open)."""
    taken_at: datetime = field(default_factory=datetime.now)
    stale_since: datetime | None = None
    """Set when a later refresh could not read the store and this frame was kept."""
    home: ProjectInfo | None = None
    """The captain's home board (T2): never one of ``projects`` and never a project to
    the shell — no card, no project page, no Doctor scope. Its agent, the captain, is
    in ``agents``, so selecting it resolves; :meth:`board` answers the home for the
    actions on that row."""
    fleet_paused: frozenset[str] = frozenset()
    """The projects whose ``fleet-paused`` signal reads on: their *Resume agents…* clears it,
    even with no agent paused."""

    def project(self, project_id: str) -> ProjectInfo | None:
        """A listed project — never the home board.

        Every caller takes the answer for a project: the page ``stop_finished``
        goes back to, the Doctor's scope, a restored selection's fallback. The
        home answered here opened a project page of ``$AISQUARE_HOME`` — "has no
        manager yet", with a Start-manager button onto the home board.
        """
        return next((p for p in self.projects if p.id == project_id), None)

    def board(self, project_id: str) -> ProjectInfo | None:
        """The board an agent's row lives on: a listed project, or the captain's home.

        Only for an action on the row itself — Stop needs the ``ProjectInfo`` of
        the captain's board as much as any agent's.
        """
        if self.is_home(project_id):
            return self.home
        return self.project(project_id)

    def is_home(self, project_id: str) -> bool:
        return self.home is not None and self.home.id == project_id

    def agent(self, project_id: str, agent_id: str) -> FleetAgentStatus | None:
        return next((s for s in self.agents.get(project_id, []) if s.agent.id == agent_id), None)


@dataclass(frozen=True)
class _Gone:
    """A manager, or Bossman, whose view's row has left the frame and that has ended."""

    by_itself: bool
    """Whether the manager had wrapped up; whether rlx stopped Bossman, for want of a second one."""
    row: FleetAgent
    """Its row as it is now: it may have run in another since the view's."""


@dataclass(frozen=True)
class _FleetRead:
    """What one read of the fleet found (:func:`_read_frame`), handed from the thread that
    read it to the UI thread that paints it (``FleetApp._paint_fleet``).

    ``error`` is why the store could not be read, the rest then empty: the frame on screen
    is kept, and labelled stale."""

    capturing: bool
    """``[projects] capture`` as the read found it."""
    projects: list[ProjectInfo] = field(default_factory=list)
    groups: list[ProjectGroup] = field(default_factory=list)
    agents: dict[str, list[FleetAgentStatus]] = field(default_factory=dict)
    notices: dict[str, str] = field(default_factory=dict)
    live: dict[str, int] = field(default_factory=dict)
    """Live rows per project, for a collapsed group's members, whose agents are not read."""
    live_total: int = 0
    """Agents live across the fleet, the captain excluded, once this read's listing ended the
    rows whose pane died (``fleet_service.live_after``): the header's "Fleet · N live", every
    project's, listed or not."""
    error: str | None = None
    home_left: str | None = None
    """Why the home this asq opened cannot be used any more (``home_away.Watch``): nothing of it
    was read then."""
    taken_at: datetime = field(default_factory=datetime.now)
    home: ProjectInfo | None = None
    """The captain's home board (T2), read only while the captain is on: in the fleet's own
    store session (:func:`_read_fleet`), its agents by :func:`_read_captain`."""
    captain: FleetAgentStatus | None = None
    """Its captain's row, when it has one."""
    captain_error: str | None = None
    """Why the home or its captain could not be read: ``FleetApp._captain`` keeps the last
    frame's then."""
    captain_asked: bool = False
    """Whether the captain's part was read: the captain was on as the read began. One begun
    before Settings switched it on found nothing of it, which is not "no captain"."""
    fleet_paused: frozenset[str] = frozenset()
    """The projects whose ``fleet-paused`` signal reads on (``FleetSnapshot.fleet_paused``)."""
    managers: dict[str, tuple[ManagerSeat, ...]] = field(default_factory=dict)
    """The managers of each project that has several (MM2); a project with one is no key."""
    over: Mapping[str, _Gone] = field(default_factory=dict)
    """Of the managers whose views were open as the read began, and of Bossman, those this frame
    has no row of and that have ended, by their view's row (:func:`_over`): their views say so."""
    asqs: tuple[instances.Instance, ...] | None = None
    """The asqs live on this home (#20), for the chip under the status line; ``None`` when the
    read did not ask (a read a test builds) or the registry could not be read."""
    service: service_host.Hosting | None = None
    """The rlx service of this release among :attr:`asqs`, which hosts what this TUI then
    leaves to it (#32, ``cli.ui.service_client``)."""
    silence: settings_service.SilenceSetting | None = None
    """``[ui] bell`` and ``[ui] critical_while_silenced`` as the read found the file
    (``settings.silence_setting``): silence mode (OA2), or its critical-only choice (SM1),
    turned in another asq on this home reaches this one with the frame
    (``FleetApp._follow_bell``). ``None`` when the file could not be read, or the read did not
    ask (a read a test builds): the shown state stands."""
    ui_saves: int | None = None
    """How many times this asq had applied ``[ui]`` of its own (``FleetApp._ui_saves``) when
    the read began: a save after it is newer than :attr:`silence`, which the frame then leaves
    alone. ``None`` for a read on the UI thread, which no save can land inside."""
    power_saver: PowerSaverSettings | None = None
    """``[power_saver]`` as the read found the file (PS1), for the sidebar's mark
    (:func:`_power_saver_frame`); ``None`` when the file could not be read, or the read did not
    ask (a read a test builds): the mark stays as it is."""
    power_saver_due: bool = False
    """Whether this asq takes power saver's tick now (:func:`_power_saver_frame`), in a worker
    of its own the paint starts (``FleetApp._tick_power_saver``)."""
    revive_due: bool = False
    """Whether this asq looks for agents a signal rlx did not send ended now (PK1,
    :func:`_revive_frame`): no rlx service hosting the look, at most every
    ``revive.EVERY`` seconds, in a worker the paint starts (``FleetApp._look_for_killed``)."""
    revive_notice: revive.Notice | None = None
    """The last batch of killed agents while it is news (``revive.latest_notice``), which asq
    says once (``FleetApp._say_revived``); ``None`` when there is none, or the read did not ask."""
    power_saver_saves: int | None = None
    """How many times this asq had saved power saver's switch (``FleetApp._power_saver_saves``:
    the bottom bar's toggle, App settings' switch) when the read began: a save after it is newer
    than :attr:`power_saver`, which the frame then leaves alone, as :attr:`ui_saves` does
    silence. ``None`` for a read on the UI thread, which no save can land inside."""
    board_seq: int | None = None
    """The newest board event on any board, read in the fleet's session when the star engine
    asked (``star_ask.read_done``); ``None`` when it did not, or the read failed."""
    tasks_done: int = 0
    """How many tasks reached done on any board after the event the star engine asked from:
    its win (ST1, ``star.WIN``)."""
    net: net_back.NetRecord | None = None
    """The newest network outage's record (NR1, ``net_back.NetRecord``), read in the fleet's
    session, for the toast and *Flush DNS*; ``None`` when there was none, or the read did not
    ask."""
    net_due: bool = False
    """Whether this asq takes the network tick now (``FleetApp._tick_net``): no rlx service
    hosts it (the same pick as the held-back nudges, #32), and a turn failed on the network."""


def _read_frame(
    show_captured: bool,
    captain: bool,
    viewed: Collection[str] | None = None,
    scope: Collection[str] | None = None,
    *,
    sweep_folded: bool = False,
    done_after: int | None = None,
    first: bool = False,
    seated: Collection[FleetAgent] = (),
    ended: Mapping[str, Collection[str]] | None = None,
) -> _FleetRead:
    """One frame of the sidebar, read on the calling thread: the fleet, then the captain's
    home board and row when the captain is on (``experimental.captain``). ``viewed``,
    ``scope``, ``sweep_folded``, ``done_after`` and ``ended`` as for :func:`_read_fleet`. The
    ``first`` frame, read on the UI thread (``FleetApp.on_mount``), reads power saver's switch
    for its mark and never picks its tick: a frame read in a thread does."""
    asqs = _live_asqs()
    service = service_host.hosting(asqs)  # it retries held-back nudges then, not this TUI (#32)
    read = _read_fleet(
        show_captured,
        viewed,
        scope,
        captain=captain,
        nudges=service is None,
        sweep_folded=sweep_folded,
        done_after=done_after,
        ended=ended,
    )
    read = replace(_read_captain(read), captain_asked=True) if captain else read
    if seated:
        read = replace(read, over=_over(read, seated))
    power_saver, due = _power_saver_frame(enforce=service is None and not first)
    revive_due, notice = _revive_frame(enforce=service is None and not first)
    return replace(
        read,
        asqs=asqs,
        service=service,
        silence=settings_service.silence_setting(),
        power_saver=power_saver,
        power_saver_due=due,
        revive_due=revive_due,
        revive_notice=notice,
    )


def _revive_frame(*, enforce: bool) -> tuple[bool, revive.Notice | None]:
    """Whether this asq looks for killed agents now (PK1), and the last batch's notice. The look
    is the rlx service's (``service_host.RevivePart``); with none hosting it, an asq takes it,
    the same pick as the held-back nudges and power saver (#32), at most once every
    ``revive.EVERY`` seconds in this process (:func:`revive.tui_look_due`), and only when the
    store holds a killed agent to look at (``revive.worth_a_look``): no worker and no read
    otherwise. Not on Windows, where rlx runs no agents. Never raises."""
    due = False
    if enforce and sys.platform != "win32":
        with contextlib.suppress(Exception):
            due = revive.tui_look_due() and revive.worth_a_look()
    notice: revive.Notice | None = None
    with contextlib.suppress(Exception):
        notice = revive.current_notice()
    return due, notice


def _power_saver_frame(*, enforce: bool) -> tuple[PowerSaverSettings | None, bool]:
    """``[power_saver]`` for the frame (:attr:`_FleetRead.power_saver`), ``None`` when the file
    could not be read; and whether this asq takes its tick now. With ``enforce``, no rlx
    service hosting it (the same pick as the held-back nudges, #32): at most one every
    ``power_saver.TICK_SECONDS``, and none while it is off with nothing left to undo
    (``power_saver.tui_tick_due``). Only decided here: the tick runs in a worker of its own
    (``FleetApp._tick_power_saver``). Not on Windows, where rlx runs no agents. Never raises."""
    settings = settings_service.power_saver_setting()
    if settings is None:
        return None, False
    due = False
    if enforce and sys.platform != "win32":
        from aisquare.services import power_saver  # lazy: only a frame with no service ticks

        with contextlib.suppress(Exception):
            due = power_saver.tui_tick_due(settings)
    return settings, due


def _live_asqs() -> tuple[instances.Instance, ...] | None:
    """The asqs live on this home (``core.instances``), read with each frame on the read's
    thread, so the chip (#20) costs no timer of its own. Read only: a stale record is pruned by
    the next asq to start and by every running asq's heartbeat (``core.instances``), never by a
    look. ``None`` when the registry could not be read."""
    try:
        return tuple(instances.live_instances(prune=False))
    except Exception:  # the chip is not worth a frame
        return None


def _read_fleet(
    show_captured: bool,
    viewed: Collection[str] | None = None,
    scope: Collection[str] | None = None,
    *,
    captain: bool = False,
    nudges: bool = True,
    sweep_folded: bool = False,
    done_after: int | None = None,
    ended: Mapping[str, Collection[str]] | None = None,
) -> _FleetRead:
    """One frame of the fleet, read on the calling thread: the projects and their groups,
    then their agents. One store session reads them all; ``list_agents_many`` then asks
    each tmux server once, and ends the dead rows through a store session of its own, on
    this thread too. A project with no recent row, or folded away in a collapsed group, is
    not read at all (#83). The captured directories are listed when ``show_captured`` and
    ``[projects] capture`` both say so.

    ``viewed``: the projects an open view shows, read even when folded away, whose view a
    frame without them would leave to age; ``None`` folds nothing (the first frame, read
    before the views it reopens). ``scope``: the only projects listed (``ui --project``).

    ``sweep_folded``: the folded projects are listed too, so the rows of panes that died there
    are ended (``list_agents_many``) as everywhere else, and the frame still holds none of their
    rows: what it shows is as without it. :data:`FOLDED_SWEEP_SECONDS` apart at most, so a folded
    project's agent never reads running much longer than that after it died (the manager's
    condition on rlx#557's skip of a left view's folded project, #51).

    With ``captain``, the captain's home board is read in the same session, by the id
    resolved here: :func:`_read_captain` opened a second session and resolved the home
    again, every tick (review of #272, m5).

    ``done_after``: the star engine's look at the board (ST1, ``star_ask.read_done``), in the
    same session: the newest event, and the tasks done after this one. ``None`` reads nothing
    of it; a look that fails is no frame lost.

    ``ended``: the managers that had ended at the last frame, by project, which stand where the
    store cannot say (:func:`_seats`)."""
    home_id = project_id_for(paths.aisquare_home().resolve())
    capturing = project_service.capture_on()
    try:
        with store_session() as store:
            # The home is hidden by default: captured for the captain, it is still no
            # project, and `a` does not list it (T2). Onboarded on purpose (`init`,
            # `project onboard`, `+`), it is one, with its own card (the owner's
            # decision D5); the captain's row stays in the captain's section and out
            # of that card, where it doubled the row and its selection key.
            projects = [
                p
                for p in store.list_projects(all=show_captured and capturing)
                if (p.id != home_id or p.onboarded_at is not None)
                and (scope is None or p.id in scope)
            ]
            groups = store.project_groups()
            home = store.get_project(home_id) if captain else None
            folded = set() if viewed is None else _folded(projects, groups) - set(viewed)
            listed = set() if sweep_folded else folded
            listings = fleet_service.read_listings(store, projects, skip=listed)
            # A manager nudge a draft held back (P0-W2, #276), read in this frame's session.
            owed = fleet_service.deferred_nudge_targets(store)
            tend = nudges and fleet_service.tend_due(store)
            # Which are fleet-paused, for their Resume (one read of the signals, any board).
            fleet_paused = fleet_service.fleet_paused_projects(store, projects)
            boards = {  # one read more, of an empty table, where no project has several
                each: store.manager_boards(each) for each in store.projects_with_several_managers()
            }
            # The header's count: `fleet capacity`'s figure, from the rows, not the cards, which
            # leave out a folded group's members, hidden directories and forgotten projects.
            live = fleet_service.live_ids(store)
            board_seq, tasks_done = None, 0
            if done_after is not None:
                with contextlib.suppress(Exception):  # the star's look is never the frame's
                    board_seq, tasks_done = read_done(store, done_after)
            # NR1: the outage's record, and whether this asq ticks it (one read each).
            net = net_back.read_net_record(store)
            net_due = nudges and net_back.tick_due(store, net)
    except Exception as exc:  # the store is briefly unavailable — keep what is shown
        return _FleetRead(capturing, error=f"{type(exc).__name__}: {exc}")
    many = fleet_service.list_agents_many(listings)
    # Less the rows this listing ended, their pane dead: counted before, the header said one
    # too many beside the card that shows the agent exited, until the next tick.
    live_total = fleet_service.live_after(live, many)
    # A folded project is no key: not read is not "no agents" (`group_header_text`, and
    # `_feed_open_views`, which leaves a view of one as it is).
    agents = {p.id: many.agents.get(p.id, []) for p in projects if p.id not in folded}
    managers = {
        each: _seats(each, opened, agents.get(each, []), (ended or {}).get(each, ()))
        for each, opened in boards.items()
    }
    notices: dict[str, str] = {}
    for project_id, failure in many.errors.items():
        if project_id in folded:
            continue  # swept, not shown: its card is folded away, as when it is not read
        # A bug in the fleet path must not take the view down: said, with its class.
        notices[project_id] = f"agents unavailable — {_why_unread(failure)}"
    if home_id in agents:  # the captain is the captain section's, never the card's
        agents[home_id] = [
            s for s in agents[home_id] if not fleet_service.is_the_captains_row(s.agent)
        ]
    # The one write a frame makes: a manager nudge a draft held back goes out once its input
    # box is clear (P0-W2, #276); nothing is opened when nothing is owed.
    if nudges:  # not while the rlx service runs, which retries them itself (#32)
        with contextlib.suppress(Exception):
            fleet_service.send_deferred_nudges(owed)
            if tend:  # a project with several managers (MM1)
                fleet_service.tend_managers()
            if one_model.tick_due():  # agents that wait already, for the one model (UM1)
                one_model.switch_waiting()
            teach_auto_mode.close_waiting()  # Claude Code's one question rlx answers (TA1)
            questions.look()  # and those their managers are told of (QM1)
            held_wakes.look()  # a wake that something held back for long (NW2)
    return _FleetRead(
        capturing,
        projects,
        groups,
        agents,
        notices,
        listings.live,
        live_total,
        home=home,
        fleet_paused=fleet_paused,
        managers=managers,
        board_seq=board_seq,
        tasks_done=tasks_done,
        net=net,
        net_due=net_due,
    )


def _over(read: _FleetRead, seated: Collection[FleetAgent]) -> dict[str, _Gone]:
    """Which of the managers whose views' rows are ``seated`` have ended and left the frame, by
    that row, and whether each had wrapped up. The store is asked about one only while the frame
    has no row of it, and one that is being restarted, or is paused, is none of them
    (``managers.gone_row``). Of Bossman, whether rlx stopped it (``bossman.is_resting``)."""
    from aisquare.services import bossman as bossman_service  # lazy: few projects have one

    over: dict[str, _Gone] = {}
    for row in seated:
        project = next((one for one in read.projects if one.id == row.project_id), None)
        listed = read.agents.get(row.project_id)
        if project is None or listed is None or row.project_id in read.notices:
            continue
        alike = (one.agent for one in listed if one.agent.label == row.label)
        if any(one.is_manager or one.is_bossman for one in alike):
            continue
        with contextlib.suppress(sqlite3.Error, OSError):
            gone = managers_service.gone_row(project.id, row.label)
            if gone is not None and row.is_bossman:
                over[row.id] = _Gone(bossman_service.is_resting(gone), gone)
            elif gone is not None:
                ended = wrap_up_service.ended(project)
                over[row.id] = _Gone(any(one.name == row.label for one in ended), gone)
    return over


def _seats(
    project_id: str,
    boards: Sequence[ManagerBoard],
    rows: Sequence[FleetAgentStatus],
    before: Collection[str] = (),
) -> tuple[ManagerSeat, ...]:
    """A project's managers for this frame. The store is asked about one only while it has no
    row that runs. Where it cannot say, those that had ended ``before``, as the last frame had
    it, still have, and no other; it is not asked again in the same frame."""
    ended: list[str] = []
    down = not_up(boards, rows)
    try:
        for name in down:
            if managers_service.has_gone(project_id, name):
                ended.append(name)
    except (sqlite3.Error, OSError):
        ended = [name for name in down if name in before or name in ended]
    return seats_of(boards, rows, ended, managers_service.lost_managers(rows))


def net_toast(
    state: str, platform: str = sys.platform, host: str = netcheck.API_HOST
) -> str | None:
    """The app's toast for an outage's ``state`` (NR1, ``netcheck.said``), the stale one naming
    ``host`` and, where rlx has *Flush DNS*, where it is, once; none behind a proxy."""
    return netcheck.said(state, platform, host, flush=f"Press F1 and choose {netcheck.FLUSH_LABEL}")


def _why_unread(exc: BaseException) -> str:
    """Why a project's agents could not be read, as a card and the captain's section both
    say it: a ``FleetError`` already says what failed; anything else is named by its class."""
    if isinstance(exc, fleet_service.FleetError):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


def _folded(projects: list[ProjectInfo], groups: list[ProjectGroup]) -> set[str]:
    """The projects a collapsed group hides: its members, bar the pinned ones, which the list
    shows first, with the other pinned rows (``project_groups.arrange``)."""
    collapsed = {group.id for group in groups if group.collapsed}
    return {p.id for p in projects if p.pinned_at is None and p.group_id in collapsed}


def _inside(node: object, view: Widget) -> bool:
    """Whether ``node`` (the focused widget, a worker's node) is ``view`` or inside it."""
    return node is view or (isinstance(node, DOMNode) and view in node.ancestors)


def _read_captain(read: _FleetRead) -> _FleetRead:
    """``read`` with its captain's row, read on the calling thread too, from the home board
    :func:`_read_fleet` read.

    Read without writing anything: the home's id is computed, not registered,
    because this runs on every refresh tick and ``captain_state.home_project()``
    would write the row each time. A read that failed says why in ``captain_error``,
    and ``FleetApp._captain`` keeps the last frame's home and row for it. A read that
    found the store unreadable is left as it is: its frame is not painted.
    """
    home = read.home
    if read.error is not None or home is None:
        return read
    try:
        statuses = fleet_service.list_agents(home)
    except Exception as exc:  # a bug in the fleet path must not take the view down
        return replace(read, captain_error=f"captain unavailable — {_why_unread(exc)}")
    # The captain's own row, by how it was launched, as brain.find and the home's card ask
    # (review of #274, m3): a role declared `captain` in the home is a plain agent.
    captain = next((s for s in statuses if fleet_service.is_the_captains_row(s.agent)), None)
    return replace(read, home=home, captain=captain)


class RemoteNews(Message):
    """What the Remote controller says the human should hear (``RemoteController.on_news``),
    posted from whichever thread learned it: ``post_message`` is safe from any thread.
    ``done``: what a control's write did (``RemoteController.on_done``), said in any case."""

    def __init__(self, text: str, trouble: bool, *, done: bool = False) -> None:
        super().__init__()
        self.text = text
        self.trouble = trouble
        self.done = done


class HomeHasLeft(Message):
    """The files of an open app are gone, or in another folder: ``fact`` says which."""

    def __init__(self, fact: str) -> None:
        super().__init__()
        self.fact = fact


class QuitAsked(Message):
    """Another asq asked this one to quit, to start in its place (``cli.ui.instance_gate``):
    posted from the registration's beat thread (``core.instances``)."""

    def __init__(self, request: instances.QuitRequest) -> None:
        super().__init__()
        self.request = request


AGENT_STATE_WORDS: dict[str, str] = {
    "working": "working",
    "waiting": "waiting for its next prompt",
    "attention": "needs you: a question or a permission to answer",
    "limited": "at its usage limit: it waits for the reset",
    "exited": "ended; its last screen is kept until Stop or Restart",
    "lost": "its tmux pane is gone",
    "paused": "paused: Resume brings it back on the same task",
    "unknown": "not read yet, or tmux could not be asked",
}
"""What each mark in ``sidebar.STATE_CHIP`` means, for the help (Q10). A state with no words
here is named as itself, so a mark added there is still explained."""

SUSPENDED_SAID = "suspended: it reads nothing until the Resume under its pane continues it"
"""What the help says of ``icons.SUSPENDED_ICON``, the mark of an agent stopped (CZ1), which is
no state of ``sidebar.STATE_CHIP``."""


class ShellFooter(Footer):
    """The footer, with ``?`` first wherever the focus is (Q9 of the UX audit).

    Textual lists the focused widget's keys before the app's, so the sidebar's ``↓ ↑`` and
    ``⏎`` came first and help sat near the end, past where a newcomer reads. Every compose
    that has keys is a ``recompose`` (the first one has none: ``Footer`` waits for the
    screen's bindings), so the help key is moved to the front after each.
    """

    NARROW_BELOW = 101
    """Columns under which the keys drop their padding and the palette's key, docked on the
    right, is left out (``F1`` still opens it, and the help says so): at 80 it covered
    ``R remote`` and ``r refresh``, and help before ``?`` came first. The padded row with the
    palette's key is 101 cells, so at exactly 100 the key covered ``r refresh``'s padding (the
    tester of #553, round 3): the footer is narrow up to and including 100 columns."""

    QUIT_MENU_FROM = 120
    """Columns from which the footer lists ``Q quit…`` (QR1's quit menu): the padded row with
    it and the palette's key is about 111 cells, so under 120 it is left out, where it would
    push ``r refresh`` off at 80 and under the palette's key at 101. ``Q`` works at every
    width, and the help and the palette list it."""

    _quit_menu_shown = True

    def on_resize(self, event: events.Resize) -> None:
        narrow = event.size.width < self.NARROW_BELOW
        self.compact = narrow
        quit_menu = event.size.width >= self.QUIT_MENU_FROM
        if self.show_command_palette == narrow or self._quit_menu_shown != quit_menu:
            self.show_command_palette = not narrow
            self._quit_menu_shown = quit_menu
            self.call_after_refresh(self.recompose)

    async def recompose(self) -> None:
        await super().recompose()
        if not self._quit_menu_shown:
            for key in list(self.query_children(FooterKey)):
                if key.action == "quit_menu":
                    await key.remove()
        # ``b board``, on the row of one of several managers, stands in ``w welcome``'s place:
        # the row is full, and ``w`` is in the help. With one manager neither changes.
        actions = {key.action: key for key in self.query_children(FooterKey)}
        if "manager_board" in actions and "welcome" in actions:
            await actions["welcome"].remove()
        helps = [key for key in self.query_children(FooterKey) if key.action == "help"]
        if helps and self.children and self.children[0] is not helps[0]:
            self.move_child(helps[0], before=0)
        self._let_go_of_old_keys()

    def _let_go_of_old_keys(self) -> None:
        """Free the keys of the composes before this one.

        Each key follows the footer's ``compact``, and Textual (8.2.8) looks through a value's
        followers for closed ones only as that value changes: here, as the window crosses
        :data:`NARROW_BELOW`. A window left alone kept every key it had ever drawn, about 15 and
        a third of a megabyte for each page opened. The list is Textual's own: where a version
        has none, or another kind, the footer draws as before (and
        ``tests/test_the_footer_lets_go_of_its_keys.py`` fails)."""
        with contextlib.suppress(Exception):
            followers = getattr(self, "__watchers")["compact"]
            if isinstance(followers, list):
                followers[:] = [each for each in followers if not each[0]._closing]


class HelpScreen(ModalScreen[None]):
    """The keys, in one place. Esc, q or ? closes; opened from the board, it shows the
    Board section first — the icon legend sat ~45 lines down, below the fold."""

    CSS = """
    HelpScreen { align: center middle; }
    #helpbox { width: 78; max-width: 100%; height: auto; max-height: 90%; border: heavy $accent;
               background: $surface; padding: 1 2; }
    #helpbox Static { height: auto; }
    """
    BINDINGS: ClassVar = [
        ("escape", "close_help", "close"),
        ("q", "close_help", "close"),
        ("question_mark", "close_help", "close"),
    ]

    @staticmethod
    def board_heading() -> str:
        """The help's Board heading: asq's own Board tab. asq names no command to type (R13)."""
        return "Board (a project's Board tab)"

    MAC_COPY_KEYS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("ctrl+c", "copy a pane's highlight again; ⌘C stays the terminal's"),
        ("⌘V", "paste into the focused pane or field"),
        ("⌥ drag", "iTerm2: select with the terminal itself, then ⌘C"),
        ("fn drag", "Terminal.app, on most Macs: the same"),
    )
    """On macOS, after ``drag``: the copy and paste keys a Mac has. Terminal.app and iTerm2
    keep ⌘C as their own Copy, so it never reaches asq; ⌘V does, as a bracketed paste."""

    PROMPT_KEYS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("ctrl+j", "a new line in an agent's prompt; Enter sends it"),
        ("ctrl+z", "undo your last edit in an agent's prompt"),
        ("alt+← alt+→", "back or forward a word in an agent's prompt"),
    )
    """Before ``wheel``: the keys that put a new line in an agent's prompt, undo an edit in it
    and move in it by a word. A terminal without the kitty keyboard protocol sends shift+Enter
    as a plain Enter, which sends the prompt; ctrl+j is the new line every terminal sends
    (``core.keys``). ctrl+z sends the agent's own undo key, never the byte that would suspend
    it (CZ1, ``TerminalPane``); the sidebar's ctrl+z is its own, beside ``u``."""

    MAC_PROMPT_KEYS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("ctrl+j ⌥⏎", "a new line in an agent's prompt; Enter sends it"),
        ("⌥⏎", "needs Use Option as Meta key in Terminal.app's Settings"),
        ("ctrl+z", "undo your last edit in an agent's prompt"),
        ("⌥← ⌥→", "back or forward a word in an agent's prompt"),
    )
    """:data:`PROMPT_KEYS` on a Mac: Option+Enter is a new line too, once Terminal.app's
    Option sends ``ESC CR`` (``cli.ui.alt_enter``); without its Meta setting the key is a
    plain Enter. Its Option+←/→ need nothing: its keyboard profile sends ``ESC b``/``ESC f``."""

    def __init__(
        self,
        escape_key: str,
        *,
        at_board: bool = False,
        capturing: bool = False,
        confirm_stop: bool = True,
        remote_on: bool = True,
    ) -> None:
        super().__init__()
        self.escape_key = escape_key
        self.at_board = at_board
        self.capturing = capturing
        self.confirm_stop = confirm_stop
        """``[ui] confirm_stop``: whether ``x`` asks first, or stops at once."""
        self.remote_on = remote_on
        """Whether Remote is on (#46): off, ``R`` is no key of the fleet's."""

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="helpbox"):
            yield Static(self.keys_text(mark_style=needs_you_style(self.app)))

    def keys_text(self, *, mark_style: str = NEEDS_YOU_FALLBACK) -> Text:
        """What the help says: the fleet's keys, the board's, and the legends. ``mark_style``:
        the needs-you mark's, as the sidebar draws it in the app's theme (OA3)."""
        text = Text()
        text.append("rlx — keys\n\n", style="bold")
        for key, what in (
            ("click", f"select a project or an agent; {icons.SETTINGS_NAME}; + adds a project"),
            # One highlight, the click's and the arrows'; passing over +, Spawn agent, Start
            # captain, ⬆ or a group header acts on nothing.
            ("↑ ↓", "move the highlight, opening a project, agent or Settings"),
            ("Enter", "click the highlighted row; the arrows only open views"),
            # Arranging the sidebar (#140): every one of these has a CLI twin.
            ("shift+↑ ↓", "move the highlighted row one place"),
            ("g p space", "group · pin · fold the highlighted row"),
            ("b", "on a manager's row: its board, in a project with several managers"),
            (
                "← →",
                "on its view's tabs, which Tab from the sidebar goes to: "
                f"{names.called('manager')} or Board",
            ),
            ("u ctrl+z", "undo the last arrangement; a toast says what"),
            ("m", "mark the highlighted card, as shift+click does"),
            ("shift+g", "group the marked cards; Esc clears the marks"),
            ("drag title", "move a card or a group header to a new place"),
            ("F2 dblclick", "rename the card in place: Enter or a click away saves, Esc cancels"),
            (
                "F2 dblclick",
                "on an agent's row, rename the agent (its label and tmux window); not the "
                "manager's or the captain's",
            ),
            (
                ". ⋯ r-click",
                "the card's menu: rename, pin, settings, start fresh, remove from the fleet",
            ),
            (
                ". ⋯ r-click",
                "on an agent's row, its menu: Pause or Resume, Stop, Restart, Rename",
            ),
            (
                ". ⋯ r-click",
                "on a group's header, its menu: rename, pin, fold, move, delete the group "
                "(its projects stay); F2 renames it in place",
            ),
            (self.escape_key.upper(), "hand focus from an agent's pane back to the sidebar"),
            (
                self.escape_key.upper(),
                f"under {Panes.ONE_PANE_BELOW} columns, one side shows: switch to the other "
                "(or click the bar on top)",
            ),
            *(self.MAC_PROMPT_KEYS if mac_keyboard() else self.PROMPT_KEYS),
            ("wheel", "scroll an agent pane; shift/alt+PgUp/PgDn too, shift+Home/End"),
            ("drag", "select text in a pane (double-click: a word) — copied on release"),
            *(self.MAC_COPY_KEYS if mac_keyboard() else ()),
            ("divider", "drag the line beside the sidebar to resize it; double-click puts it back"),
            ("> < =", "from the sidebar: widen, narrow, reset the divider"),
            (
                "x",
                "from the sidebar: stop the selected agent "
                + ("(asks first)" if self.confirm_stop else "(at once: Settings says not to ask)"),
            ),
            ("t", "themes (applied live, autosaved)"),
            *(
                [("R", "remote control — the fleet on your phone: link, QR, password, devices")]
                if self.remote_on
                else []
            ),
            ("r", "refresh now"),
            # Only while `[projects] capture` is on: off, nothing is captured to show.
            *(
                [("a", "show or hide the captured directories (never added)")]
                if self.capturing
                else []
            ),
            ("l ○", "from the sidebar: list only the projects with a live agent, or all again"),
            ("+  w", "onboard a project · back to the Welcome page"),
            # L1: home is the last-used project's Manager tab.
            (
                "Home  r\\x",
                f"home, the last-used project's {names.called('manager')} tab: Home from the "
                "sidebar, Esc there "
                "when nothing is marked, or a click on the logo",
            ),
            ("F1", "command palette"),
            ("q", "quit — from the sidebar; inside a pane every key goes to the agent"),
            ("Q", "quit rlx, quit rlx and stop agents, or restart agents — from the sidebar"),
            ("?", "this help — from anywhere but an agent's pane"),
        ):
            text.append(f"  {key:<11}", style="bold cyan")
            text.append(f" {what}\n")
        text.append("\nAn agent's mark (its row, its card, its header)\n", style="bold")
        # The sidebar's own marks, read here, so a mark changed there is the one explained.
        for state, (mark, style) in STATE_CHIP.items():
            text.append("  ")
            text.append(mark, style=mark_style if state == "attention" else style)
            # By cells, as the keys above line up: every mark is one (``ui.icons``, IC1).
            text.append(" " * max(1, 11 - cell_len(mark)))
            text.append(f" {AGENT_STATE_WORDS.get(state, state)}\n")
        # Not a state: an agent stopped beside its state (CZ1), drawn in paused's ink as its
        # row draws it (``sidebar.row_mark``).
        text.append("  ")
        text.append(icons.SUSPENDED_ICON, style=STATE_CHIP["paused"][1])
        text.append(" " * max(1, 11 - cell_len(icons.SUSPENDED_ICON)))
        text.append(f" {SUSPENDED_SAID}\n")
        text.append(f"\n{self.board_heading()}\n", style="bold")
        text.append_text(board_help(mark_style=mark_style))
        text.append(f"\nAccounts ({icons.SETTINGS_NAME} ▸ Accounts)\n", style="bold")
        text.append(f"  {'F2 dblclick':<11}", style="bold cyan")
        text.append(" rename an account in place; Enter on its row does too\n")
        text.append(f"\nBeside {icons.SETTINGS_NAME}\n", style="bold")
        text.append(f"  {'✗ 1  ⚠ 2':<11}", style="bold cyan")
        text.append(" what the doctor's last run found; its page has the report\n")
        # Silence mode's toggle (OA2), at the row's end: its own icons, as drawn there. One
        # glyph for both where the set says so; on, it is struck through (``SilenceToggle``).
        same = icons.SOUND_OFF_ICON == icons.SOUND_ON_ICON
        toggle = icons.SOUND_ON_ICON if same else f"{icons.SOUND_ON_ICON} {icons.SOUND_OFF_ICON}"
        text.append(f"  {toggle}", style="bold cyan")
        text.append(" " * max(1, 11 - cell_len(toggle)))
        text.append(" silence, at the row's end: a click turns it on, ")
        text.append(icons.SOUND_OFF_ICON, style="strike dim")
        text.append(" struck\n")
        text.append("              through: no bell and no needs-you dots; another click, off\n")
        text.append("              (App settings ▸ Display can keep critical needs showing)\n")
        # Power saver's quick toggle (QT1), just before silence's: muted while off, lit in the
        # theme's accent (and bold) while on, as drawn there. Not on native Windows, where rlx
        # runs no agents and the toggle is not shown.
        if sys.platform != "win32":
            power = icons.POWER_SAVER_ICON
            text.append(f"  {power}", style="bold cyan")
            text.append(" " * max(1, 11 - cell_len(power)))
            text.append(f" power saver, just before {icons.SOUND_ON_ICON}: one click turns it on, ")
            text.append(power, style="bold")
            text.append(" lit:\n")
            text.append("              agents kept under its limits; another click, off\n")
            text.append("              (App settings ▸ Display can hide it)\n")
        text.append(f"\nThe line under {icons.SETTINGS_NAME}", style="bold")
        text.append(" (a click on it opens Accounts)\n", style="dim")
        # The line's own words (Q8), as the sidebar draws them: its own function's.
        one, by_agent, counts = (line.plain for line in _legend_lines())
        text.append(f"  {one}\n", style="bold cyan")
        text.append("     one agent's usable accounts and the room LEFT across them:\n")
        text.append("     each account 100 - max(session % used, week % used), averaged —\n")
        text.append("     ")
        # The line's own dots, so the legend paints exactly what the line does.
        for level, what in (
            ("good", "over 50 %"),
            ("fair", "25-50 %"),
            ("low", "5-25 %"),
            ("critical", "under 5 %"),
        ):
            dot, colour = HEADROOM_DOT[level]
            text.append(dot, style=colour)
            text.append(f" {what}  ")
        text.append("💀 none left  ")
        dot, colour = HEADROOM_DOT["unknown"]
        text.append(dot, style=colour)
        text.append(" usage could not be read (offline, a locked Keychain, nothing usable)\n")
        text.append("     ")
        text.append("●", style=RED)
        text.append(" and ⚠ — accounts that need a login (signed out, token expired or refused);\n")
        text.append("     the dot is red when every enabled account needs one\n")
        text.append(f"  {by_agent}\n", style="bold cyan")
        text.append("     more than one agent's accounts: each agent's count and its own room\n")
        text.append("     left under its mark, never one figure for two agents' quotas; the\n")
        text.append("     dot is the agent's with the least room left\n")
        text.append(f"  {counts}\n", style="bold cyan")
        text.append("     the counts alone, where the figures do not fit (the line's hover\n")
        text.append("     says them); one count with Display ▸ Agent marks off\n")
        text.append("  ~58%", style="bold cyan")
        text.append("  an old figure: the last reading of an account whose token has\n")
        text.append("     expired, which its next session renews; it still counts\n")
        text.append("\nEsc closes this", style="dim")
        return text

    def on_mount(self) -> None:
        if self.at_board:
            # Once laid out: until then the box has nothing to scroll.
            self.call_after_refresh(self._show_the_board)

    def _show_the_board(self) -> None:
        """Scroll the Board heading to the top. It is found among the lines as laid out:
        keys above it wrap at the box's width, and its line in the text was rows short."""
        if not whole(self):
            return  # closed before it was drawn
        box = self.query_one("#helpbox", VerticalScroll)
        keys = box.query_one(Static)
        lines = keys.render_lines(Region(0, 0, keys.size.width, keys.size.height))
        row = next(
            (y for y, line in enumerate(lines) if line.text.startswith(self.board_heading())), 0
        )
        box.scroll_to(y=row, animate=False)

    def action_close_help(self) -> None:
        self.dismiss(None)


PaneSide = Literal["sidebar", "content"]
SIDEBAR_SIDE: PaneSide = "sidebar"
CONTENT_SIDE: PaneSide = "content"


class Panes(Horizontal):
    """The two panes and the partition between them — and the partition's wiring (#137).

    ``Sidebar`` and ``Divider`` are siblings, so a message that bubbles from one
    can never reach the other; it reaches this container, which is where the
    sidebar's keyboard request (``ResizeSidebar``) meets the handle. Two more
    things are the container's because they are about the layout, not about
    either child:

    - **The content's minimum.** A ``TerminalPane`` under :data:`MIN_CONTENT`
      columns wraps every prompt line and Claude Code's own layout gives up.
      Rather than re-derive that bound on every gesture — which left it
      unenforced when the TERMINAL shrank, collapsing the pane to one column
      with the handle off screen — the container writes it as the sidebar's
      ``max-width`` whenever its own width changes, and Textual clamps against
      ``max-width`` on every layout pass. Too narrow for both minimums, the
      navigator's wins: one you can read beats a pane you cannot, and the pane
      says so with its own placeholder.
    - **The focus signal.** Focus is in the sidebar or in a pane (§4.3), and
      the sidebar's ``border-right`` used to say which. The divider is that
      line now — one column, the one the hand grabs — and lights ``$accent``
      while focus is in the sidebar. A one-column line was too quiet to stop
      a sentence typed at the agent from landing on the sidebar's one-key
      bindings, so the side WITHOUT the focus is faded too (``-unfocused``):
      the side the keys go to is the brighter one.
    - **One pane at a time** (L2), below :attr:`ONE_PANE_BELOW` columns (SSH, a phone): the
      sidebar and the content never share the row. The side shown is the side the focus is
      in, so the keys go to what is on screen: an agent's pane taking the keyboard shows the
      content, ``F12`` from it shows the sidebar. The escape key from anywhere else, and the
      bar above (``PaneSwitch``), switch sides (:meth:`switch_side`). The sidebar fills the
      row through its floor (``min-width``), never its width: that is the divider's ask,
      kept for a wider terminal, and the divider is hidden. Crossing the line keeps the
      selection and the focus.

    The app keeps no handler for any of it, and nothing here assumes there is
    one ``Divider`` on the screen: the handle and the navigator are this
    container's direct children, and a later split inside a view is not its
    business.
    """

    # The fade's strength, in one place. `opacity`, not `text-opacity` or `tint`: it
    # is the one of the three Textual multiplies into every widget below at paint
    # time, so a focus change restyles the side alone (`_fade`). The other two are
    # set per widget, so they need a rule for every descendant: each focus change
    # then restyled every row of the sidebar (~80 ms of CPU at 50 projects of 3
    # agents, growing with the fleet), and the universal selector is matched against
    # every node the app restyles. The fade is not free to paint: a faded pane
    # repaints at about 1.8x the cost of one with the focus (every segment is
    # blended), still no slower than with `text-opacity` and faster than with
    # `tint`; the pane being typed into is never faded. What it gives up: Textual
    # blends a 16-colour SGR colour (31 red, 42 green background…) by its ANSI
    # number and maps that to the theme afterwards, so such text and backgrounds in
    # a pane keep their strength; the pane's own text, and the 256- and 24-bit
    # colours Claude Code draws in (the bundled tmux conf passes `Tc`), fade with
    # the rest.
    # One number with the theme's (``theme.FADE_OPACITY``): the product mark stays out of the
    # fade, and draws the rest of its widget's text as the fade would (``theme.MarkStatic``).
    DEFAULT_CSS = f"""
    Panes > .-unfocused {{ opacity: {FADE_OPACITY}; }}
    Panes.-one-pane > Divider {{ display: none; }}
    Panes.-one-pane > ContentSwitcher {{ display: none; }}
    Panes.-one-pane.-content-side > ContentSwitcher {{ display: block; }}
    Panes.-one-pane.-content-side > Sidebar {{ display: none; }}
    Panes > .{KEYBOARD_CLASS} Activatable.selected {{
        background: ${HIGHLIGHT_VARIABLE};
        color: ${HIGHLIGHT_TEXT_VARIABLE};
    }}
    """
    # R16 (#149): the sidebar's highlighted row is a coloured bar while the sidebar holds the
    # keyboard, and the neutral one it was otherwise: which pane has the keyboard, at a
    # glance. The colours are the theme's (``theme.highlight_colours``), and only the shell
    # (FleetApp) defines them, so the rule lives here, with the panes, not with the rows.

    MIN_CONTENT: ClassVar[int] = 40
    """The columns the content pane keeps, whatever the drag or the terminal's size."""
    ONE_PANE_BELOW: ClassVar[int] = 70
    """Below this many columns one side shows at a time (L2: SSH and phones)."""

    class SideShown(Message):
        """The side on screen changed, or whether one side shows at a time did."""

        def __init__(self, one_pane: bool, side: PaneSide) -> None:
            self.one_pane = one_pane
            self.side: PaneSide = side
            super().__init__()

    one_pane = False
    """Whether one side shows at a time: the terminal is under :attr:`ONE_PANE_BELOW`."""
    side: PaneSide = "sidebar"
    """The side shown while :attr:`one_pane`: the one the focus is in, or was last in."""

    @property
    def sidebar(self) -> Sidebar:
        return self.query_children(Sidebar).first()

    @property
    def content(self) -> ContentSwitcher:
        return self.query_children(ContentSwitcher).first()

    @property
    def divider(self) -> Divider:
        return self.query_children(Divider).first()

    @classmethod
    def sidebar_ceiling(cls, total: int, floor: int) -> int:
        """The widest the navigator may be in ``total`` columns; the divider takes one of them."""
        return max(floor, total - 1 - cls.MIN_CONTENT)

    def on_mount(self) -> None:
        # Before the first layout as well as on every resize, so a width the
        # divider restores from the file is bounded whenever it is applied.
        self._fit(self.app.size.width)

    def on_resize(self, event: events.Resize) -> None:
        self._fit(event.size.width)

    def _fit(self, total: int) -> None:
        sidebar = self.sidebar
        one_pane = total < self.ONE_PANE_BELOW
        if one_pane:
            # The whole row while it is the side shown: its floor is the row, and its width
            # stays the divider's ask (``Divider._restore``), for a wider terminal.
            sidebar.styles.max_width = None
            sidebar.styles.min_width = total
        else:
            sidebar.styles.min_width = None  # the stylesheet's floor again
            sidebar.styles.max_width = self.sidebar_ceiling(total, floor_of(sidebar))
        if one_pane is self.one_pane:
            return
        self.one_pane = one_pane
        self.set_class(one_pane, "-one-pane")
        # The side the focus is in, crossing the line either way; the sidebar with none.
        in_content = self._side_of(self.screen.focused) is self.content
        self._show_side(CONTENT_SIDE if in_content else SIDEBAR_SIDE, changed=True)

    def _show_side(self, side: PaneSide, *, changed: bool = False) -> None:
        """Show ``side`` while one side shows at a time, and say so (:class:`SideShown`)."""
        if side == self.side and not changed:
            return
        self.side = side
        self.set_class(side == CONTENT_SIDE, "-content-side")
        self.post_message(self.SideShown(self.one_pane, side))

    def show_sidebar(self) -> None:
        """One side at a time: the sidebar, with the keyboard."""
        if not self.one_pane:
            return
        self._show_side(SIDEBAR_SIDE)
        self.sidebar.focus()

    def show_content(self, *, focus: bool = True) -> None:
        """One side at a time: the content, and the keyboard in it once it is laid out
        (``focus``): an agent's pane, else the open view's first stop. A view with nothing to
        focus leaves the keyboard with no widget, where the app's keys are live, not with the
        hidden sidebar's rows."""
        if not self.one_pane:
            return
        self._show_side(CONTENT_SIDE)
        if focus:
            self.call_after_refresh(self._focus_content)

    def switch_side(self) -> None:
        """The escape key or the bar (``PaneSwitch``): the other side."""
        if self.side == CONTENT_SIDE:
            self.show_sidebar()
        else:
            self.show_content()

    def _focus_content(self) -> None:
        if not self.one_pane or self.side != CONTENT_SIDE:
            return
        screen = self.screen
        content = self.content
        if self._side_of(screen.focused) is content:
            return  # already there: a selected agent's pane took it (``FleetApp._focus_pane``)
        view = content.visible_content
        if view is None:
            target: Widget | None = None
        elif isinstance(view, AgentView):
            target = view.takes_keys()
        else:
            # A view may name its first stop (App settings: its tabs, under Search settings);
            # else the first that takes the keyboard, top to bottom.
            first = getattr(view, "first_stop", None)
            target = (
                first
                if isinstance(first, Widget) and first.focusable
                else next((w for w in screen.focus_chain if view in w.ancestors_with_self), None)
            )
        screen.set_focus(target)

    def _side_of(self, focused: Widget | None) -> DOMNode | None:
        """The direct child ``focused`` is in; ``None`` for no focus or one outside."""
        if focused is None:
            return None
        return next((node for node in focused.ancestors_with_self if node.parent is self), None)

    def on_resize_sidebar(self, event: ResizeSidebar) -> None:
        """The sidebar's keyboard fallback: step or reset the partition. Not while one side
        shows at a time: no divider is on screen, and a step would remember a width the
        sidebar's floor, the whole row, had clamped."""
        event.stop()
        if self.one_pane:
            return
        if event.delta is None:
            self.divider.reset()
        else:
            self.divider.step(event.delta)

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        self._mark_focus()

    def on_descendant_blur(self, event: events.DescendantBlur) -> None:
        self._mark_focus()

    def _mark_focus(self) -> None:
        """Light the divider iff focus is in the sidebar, and fade the side focus is not
        in — read off the screen, not the event.

        A pane's ``DescendantBlur`` bubbles up through the content switcher while
        the sidebar's ``DescendantFocus`` is posted straight here, so the two can
        arrive in either order; the screen's ``focused`` is already settled by
        the time either does. The side is the direct child the focused widget is
        in; with nothing focused, or the focus outside this container, no side
        has it and none is faded.
        """
        side = self._side_of(self.screen.focused)
        divider = self.divider
        divider.set_class(side is self.sidebar, "-neighbour-focused")
        if self.one_pane and side is not None:
            # The side shown follows the keyboard: what the keys go to is what is on screen.
            self._show_side(SIDEBAR_SIDE if side is self.sidebar else CONTENT_SIDE)
        # Display ▸ *Fade the side without the keyboard* (``[ui] fade_unfocused``, R17): off,
        # neither side fades; the divider's light still says where the keyboard is.
        ui = getattr(self.app, "ui_shown", None)
        fading = ui is None or ui.fade_unfocused
        for child in self.children:
            if child is not divider:
                # R16's highlight (``holds``) follows the keyboard whatever the fade's switch.
                self._fade(
                    child, fading and side is not None and child is not side, holds=child is side
                )

    def mark_focus(self) -> None:
        """:meth:`_mark_focus`, for the shell once the fade's switch changed."""
        self._mark_focus()

    def _fade(self, side: Widget, faded: bool, *, holds: bool = False) -> None:
        """Fade ``side`` or bring it back, and mark it as holding the keyboard or not
        (:data:`theme.KEYBOARD_CLASS`, R16), restyling ``side`` alone.

        ``set_class`` would match the CSS again for every widget below it, and
        only ``side``'s own rules change: the fade is ``opacity``, which Textual
        multiplies in from the ancestors, and setting it repaints the children.
        What the children keep of the old opacity is dropped by hand:
        ``get_visual_style`` caches the ancestors' opacity until
        ``notify_style_update``, and an OptionList (the Board's live feed), a
        DataTable or a Tree paints from that cache, so without this they kept
        the fade after focus came back (review of #470, M2). That call is the
        one step of a restyle the children need, and it matches no CSS.

        The primary and error buttons below are the exception, matched again: under
        rlx their label is light on the faded side and dark on the other
        (``RLX_CSS``, #139), a rule a restyle of ``side`` alone never reached, so the
        light label stayed after focus came back (3.84:1 on the blue). A hidden
        page's count too: it may be shown on the faded side. A side holds a handful
        of them, not the sidebar's hundreds of rows.

        And the side's highlighted row and its line (``sidebar.KEYBOARD_STYLED``: one row at
        most, and a card's header or the Settings bar it is drawn across, SB1), when the
        keyboard comes or goes: it is a coloured bar while its side holds the keyboard
        (R16, #149), and the restyle of ``side`` alone never reached it either.
        """
        fades = side.has_class("-unfocused") is not faded
        moves = side.has_class(KEYBOARD_CLASS) is not holds
        if not (fades or moves):
            return
        side.set_class(faded, "-unfocused", update=False)
        side.set_class(holds, KEYBOARD_CLASS, update=False)
        nodes: list[Widget] = [side]
        if fades:
            nodes += [b for b in side.query(Button) if b.variant in FADE_RELABELLED]
        if moves:
            nodes += list(side.query(KEYBOARD_STYLED))
        self.app.stylesheet.update_nodes(nodes)
        if fades:
            for widget in side.walk_children(Widget):
                widget.notify_style_update()


class PaneSwitch(Static):
    """The bar above the panes while one side shows at a time (L2): the side that is hidden,
    and the way to it, a click here or the escape key (:meth:`Panes.switch_side`). Hidden
    from :attr:`Panes.ONE_PANE_BELOW` columns up."""

    DEFAULT_CSS = """
    PaneSwitch { height: 1; width: 1fr; padding: 0 1; display: none; background: $boost; }
    PaneSwitch:hover { background: $accent 30%; }
    """
    ALLOW_SELECT: ClassVar[bool] = False

    def __init__(self, key: str, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.key = key.upper()

    def show_side(self, one_pane: bool, side: PaneSide) -> None:
        """Shown while ``one_pane``, naming the side ``side`` hides."""
        self.display = one_pane
        hidden = "▸ open view" if side == SIDEBAR_SIDE else "◂ sidebar"
        self.update(Text.assemble(hidden, " · ", (self.key, "bold")))

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.screen.query_one(Panes).switch_side()


class _WorkerThreads(WorkerManager):
    """The app's worker manager, which also knows the thread workers a quit would cut off,
    and holds back the reads asq starts while it waits to hand its terminal over.

    Textual's ``Worker.cancel`` cancels the task that awaits a thread worker's thread, not
    the thread: the callable runs on while the worker reads finished and leaves
    ``app.workers``. A newer exclusive start cancels an older one (the doctor on a project
    switch, a usage or credits read), and so does the removal of the view that started it,
    so a hand-over that went by the workers quit under a thread still opening the store
    (round 23 of #257). Every worker start passes through ``_new_worker``, ``@work``'s too,
    so each thread worker's callable is counted here from its first line to its last. An
    ``async def`` or an awaitable run in a thread is counted too: it is handed to Textual
    as the callable that runs it in a loop of its own, as Textual's own runner would
    (:func:`_in_its_own_loop`), since a cancel leaves that thread running as well (round 24).

    The hand-over waits out every thread worker still running
    (``FleetApp._holding_the_quit``), so a read that began after its last look would be cut
    off by the quit. While one is pending (``app.hand_off``), a read (:func:`_waited_reads`)
    is made but not started: it is held, and the newest start of a node's read replaces one
    held before it, as a newer exclusive start cancels an older. A call-off starts each
    held read once (:meth:`release`), and the quit drops them (:meth:`drop_held`). Held
    here, a read is held whatever began it (a tick, a page's mount or show, a tab, a
    keystroke): each start site asked for itself until round 26, and rounds 19 to 25 each
    found one that did not. A writer, and any worker not filed as a read, starts as ever
    and is waited out, so nothing anyone asked to write is dropped.

    Textual's own thread workers are left out (:func:`_textuals_own`): the Onboard view's
    ``DirectoryTree`` lists each folder in one, ``_load_directory``, which writes nothing,
    and one listing a hung mount never ends (round 23).
    """

    def __init__(self, app: Any) -> None:
        super().__init__(app)
        self._lock = threading.Lock()
        self._threads: Counter[str] = Counter()
        self._waited: set[Worker[Any]] = set()
        self._held: dict[tuple[DOMNode, str], tuple[Worker[Any], bool]] = {}
        """The reads held for a pending hand-over, by node and name, each with whether it
        is exclusive (applied when it starts)."""

    def _new_worker(self, work: WorkType[Any], node: Any, *args: Any, **kwargs: Any) -> Worker[Any]:
        # Textual's private method, so what it is given is handed on as it came: a keyword
        # a later 8.x adds to `run_worker` and passes here must reach it, or every worker
        # start raises TypeError (round 25 of #257). Only those read here are named.
        waited = bool(kwargs.get("thread")) and not _textuals_own(work)
        if waited and (callable(work) or inspect.isawaitable(work)):
            # The name and description Textual would give it, read off the work before it
            # is wrapped.
            name = kwargs.get("name") or getattr(work, "__name__", "") or ""
            kwargs.update(name=name, description=kwargs.get("description") or repr(work))
            work = self._counted(_in_its_own_loop(work), name)
        held = (
            waited
            and kwargs.get("start", True)
            and getattr(self._app, "hand_off", None) is not None
            and kwargs.get("name") in _waited_reads()
        )
        if held:
            exclusive = bool(kwargs.pop("exclusive", False))
            worker = super()._new_worker(work, node, *args, **{**kwargs, "start": False})
            replaced = self._held.pop((node, worker.name), None)
            if replaced is not None:
                self._remove_worker(replaced[0])
            self._held[(node, worker.name)] = (worker, exclusive)
            return worker
        worker = super()._new_worker(work, node, *args, **kwargs)
        if waited:
            self._waited.add(worker)
        return worker

    def release(self) -> list[tuple[str, Exception]]:
        """Start each read held for a hand-over now called off, once, for a node still in
        the app and not cancelled since (a newer session's credits, a view removed).

        Each on its own: one that raises is answered, ``(name, error)``, and the rest
        still start. In the key's handler, the first to raise took asq down on the press
        that keeps it open, and the starts after it never ran (round 25 of #257).
        """
        held, self._held = self._held, {}
        failed: list[tuple[str, Exception]] = []
        for (node, name), (worker, exclusive) in held.items():
            if worker.is_cancelled or not node.is_attached:
                self._remove_worker(worker)
                continue
            try:
                if exclusive:
                    for other in list(self):
                        if (
                            other is not worker
                            and other.node is node
                            and other.group == worker.group
                        ):
                            other.cancel()
                self._waited.add(worker)
                worker._start(self._app, self._remove_worker)
            except Exception as exc:
                self._remove_worker(worker)
                failed.append((name, exc))
        return failed

    def drop_held(self) -> None:
        """Forget every held read: asq quits, and a read it never began loses nothing."""
        held, self._held = self._held, {}
        for worker, _exclusive in held.values():
            self._remove_worker(worker)

    def _remove_worker(self, worker: Worker[Any]) -> None:
        self._waited.discard(worker)
        super()._remove_worker(worker)

    def _counted(self, work: Callable[[], Any], name: str) -> Callable[[], Any]:
        """``work`` counted while its thread runs it (:meth:`still_running`), and its worker let
        go of by that thread once it ends.

        Textual runs a thread worker's callable in the loop's executor and sets its
        ``active_worker`` there first (``Worker._run_threaded``). ``run_in_executor`` copies no
        context, so the set lands in the pool thread's own and stays: an idle thread held the
        last worker it ran and, through its ``node``, the widget that started it. A removed
        agent view, and its pane, outlived the removal for as long as its thread idled (#43:
        windows-py3.12, CI 46092818407; 3 runs in 5 on Python 3.12). Cleared here, the last
        thing the thread does for it."""

        def counted() -> Any:
            with self._lock:
                self._threads[name] += 1
            try:
                return work()
            finally:
                with self._lock:
                    self._threads[name] -= 1
                active_worker.set(None)  # type: ignore[arg-type]  # Textual's var takes a Worker

        return counted

    def still_running(self) -> set[str]:
        """The names of the thread workers a quit would cut off: still to start, running, or
        cancelled with their callable still running."""
        with self._lock:
            names = set(+self._threads)
        return names | {worker.name for worker in self._waited if not worker.is_finished}


def _in_its_own_loop(work: WorkType[Any]) -> Callable[[], Any]:
    """``work`` as the plain callable its thread runs: an ``async def`` (or a ``partial`` of
    one) or an awaitable is run to its end in an event loop of its own, as Textual runs one
    in a thread (``Worker._run_threaded``); a plain callable is itself."""
    if inspect.iscoroutinefunction(work) or inspect.iscoroutinefunction(
        getattr(work, "func", None)
    ):
        return lambda: asyncio.run(_awaited(work()))  # type: ignore[operator]
    if inspect.isawaitable(work):
        return lambda: asyncio.run(_awaited(work))
    return work


async def _awaited(awaitable: Awaitable[Any]) -> Any:
    return await awaitable


def _textuals_own(work: object) -> bool:
    """Whether ``work`` is one of Textual's own methods; ``@work`` hands over a ``partial``."""
    return str(getattr(getattr(work, "func", work), "__module__", "")).startswith("textual.")


class FleetApp(SelectionHost, inherit_bindings=False):
    """One `asq` view over every project, agent and session.

    A :class:`~aisquare.cli.ui.terminal.SelectionHost`: the press, the release
    and the copy key of a pane selection are the base class's, shared with the
    pane tests' host so the two cannot drift (review of #120, round 9; review
    of #135, findings 7 and 10).
    """

    TITLE = PRODUCT_NAME
    """The window's title: the product's name (``core.version.PRODUCT_NAME``, #133). The
    sidebar's header read it too (#135) until the owner's logo took the top-left corner
    (``PRODUCT_LOGO``, R23): the title stays rlx."""
    COMMAND_PALETTE_BINDING = "f1"
    CSS = (
        """
    #main { height: 1fr; }
    #content { width: 1fr; height: 1fr; }
    /* The narrow footer (ShellFooter.NARROW_BELOW). Textual's compact footer draws a key
       group's label with no margin, so "move" touched the "⏎ open" after it, and gives the
       group a cell on its left, which doubled the gap after "? help" once help came first.
       The cell moves from the group's left to its label's right: the row keeps its 80. */
    ShellFooter.-compact FooterLabel { margin: 0 1 0 0; }
    ShellFooter.-compact KeyGroup.-compact { padding-left: 0; }
    """
        + RLX_CSS
    )
    BINDINGS: ClassVar = [
        # First, where a newcomer looks (Q9): ``ShellFooter`` keeps it first when a widget's
        # own keys come before the app's.
        Binding("question_mark", "help", "help", key_display="?"),
        Binding("q", "quit", "quit"),
        # Its own action: live wherever focus is, but an agent's pane (`check_action`), where
        # `q` and `w` stay the sidebar's (the validator's F15).
        Binding("ctrl+q", "quit_anywhere", "quit", show=False),
        # The ways out (QR1): quit, quit and stop agents, restart agents. `q` keeps its meaning.
        Binding("Q", "quit_menu", "quit…", key_display="Q"),
        Binding("w", "welcome", "welcome"),
        Binding("home", "home", "home", show=False),
        Binding("plus", "add_project", "add project", key_display="+"),
        Binding("t", "pick_theme", "theme"),
        # In the footer, where the owner looks for it (#33). The ? screen and the palette
        # list it too.
        Binding("R", "remote_panel", "remote"),
        Binding("r", "refresh_now", "refresh"),
        Binding("a", "toggle_captured", "captured", show=False),
    ]
    SIDEBAR_ACTIONS: ClassVar[frozenset[str]] = frozenset(
        {
            "quit",
            "quit_menu",
            "pick_theme",
            "remote_panel",
            "refresh_now",
            "command_palette",
            "change_theme",
            "toggle_captured",
            "add_project",
            "welcome",
            "home",
        }
    )
    """Actions that are live only while focus is in the sidebar (§4.3)."""

    def __init__(
        self,
        *,
        refresh_seconds: float = 2.0,
        doctor: DoctorRunner | None = diagnostics.doctor,
        escape_key: str | None = None,
        accounts: AccountsReader | None = accounts_service.overview,
        headroom: HeadroomReader | None = accounts_service.read_fleet_headroom,
        headroom_seconds: float = HEADROOM_SECONDS,
        remote: RemoteController | None = None,
        release_check: ReleaseCheck | None = None,
        restart_check: RestartCheck | None = None,
        service_start: ServiceStart | None = None,
        after_update: bool = False,
        scope: Collection[str] | None = None,
        sharing: usage_sharing.Sharing | None = None,
        star: bool = False,
        whats_new: bool = False,
        bring_back: Callable[..., object] | None = None,
        renew_the_watcher: Callable[[], str | None] | None = None,
    ) -> None:
        super().__init__()
        register_themes(self)  # rlx, offered and restored like every built-in theme
        self._sharing = sharing
        """How the sharing switch, its dialogs and the shipper reach ``services.usage_share``
        (``None``: the real service); a test hands in a fake."""
        self._sharing_asked = False
        """The consent question was put (or found already answered) in this run."""
        self._ship_at = time.monotonic() + SHIP_FIRST_SECONDS
        """When the housekeeping tick next lets the usage shipper try (``time.monotonic``)."""
        self.scope = None if scope is None else frozenset(scope)
        """The projects ``aisquare ui --project/--group`` listed; ``None`` lists every one."""
        self._workers = self._worker_threads = _WorkerThreads(self)
        """Textual's own manager, which ``self.workers`` reads, and the threads it ran."""
        self._home_watch = home_away.Watch()
        self._hand_off_since = 0.0
        """When the pending hand-over was asked for (``_hand_off_clock``)."""
        self._hand_off_overdue = False
        """The pending hand-over has waited ``_HAND_OFF_PATIENCE``: a second press calls it off."""
        self._hand_off_poll: Timer | None = None
        self.remote_on = remote is not None or experimental.remote_enabled()
        """Remote (#46), read at the start and set by Settings' *Remote* box: off, nothing of
        it is built, loaded, started or shown (:meth:`on_remote_switched`)."""
        self._remote: RemoteController | None = None
        """The Remote (``R``) model — one per app, so the tunnel outlives the dialog; ``None``
        while Remote is off (:attr:`remote`)."""
        self.remotes_stopping: list[RemoteController] = []
        """Remotes turned off while the TUI runs, still stopping on their own threads: run_ui
        waits for them as for :attr:`remote`, and their saves are the app's (Autosave)."""
        self._remote_savers: dict[str, Autosave] = {}
        """Remote's switches' saves, and its deadline's, as the theme's (``autosave.py``)."""
        self._remote_revive: Timer | None = None
        self.remote_guard = contextlib.ExitStack()
        """While a run_ui's Remote is up, a hangup or a SIGTERM ends its ngrok first
        (``remote_control.ngrok_ends_with``); run_ui closes it once Remote's waits are done."""
        self.ends_ngrok_on_signals = False
        """Set by run_ui: a Remote built here then guards its ngrok (:attr:`remote_guard`)."""
        self.service_client = ServiceClient(
            None,
            lambda said: self.notify(
                said, title=service_host.SERVICE, severity="warning", timeout=10
            ),
        )
        """The rlx service, if one runs: this TUI is then its client (#32)."""
        if self.remote_on:
            self._build_remote(remote)
        self.refresh_seconds = refresh_seconds
        self._doctor = doctor
        self._release_check = release_check
        self._restart_check = restart_check
        """Asked once, at the start: whether to say the agents need a restart after an update
        (:meth:`_say_restart_after_update`). ``None`` in an app a test builds without one."""
        self._star = StarAsk(self) if star else None
        """The star engine (ST1, ``cli.ui.star_ask``): the asq a person opens has it
        (``run_ui``); an app a test builds has none unless it asks, so no test asks ``gh``."""
        self._trust = TrustNotice(self) if star else None
        """Each yes to a project's own code, shown once (``cli.ui.trust_notice``), in the asq a
        person opens alone."""
        self._share = ShareAsk(self) if star else None
        """*Your week* pointed out (SHR1, ``cli.ui.share_ask``), in the asq a person opens alone, as
        the star's: never both in one run."""
        self._whats_new_wanted = whats_new
        self._whats_new: WhatsNew | None = None
        """*What's new* after an update (WN1, ``cli.ui.whats_new``), in the asq a person opens, as
        the star's; built at the start, and only in a release that has notes."""
        self._service_start = service_start
        """Asked once, at the start: start rlx's service when it is meant to run and none does
        (:meth:`_start_the_service`). ``None`` in an app a test builds without one."""
        self.release: updates_service.Offer | None = None
        """The newer release the ⬆ row offers; ``None`` while none is (``check_release``)."""
        self.after_update = after_update
        """Opened by ``upgrade --one-click``: reattach the agents the press recorded."""
        self._bring_back = bring_back
        """Asked once, at the start, off the UI thread: bring back the agents a *Quit rlx and
        stop agents* stopped (``quit_choices.bring_back_waiting``, QR1). ``None`` in an app
        a test builds without one."""
        self._renew_the_watcher = renew_the_watcher
        """Asked once, at the start: put a watcher of this release in the place of one that an
        older rlx left running (:meth:`_start_the_service`). ``None`` in an app a test builds."""
        self._release_asked_at = 0.0
        """When the release check was last asked (``time.monotonic``): the housekeeping tick
        asks again once ``updates.ASK_EVERY_SECONDS`` have passed (:meth:`_housekeeping`)."""
        self._usage_sweep_at = time.monotonic() + USAGE_SWEEP_FIRST_SECONDS
        """When the housekeeping tick next sweeps the agents' transcripts for the Usage & stats
        page (``time.monotonic``): soon after start, then every ``SWEEP_EVERY``."""
        self._release_off = release_check is not None and not updates_service.check_enabled()
        """``[updates] check`` as App settings last read it, off: the row is taken away at once
        (:meth:`on_ui_settings_changed`); a check asked after reads the setting itself. Seeded
        from the config asq starts with: seeded on, an asq started with the check off and then
        switched on asked nothing until the hourly tick (review of #401, m1)."""
        self._release_stale = False
        """A check was running as ``[updates] check`` was switched: its answer is dropped, and
        asked again if the check is on (:meth:`on_ui_settings_changed`)."""
        self._planned_runnable: tuple[str, bool] | None = None
        """The release the update dialog's last plan was read for, and whether it could run the
        update here: the row says what it said for that release, whatever the route alone says
        at the next check (:meth:`_release_checked`). Another release is the route's again: a
        passing reason (uv off PATH, a lock) stuck for every later one (review of #401, n2)."""
        self._refreshed: tuple[str | None] | None = None
        """PyPI's answer to the update dialog's own ask (``updates.refresh_latest``), once it
        has landed: ``(None,)`` when the lookup found none. ``None`` while it is out."""
        self._refresh_worker: Worker[str | None] | None = None
        """That ask, while its answer still counts: only its answer reaches the dialog and the
        row. Let go when the dialog closes and at the deadline, so a late answer, or one for a
        dialog closed since, changes nothing (review of #301, m4, m5)."""
        self._refresh_deadline: asyncio.TimerHandle | None = None
        """The ask's deadline (``REFRESH_DEADLINE_SECONDS``), cancelled once it is let go."""
        self._press_worker: Worker[updates_service.Press] | None = None
        """*Restart & update*'s read and record of the agents alive at the press: only its
        answer hands over (:meth:`_update_pressed`)."""
        self._update_screen: UpdateScreen | None = None
        """The ⬆ dialog last opened, read as it closes."""
        self._resuming_only = False
        """Whether the last ⬆ press was *Restart & resume*: what a move of the home left paused,
        alone (0.10.2.1). It installs nothing, so no other rlx window refuses its hand-over."""
        self._accounts = accounts
        self.accounts_overview: AccountsOverview | None = None
        """The last Accounts frame that was read; ``None`` before the first or when disabled."""
        self._accounts_worker: Worker[AccountsOverview] | None = None
        """The accounts read in flight, or the last one; only one runs at a time."""
        self._accounts_owed = False
        """A frame was asked for while a read was in flight: read once more after it."""
        self._accounts_began = 0
        """How many fleet calls (:attr:`_fleet_calls`) had been made when the newest accounts
        read was started: a fleet frame asks for none when one began after the calls it
        answers (:meth:`_paint_fleet`)."""
        self._headroom = headroom
        self.headroom_seconds = headroom_seconds
        self._headroom_worker: Worker[list[_AgentHeadroomRead]] | None = None
        self._power_saver_worker: Worker[object] | None = None
        self._net_worker: Worker[object] | None = None
        self._net: net_back.NetRecord | None = None
        """The newest outage's record (NR1), as the last frame read it."""
        self._net_said: set[tuple[str, str]] = set()
        """Each outage's states (episode, state) this asq has toasted: once each."""
        self._revive_worker: Worker[object] | None = None
        self._revive_said: set[str] = set()
        """The batches of killed agents this asq has said, each as what became of it
        (``revive.Notice.said_as``, ``FleetApp._say_revived``)."""
        self._opened_at = datetime.now(UTC)
        """When this asq started: a batch from before it is not news to say."""
        """The headroom read in flight, or the last one; only one runs at a time."""
        self._headroom_owed = False
        """A headroom read was asked for while one ran: read once more after it."""
        self._headroom_due = True
        """Read the headroom once the next accounts frame lands: the first frame at start,
        and the one after the Accounts page changed something (``AccountsChanged``)."""
        self.session_usage: dict[accounts_service.AccountKey, float] = {}
        """Agent and number → its window that limits, percent USED, from the last headroom read
        (``claude_accounts.limit_by_account``): what the agent rows and info lines show. It
        is the slow read's, handed on when it lands — the two-second tick reads no usage."""
        self.agents_named = False
        """Whether the agent info lines name each agent (``views.agent.info_line``'s ``named``):
        exactly when the Accounts page marks its rows with their agent, accounts of more
        than one agent listed (``views.accounts.marks_shown`` over the same frame). A
        Claude-only machine never names one, as 0.9.2 did not (C1 of #120). From the
        accounts read, handed on when it lands; a read that failed leaves it as it was."""
        self.escape_key = escape_key or fleet_service.settings().escape_key
        # Below Panes.ONE_PANE_BELOW columns it switches sides from anywhere an agent's pane
        # does not hold it (the pane hands it back to the sidebar itself); wide, it is live in
        # the view of one of several managers alone.
        self.bind(self.escape_key, "switch_pane", description="switch side", show=False)
        ui = settings_service.ui_settings()
        icons.draw_style(ui.icons)  # the person's set of marks (IC1), before anything is drawn
        names.draw(settings_service.called_now())  # and what they call each role (NT1)
        self._power_saver_saves = 0
        """How many times this asq has saved power saver's switch (QT1: the bottom bar's toggle,
        App settings' switch): a fleet read begun before is older than the save
        (:attr:`_FleetRead.power_saver_saves`), and its frame shows nothing of power saver."""
        self._ui_saves = 0
        """How many times this asq has applied ``[ui]`` of its own (``UiSettingsChanged``: the
        silence toggle, App settings' saves, reloads and resets). A fleet read notes it as it
        begins (:attr:`_FleetRead.ui_saves`), so its frame never undoes a save it began before
        (:meth:`_follow_bell`)."""
        self.ui_shown: UiSettings = ui
        """``[ui]`` as the shell last applied it: Display's switches (R17) are applied again only
        where a re-read changed them, so a board's ``a`` held is not undone by an unrelated
        save."""
        self._ringing_for_a_need = False
        """Set while :meth:`need_bell` rings, so :meth:`bell` lets it through silence's
        critical-only choice (SM1)."""
        self.always_show_project_path = ui.always_show_project_path
        """``[ui] always_show_project_path``, read once at the start and again when App
        settings saves, reloads or resets (``UiSettingsChanged``) — never on the refresh tick,
        which would read ``config.toml`` every two seconds for a value only that page sets."""
        self.confirm_stop = ui.confirm_stop
        """``[ui] confirm_stop``: whether Stop and ``x`` ask first. Read as
        :attr:`always_show_project_path` is, and again when the Stop dialog saves *Don't ask
        again*, which posts the same ``UiSettingsChanged``."""
        self._quick_stops: dict[Worker[Any], tuple[FleetAgent, Notification]] = {}
        self._manager_asks: dict[Worker[Any], _ManagerAsk] = {}
        """What :meth:`_of_a_manager` started and waits for."""
        self._menu_actions: dict[Worker[Any], FleetAgent] = {}
        """Each pause or restart an agent's menu started here, with no view of it open, and
        the row it acts on (:meth:`_menu_start`)."""
        """Each stop :meth:`on_stop_agent` started with no dialog, with the row it stops and
        its ``stopping …`` toast: a second press for that row while it runs does nothing
        (:meth:`_stop_at_once`), and the toast goes when the stop answers."""
        self.snapshot: FleetSnapshot | None = None
        self._rows_kept: dict[str, list[FleetAgentStatus]] = {}
        """The rows last read of each project whose agents this frame could not read
        (:meth:`_rows_known`)."""
        """The last frame that was read successfully; ``None`` before the first."""
        self.after_sign_in: ReturnTo | None = None
        """Where a sign-in started from Welcome, the picker or the Spawn dialog goes back to
        once it lands (#286, #215): at most one, used once, and dropped when the sign-in
        does not land or the Accounts page is left first (:meth:`_content_switched`)."""
        self.store_error: str | None = None
        """Why the newest refresh kept the previous frame, or ``None`` when it did not."""
        self._fleet_worker: Worker[_FleetRead] | None = None
        """The fleet read in flight, or the last one; only one runs at a time."""
        self._fleet_owed = False
        """A frame was asked for while a read was in flight: read once more after it."""
        self._fleet_viewed: frozenset[str] = frozenset()
        """The project the next fleet read reads though folded (:meth:`_viewed_projects`)."""
        self._folded_swept_at = time.monotonic()
        """When the last fleet read that listed the folded projects too and painted its frame
        began (:data:`FOLDED_SWEEP_SECONDS`); the first frame folds nothing."""
        self._fleet_sweeps: dict[Worker[_FleetRead], float] = {}
        """When each read that lists the folded projects too began, by read, until it ends."""
        self._fleet_calls = 0
        """How many calls have asked for a fleet frame (:meth:`refresh_data`): the newest
        one's number. It orders a call against an accounts read where a clock cannot:
        ``time.monotonic`` moves in 15.6 ms steps on Windows before Python 3.13."""
        self._fleet_owed_at = 0
        """The newest call that owes a read, by its number (:attr:`_fleet_calls`)."""
        self._fleet_asked: dict[Worker[_FleetRead], int] = {}
        """The newest call each read answers, by its number, by read: its accounts' cue."""
        self._fleet_since = 0.0
        """When the fleet read in flight began running (``time.monotonic``)."""
        self._fleet_after: dict[Worker[_FleetRead], list[Callable[[], object]]] = {}
        """What waits for a read's frame (``refresh_data(then=…)``), by the read it waits for."""
        self._fleet_owed_after: list[Callable[[], object]] = []
        """What waits for the owed read's frame: the read in flight may predate its change."""
        self.doctor_checks: list[DoctorCheck] = []
        """The newest report on the Doctor page; its ✗/⚠ counts are beside *⚙ Settings*."""
        self.doctor_scope: str | None = None
        """The project the doctor answers for when it NEXT runs — the one most recently
        selected; ``None`` = global checks. Selecting changes it and runs nothing: the
        report on screen keeps the root it ran in (:attr:`_doctor_root`), so its fixes
        never run in the project just selected."""
        self._doctor_root: Path | None = None
        """The root the report on screen — or the run under way — is about: the cwd its
        project fixes run in. Set only when a run starts, never by a selection."""
        self._doctor_worker: Worker[Any] | None = None
        """The newest doctor run; an older one's result is not ours to paint."""
        self._theme_restored = False
        self._theme_autosave = theme_autosave(self)
        self.unsaved: list[str] = []
        """What the quit-time flush could not land (a preference each), for ``run_ui`` to say
        once the screen is gone."""
        self.show_captured = False
        """Whether the sidebar also lists the directories sessions merely ran in (#139)."""
        self.capturing = False
        """``[projects] capture``, read at each refresh. Off, the default, the captured rows
        are never listed, whatever ``show_captured`` says, and ``a`` is no key."""
        self._undo: list[project_groups.UndoEntry] = []
        """The layout gestures of this session, newest last; ``u`` reverts the last (#140)."""
        self._relabels: dict[Worker[Any], RenameAgent] = {}
        """Each agent rename on its way (:data:`AGENT_RENAME_WORKER`), with what asked for it:
        a refusal reopens that row's field with what was typed."""
        self._fresh_choices: dict[str, FreshChoice] = {}
        """Each project's last confirmed Start fresh, by id: what a reopened dialog ticks."""
        self._fresh_asked: dict[str, FreshChoice] = {}
        """The Start fresh dialogs to open with a run's extras ticked, by project id, once."""
        self._bulk_action: fleet_service.BulkAction = "pause"
        """What the shell's own :data:`BULK_WORKER` does (a card's pause or resume): the verb
        of its error toast."""
        self._bulk_of: tuple[ProjectInfo, fleet_service.BulkPlan] | None = None
        """Whose agents it paused or resumed last, and the plan its dialog showed."""
        self.captain_on = experimental.captain_enabled()
        """The experimental captain, read at the start: off, there is no Start captain, captain
        row or captain view, and no ui receiver is started (:meth:`on_mount`). Settings'
        *Captain* box switches it while asq runs (:meth:`on_captain_switched`)."""

    # --- layout -------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield PaneSwitch(self.escape_key, id="pane-switch")
        with Panes(id="main"):
            yield Sidebar(id="sidebar", captain=self.captain_on)
            # The partition is a widget, not a border: drag it, or step it with
            # < > = from the sidebar; the width is remembered (#137).
            yield Divider(
                "#sidebar", state_key=SIDEBAR_WIDTH_KEY, what="the navigator's width", id="divider"
            )
            # Welcome is built when first shown (#45, :meth:`_new_welcome`): on a home with a
            # project, start opens that project, and Welcome only when asked for.
            with ContentSwitcher(id="content"):
                # The Onboard view is built on the first `+` (on_add_project): its
                # DirectoryTree scans the home directory and keeps a loader worker
                # alive for its whole life — not a cost to pay at every start-up.
                yield DoctorView(id="doctor", machine=True, manager=self._doctor_manager_name)
        yield ShellFooter()

    def on_mount(self) -> None:
        feature_use.record("tui.launch")
        restore_theme(self)
        self._theme_restored = True
        self.watch(self.content, "current", self._content_switched, init=False)
        self.show_captured = _ui_state(SHOW_CAPTURED_KEY) == "1"
        self.sidebar.set_active_only(_ui_state(ACTIVE_ONLY_KEY) == "1")
        self._show_display_on_sidebar(self.ui_shown)
        # The first frame is read here, on the UI thread, before anything is drawn: there
        # is nothing on screen yet for the read to hold up, and what was open last time is
        # reopened from it below. Every frame after it is read in a thread (`refresh_data`).
        # Power saver's tick is never picked here (``first``), let alone run: a frame read in
        # a thread picks it, and a worker of its own runs it.
        self._paint_fleet(
            _read_frame(self.show_captured, self.captain_on, scope=self.scope, first=True)
        )
        self.set_interval(self.refresh_seconds, self.refresh_data)
        # The status line's headroom is the usage cache's, on its own slow clock: never
        # on the two-second tick, which would ask the network as often as it went stale.
        # Its first read waits for the first accounts frame, whose signed-out slots it
        # counts (`_accounts_read`); with no accounts reader there is no frame to wait for.
        if self._accounts is None:
            self.refresh_headroom()
        self.set_interval(self.headroom_seconds, self.refresh_headroom)
        # Home at start (L1 of the UX audit): the last-used project's Manager tab, or Welcome
        # while no project is listed. The doctor runs ONCE at start, about that project.
        # A home's first run (ON1) opens on Welcome's repo pick even with the installer's
        # repo listed: the first screen asks for the first repo to work on.
        home = None if _opens_on_the_pick() else self.home_project()
        if home is not None:
            self.doctor_scope = home
            self.call_later(self.go_home)
        else:
            self.content.add_content(self._new_welcome(), set_current=True)
            # Start lands on Welcome, no project listed. While one side shows at a time (L2,
            # under ONE_PANE_BELOW) it is the side shown, as any view a person asks for is: the
            # focus sat in the sidebar, so the narrow layout showed that, with Welcome hidden
            # (review of #585, #1247).
            self.call_after_refresh(self.query_one(Panes).show_content)
        self._start_the_service()
        self.run_doctor()
        # After the first frame, off the UI thread: the reopen's look at the agents the press
        # recorded, and the release check, which asks PyPI at most once a day whatever the
        # hourly ask (`services.updates`).
        if self.after_update:
            self._reattach()
        if self._bring_back is not None:
            from aisquare.cli.ui import quit_menu

            quit_menu.start_bring_back(self, self._bring_back)
        self._say_restart_after_update()
        if self._star is not None:
            self._star.star_opened()  # its good moments, from here on (ST1)
        if self._share is not None:
            self._share.share_opened()
        if self._trust is not None:
            self._trust.trust_opened()
        if self._whats_new_wanted and whats_new_service.releases_with_notes():
            from aisquare.cli.ui.whats_new import WhatsNew

            self._whats_new = WhatsNew(self)
            self._whats_new.app_opened()
        if self._release_check is not None:
            self.check_release()
        if self._remote is not None:
            self._start_remote()
        self.set_interval(HOUSEKEEPING_SECONDS, self._housekeeping)
        # The captain's ui actions (T4): after the first frame, which they resolve against.
        # Only with the captain on, read once at start as the rest of the shell reads it: off,
        # asq bound a socket, made its folder and ran a thread that main 0.8.2 has none of,
        # for actions the receiver then refused one by one (review of #240, F6).
        if self.captain_on:
            listen_for_ui(self)
        # Another asq's request to quit (#17) reaches the app from here on: before, there is
        # no loop to post to, and the request waits in its file.
        registration = instances.this_registration()
        if registration is not None:
            registration.deliver_quits_to(lambda request: self.post_message(QuitAsked(request)))

    async def on_captain_switched(self, event: CaptainSwitched) -> None:
        """Settings' *Captain* box (#33): all that :attr:`captain_on` gates, at once, with no
        restart: Start captain and the captain's row, the captain's part of the fleet read
        (read as each read runs) and the ui receiver."""
        if event.on == self.captain_on:
            return
        self.captain_on = event.on
        await self.sidebar.set_captain(event.on)
        if event.on:
            listen_for_ui(self)
        else:
            stop_listening_for_ui(self)
        self.refresh_data()

    @property
    def remote(self) -> RemoteController:
        """The Remote (``R``) model while Remote is on. Off (#46) there is none, and this raises
        ``AttributeError``, so ``getattr(app, "remote", None)`` reads ``None``
        (``_run_registered``); the app itself reads :attr:`_remote`."""
        if self._remote is None:
            raise AttributeError("remote: Remote is off")
        return self._remote

    def on_power_saver_shown(self, event: PowerSaverShown) -> None:
        """App settings' power saver switch (PS1): the sidebar's mark and the bottom bar's
        toggle (QT1) follow it at once. Counted (:attr:`_power_saver_saves`): a fleet read begun
        before it is older than it."""
        self._power_saver_saves += 1
        self.sidebar.show_power_saver(event.settings)

    def on_power_saver_toggled(self, event: PowerSaverToggled) -> None:
        """The bottom bar's power saver toggle (QT1): power saver turned the way the click asks,
        through the switch App settings' and the tray's turn (``settings.set_power_saver``), with
        the limits App settings holds, and said for a moment. Whichever rlx holds power saver's
        tick (this asq, another, the rlx service) acts on it at its next one. Refused, from a
        fleet agent's environment (the switch is the owner's) or by a config that will not read
        or be written, nothing changes, a toast says why, and the toggle shows the file again."""
        event.stop()
        try:
            settings = settings_service.set_power_saver(event.on)
        except settings_service.NotTheOwners as exc:  # an asq in an agent's shell (PS1)
            self._power_saver_refused(str(exc))
        except OSError as exc:  # the person's filesystem saying no
            self._power_saver_refused(
                f"could not write the config — power saver is left as it was: {exc}"
            )
        except Exception as exc:  # a config.toml that will not read: nothing written
            self._power_saver_refused(f"config unreadable — power saver is left as it was: {exc}")
        else:
            self._power_saver_saves += 1
            self.sidebar.show_power_saver(settings)
            for view in self.query(AppSettingsView):  # its switch now, not at its file read
                view.follow_power_saver(settings)
            self.notify(power_saver_said(settings), timeout=4, markup=False)

    def _power_saver_refused(self, why: str) -> None:
        """The toggle's click changed nothing: said, and the toggle shows the file again."""
        self.notify(why, severity="warning", timeout=8, markup=False)
        shown = settings_service.power_saver_setting()
        if shown is not None:
            self.sidebar.show_power_saver(shown)

    def _tick_power_saver(self, settings: PowerSaverSettings) -> None:
        """Power saver's tick, where no rlx service hosts it (PS1), in a thread worker of its
        own (:data:`POWER_SAVER_WORKER`): a pause waits out its grace and a turn-off resumes
        agents, which never hold up the sidebar's read. None while one still runs; a tick
        that fails is the next one's to try."""
        running = self._power_saver_worker
        if running is not None and not running.is_finished:
            return
        from aisquare.services import power_saver  # lazy: only an asq with no service ticks

        self._power_saver_worker = self.run_worker(
            functools.partial(power_saver.tick_power_saver, settings=settings, by="asq"),
            name=POWER_SAVER_WORKER,
            group=POWER_SAVER_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _tick_net(self) -> None:
        """The network tick (NR1, ``net_back.tick_net_back``), where no rlx service hosts it, in a
        thread worker of its own (:data:`NET_WORKER`): typing a waiting agent's continue takes
        seconds. None while one still runs."""
        running = self._net_worker
        if running is not None and not running.is_finished:
            return
        self._net_worker = self.run_worker(
            net_back.tick_net_back,
            name=NET_WORKER,
            group=NET_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _look_for_killed(self) -> None:
        """The look for agents a signal rlx did not send ended (PK1,
        ``revive.look_for_killed``), where no rlx service hosts it, in a thread worker of its
        own (:data:`REVIVE_WORKER`): a restart takes seconds, which never hold up the sidebar's
        read. None while one still runs; a look that fails is the next one's to try."""
        running = self._revive_worker
        if running is not None and not running.is_finished:
            return
        self._revive_worker = self.run_worker(
            revive.look_for_killed,
            name=REVIVE_WORKER,
            group=REVIVE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _follow_net(self, record: net_back.NetRecord | None) -> None:
        """An outage as the frame read it (NR1): each state toasted once an outage (offline, then
        stale), and "back" only after one of them was; *Flush DNS* in the palette while stale."""
        self._net = record
        if record is None or record.state is None:
            return
        key = (record.episode, record.state)
        if key in self._net_said:
            return
        if record.state == netcheck.OK:
            if not any(episode == record.episode for episode, _ in self._net_said):
                return  # never said it was down: nothing to say it is back
        elif not record.open:
            return
        said = net_toast(record.state, host=record.stale_host)
        if said is None:
            return
        self._net_said.add(key)
        back = record.state == netcheck.OK
        self.notify(said, severity="information" if back else "warning", timeout=8 if back else 20)

    def action_flush_dns(self) -> None:
        """*Flush DNS* (NR1), from the command palette while the Mac still remembers the API as
        not found: the system's password prompt, then the check again, said in a toast."""
        self.run_worker(
            self._flush_dns,
            name=FLUSH_WORKER,
            group=FLUSH_WORKER,
            thread=True,
            exclusive=True,
            exit_on_error=False,
        )

    def _flush_dns(self) -> None:
        flushed = netcheck.flush_dns()
        if not flushed.ok:
            self.call_from_thread(self.notify, flushed.said, severity="warning", timeout=10)
            return
        found = net_back.check_after_flush()
        self.call_from_thread(self._flushed, found)

    def _flushed(self, found: net_back.FlushCheck) -> None:
        back = found.state in netcheck.SETTLED
        if self._net is not None and back:
            self._net_said.add((self._net.episode, netcheck.OK))  # said here: no second "back"
        self.notify(
            netcheck.after_flush_said(found.state, host=found.host),
            severity="information" if back else "warning",
            timeout=10,
        )

    def _say_revived(self, notice: revive.Notice) -> None:
        """A batch of killed agents rlx brought back, said once (PK1): ``9 agents were killed at
        11:01; rlx brought them back.`` Not one from before this asq started, which the person
        could not have missed here; one that leaves an agent for the person as a warning."""
        if notice.said_as in self._revive_said or notice.at < self._opened_at:
            return
        self._revive_said.add(notice.said_as)
        whole = not notice.left and notice.back >= notice.killed
        severity: SeverityLevel = "information" if whole else "warning"
        self.notify(notice.in_words(), severity=severity, timeout=10, markup=False)

    async def on_remote_switched(self, event: RemoteSwitched) -> None:
        """Settings' *Remote* box (#46): all that :attr:`remote_on` gates, at once, with no
        restart. On: Remote loaded and built, as its own switch left it (serving again if that
        was on), its chip and tunnel check, R, the palette's entry, App settings' *Remote* tab
        and the hub's link. Off: those gone at once, and Remote stopped on a thread of its own
        (its saved switches kept, its writes and saves landing as at a quit: run_ui waits for
        them). The modules it loaded stay until rlx's next start, as the box says."""
        if event.on == self.remote_on:
            return
        self.remote_on = event.on
        if event.on:
            self._build_remote()
            if self.ends_ngrok_on_signals:  # run_ui's: its ngrok ends with the process
                from aisquare.cli.ui.remote_control import ngrok_ends_with

                self.remote_guard.enter_context(ngrok_ends_with())
            self._start_remote()
        else:
            await self._bring_remote_down()
        self.refresh_bindings()
        from aisquare.cli.ui.views.app_settings import AppSettingsView

        for view in self.query(AppSettingsView):
            await view.show_remote(event.on)
        if _opened(SETTINGS_HUB_MODULE):
            from aisquare.cli.ui.views.settings_hub import SettingsHubView

            for hub in self.query(SettingsHubView):
                hub.show_remote(event.on)

    def _build_remote(self, remote: RemoteController | None = None) -> None:
        """Remote's controller, wired to this app: only once Remote is on (#46). A run_ui
        guards its ngrok against a hangup (:attr:`remote_guard`), for this one built at the
        start, and :meth:`on_remote_switched` for one turned on later."""
        from aisquare.cli.ui.remote_control import SWITCHES, RemoteController

        controller = remote if remote is not None else RemoteController()
        if not self._remote_savers:  # one per switch for the app's life, as the theme's
            self._remote_savers = {
                key: Autosave(self, key, what=what) for key, what in SWITCHES.items()
            }
        controller.save_switch = self._save_remote_switch
        controller.on_news = self._post_remote_news
        controller.on_done = self._post_remote_done
        # A start saves its switch here once its deadline is written on the controller's
        # writer thread, in order with a turn-off's own save (post_message is thread-safe).
        controller.call_back = self.call_later
        # The R panel's switch waits for those still turning off too (review of #45, #3931).
        controller.others_stopping = lambda: [
            old for old in self.remotes_stopping if old is not controller
        ]
        self._remote = controller
        self.service_client.use_remote(controller)

    def _start_remote(self) -> None:
        """Remote, built, brought up as its saved switch says, with its chip and tunnel check.

        One turned off a moment ago may still be stopping, a write of it still in flight
        (Remote off and on again at once). The two share ``remote.json`` and the server's
        runtime, and their locks are each their own, so this one comes up only once that one
        is off and its writes have landed: waited for off the UI thread
        (:meth:`_restore_after`), as stopping takes seconds (review of #46, #3780)."""
        from aisquare.cli.ui.views.settings_remote import RemoteChip

        remote = self._remote
        assert remote is not None
        stopping = [
            old
            for old in self.remotes_stopping
            if not (old.wait_until_off(0) and old.writes_done(0))
        ]
        if stopping:
            self.run_worker(
                lambda: self._restore_after(remote, stopping),
                name=remote_workers.RESTORE_WORKER,
                thread=True,
                exit_on_error=False,
            )
        else:
            # wait=False here and below: a Remote that stops runs down on a thread of its own,
            # since stopping uvicorn and ngrok froze the fleet UI for seconds (r3 review of #243).
            remote.restore(wait=False)
        # "⊙ remote · N devices" under the status line while Remote is on (#33).
        self.query_one("#others").mount(RemoteChip(remote, id="remote-chip"))
        self._remote_revive = self.set_interval(30.0, remote.revive_tunnel_if_dead)

    def _restore_after(self, remote: RemoteController, stopping: list[RemoteController]) -> None:
        """On a worker's thread: wait for ``stopping`` to be off, their writes landed, then
        bring ``remote`` up on the UI thread, unless it was turned off again meanwhile.

        The wait is bounded (review of #46, #3839). Every :data:`_RESTORE_SLICE` it looks
        whether rlx is quitting (Textual cancels every worker as it exits) or ``remote`` was
        turned off again, and ends at once if so: there is nothing to bring up, and a worker
        left waiting held the process's end, whose executor joins its thread. Past
        :data:`_RESTORE_PATIENCE` it gives up and says so (:meth:`_restore_overdue`)."""
        worker = get_current_worker()
        deadline = time.monotonic() + _RESTORE_PATIENCE
        for old in stopping:
            while not (old.wait_until_off(_RESTORE_SLICE) and old.writes_done(_RESTORE_SLICE)):
                if worker.is_cancelled or self._remote is not remote:
                    return
                if time.monotonic() >= deadline:
                    self._from_its_thread(self._restore_overdue, remote)
                    return
        self._from_its_thread(self._restore_if_current, remote)

    def _from_its_thread(
        self, then: Callable[[RemoteController], None], remote: RemoteController
    ) -> None:
        with contextlib.suppress(RuntimeError):  # rlx quit meanwhile: nothing to bring up
            self.call_from_thread(then, remote)

    def _restore_if_current(self, remote: RemoteController) -> None:
        """Bring ``remote`` up: still the app's, and rlx still running. A look that passed
        just before Textual's cancel at the quit hops here as rlx goes (``is_running`` is
        false by then, before the app's unmount on both of its exit paths), and a Remote
        started then came up after its own ``shutdown_for_exit``, run_ui's wait passing
        over it: it served on after rlx quit (review of #45, #3931)."""
        if self._remote is remote and self.is_running:
            remote.restore(wait=False)

    def _restore_overdue(self, remote: RemoteController) -> None:
        """The one turning off still is after :data:`_RESTORE_PATIENCE`: ``remote`` stays
        down, and the toast says what Remote's own switch says to a start it refuses."""
        if self._remote is remote:
            from aisquare.cli.ui.remote_control import STILL_TURNING_OFF

            self.notify(STILL_TURNING_OFF, severity="warning", timeout=10)

    async def _bring_remote_down(self) -> None:
        """Remote turned off from Settings: what shows of it gone, and it stopped on its own
        thread, its saved switches kept (``shutdown_for_exit``, as at a quit)."""
        remote = self._remote
        if remote is None:
            return
        if self._remote_revive is not None:
            self._remote_revive.stop()
            self._remote_revive = None
        await self.query("#remote-chip").remove()
        remote_page = sys.modules.get("aisquare.cli.ui.views.remote")
        if remote_page is not None and isinstance(self.screen, remote_page.RemotePanel):
            self.pop_screen()
        remote.shutdown_for_exit(wait=False)
        self.remotes_stopping.append(remote)
        self._remote = None
        self.service_client.use_remote(None)

    # --- what was open (#144), and home (L1) ------------------------------------------

    def _remember_selection(self, value: str | None) -> None:
        _remember_ui_state(SELECTED_KEY, value)
        project = selected_project(value)
        # Only a project the frame lists: the captain's row is ``agent:<home>/<id>``, and its
        # board is no project, so it erased the last-used one and home fell back to the first
        # card (the tester of #580, #828).
        if project is not None and self.snapshot is not None and self.snapshot.project(project):
            _remember_ui_state(LAST_PROJECT_KEY, project)

    def home_project(self) -> str | None:
        """The project home opens (L1): the last one used while it is still listed (its own
        memory, else the project of the view last open), else the first the sidebar lists;
        ``None`` with no project listed, when home is Welcome."""
        snapshot = self.snapshot
        if snapshot is None or not snapshot.projects:
            return None
        for remembered in (_ui_state(LAST_PROJECT_KEY), selected_project(_ui_state(SELECTED_KEY))):
            if remembered and snapshot.project(remembered) is not None:
                return remembered
        # The first card as the sidebar lists it (its groups, pins and order), not the store's.
        for card in self.sidebar.query(ProjectCard):
            if snapshot.project(card.project.id) is not None:
                return card.project.id
        return snapshot.projects[0].id

    async def go_home(self) -> None:
        """Home (L1 of the UX audit): the last-used project's Manager tab, its manager's view (the
        Project board, where it has several), at start, on the logo and on the ``home`` key;
        Welcome while no project is listed, as ``w`` opens it whenever asked."""
        project_id = self.home_project()
        if project_id is None:
            await self.action_welcome()
            return
        await self.on_project_selected(ProjectSelected(project_id))
        view = next(
            (view for view in self.content.query(ProjectView) if view.project.id == project_id),
            None,
        )
        if view is not None:
            view.active = view.home_tab

    async def action_home(self) -> None:
        await self.go_home()

    async def on_home_requested(self, event: HomeRequested) -> None:
        """Esc in the sidebar with no marks to clear (L1, seq 441's decision (2))."""
        event.stop()
        await self.go_home()

    @on(events.Click, "Sidebar #fleet-title")
    async def _logo_clicked(self, event: events.Click) -> None:
        """The logo, ``r\\x``, at the sidebar's top: home, as a site's logo goes (L1). The
        sidebar's alone: Welcome's step-3 card has a ``#fleet-title`` of its own, and a click on
        it went home (the tester of #580, #828)."""
        event.stop()
        await self.go_home()

    @property
    def sidebar(self) -> Sidebar:
        return self.query_one(Sidebar)

    @property
    def content(self) -> ContentSwitcher:
        return self.query_one("#content", ContentSwitcher)

    # --- focus model (§4.3) ---------------------------------------------------------

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """App keys are live only while focus is in the sidebar (or nowhere yet).

        Gated on the sidebar rather than on ``isinstance(focused, TerminalPane)``:
        of everything the views mount only ``Input`` implements
        ``check_consume_key``, so with a ``Button``, ``Select``, ``Switch``,
        ``DataTable`` or ``DirectoryTree`` focused these letters stayed live —
        measured against the running app, ``q`` with the Settings tab's
        permission-mode ``Select`` focused exited the UI and took the unsaved
        form with it. Focus nowhere keeps them live, or the shell would open
        unquittable (at mount the sidebar has focus, so this is only the
        fallback).
        """
        if action in ("help", "quit_anywhere"):
            # `?` from anywhere it is not typing: the board, a form's button, a list —
            # never an agent's pane, where every key is the agent's. An Input keeps it
            # itself (``check_consume_key``). ctrl+q likewise: a Settings page's form held
            # it too, with q and w, and nothing quit (the validator's F15); an Input has no
            # use for it.
            focused = self.focused
            return focused is None or not any(
                isinstance(node, TerminalPane) for node in (focused, *focused.ancestors)
            )
        if action == "toggle_captured" and not self.capturing:
            return False  # nothing is captured, so there is nothing to show (#139)
        if action == "remote_panel" and not self.remote_on:
            return False  # Remote is off (#46): no R, in the footer either
        if action == "switch_pane":
            panes = next(iter(self.query(Panes)), None)
            return panes is not None and (panes.one_pane or self._beside_a_managers_session())
        if action not in self.SIDEBAR_ACTIONS:
            return True
        focused = self.focused
        # query, not self.sidebar: bindings are inspected while the screen is
        # still composing, and a missing sidebar must not raise from a key press.
        sidebar = next(iter(self.query(Sidebar)), None)
        if focused is None or sidebar is None:
            return True
        return focused is sidebar or sidebar in focused.ancestors

    def on_enter(self, event: events.Enter) -> None:
        self._mouse_moved(event.node)

    def on_leave(self, event: events.Leave) -> None:
        self._mouse_moved(event.node)

    def _mouse_moved(self, node: DOMNode) -> None:
        """Each crossing of the mouse, anywhere (``Enter`` and ``Leave`` bubble here), passed on
        to the settings pages shown (``settings_kit.mouse_moved``, SU2): Textual sends a greyed
        control neither, so a page hears the mouse reach one from outside it only this way.
        Until a settings page opens, its kit is not loaded, and there is no page to tell."""
        kit = sys.modules.get("aisquare.cli.ui.settings_kit")
        if kit is not None:
            kit.mouse_moved(self, node)

    def on_escape_to_sidebar(self, event: EscapeToSidebar) -> None:
        self.sidebar.focus()

    def action_switch_pane(self) -> None:
        """The escape key while one side shows at a time (L2): the other side. With both, from a
        manager's board, its tabs or its buttons: the sidebar, as from its session."""
        panes = self.query_one(Panes)
        if panes.one_pane:
            panes.switch_side()
        else:
            self.sidebar.focus()

    def _beside_a_managers_session(self) -> bool:
        """Whether the keyboard is in the view of one of several managers, and not in its
        session, whose own way out the escape key is."""
        for node in self.focused.ancestors_with_self if self.focused is not None else ():
            if isinstance(node, TerminalPane):
                return False
            if isinstance(node, AgentView):
                return bool(getattr(node, "several", False))
        return False

    def on_panes_side_shown(self, event: Panes.SideShown) -> None:
        self.query_one(PaneSwitch).show_side(event.one_pane, event.side)

    # --- theme ----------------------------------------------------------------------

    def get_theme_variable_defaults(self) -> dict[str, str]:
        # The product mark's colour, under every theme (cli/ui/theme.py's MARK_VARIABLE).
        return {**super().get_theme_variable_defaults(), **theme_variable_defaults(self)}

    def action_pick_theme(self) -> None:
        self.push_screen(ThemePicker())

    def action_change_theme(self) -> None:
        # The command palette's "Change theme" lands here — route it to the
        # stays-open picker instead of textual's pick-and-close one.
        self.action_pick_theme()

    # --- remote (R) ------------------------------------------------------------------

    def action_remote_panel(self) -> None:
        """The one Remote page (Q17), as the hub's *Remote control* and App settings open it."""
        if self._remote is None:
            return
        from aisquare.cli.ui.views.remote import open_remote_page

        open_remote_page(self)

    def _save_remote_switch(self, key: str, value: object) -> None:
        """A Remote switch's save, as the theme's: on a thread of its own, a refusal toasted
        once and said again at quit. Saved where it changed, it waited for ``state.json``'s
        lock on Textual's thread, two seconds a key while another process held it (r3 review
        of #243: nothing that stops or saves Remote may hold that thread)."""
        self._remote_savers[key].remember(value)

    def _post_remote_news(self, text: str, trouble: bool) -> None:
        self.post_message(RemoteNews(text, trouble))

    def _post_remote_done(self, text: str, trouble: bool) -> None:
        self.post_message(RemoteNews(text, trouble, done=True))

    def on_remote_news(self, news: RemoteNews) -> None:
        """Toast what Remote says, unless the R panel is open, whose status line says it:
        a Remote that did not come back at start, a tunnel that did not come up, auto-off.
        Said only there, the human found out from the phone, away from the desk (sweep of
        #243). What a control's write did (a new passphrase, a revoke) is said in any case:
        no line of the panel says it.

        Remote's threads post news as asq quits (its auto-off, a write landing): news that
        arrives once the screens are gone has no one to tell, and reading the screen then
        raised ``ScreenStackError`` out of asq's exit (#517, Windows CI)."""
        try:
            screen = self.screen
        except (ScreenStackError, UnknownModeError):
            return
        from aisquare.cli.ui.views.remote import RemotePanel  # loaded: Remote sent this

        if not news.done and isinstance(screen, RemotePanel):
            return
        severity: SeverityLevel = "warning" if news.trouble else "information"
        self.notify(news.text, title="Remote", severity=severity, timeout=10, markup=False)

    def _housekeeping(self) -> None:
        """Every :data:`HOUSEKEEPING_SECONDS`: Remote's auto-off, the release check's ask
        once :data:`~aisquare.services.updates.ASK_EVERY_SECONDS` have passed since the last,
        the usage sweep (:meth:`_sweep_usage`) once :data:`USAGE_SWEEP_FIRST_SECONDS` after
        start and every ``SWEEP_EVERY`` after that, and the usage shipper's look
        (:meth:`_ship_usage`) once :data:`SHIP_FIRST_SECONDS` after start and every
        :data:`SHIP_CHECK_SECONDS`.

        One tick for all, not a timer each: on Windows every pending Textual timer holds a
        thread of asyncio's default executor for as long as it sleeps (``textual._win_sleep``),
        and a runner has eight. An hourly interval of the release check's own took one for
        the app's whole life, and the UI tests whose thread workers then queued behind the
        timers failed on Windows CI, the same seven twice (runs 39991862850, 40013337378)."""
        self.service_client.take_back()  # the rlx service died: what it hosted is ours again
        self._remote_auto_off()
        if (
            self._release_check is not None
            and time.monotonic() - self._release_asked_at >= updates_service.ASK_EVERY_SECONDS
        ):
            self.check_release()
        if time.monotonic() >= self._usage_sweep_at:
            self._usage_sweep_at = time.monotonic() + usage_service.SWEEP_EVERY.total_seconds()
            self._sweep_usage()
        if time.monotonic() >= self._ship_at:
            self._ship_at = time.monotonic() + SHIP_CHECK_SECONDS
            self._ship_usage()

    def _remote_auto_off(self) -> None:
        """The 30 s auto-off check; a Remote whose timer ran out stops without this thread."""
        if self._remote is not None:
            self._remote.enforce_auto_off(wait=False)

    def get_system_commands(self, screen: Screen[Any]) -> Iterable[SystemCommand]:
        yield from super().get_system_commands(screen)
        yield SystemCommand(
            "Quit…",
            "Quit rlx, quit rlx and stop agents, or restart agents (Q)",
            self.action_quit_menu,
        )
        if self.remote_on:
            yield SystemCommand(
                "Remote control",
                "Remote on/off, link + QR, password, devices (R)",
                self.action_remote_panel,
            )
        if whats_new_service.releases_with_notes():
            yield SystemCommand(
                "What's new",
                "What the last update brought, shown again",
                self.action_whats_new,
            )
        if self._net is not None and self._net.stale and netcheck.can_flush():
            yield SystemCommand(
                netcheck.FLUSH_LABEL,
                f"Forget the 'not found' {netcheck.computer()} remembers for {self._net.stale_host}"
                + (" (asks for your password)" if sys.platform == "darwin" else ""),
                self.action_flush_dns,
            )

    def watch_theme(self, theme_name: str) -> None:
        # Fires on ANY theme change (our picker or the palette): every change is
        # the save. Not while the saved theme is being restored at mount.
        parent = getattr(super(), "watch_theme", None)
        if parent is not None:
            parent(theme_name)
        if self._theme_restored:
            self._theme_autosave.remember(theme_name)

    def on_unmount(self) -> None:
        stop_listening_for_ui(self)  # first: no ui action lands on a shell that is quitting
        registration = instances.this_registration()
        if registration is not None:
            registration.deliver_quits_to(None)
        # The TUI is leaving: no ngrok may outlive it. The saved switches stay, so a
        # Remote that was on comes back on at the next start (restore()). It stops on a
        # thread of its own, started first so the saves below overlap it; run_ui waits
        # for it once the terminal is back.
        if self._remote is not None:
            self._remote.shutdown_for_exit(wait=False)
        # Every saver — the theme's here, the divider's — started first and joined
        # against ONE deadline, so quit waits once, not once per preference.
        self.unsaved = Autosave.flush_all(self)

    # --- help / refresh ---------------------------------------------------------------

    def action_help(self) -> None:
        self.push_screen(
            HelpScreen(
                self.escape_key,
                at_board=self._focus_on_the_board(),
                capturing=self.capturing,
                confirm_stop=self.confirm_stop,
                remote_on=self.remote_on,
            )
        )

    def _focus_on_the_board(self) -> bool:
        """Whether the focus is on a project's Board tab — its table, or the tab row on it."""
        for node in self.focused.ancestors_with_self if self.focused is not None else ():
            if isinstance(node, BoardPanel):
                return True
            if isinstance(node, ProjectView):
                return node.active == "tab-board"
        return False

    def action_refresh_now(self) -> None:
        """The fleet, now. Not the doctor: it runs at start, when its page opens, after a fix
        and from its Re-run button — seconds of git/tmux/claude probing per run."""
        self.refresh_data()

    def _listing_captured(self) -> bool:
        """Whether the sidebar lists the captured directories: ``a`` showed them, and capture
        is on. A ``show_captured`` saved while it was on lists nothing once it is off."""
        return self.show_captured and self.capturing

    def action_toggle_captured(self) -> None:
        """Show, or hide again, the captured directories the sidebar leaves out (#139).

        Only the project list changes, so only the store is re-read: the doctor's
        findings do not depend on which cards are shown, and ``r`` re-runs it.
        """
        self.show_captured = not self.show_captured
        _remember_ui_state(SHOW_CAPTURED_KEY, "1" if self.show_captured else None)
        self.refresh_data()
        self.notify(
            "showing captured directories too — `a` hides them again"
            if self.show_captured
            else "captured directories hidden — `a` shows them",
            timeout=4,
        )

    def on_toggle_active_only(self, event: ToggleActiveOnly) -> None:
        """The header's ○/● or ``l``: only the projects with a live agent, or all of them.

        The sidebar filters the frame it holds, so nothing is re-read: each tick then
        shows a project as its agents start, and hides it as the last one exits.
        """
        on = not self.sidebar.active_only
        self.sidebar.set_active_only(on)
        _remember_ui_state(ACTIVE_ONLY_KEY, "1" if on else None)
        self.notify(
            "showing only the projects with a live agent — `l` shows them all"
            if on
            else "showing every project — `l` shows only the active ones",
            timeout=4,
        )

    # --- data ---------------------------------------------------------------------------

    @while_running
    def refresh_data(self, *, then: Callable[[], object] | None = None) -> None:
        """Re-read projects and agents OFF the UI thread; :meth:`_fleet_read` paints the frame.

        The read (:func:`_read_frame`) opens the store and asks ``list_agents`` about
        every project, and that asks tmux: ~11 ms a project, ~44 ms with four, on the
        event loop every two seconds (measured 2026-10-20 on an M4 Pro). Every click,
        scroll or key that landed in that window waited for it — "everything feels
        sluggish, happens after a tick". It runs in a thread worker now; the snapshot,
        the sidebar, the open views and the accounts' read are still the UI thread's.

        One read at a time, as :meth:`refresh_accounts` reads the accounts, and for its
        reasons (no ``exclusive``: a cancelled read keeps its thread). A call that finds
        a read in flight leaves it be and owes one more, which :meth:`_fleet_read`
        starts once it has painted: however many ticks, gestures and keys a busy store
        outlives, they cost one read after it, begun after the last of them, so what
        they changed is in its frame.

        ``then`` is for a caller that reads the frame next (a restart's new row, a
        project just onboarded): it is called on the UI thread once a frame read after
        this call has painted, or once that read found the store unreadable and kept the
        frame shown.

        While asq waits to hand its terminal over, the read this starts is held
        (:class:`_WorkerThreads`), and a tick that finds it held asks for nothing more.
        """
        self._fleet_calls += 1
        asked = self._fleet_calls
        reading = self._fleet_worker
        if reading is not None and not reading.is_finished:
            if reading.state is WorkerState.PENDING:
                # A read held for a pending hand-over has not begun, and reads what this would.
                self._fleet_asked[reading] = asked
                if then is not None:
                    self._fleet_after.setdefault(reading, []).append(then)
            else:
                self._fleet_owed, self._fleet_owed_at = True, asked
                if then is not None:
                    self._fleet_owed_after.append(then)
                self._label_a_hung_read()
            return
        self._start_fleet_read(asked, then)

    @on(HomeHasLeft)
    def _home_has_left(self, event: HomeHasLeft) -> None:
        """The home's disk was pulled out, or the home is in another folder now: the page that
        waits for it covers everything, and the app opens again once it is there, as what it
        shows and holds open is of the home that was."""
        from aisquare.cli.ui.home_gone import HomeGone

        if self.hand_off is not None or any(isinstance(s, HomeGone) for s in self.screen_stack):
            return
        self.push_screen(HomeGone(event.fact), self._home_answered)

    def _home_answered(self, answer: str | None) -> None:
        if answer == "quit":
            self.call_later(self.action_quit)
            return
        flags = [word for project in sorted(self.scope or ()) for word in ("--project", project)]
        self.hand_off = ("ui", *flags)
        self._hand_off_since = _hand_off_clock()
        self._hand_off_overdue = False
        self._exit_when_read()

    def _start_fleet_read(self, asked: int, then: Callable[[], object] | None = None) -> None:
        """Start the fleet read that answers the calls up to number ``asked``, the newest."""
        after = [*self._fleet_owed_after, *([] if then is None else [then])]
        self._fleet_owed, self._fleet_owed_after = False, []
        # `a`'s choice and the viewed project are read as the read begins, so one held for a
        # hand-over and started when it is called off reads what is shown then.
        self._fleet_since = time.monotonic()
        self._fleet_viewed = self._viewed_projects()  # asked here, on the UI thread
        sweep = self._fleet_since - self._folded_swept_at >= FOLDED_SWEEP_SECONDS
        saves = self._ui_saves  # [ui] as this asq applied it when the read begins (OA2)
        power_saves = self._power_saver_saves  # and power saver's switch (QT1)
        done_after = None if self._star is None else self._star.done_after()  # ST1's win
        seated = self._seated_views()
        ended = {  # as this frame has them, for a store that cannot say
            project: [seat.id for seat in seats if seat.gone or seat.stopped]
            for project, seats in self.sidebar.managers.items()
        }

        def read() -> _FleetRead:
            left = self._home_watch.left()  # first: a store on a disk that is gone ends asq
            if left is not None:
                return _FleetRead(self.capturing, error=left, home_left=left)
            frame = _read_frame(
                self.show_captured,
                self.captain_on,
                self._fleet_viewed,
                self.scope,
                sweep_folded=sweep,
                done_after=done_after,
                seated=seated,
                ended=ended,
            )
            return replace(frame, ui_saves=saves, power_saver_saves=power_saves)

        self._fleet_worker = self.run_worker(
            read,
            name=FLEET_WORKER,
            group=FLEET_WORKER,
            thread=True,
            exit_on_error=False,
        )
        self._fleet_asked[self._fleet_worker] = asked
        if sweep:
            self._fleet_sweeps[self._fleet_worker] = self._fleet_since
        if after:
            self._fleet_after[self._fleet_worker] = after

    def _fleet_read(self, event: Worker.StateChanged) -> None:
        """Paint the frame a fleet read answered; then the read that was owed while it ran,
        if one was (:meth:`refresh_data`), and what waited for this frame, in its turn.

        Every read's answer, not only the newest read's, for the reason
        ``on_worker_state_changed`` gives the accounts'. A read that raised is painted as
        one that found the store unreadable: the frame stands, and says so.
        """
        worker = event.worker
        if event.state is WorkerState.CANCELLED:
            self._fleet_after.pop(worker, None)  # with the app: nothing to paint or owe
            self._fleet_asked.pop(worker, None)
            self._fleet_sweeps.pop(worker, None)
            return
        result = worker.result if event.state is WorkerState.SUCCESS else None
        if isinstance(result, _FleetRead):
            read = result
        elif event.state is WorkerState.ERROR:
            read = _FleetRead(
                self.capturing, error=f"{type(worker.error).__name__}: {worker.error}"
            )
        else:
            if event.state is WorkerState.RUNNING:
                self._fleet_since = time.monotonic()  # a read held for a hand-over begins now
            return  # still running
        swept = self._fleet_sweeps.pop(worker, None)
        if swept is not None and read.error is None:
            # Swept only by a read that painted its frame: one that failed listed nothing, so the
            # next read sweeps, and a folded project's dead pane is still ended within the bound.
            self._folded_swept_at = max(self._folded_swept_at, swept)
        self._paint_fleet(read, asked=self._fleet_asked.pop(worker, None))
        newer = self._fleet_worker
        if self._fleet_owed and (newer is None or newer.is_finished):
            # The calls this read outlived: one read, after it, answering the newest of them.
            # A newer read in flight starts it instead: this one finished, then a tick
            # started that one before this frame was painted (the app was busy), and the
            # read owed while it runs is its to start, one read at a time.
            self._start_fleet_read(self._fleet_owed_at)
        for then in self._fleet_after.pop(worker, []):
            self.call_later(then)

    def _label_a_hung_read(self) -> None:
        """A tick found the read in flight: once it has run :data:`FLEET_STALE_AFTER`, say the
        frame shown is the one from before it. Its own frame, when it comes, clears this."""
        if self.snapshot is None or time.monotonic() - self._fleet_since < FLEET_STALE_AFTER:
            return
        if self.snapshot.stale_since is None:
            self.snapshot = replace(self.snapshot, stale_since=datetime.now())
        self.sidebar.show_notice(
            f"still reading the fleet — showing the frame from {self.snapshot.taken_at:%H:%M:%S}"
        )

    def _paint_fleet(self, read: _FleetRead, *, asked: int | None = None) -> None:
        """Paint one read's frame, or keep (and label) the frame shown when the read found
        the store unreadable. The painting only: nothing here opens the store or asks tmux.

        Then the accounts' read, which a tick asked for with its frame as it always has,
        unless one began after call number ``asked``, the newest call the frame answers:
        that read already answers those calls. The frame comes after its calls now, so one
        painted after a slow accounts read had ended asked again. The ticks the wait
        outlived cost two reads after it, not one, and a fourth frame on Windows CI
        (d13455de). The order is the calls' count, not a clock: on Windows' 15.6 ms steps
        a tick and the read just before it read the same time, and the tie lost the read
        after a wait (738d5594). ``None`` (the first frame, which no call asked for) asks."""
        if read.home_left is not None:
            self.post_message(HomeHasLeft(read.home_left))
            return
        sidebar = self.sidebar
        self.capturing = read.capturing
        self._follow_bell(read.silence, read.ui_saves)  # before the frame's rows can ring (OA2)
        # A read begun before this asq's own save of power saver's switch (QT1: the toggle, App
        # settings' switch) is older than the save: its frame shows nothing of power saver, and
        # skips a tick it found due too, which then comes at most power_saver.TICK_SECONDS (5 s)
        # later (tui_tick_due spent its slot on the stale read), never with the stale switch.
        stale = read.power_saver_saves not in (None, self._power_saver_saves)
        if read.power_saver is not None and not stale:  # PS1: its mark, read beside the store
            sidebar.show_power_saver(read.power_saver)
            if read.power_saver_due:
                self._tick_power_saver(read.power_saver)
        if read.error is None:  # NR1: an outage's toast and Flush DNS, and its tick
            self._follow_net(read.net)
            if read.net_due:
                self._tick_net()
        if read.revive_due:
            self._look_for_killed()
        if read.revive_notice is not None:
            self._say_revived(read.revive_notice)
        if read.asqs is not None:  # read beside the store, so said whatever the store said
            mine = instances.this_instance()
            sidebar.show_instances(read.asqs, None if mine is None else mine.id)
            self.service_client.note_hosting(read.service)
        if read.error is not None:  # the store is briefly unavailable — keep what is shown
            self.store_error = read.error
            if self.snapshot is None:
                sidebar.show_notice("store unreadable — nothing to show yet")
            else:
                if self.snapshot.stale_since is None:
                    self.snapshot = replace(self.snapshot, stale_since=datetime.now())
                sidebar.show_notice(
                    f"store unreadable — showing the frame from {self.snapshot.taken_at:%H:%M:%S}"
                )
            return
        home, captain, captain_notice = self._captain(read)
        # The cards show each board's own agents; the captain's row is the captain section's
        # alone, never the home's card, which the owner can add as a project (D5). The frame
        # holds both, so a lookup by the home's id still finds the captain.
        cards = read.agents
        agents = read.agents
        if home is not None:
            own = [
                s
                for s in read.agents.get(home.id, [])
                if captain is None or s.agent.id != captain.agent.id
            ]
            cards = {**read.agents, home.id: own} if home.id in read.agents else read.agents
            agents = {**read.agents, home.id: [*([captain] if captain is not None else []), *own]}
        self.store_error = None
        self._rows_kept = {unread: self._rows_known(unread) for unread in read.notices}
        self.snapshot = FleetSnapshot(
            read.projects,
            agents,
            read.notices,
            read.taken_at,
            home=home,
            fleet_paused=read.fleet_paused,
        )
        if names.agents_are(row.agent.label for rows in agents.values() for row in rows):
            self.icons_switched()
        sidebar.show_notice(None)
        sidebar.show_captain(captain, notice=captain_notice)
        sidebar.show_projects(
            read.projects,
            cards,
            notices=read.notices,
            groups=read.groups,
            live=read.live,
            always_show_paths=self.always_show_project_path,
            managers=self._managers_now(read),
        )
        sidebar.show_live_total(read.live_total)
        self._feed_open_views(self.snapshot, read.over)
        if self._star is not None:  # a win or a calm moment, from this frame (ST1)
            self._star.star_frame(agents, read.board_seq, read.tasks_done)
        if self._share is not None:  # a calm moment, for Your week's card (SHR1)
            self._share.share_frame(agents)
        if self._views_stopped_off_screen():
            self.call_later(self._remove_views_left)
        if asked is None or self._accounts_began < asked:
            self.refresh_accounts()

    def _rows_known(self, project_id: str) -> list[FleetAgentStatus]:
        """The project's agents as last read: the frame's, or where it could not read them (a
        notice, and no rows) those of the last one that did. For what is said of a manager's
        agents: none read is not none running."""
        if project_id in self._rows_kept:
            return self._rows_kept[project_id]
        return self.snapshot.agents.get(project_id, []) if self.snapshot is not None else []

    def _managers_now(self, read: _FleetRead) -> dict[str, tuple[ManagerSeat, ...]]:
        """Each project's managers for this frame: the last one's where a project's agents could
        not be read, since how a manager that has ended left them is read off those."""
        managers = dict(read.managers)
        before = self.sidebar.managers
        for unread in read.notices:
            if unread in managers and unread in before:
                managers[unread] = tuple(before[unread])
        return managers

    def _captain(
        self, read: _FleetRead
    ) -> tuple[ProjectInfo | None, FleetAgentStatus | None, str | None]:
        """The home board, its captain's row, and — when the read failed — why
        (:func:`_read_captain` read them, off the UI thread).

        **A read that failed is not "no captain".** ``list_agents`` opens its own
        session, so one momentarily locked sqlite db fails this read while the
        projects' succeeded. Answered as ``(None, None)``, it took the LIVE
        captain's row off the screen and told the owner to start one. A failure
        keeps the last frame's home and row instead — Stop and Restart still
        resolve against them — and the notice says why where the "starts one"
        line would be: the project cards' rule, for the captain.
        """
        if not self.captain_on:  # a read begun before Settings switched the captain off
            return None, None, None
        if read.captain_asked and read.captain_error is None:
            return read.home, read.captain, None
        last = self.snapshot
        kept = last.home if last is not None else None
        rows = last.agents.get(kept.id, []) if last is not None and kept is not None else []
        # Not asked: begun before Settings switched the captain on, and the next read asks.
        # By role: the home, added as a project (D5), holds its own agents beside it.
        captain = next((r for r in rows if fleet_service.is_the_captains_row(r.agent)), None)
        return kept, captain, read.captain_error or CAPTAIN_READING

    def refresh_accounts(self) -> None:
        """Re-read the Claude accounts OFF the UI thread; the status line and the page follow.

        ``accounts_service.overview`` reads the registry through ``context.db``
        and reconciles it as it reads: a slot ``+ Add`` just made gets its row,
        a vanished one is deleted and the order renumbered. Behind another
        process's write that waits out the store's busy timeout, and this rides
        the two-second tick whatever page is open, so the whole UI froze for as
        long as a writer held the lock. The board, the agent header and the
        Settings tab moved this same call into thread workers (review of #205,
        fourth round); the shell's tick was the caller they missed (final
        review of #203, accounts F2). :meth:`_accounts_read` paints the answer.

        One read at a time. It was an ``exclusive`` worker, so each tick
        cancelled the read still waiting and started another; a thread cannot be
        stopped, so the cancelled read kept its thread and its answer was
        dropped. While the store stayed busy every read outlived the tick,
        nothing was painted, and a thread piled up per tick (review of that fix,
        round 1). A call that finds a read waiting now leaves it be and marks one
        more read owed, which :meth:`_accounts_read` starts once it has painted:
        however many ticks a wait outlives, they cost one read after it, and
        what the page asked for meanwhile (``AccountsChanged`` after a write it
        does not show optimistically) is still read after that write. The usage
        numbers are the view's own, slower business
        (``AccountsView.refresh_usage``).
        """
        if self._accounts is None:
            return
        reading = self._accounts_worker
        if reading is not None and not reading.is_finished:
            # A read held for a pending hand-over has not begun, and reads what this would.
            self._accounts_owed = reading.state is not WorkerState.PENDING
            return
        self._accounts_owed = False
        self._accounts_began = self._fleet_calls
        self._accounts_worker = self.run_worker(
            self._accounts,
            name=ACCOUNTS_WORKER,
            group=ACCOUNTS_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _accounts_read(self, event: Worker.StateChanged) -> None:
        """Paint the frame the accounts read answered. Then the read that was owed while this
        one waited, if one was (:meth:`refresh_accounts`). The AISquare session is the
        Accounts page's own read (``AccountsView.show``): the sidebar does not show it."""
        if event.state is WorkerState.SUCCESS:
            result = event.worker.result
            overview = result if isinstance(result, AccountsOverview) else None
        elif event.state is WorkerState.ERROR:
            overview = None  # a directory we cannot read costs the line, never the frame
        else:
            return  # still running, or cancelled with the app: nothing to paint or owe
        self.accounts_overview = overview
        if overview is not None:
            self._show_agents_named(marks_shown(overview.accounts))
            for view in self.query(AccountsView):
                view.show(overview)
            if len(self.screen_stack) > 1:  # the page's add menu, which covers the page
                from aisquare.cli.ui.account_menus import AddAccountMenu

                if isinstance(self.screen, AddAccountMenu):
                    self.screen.show_frame(overview)
        # The read owed first: an AccountsChanged that landed while this read was in flight
        # asked for the frame AFTER the change, and the headroom it is due waits for that
        # frame — spent on this one, the ⚠ lagged a sign-out by a minute (review of #261, N1).
        if self._accounts_owed:
            self.refresh_accounts()  # the ticks this read outlived: one read, after it
        elif self._headroom_due:
            self._headroom_due = False
            self.refresh_headroom()

    @while_running
    def refresh_headroom(self) -> None:
        """Re-read the status line's headroom OFF the UI thread; :meth:`_headroom_read` paints it.

        Through the usage cache (``claude_accounts.read_fleet_headroom``): the network is
        asked only for an account whose reading is over five minutes old, and never from
        the two-second tick — this runs once the first accounts frame lands, every
        :attr:`headroom_seconds`, after the Accounts page changed something, and when its
        usage read lands (``UsageRead``: the same cache, no request). The accounts are the
        last frame's, so what the dot counts is what the page lists.

        The ⚠ counts every enabled slot that needs a login — the page's *Log in* rows: an
        expired or refused token is in the summary (its reading says so), and a signed-out
        slot, which the reader never asks, is added from the frame (review of #261, m2).

        One read at a time. One asked for while another runs is owed, and made once that
        one has painted, as :meth:`refresh_accounts` does: a login landing mid-read is
        counted then, not a minute later (review of #261, m3).
        """
        if self._headroom is None:
            return
        reading = self._headroom_worker
        if reading is not None and not reading.is_finished:
            self._headroom_owed = True
            return
        self._headroom_owed = False
        overview = self.accounts_overview
        by_agent: dict[str, list[ClaudeAccountStatus]] = {}
        for status in overview.accounts if overview is not None else []:
            by_agent.setdefault(status.account.agent, []).append(status)
        read_headroom = self._headroom

        def tally(
            statuses: list[ClaudeAccountStatus] | None,
        ) -> tuple[HeadroomSummary, bool, int]:
            if statuses is None:
                return read_headroom(None), False, 0
            summary = read_headroom([status.account for status in statuses])
            enabled = [s for s in statuses if not s.account.disabled]
            signed_out = sum(1 for s in enabled if not s.signed_in)
            if signed_out:
                needs = summary.needs_login + signed_out
                summary = summary.model_copy(update={"needs_login": needs})
            # Every enabled slot needs a login — the one case the dot is red for want of
            # one; an unreadable slot beside a signed-out one is grey with the ⚠ (N2).
            return summary, bool(enabled) and summary.needs_login >= len(enabled), len(enabled)

        def read() -> list[_AgentHeadroomRead]:
            # One read per agent, each over its own accounts (its usage is its own to ask
            # for), and the frame lists Claude Code's first. The line counts them together.
            if not by_agent:
                return [(None, *tally(None))]
            return [(agent, *tally(statuses)) for agent, statuses in by_agent.items()]

        self._headroom_worker = self.run_worker(
            read,
            name=HEADROOM_WORKER,
            group=HEADROOM_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _headroom_read(self, event: Worker.StateChanged) -> None:
        """Paint the headroom a read answered (a read that failed leaves the dot as it was),
        then make the read that was owed while it ran, if one was."""
        result = event.worker.result
        if event.state is WorkerState.SUCCESS and isinstance(result, list) and result:
            (agent, summary, every_needs_login, _enabled), *others = result
            if others:
                # One line counts every agent's accounts: its dot is red only when every
                # enabled account of every agent needs a login (N2, over them all).
                enabled = sum(count for *_, count in result)
                needs = sum(read.needs_login for _, read, _, _ in result)
                every_needs_login = bool(enabled) and needs >= enabled
            # The per-account session use rides this read to the agent rows and every open
            # info line, every agent's accounts, each by agent and number (#106: by number
            # alone, a Codex account in a Claude Code account's number took the other's
            # figure); the views never read usage themselves, and the two-second tick never
            # asks for it. Asked of the switcher that holds the views, as `_forget_views` does,
            # whatever screen is on top (review of #267, 2).
            self.session_usage = accounts_service.limit_by_account((a, s) for a, s, *_ in result)
            self.sidebar.show_headroom(
                summary,
                every_needs_login=every_needs_login,
                name=_binary_of(agent),
                more=[AgentHeadroom(_binary_of(a), s, every) for a, s, every, _ in others],
                usage=self.session_usage,
            )
            self._show_usage_in_views()
        if event.state in (WorkerState.SUCCESS, WorkerState.ERROR) and self._headroom_owed:
            self.refresh_headroom()

    def _viewed_projects(self) -> frozenset[str]:
        """The project the right pane's Project or Agent view shows now (:func:`_read_fleet`'s
        ``viewed``): a view left open behind another keeps its folded project unread."""
        shown = self._shown_project_id()
        return frozenset() if shown is None else frozenset({shown})

    def _feed_open_views(
        self, snapshot: FleetSnapshot, over: Mapping[str, _Gone] | None = None
    ) -> None:
        """Hand every open Project/Agent view its row from the new frame.

        The views are built once and kept (see the module docstring), so without
        this an agent's header would show the state it had when first clicked.
        The attribute is the scaffold's contract; ``show`` is called when a view
        offers one (the views are another work package's), and a view whose row
        has left the frame keeps what it has — the pane it renders is still real.

        **Only a frame that actually answered is pushed.** ``refresh_data``
        records ``agents[id] = []`` plus a notice when a fleet read failed open,
        and that empty list is indistinguishable from "this project has no
        manager": handed on, ``ManagerTab.show(None)`` detaches the LIVE
        manager's pane, hides it, paints "<name> has no manager yet" with a
        Start-manager button and takes the focus the user was typing into with
        it (measured: ``pane_id`` %7 → ``None``, focus ``TerminalPane`` →
        ``Button``, for one momentarily locked sqlite db). So a noticed project
        keeps what its view has; what failing open costs here is a manager
        header that ages until the next read succeeds, while the sidebar carries
        the reason on the project's own card.

        A manager's view is held to that whole: a frame that read its project hands it all that
        is true now, its board's agents too and once its row has gone as well; one that did not
        changes nothing on it.

        The views are the content switcher's own children, and only they are looked
        at: a query of the app walked every widget on the screen, three times a frame.
        """
        content = self.content
        if _opened(WELCOME_MODULE):
            from aisquare.cli.ui.views.welcome import WelcomeView

            for welcome in content.query_children(WelcomeView):
                welcome.note_frame()  # shown or not: the manager the pick started opens
        for agent_view in content.query_children(AgentView):
            fresh = snapshot.agent(agent_view.status.agent.project_id, agent_view.status.agent.id)
            if fresh is not None and fresh != agent_view.status:
                agent_view.refresh_status(fresh)
            if fresh is None and agent_view.status.agent.is_bossman:
                became = self._bossman_left(agent_view.status.agent, snapshot, over or {})
                if became is not None:
                    agent_view.show_left(*became)  # type: ignore[attr-defined]
            show_seat = getattr(agent_view, "show_seat", None)  # a manager's view
            if not callable(show_seat):
                continue
            agent = agent_view.status.agent
            rows = snapshot.agents.get(agent.project_id)
            if rows is None or snapshot.notices.get(agent.project_id) is not None:
                continue
            if fresh is not None:
                seat, several = self._seated(fresh)
                show_seat(seat, several=several)
            elif (left := self._without_a_row(agent, rows, over or {})) is not None:
                seat, running, wrapped, now = left
                gone = (over or {}).get(agent.id)
                last = gone.row if gone is not None and now is None else None
                agent_view.show_over(seat, running, wrapped=wrapped, now=now, last=last)  # type: ignore[attr-defined]
            agent_view.show_agents(rows)  # type: ignore[attr-defined]
        for project_view in content.query_children(ProjectView):
            fresh_project = snapshot.project(project_view.project.id)
            if fresh_project is None:
                continue  # the row has left the frame: keep what the view has
            if fresh_project != project_view.project:
                # A new codename, root or nickname: the view re-reads what depends on it.
                project_view.refresh_project(fresh_project)
            if snapshot.notices.get(fresh_project.id) is not None:
                continue  # we could not ask — not "the fleet answered: none"
            if fresh_project.id not in snapshot.agents:
                continue  # folded away and not read (#83) — not "none" either
            # ProjectView.show() is the MANAGER status renderer; the snapshot
            # goes through refresh_status, which picks the manager out of it.
            project_view.refresh_status(
                snapshot.agents.get(fresh_project.id, []),
                fleet_paused=fresh_project.id in snapshot.fleet_paused,
            )
            project_view.show_managers(self.sidebar.managers.get(fresh_project.id, ()))
        if _opened(STOPPED_BOARD_MODULE):
            from aisquare.cli.ui.stopped_board import StoppedBoardScreen

            for screen in self.screen_stack:
                if isinstance(screen, StoppedBoardScreen):
                    of = screen.project.id
                    unread = snapshot.notices.get(of) is not None
                    screen.show_managers(
                        self.sidebar.managers.get(of, ()),
                        None if unread else snapshot.agents.get(of),
                    )

    def _bossman_left(
        self, agent: FleetAgent, snapshot: FleetSnapshot, over: Mapping[str, _Gone]
    ) -> tuple[Left, FleetAgent | None] | None:
        """What became of the Bossman ``agent``, which has no row in the frame, where that is
        known, with its row as it is now, where it has ended."""
        if is_up(snapshot.agents.get(agent.project_id, ())):
            return "back", None
        gone, several = over.get(agent.id), agent.project_id in self.sidebar.managers
        if gone is None:
            return None
        return "rests" if gone.by_itself and not several else "stopped", gone.row

    def _without_a_row(
        self, agent: FleetAgent, rows: Sequence[FleetAgentStatus], over: Mapping[str, _Gone]
    ) -> tuple[ManagerSeat | None, int, bool, str | None] | None:
        """What is true of the manager ``agent``, whose row has left the frame's ``rows``: its
        seat, how many of its agents run on, whether it had wrapped up, and the state of the row
        it is in by now, or ``None`` where it has ended (:func:`_over`). ``None`` alone where it
        is not known which, as while it is being restarted: what its view says stands."""
        there = [row for row in rows if row.agent.is_manager and row.agent.label == agent.label]
        if not there and agent.id not in over:
            return None
        seats, gone = self.sidebar.managers.get(agent.project_id, ()), over.get(agent.id)
        return (
            next((seat for seat in seats if seat.id == agent.label), None),
            running_of(rows, agent.label),
            gone is not None and gone.by_itself,
            there[0].state if there else None,
        )

    def _views_stopped_off_screen(self) -> list[AgentView]:
        """The agent views off screen whose agent has stopped (#43): its row is no longer
        ``ALIVE_STATES`` (exited, lost or paused), or it has left the list of a project this
        frame read. Each is to go, its pane and the rows it rendered with it, and opening the
        agent again builds it anew; :meth:`_views_left` says which may go now. The owner's
        TUI had built about 414 agent views in three days, a new agent id on every launch,
        and removed none but with its project.

        Not the view shown, whatever its agent does: it goes once it is left. Nor a view of a
        project this frame did not answer for, folded away and not read or read and failed
        (a notice): not read is not "gone", as :meth:`_feed_open_views` keeps what such a
        view has."""
        snapshot = self.snapshot
        if snapshot is None:
            return []
        shown = self.current_view()
        stopped: list[AgentView] = []
        for view in self.content.query_children(AgentView):
            agent = view.status.agent
            if view is shown or agent.project_id not in snapshot.agents:
                continue
            if snapshot.notices.get(agent.project_id) is not None:
                continue
            row = snapshot.agent(agent.project_id, agent.id)
            if row is None or row.state not in ALIVE_STATES:
                stopped.append(view)
        return stopped

    def _views_left(self) -> list[AgentView]:
        """The views of :meth:`_views_stopped_off_screen` that may go now. A later frame takes
        the others, once what keeps each is over:

        - a worker of its own (or of a widget in it) still running: Pause, Restart, Move,
          the labels' or the task's read, a pane's paste. Textual cancels a removed widget's
          workers, and a cancelled worker's answer is never handled: a pause's toast would be
          lost, and a quit would no longer wait for its write. The frame that brings the
          stopped row starts the labels' and the task's reads itself (``refresh_status``), so
          the view goes at the frame after it;
        - a dialog that is up: it gives the keyboard back to the view that had it as it
          closes, and it may be a view's own question, a Restart picked in its agent's menu,
          which that view is to act on. With no dialog up, the keyboard leaves it first
          (:meth:`_keyboard_from`).

        A worker that has just finished keeps nothing. Its state setter queues its answer on
        its widget at once, so the ``Prune`` a removal posts lands behind it (Textual 8.2.8),
        and the view handles its whole queue before the close that ``Prune`` queues in turn.
        A pause's toast is said (``notify`` goes to the app directly), and a Restart's or a
        Move's ``AgentRestarted``, which the view posts to itself as it handles the answer,
        is handled before that close and bubbles to the shell: the view's own parent is
        still active. Each child of the view drains its own queue too, after the view's, but
        a message a child BUBBLES then is dropped, its parent the view being closed by then
        (``is_parent_active``). That loses nothing today: the only child message the shell
        handles is the pane's ``EscapeToSidebar``, a keystroke, and a view that goes holds
        no keyboard (:meth:`_keyboard_from`). Waiting for a quiet queue instead kept a view
        for frame after frame of its widgets' own layout traffic (#644, round 3: CI
        46097779329; reviewer #3797 for the child's bubble).
        """
        if self.screen is not self.content.screen:
            return []
        busy = [worker.node for worker in self.workers if not worker.is_finished]
        return [
            view
            for view in self._views_stopped_off_screen()
            if not any(_inside(node, view) for node in busy)
        ]

    async def _remove_views_left(self) -> None:
        """Remove what :meth:`_views_left` finds now, not what the frame that asked found: this
        runs after that frame's handler, and a view opened or shown since is no longer left.
        Awaited here, in the app's own turn, so no click on the agent's row lands between
        the look and the removal and opens a view on its way out."""
        views = self._views_left()
        self._keyboard_from(views)
        await self._remove_views(views)

    def _keyboard_from(self, views: Sequence[Widget]) -> None:
        """The keyboard out of ``views``, which are going, so it is never left on a removed
        widget: put where showing the side shown puts it.

        A view that is not shown can still hold it: after Stop pressed in an agent's view,
        ``stop_finished`` shows the project and the keyboard stays behind in the hidden
        view (on its Restart button, measured). With both sides shown, or the
        sidebar alone, the sidebar takes it, as the click on a project's title a stop goes
        back by gives it; with the content alone, the view shown, as
        ``Panes.show_content`` gives it."""
        screen = self.content.screen
        if not any(_inside(screen.focused, view) for view in views):
            return
        panes = self.query_one(Panes)
        if panes.one_pane and panes.side == CONTENT_SIDE:
            screen.set_focus(None)
            panes._focus_content()
        else:
            screen.set_focus(self.sidebar)

    async def _remove_views(self, views: Sequence[Widget]) -> None:
        """Take ``views`` off the content switcher: a removed project's (:meth:`_leave_forgotten`)
        and the agent views no longer needed (:meth:`_remove_views_left`). A pane goes with its
        view, its timers, its control client and its selection with it
        (``TerminalPane.on_unmount``)."""
        if views:
            await self.content.remove_children(views)

    # --- doctor -------------------------------------------------------------------------

    def _scoped_project(self) -> ProjectInfo | None:
        """The project the next doctor run is about, or ``None`` for the global checks.

        One place for it: :meth:`run_doctor` takes its root as the doctor's ``cwd``
        and keeps the same root as :attr:`_doctor_root`, the cwd the report's
        project-scoped fix buttons run in — the two must never disagree.
        """
        snapshot = self.snapshot
        if snapshot is None or not self.doctor_scope:
            return None
        return snapshot.project(self.doctor_scope)

    def run_doctor(self) -> None:
        """Run the checks for :attr:`doctor_scope` off the UI thread; the worker state paints them.

        Called at start, when the Doctor page opens, after a one-click fix and
        from the page's Re-run button — nowhere else: a run is seconds of
        git/tmux/claude probing, and selecting a project or pressing ``r`` must
        not pay for it.

        The result carries the SCOPE it was run for, the newest run is
        remembered, and :attr:`_doctor_root` — what the report's fixes run in —
        moves only here. Without all three, a report that finished after the
        scope had changed was painted with the new scope's root, and a one-click
        project fix would have run in the wrong project.
        """
        if self._doctor is None:
            return
        injected: DoctorRunner = self._doctor
        project = self._scoped_project()
        scope: Path | None = project.root if project is not None else None
        self._doctor_root = scope
        # An injected fake keeps its own signature and stays global; it is still
        # tagged with the scope its report is ABOUT, which is what the page and
        # the fix buttons are keyed on.
        runner: Callable[[], _DoctorReport] = lambda: (scope, injected())  # noqa: E731
        if project is not None and self._doctor is diagnostics.doctor:
            # Per-project checks: the real doctor takes the project's root as
            # cwd (services.diagnostics.doctor(cwd=...)).
            runner = lambda: (scope, diagnostics.doctor(cwd=scope))  # noqa: E731 — worker target
        self._doctor_worker = self.run_worker(
            runner,
            name=_DOCTOR_WORKER,
            group=_DOCTOR_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )
        self.query_one("#doctor", DoctorView).show_running(self._doctor_subject(scope))

    def _doctor_subject(self, root: Path | None) -> str:
        """What a report about ``root`` is about, as the Doctor page's header names it: "the
        project" and its name, or "this machine" for the global checks. Named AS a project, so
        a project named like a release (``rlx 0.10.3``) never reads as rlx's version (VR1)."""
        if root is None:
            return "this machine"
        snapshot = self.snapshot
        project = next((p for p in snapshot.projects if p.root == root), None) if snapshot else None
        name = project_service.display_name(project) if project is not None else root.name
        return f"{A_PROJECT}{name}"

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        """Paint what the app's own workers answered: the accounts read and the doctor.

        Nothing once asq has stopped running. A thread worker that finishes as the app
        shuts down delivers its answer all the same, after the frame it would paint has
        gone, and the first query for it raised NoMatches out of this handler: the
        accounts read's on windows-latest (round 25 of #257), and a doctor run's in
        ``show_doctor`` and ``show_doctor_failure`` (round 26). One check here answers for
        every worker the app runs. A view's own answers need none: Textual handles its
        messages only until it is pruned, and prunes its children after that.
        """
        if not self.is_running:
            return
        if _opened(QUIT_MENU_MODULE):
            from aisquare.cli.ui import quit_menu

            if quit_menu.worker_done(self, event):
                return
        if event.worker.name == PROJECT_REMOVE_WORKER:
            self._project_removal(event)
            return
        if event.worker.name == PROJECT_FRESH_WORKER:
            self._project_freshened(event)
            return
        if event.worker.name == BULK_WORKER:
            self._bulk_done(event)
            return
        if event.worker.name == PROJECT_CODENAME_WORKER:
            self._codename_followed(event)
            return
        if event.worker.name == AGENT_RENAME_WORKER:
            self._agent_renamed(event)
            return
        if _opened(STOP_MODULE):
            from aisquare.cli.ui.stop import STOP_WORKER

            if event.worker.name == STOP_WORKER:
                self._stopped_at_once(event)
                return
        if event.worker.name in (PAUSE_WORKER, RESTART_WORKER):
            self._menu_action_answered(event)
            return
        if event.worker in self._manager_asks:
            self._manager_answered(event)
            return
        if event.worker.name == FLEET_WORKER:
            self._fleet_read(event)
            return
        if event.worker.name == ACCOUNTS_WORKER:
            # Every read's answer, not only the newest read's: a worker is finished
            # before its StateChanged is handled, so a tick handled in between
            # starts the next read, and the answer that then arrived was dropped
            # (review of the #203 accounts fix, round 2). Reads never overlap
            # (`refresh_accounts`), so answers arrive in the order they were read.
            self._accounts_read(event)
            return
        if event.worker.name == HEADROOM_WORKER:
            self._headroom_read(event)
            return
        if event.worker.name == USAGE_SWEEP_WORKER:
            self._usage_swept(event)
            return
        if event.worker.name == CONSENT_DUE_WORKER:
            self._consent_due(event)
            return
        if event.worker.name == CONSENT_WORKER:
            self._consent_saved(event)
            return
        if event.worker.name == CHECK_WORKER:
            self._release_checked(event)
            return
        if event.worker.name == PLAN_WORKER:
            self._update_planned(event)
            return
        if event.worker.name == PRESS_WORKER:
            self._update_pressed(event)
            return
        if event.worker.name == REFRESH_WORKER:
            self._update_refreshed(event)
            return
        if event.worker.name == REATTACH_WORKER:
            self._reattached(event)
            return
        if event.worker.name == SERVICE_START_WORKER:
            self._service_started(event)
            return
        if event.worker.name == WATCHER_WORKER:
            self._watcher_renewed(event)
            return
        if event.worker.name != _DOCTOR_WORKER:
            return
        if event.worker is not self._doctor_worker:
            return  # a superseded run: the newest one owns the page
        if event.state is WorkerState.SUCCESS:
            report = _doctor_report(event.worker.result)
            if report is None or report[0] != self._doctor_root:
                return  # a report about a scope the newest run left is not ours to paint
            self.show_doctor(report[1])
        elif event.state is WorkerState.ERROR:
            self.show_doctor_failure(f"{type(event.worker.error).__name__}: {event.worker.error}")

    def show_doctor(self, checks: list[DoctorCheck]) -> None:
        """Paint a report about :attr:`_doctor_root` on the Doctor page, and its counts beside
        *⚙ Settings* and the hub's Doctor link."""
        self.doctor_checks = checks
        self._feed_doctor(
            self.query_one("#doctor", DoctorView),
            checks,
            self._doctor_root,
            self._doctor_subject(self._doctor_root),
        )
        self._show_doctor_findings()

    def _show_doctor_findings(self) -> None:
        """The newest report's ✗/⚠ counts on *⚙ Settings* and on the hub's Doctor link.

        The doctor runs at start with its page hidden, and these are the only places
        that say what it found before someone opens the page (review of #261, m9).
        """
        failing = sum(check.status is CheckStatus.fail for check in self.doctor_checks)
        warning = sum(check.status is CheckStatus.warn for check in self.doctor_checks)
        self.query_one(SettingsRow).show_findings(failing, warning)
        if _opened(SETTINGS_HUB_MODULE):
            from aisquare.cli.ui.views.settings_hub import SettingsHubView

            for hub in self.query(SettingsHubView):
                hub.show_findings(failing, warning)

    @staticmethod
    def _feed_doctor(
        view: DoctorView, checks: list[DoctorCheck], root: Path | None, about: str
    ) -> None:
        """Hand a Doctor view the report, what it is about AND the root its project fixes run in.

        Without the root every ``scope == "project"`` fix renders disabled with
        "(select a project first)" — while a project is selected — so the
        one-click fix of §0 item 4 never worked from the shell. ``show(cwd=None)``
        means "keep the cwd you have", so the global scope is set on the
        attribute: a project's root must not linger once the report is the
        machine-wide one, or a button would run in a project the user has left.
        """
        view.cwd = root
        view.show(checks, about=about)

    def show_doctor_failure(self, reason: str) -> None:
        """Doctor itself crashed: say so on the Doctor page, as its one finding."""
        self.doctor_checks = [
            DoctorCheck(
                name="doctor",
                status=CheckStatus.fail,
                detail=f"the checks crashed: {reason}",
                fix=f"Run it in a terminal for the full traceback: {prog.word()} doctor",
            )
        ]
        self.query_one("#doctor", DoctorView).show(
            self.doctor_checks, about=self._doctor_subject(self._doctor_root)
        )
        self._show_doctor_findings()

    # --- selection → content ----------------------------------------------------------

    async def _show(
        self, view_id: str, factory: Callable[[], Widget] | None = None, *, counted: bool = True
    ) -> None:
        """Switch the right pane to ``view_id``, building it with ``factory`` the first time.

        ``counted``: a use of the view for the feature counts. Not one the sidebar's arrows
        open on their way past its row — browsing ten rows is not ten uses (#77). A counted
        view is one asked for, so while one side shows at a time it is the side shown, the
        keyboard in it (L2); the arrows' views open behind the sidebar.
        """
        switcher = self.content
        try:
            switcher.get_child_by_id(view_id)
        except NoMatches:
            if factory is None:
                return
            await switcher.add_content(factory(), set_current=True)
        else:
            switcher.current = view_id
        if counted:
            feature_use.record(view_feature(view_id))
            self.query_one(Panes).show_content()
        self.call_after_refresh(self._maybe_ask_sharing)  # once, after onboarding: see there

    async def on_add_project(self, event: AddProject) -> None:
        from aisquare.cli.ui.views.onboard import OnboardView

        kept = next(iter(self.content.query_children(OnboardView)), None)
        await self._show("onboard", lambda: OnboardView(id="onboard"))
        if kept is not None:
            kept.reload()  # built once and kept: a folder cloned since it was last open shows
        self.sidebar.select(None)

    async def on_clone_project(self, event: CloneProject) -> None:
        """The ``+`` ▸ *Clone from GitHub*: its view (``views.clone``), built once and kept;
        shown again, it drops the last clone's result."""
        from aisquare.cli.ui.views.clone import CloneView

        kept = next(iter(self.content.query_children(CloneView)), None)
        await self._show("clone", lambda: CloneView(id="clone"))
        if kept is not None:
            kept.shown_again()
        self.sidebar.select(None)

    async def on_repo_cloned(self, event: RepoCloned) -> None:
        """A clone worked: the folder goes to the Onboard view, which adds it and opens the
        project (``on_project_onboarded``), as *From this computer* does with a folder picked
        there; after the onboarding running there, if one is (``OnboardView.add_folder``).
        The keyboard goes with it, so the hand-on after onboarding happens too."""
        from aisquare.cli.ui.views.onboard import OnboardView

        await self.on_add_project(AddProject())
        view = next(iter(self.content.query_children(OnboardView)), None)
        if view is None:
            return
        view.query_one("#onboard-path").focus()
        view.add_folder(event.path)

    def _moved_on(self, event: ViewSelected, key: str) -> bool:
        """Whether the sidebar's highlight has left the row that posted ``event`` since it did.

        The arrows (or a click) went on to another row, whose own message is queued behind
        this one. Opened now, this row's view would be built for nothing — an agent's pane
        attaches — and shown under a highlight that is on another row.
        """
        return event.from_row and self.sidebar.selected_key != key

    async def _open_row(
        self,
        key: str,
        view_id: str,
        factory: Callable[[], Widget] | None = None,
        *,
        browsing: bool = False,
    ) -> bool:
        """Show ``view_id`` and put the sidebar's highlight on ``key``'s row; ``False`` when,
        while the view was being built, the highlight went to another row that opens a view.

        Building a view awaits its mount, and a click (or an arrow) handled meanwhile puts the
        highlight on its own row. Selecting ``key`` after the wait pulled the highlight back,
        and a view row's message, queued behind this one, then found it gone and opened
        nothing: the click was lost. That message opens its view next, so nothing more of
        this one's is done. A row that opens no view (``+``, *Spawn agent*, a group header)
        sends no message to follow: this view stays the one shown, so its open is finished —
        the caller's Doctor scope and remembered selection — under the highlight the user put
        elsewhere (the caller asks before handing anything the keyboard).

        ``browsing``: the arrows opened it in passing, which the feature counts skip.
        """
        highlight = self.sidebar.selected_key
        await self._show(view_id, factory, counted=not browsing)
        if self.sidebar.selected_key == highlight:
            self.sidebar.select(key)
            return True
        return not self.sidebar.highlight_opens_a_view()

    async def on_project_selected(self, event: ProjectSelected) -> None:
        if self._moved_on(event, f"project:{event.project_id}"):
            return
        project = self.snapshot.project(event.project_id) if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        view_id = f"project-{project.id}"
        key = f"project:{project.id}"
        if not await self._open_row(
            key, view_id, lambda: self._project_view(project, view_id), browsing=event.browsing
        ):
            return
        self.doctor_scope = project.id
        self._remember_selection(f"project:{project.id}")

    def _show_agents_named(self, named: bool) -> None:
        """Hand :attr:`agents_named` to every open Agent view and Manager tab when it changes,
        through the switcher that holds them, as the headroom read hands the usage."""
        if named == self.agents_named:
            return
        self.agents_named = named
        content = self.content
        for view in content.query(AgentView):
            view.show_named(named)
        for project_view in content.query(ProjectView):
            project_view.show_named(named)

    def _project_view(self, project: ProjectInfo, view_id: str) -> ProjectView:
        """A new Project view, handed the frame already read: its Settings tab names the
        session to attach to at once, not "no live tmux session" until the next tick
        (review of #267, 7). Not a frame whose fleet read failed open, as
        :meth:`_feed_open_views` does not push one."""
        snapshot = self.snapshot
        view = ProjectView(
            project,
            id=view_id,
            usage=self.shown_usage,
            named=self.agents_named,
            seats=self.sidebar.managers.get(project.id, ()),
            bossman_up=snapshot is not None and is_up(snapshot.agents.get(project.id, ())),
        )
        if snapshot is not None and snapshot.notices.get(project.id) is None:
            view.refresh_status(
                snapshot.agents.get(project.id, []),
                fleet_paused=project.id in snapshot.fleet_paused,
            )
        return view

    async def on_agent_selected(self, event: AgentSelected) -> None:
        """The agent's view, its pane taking the keyboard (#147) — not while the arrows pass
        over its row (:attr:`ViewSelected.browsing`): there the next ↓ is the sidebar's."""
        if self._moved_on(event, f"agent:{event.agent_id}"):
            return
        status = self.snapshot.agent(event.project_id, event.agent_id) if self.snapshot else None
        if status is None:
            self.notify("that agent is no longer listed", severity="warning", timeout=4)
            return
        view_id = f"agent-{status.agent.id}"
        key = f"agent:{status.agent.id}"
        if not await self._open_row(
            key, view_id, lambda: self._agent_view(status, view_id), browsing=event.browsing
        ):
            return
        self.doctor_scope = self._doctor_scope_of(status.agent)
        self._remember_selection(f"agent:{event.project_id}/{status.agent.id}")
        if not event.browsing and self.sidebar.selected_key == key:
            # Not when an arrow took the highlight elsewhere while the view was built: the
            # user is on the sidebar's rows, and the next arrow would type into the pane.
            view = self.content.get_child_by_id(view_id)
            show_tab = getattr(view, "show_tab", None)  # a manager's view
            if event.board and callable(show_tab):
                show_tab("board", goes_in=True)
            else:
                self._focus_pane(view_id)

    def _doctor_scope_of(self, agent: FleetAgent) -> str | None:
        """The Doctor's scope for ``agent``: its project, or ``None`` (the global checks)
        for the captain, whose board is no project (T2). Scoped to the home, the Doctor ran
        the per-project checks with ``cwd=$AISQUARE_HOME`` and armed their fixes there. A
        home added as a project (D5) holds its own agents too: theirs is that project."""
        if self._is_the_captain(agent):
            return None
        return agent.project_id

    def _is_the_captain(self, agent: FleetAgent) -> bool:
        """Whether ``agent`` is the captain's row, not merely one on the home's board: the
        home, added as a project (D5), holds its own agents beside it."""
        # Off, the frame reads no home (``_read_frame``), so no row is the home's.
        return (
            self.snapshot is not None
            and self.snapshot.is_home(agent.project_id)
            and fleet_service.is_the_captains_row(agent)
        )

    def _agent_view(self, status: FleetAgentStatus, view_id: str) -> AgentView:
        """The view for one agent's row: the captain's has its own bar (T4)."""
        if self._is_the_captain(status.agent):
            from aisquare.cli.ui.views.captain import CaptainView

            return CaptainView(status, usage=self.shown_usage, named=self.agents_named, id=view_id)
        project = self.snapshot.project(status.agent.project_id) if self.snapshot else None
        if project is not None and status.agent.role == MANAGER_ROLE:
            from aisquare.cli.ui.views.manager import ManagerView

            seat, several = self._seated(status)
            return ManagerView(
                status,
                project,
                seat,
                several=several,
                agents=self._rows_known(project.id),
                usage=self.shown_usage,
                named=self.agents_named,
                id=view_id,
            )
        usage, named = self.shown_usage, self.agents_named
        if status.agent.is_bossman:
            from aisquare.cli.ui.views.bossman import BossmanView

            return BossmanView(status, usage=usage, named=named, id=view_id)
        return AgentView(status, usage=usage, named=named, id=view_id)

    def _seated_views(self) -> list[FleetAgent]:
        """The rows of the managers whose views are open, where a project has several, or its
        last one wraps up, and of Bossman: a frame says of these that they have ended
        (:func:`_over`)."""
        return [
            view.status.agent
            for view in self.content.query_children(AgentView)
            if getattr(view, "seat", None) is not None or view.status.agent.is_bossman
        ]

    def _seated(self, status: FleetAgentStatus) -> tuple[ManagerSeat | None, bool]:
        """The seat of the manager whose row ``status`` is, and whether it is one of several."""
        seats = self.sidebar.managers.get(status.agent.project_id, ())
        seat = seat_of(seats, status)
        return seat, grouped(seats) and seat in seats

    def _own_running(self, status: FleetAgentStatus) -> int | None:
        """How many agents run of the manager whose row ``status`` is, one of several, as the
        last frame had them; ``None`` for a project's only manager, and any other agent."""
        seat, several = self._seated(status)
        if seat is None or not several:
            return None
        return running_of(self._rows_known(status.agent.project_id), seat.id)

    async def on_project_board_wanted(self, event: ProjectBoardWanted) -> None:
        """A manager's board asked for the one its project's managers share: the project's page
        on that tab, whichever it was left on, and the keyboard there."""
        await self.on_project_selected(ProjectSelected(event.project_id))
        view = self.current_view()
        if isinstance(view, ProjectView) and view.project.id == event.project_id:
            view.active = "tab-board"
            board = next(iter(view.query(BoardPanel)), None)
            if board is not None:
                self.call_after_refresh(self._focus_board, board)

    def _focus_board(self, board: BoardPanel) -> None:
        """The keyboard to ``board``, unless its page has gone meanwhile: on that page's own
        screen, as a dialog may be up by now, whose keyboard this is not."""
        if whole(board):
            board.screen.set_focus(board.takes_keys())

    def on_add_manager(self, event: AddManager) -> None:
        """*Add manager* on a project's page or in its card's menu: the dialog."""
        project = self.snapshot.project(event.project_id) if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        listed = self.snapshot.agents.get(project.id, []) if self.snapshot else []
        seats = self.sidebar.managers.get(project.id, ())
        unread = self.snapshot.notices.get(project.id) if self.snapshot else None
        if unread is not None and not seats:  # nobody is listed: that is not "it has none"
            self.notify(unread, title="no manager added", severity="warning", timeout=6)
            return
        if not seats and not any(status.agent.is_manager for status in listed):
            # Its first has the whole project: the Spawn dialog, which opens on that role.
            self.notify("start the project's first manager, then add another", timeout=6)
            self.post_message(SpawnAgent(project.id))
            return

        def down(names: Iterable[str]) -> list[str]:
            """Which of the managers ``names`` do not run, as the newest frame has them."""
            frame = self.snapshot
            if frame is None or project.id in frame.notices or project.id not in frame.agents:
                return []  # not read: nobody is said to be down
            up = {
                row.agent.label
                for row in frame.agents[project.id]
                if row.agent.is_manager
                and row.state in fleet_service.PROCESS_STATES
                and not row.held
            }
            return [name for name in names if name not in up]

        def add(new: NewManager, press: fleet_service.PersonsPress) -> fleet_service.SpawnReceipt:
            source = new.split_from
            if source is not None and not new.brief and down([source]):
                raise fleet_service.FleetError(f"{cannot_write(source)}: write one here")
            return fleet_service.add_manager(
                project,
                new.name,
                new.work,
                brief=new.brief or None,
                split_from=new.split_from,
                press=press,
            )

        # A project's only manager has no board of its own yet: it is the one to split off from.
        if not seats:
            only = next(status.agent.label for status in listed if status.agent.is_manager)
            seats = (ManagerSeat(only, only),)
        name = project_service.display_name(project)
        self.push_screen(
            AddManagerScreen(name, seats, add, splits=True, down=down(seat.id for seat in seats)),
            callback=self.spawn_finished,
        )

    def _of_a_manager(
        self,
        worker: str,
        about: tuple[str, str, str],
        ask: Callable[[], _Answer],
        then: Callable[[_Answer], None],
        refused: str,
        doing: str | None = None,
    ) -> None:
        """``ask`` the service in the thread worker ``worker``, which Update and Quit wait for
        by that name, ``then`` say what it answered. A refusal is a warning titled ``refused``,
        and the frame is read again: one that came too late says that a manager has gone;
        ``doing`` is on screen for as long as it takes. A second press while the same is being
        asked ``about`` the same manager does nothing."""
        if any(asked.about == about for asked in self._manager_asks.values()):
            return
        toast = Notification(doing, timeout=STOPPING_TOAST_CAP) if doing is not None else None
        if toast is not None:
            self.post_message(Notify(toast))
        running = self.run_worker(ask, name=worker, group=worker, thread=True, exit_on_error=False)
        self._manager_asks[running] = _ManagerAsk(about, then, refused, toast)

    def _manager_answered(self, event: Worker.StateChanged) -> None:
        """What :meth:`_of_a_manager` asked is answered, or refused in the service's words."""
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return
        asked = self._manager_asks.pop(event.worker)
        if asked.toast is not None:
            self._unnotify(asked.toast)
        if event.state is WorkerState.SUCCESS:
            asked.then(event.worker.result)
        elif event.worker.error is not None:
            from aisquare.cli.ui.stop import refusal

            why = refusal(event.worker.error)
            self.notify(why, title=asked.refused, severity="warning", timeout=10, markup=False)
            self.refresh_data()

    def on_carry_on(self, event: CarryOn) -> None:
        """*Carry on* in the bar of a manager that wraps up: its wrap-up is taken back."""
        project = self.snapshot.project(event.project_id) if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        name = event.manager

        def told(answer: fleet_service.CarriedOn) -> None:
            called = names.labelled(name, "manager")
            said = f"{called} carries on" if answer else f"{called} was not wrapping up any more"
            self.notify(said, timeout=6, markup=False)
            if answer.said:  # which of its agents were stopped by then, and what brings them back
                self.notify(answer.said, title=name, severity="warning", timeout=12, markup=False)
            self.refresh_data()

        self._of_a_manager(
            MANAGER_WORKER,
            (project.id, name, "carry on"),
            lambda: fleet_service.carry_on(project, name),
            told,
            f"{name} does not carry on",
        )

    def _wrap_up(self, project: ProjectInfo, name: str) -> None:
        """*Wrap up*: the manager finishes what it has, and rlx quits it once it has."""

        def told(answer: fleet_service.WrappingUp) -> None:
            called = names.labelled(name, "manager")
            said = f"{called} is wrapping up. It quits by itself when it has finished."
            self.notify(said, timeout=8, markup=False)
            if answer.waits:
                self.notify(answer.waits, title=name, severity="warning", timeout=8, markup=False)
            self.refresh_data()

        self._of_a_manager(
            MANAGER_WORKER,
            (project.id, name, "wrap up"),
            lambda: fleet_service.wrap_up(project, name),
            told,
            f"{name} is not wrapping up",
        )

    def _stop_with_its_agents(self, project: ProjectInfo, name: str) -> None:
        """*Stop now*: the manager and its running agents, their conversations kept."""
        called = names.labelled(name, "manager")

        def stopped(answer: fleet_service.StoppedManager) -> None:
            from aisquare.cli.ui.stop import warn_release_failed

            for receipt in answer.receipts:
                warn_release_failed(self, receipt)
            for label, why in answer.failed:
                self.notify(
                    why, title=f"{label} not stopped", severity="warning", timeout=10, markup=False
                )
            ended = [receipt.agent for receipt in answer.receipts]
            itself = next((agent for agent in ended if agent.is_manager), None)
            if not ended:
                self.refresh_data()
            elif itself is None:  # it had stopped before, and they ran on
                said = f"✓ stopped {counted(len(ended), 'agent')} of {called}"
                self.stop_finished(ended[0], said=said)
            else:
                agents = f" and {counted(len(ended) - 1, 'agent')}" if ended[1:] else ""
                self.stop_finished(itself, said=f"✓ stopped {called}{agents}")

        self._of_a_manager(
            MANAGER_WORKER,
            (project.id, name, "stop"),
            lambda: fleet_service.stop_manager(project, name),
            stopped,
            f"{name} not stopped",
            doing=f"stopping {called}, and its agents if any run …",
        )

    def on_stop_gone(self, event: StopGone) -> None:
        """*Stop now* on the project board, for a manager that has no row to stop it by, or
        *Remove*, for one with a row and nothing else left."""
        project = self.snapshot.project(event.project_id) if self.snapshot else None
        seats = self.sidebar.managers.get(event.project_id, ())
        seat = next((each for each in seats if each.id == event.manager), None)
        if project is None or seat is None:
            self.notify("that manager is no longer listed", severity="warning", timeout=4)
            return
        rows = self.snapshot.agents.get(project.id, []) if self.snapshot else []
        listed = (row for row in rows if row.agent.is_manager and row.agent.label == seat.name)
        self._ask_how_to_stop(project, next(listed, None) if seat.stopped else None, seat, ask=True)

    def on_manager_board_wanted(self, event: ManagerBoardWanted) -> None:
        """*Board* on the line of a manager that is not running: its view's, while it has a row
        in the sidebar, else the board alone, which offers what the line does."""
        rows = self.snapshot.agents.get(event.project_id, []) if self.snapshot else []
        for row in rows:
            if row.agent.is_manager and row.agent.label == event.manager:
                self.post_message(AgentSelected(event.project_id, row.agent.id, board=True))
                return
        project = self.snapshot.project(event.project_id) if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        from aisquare.cli.ui.stopped_board import StoppedBoardScreen

        seats = self.sidebar.managers.get(event.project_id, ())

        def asked(answer: Message | None) -> None:
            if answer is not None:
                self.post_message(answer)

        self.push_screen(
            StoppedBoardScreen(
                project,
                event.manager,
                seats,
                self._rows_known(event.project_id),
                refresh_seconds=self.refresh_seconds,
            ),
            asked,
        )

    def on_start_again(self, event: StartAgain) -> None:
        """*Start again* on the project board, for a manager that has stopped: the restart its
        menu has while it has a row, its conversation with it."""
        project_id, name = event.project_id, event.manager
        called = names.labelled(name, "manager")

        lost = next(  # one whose window is gone has not ended, for the store
            (
                row.agent
                for row in self._rows_known(project_id)
                if row.agent.is_manager and row.agent.label == name and row.state == "lost"
            ),
            None,
        )

        def found(agent: FleetAgent | None) -> None:
            if agent is None:  # the line is a frame old: another start brought it back
                self.notify(f"{called} is not stopped any more", timeout=6, markup=False)
                self.refresh_data()
                return
            self.notify(f"starting {called} …", timeout=4, markup=False)
            self._menu_start(agent, RESTART)

        self._of_a_manager(
            MANAGER_LOOK_WORKER,
            (project_id, name, "start"),
            lambda: managers_service.gone_row(project_id, name) or lost,
            found,
            f"{name} not started",
        )

    def _ask_how_to_stop(
        self,
        project: ProjectInfo,
        status: FleetAgentStatus | None,
        seat: ManagerSeat,
        *,
        ask: bool,
    ) -> None:
        """Stop on one of several managers, or on the last one while it wraps up: with agents
        of its running, or open tasks on its board, *Wrap up* or *Stop now*, whatever *Don't ask
        again* says of a plain stop: this is a choice, not a confirmation. With neither, the
        stop every other agent has. ``status`` is ``None`` for one that is gone: its agents are
        what is left to stop."""

        def answered(choice: StopChoice | None) -> None:
            if choice == "wrap-up":
                self._wrap_up(project, seat.name)
            elif choice == "stop-now":
                self._stop_with_its_agents(project, seat.name)

        def found(leaves: fleet_service.Leaves | None) -> None:
            from aisquare.cli.ui.stop import StopAgentScreen

            if any(isinstance(s, (StopManagerScreen, StopAgentScreen)) for s in self.screen_stack):
                return  # a press more, made before the question of the first was on screen
            if leaves is not None:
                self.push_screen(StopManagerScreen(seat.name, leaves, seat.waits), answered)
            elif status is not None:
                self._ask_to_stop(project, status, ask=ask)
            else:
                called = names.labelled(seat.name, "manager")
                self.notify(f"{called} has no agent left running", timeout=6, markup=False)
                self.refresh_data()

        self._of_a_manager(
            MANAGER_LOOK_WORKER,
            (project.id, seat.name, "stop"),
            lambda: fleet_service.leaves_agents(project, seat.name),
            found,
            f"{seat.name} not stopped",
        )

    def on_captain_requested(self, event: CaptainRequested) -> None:
        """*▶ Start captain*: the captain's view when live, else the Spawn dialog preset to it.

        Decided from the frame the row was painted from, so the click does what the sidebar
        showed: a live row (``ALIVE_STATES``) opens its view, none — or one that is gone, which
        a start replaces (``brain.find`` reaps it first) — starts one.
        """
        if not self.captain_on:
            return  # the row is not there to click; nothing else may start one
        # Imported here, not at the top: the shell starts without the captain's modules.
        from aisquare.services.captain import brain
        from aisquare.services.captain import state as captain_state

        snapshot = self.snapshot
        home = snapshot.home if snapshot is not None else None
        rows = snapshot.agents.get(home.id, []) if snapshot is not None and home else []
        # By role: the home, added as a project (D5), holds its own agents beside it.
        captain = next((r for r in rows if fleet_service.is_the_captains_row(r.agent)), None)
        if captain is not None and captain.state in ALIVE_STATES:
            self.post_message(AgentSelected(captain.agent.project_id, captain.agent.id))
            return
        if home is None:
            # No home row yet (a store that never saw a captain): registering it is what
            # the start is about to do anyway, on a deliberate click.
            try:
                home = captain_state.home_project()
            except Exception as exc:
                self.notify(
                    f"could not open the captain's board: {type(exc).__name__}: {exc}",
                    severity="error",
                    timeout=8,
                    markup=False,
                )
                return
        from aisquare.cli.ui.spawn import SpawnDialog

        self.push_screen(
            SpawnDialog(
                home,
                role=fleet_service.CAPTAIN_ROLE,
                persona=brain.PERSONA,
                accounts=self._accounts,
            ),
            callback=self.spawn_finished,
        )

    def _focus_pane(self, view_id: str) -> None:
        """Give the agent just selected the keyboard (#147): its pane, or what shows in the
        pane's place, a manager's board.

        Selecting a row showed the pane and left focus in the sidebar, where the
        app's bindings are live: a sentence typed at what looked like Claude Code
        quit the UI on its first ``q``. The pane takes focus once the frame that
        shows it has been drawn — a view mounted this instant has no size to
        focus into yet — and ``F12`` stays the deliberate way back.
        """
        try:
            view = self.content.get_child_by_id(view_id)
        except NoMatches:
            return
        if isinstance(view, AgentView):
            self.call_after_refresh(self._focus_unless_typing, view)

    def _focus_unless_typing(self, view: AgentView) -> None:
        """Focus what ``view`` shows by now — unless an in-place field holds the keys. A
        double-click's second click lands while the first one's view is still being shown, and
        opens a field over the agent's row (its rename): taken from it, the field closed unsaved, as
        a blur closes it (validator of #455, minor 2). Nor once ``view`` has gone."""
        if isinstance(self.focused, InPlaceField) or not whole(view):
            return
        if any(row.renaming for row in self.sidebar.query(AgentRow)):
            return
        view.takes_keys().focus()

    async def on_agent_restarted(self, event: AgentRestarted) -> None:
        """A restart minted a new row (#138): say so, and show it where the old one was — but
        only from the old row's own view, still on screen.

        A restart takes seconds, and by its end the user may be on another agent: the new
        row was shown, selected and focused all the same, which took the screen back to
        it, with its Stop and Restart under a pointer aimed at the other pane (user
        feedback, 2026-10-19: "it takes me back to manager 0's pane … that had destroyed
        my manager session on more than one occasion"). Anywhere else, the view, the
        sidebar's highlight, the remembered selection and the focus stay where the user
        put them; the sidebar's next frame lists the new row, and the toast names the
        project, as one ``manager`` reads like another's.

        The view that posted this asked for a frame as it did, and frames are
        read off the UI thread, so the row may not be in the snapshot yet. Then
        it is looked for again once a frame read after this one has painted,
        and the old row's view must still be the one on screen by then. A row
        still missing is reported, not invented — the next tick lists it. The
        new pane takes the keyboard, as a selected agent's does (#147): the
        Restart button that had it went with the view it was on, and focus was
        left with nobody — where the app's keys are live, so a ``q`` typed at
        the restarted agent quit the UI.
        """
        receipt = event.receipt
        started = event.agent
        project = self.snapshot.project(started.project_id) if self.snapshot else None
        named = agent_name(names.shown_as(started), project)
        if event.moved_to is None and isinstance(receipt, fleet_service.RestartReceipt):
            said = f"✓ {restart_word(receipt)} {named} — {receipt.how}"
        else:
            said = event.headline(named)  # a Move's, said once (#14)
        self.notify(said, timeout=6, markup=False)
        for note in receipt.notes:
            self.notify(note, severity="warning", timeout=8, markup=False)
        await self._show_restarted(event, read_again=True)

    async def _show_restarted(self, event: AgentRestarted, *, read_again: bool) -> None:
        """Show the row a restart started, from its old row's view (:meth:`on_agent_restarted`)."""
        started = event.agent
        view = self.current_view()
        if not (isinstance(view, AgentView) and view.status.agent.id == event.replaced.id):
            return  # the user is elsewhere: nothing of theirs moves
        status = self.snapshot.agent(started.project_id, started.id) if self.snapshot else None
        if status is None and read_again:
            self.refresh_data(then=lambda: self._show_restarted(event, read_again=False))
            return
        if status is None:
            receipt = event.receipt
            done = (
                restart_word(receipt)
                if isinstance(receipt, fleet_service.RestartReceipt)
                else "moved"  # a Move's switch (#14)
            )
            self.notify(
                f"{names.shown_as(started)} {done} — its row appears on the next refresh",
                timeout=5,
                markup=False,
            )
            return
        view_id = f"agent-{status.agent.id}"
        await self._show(view_id, lambda: self._agent_view(status, view_id))
        self.sidebar.select(f"agent:{status.agent.id}")
        self.doctor_scope = self._doctor_scope_of(status.agent)
        self._remember_selection(f"agent:{started.project_id}/{status.agent.id}")
        self._focus_pane(view_id)

    # --- groups, pins and order (#140) -------------------------------------------------

    def _layout(self, what: Callable[[ContextStore], project_groups.UndoEntry], said: str) -> bool:
        """Apply one gesture through the service, remember its way back, repaint, say so;
        whether it was applied."""
        try:
            with store_session() as store:
                entry = what(store)
        except KeyError as exc:
            self.notify(f"nothing to do: {exc.args[0]!r} is gone", severity="warning", timeout=4)
            return False
        except ValueError as exc:
            self.notify(str(exc), severity="error", timeout=6, markup=False)
            return False
        except Exception as exc:  # the store said no: the frame stands, the gesture is lost
            self.notify(f"could not {said}: {exc}", severity="error", timeout=6, markup=False)
            return False
        if entry.projects or entry.groups:
            # A gesture that touched no row ("nothing to move": a step at an end,
            # a pinned row) is no step back — `u` would undo nothing and say it did.
            self._undo.append(entry)
            del self._undo[:-UNDO_DEPTH]
        self.refresh_data()
        return True

    def on_move_row(self, event: MoveRow) -> None:
        # One step is one row ON SCREEN: the captured rows count only while `a` shows them,
        # and none the active-only filter hides counts.
        if event.kind == "group":
            groups = self.sidebar.hidden_groups
            self._layout(
                lambda s: project_groups.step_group(s, event.ident, event.delta, hidden=groups),
                "move",
            )
        else:
            shown = self._listing_captured()
            hidden = self.sidebar.hidden_projects
            self._layout(
                lambda s: project_groups.step(
                    s, event.ident, event.delta, all=shown, hidden=hidden
                ),
                "move",
            )

    def on_toggle_pin(self, event: TogglePin) -> None:
        def flip(store: ContextStore) -> project_groups.UndoEntry:
            if event.kind == "group":
                group = store.get_project_group(event.ident)
                if group is None:
                    raise KeyError(event.ident)
                return project_groups.pin_group(store, event.ident, group.pinned_at is None)
            project = store.update_project_layout(event.ident)
            return project_groups.pin(store, event.ident, project.pinned_at is None)

        self._layout(flip, "pin")

    def on_toggle_collapse(self, event: ToggleCollapse) -> None:
        def fold(store: ContextStore) -> project_groups.UndoEntry:
            group = store.get_project_group(event.group_id)
            if group is None:
                raise KeyError(event.group_id)
            return project_groups.set_collapsed(store, event.group_id, not group.collapsed)

        self._layout(fold, "fold")

    def on_drop_project(self, event: DropProject) -> None:
        ids = list(event.project_ids)

        def drop(store: ContextStore) -> project_groups.UndoEntry:
            entry = project_groups.UndoEntry(f"move {len(ids)} project(s)")
            before = event.before
            # One gesture, one transaction, as the service's own changes are: a move
            # the store refuses part-way leaves the moves before it undone too, so no
            # part of the drop lands without its entry (review of #203).
            with store.layout_change():
                for project_id in ids:
                    part = project_groups.move_project(
                        store, project_id, to=event.scope or project_groups.TOP, before=before
                    )
                    for pid, layout in part.projects.items():
                        entry.projects.setdefault(pid, layout)
            return entry

        self._layout(drop, "move")
        self.sidebar.action_clear_marks()

    def on_drop_group(self, event: DropGroup) -> None:
        self._layout(
            lambda s: project_groups.move_group(s, event.group_id, before=event.before), "move"
        )

    def on_group_projects(self, event: GroupProjects) -> None:
        """``g`` / ``shift+g``: the picker, then the move it chose."""
        ids = list(event.project_ids)
        try:
            with store_session() as store:
                groups = [g for g in store.project_groups()]
        except Exception as exc:
            self.notify(f"could not read the groups: {exc}", severity="error", markup=False)
            return

        def chosen(choice: str | None) -> None:
            if choice is None:
                return
            if choice == "ungroup":
                self._layout(lambda s: project_groups.remove_from_group(s, ids), "ungroup")
            elif choice.startswith("new:"):
                name = choice[4:]
                self._layout(lambda s: project_groups.create_group(s, name, ids)[1], "group")
            elif choice.startswith("group:"):
                gid = choice[6:]
                self._layout(lambda s: project_groups.add_to_group(s, gid, ids), "group")
            self.sidebar.action_clear_marks()

        self.push_screen(GroupPicker(groups, len(ids)), chosen)

    def on_open_group_menu(self, event: OpenGroupMenu) -> None:
        """⋯, ``.`` or a right-click on a group's header (#39): its menu, then what was chosen,
        each through the gesture's own handler, onto the one undo stack."""
        group_id, name = event.group.id, event.group.name

        def chosen(choice: str | None) -> None:
            if choice == RENAME:
                # Once the menu has gone: closing it hands the focus back to the sidebar.
                self.call_after_refresh(self.sidebar.open_group_rename, group_id)
            elif choice == PIN:
                self.on_toggle_pin(TogglePin("group", group_id))
            elif choice == COLLAPSE:
                self.on_toggle_collapse(ToggleCollapse(group_id))
            elif choice in (MOVE_UP, MOVE_DOWN):
                self.on_move_row(MoveRow("group", group_id, -1 if choice == MOVE_UP else 1))
            elif choice == DELETE and self._layout(
                lambda s: project_groups.delete_group(s, group_id), "delete the group"
            ):
                self.notify(f"Deleted group {name} · Undo: {UNDO_SAID}", timeout=6, markup=False)

        menu = GroupMenu(event.group, event.anchor, count=event.count, up=event.up, down=event.down)
        self.push_screen(menu, chosen)

    def on_rename_group(self, event: RenameGroup) -> None:
        """A group header's name field was saved (#39). A name another shell took since the
        frame was read is refused in the sidebar's words (``group_name_refusal``, asked of the
        store's groups now), and the field opens again with what was typed."""

        def rename(store: ContextStore) -> project_groups.UndoEntry:
            refusal = group_name_refusal(event.typed, event.group_id, store.project_groups())
            if refusal is not None:
                raise ValueError(f"not renamed: {refusal}")
            return project_groups.rename_group(store, event.group_id, event.typed)

        if not self._layout(rename, "rename"):
            self.sidebar.open_group_rename(event.group_id, event.typed)

    def on_undo_layout(self, event: UndoLayout) -> None:
        if not self._undo:
            self.notify("nothing to undo", timeout=3)
            return
        entry = self._undo.pop()
        try:
            with store_session() as store:
                done = project_groups.undo(store, entry)
        except Exception as exc:
            # Back on the stack: an undo is one transaction (`project_groups.undo`), so
            # one the store refused changed nothing, and popped for good it was the way
            # back lost with nothing done — `u` again said "nothing to undo" (review of #203).
            self._undo.append(entry)
            self.notify(f"could not undo: {exc}", severity="error", markup=False)
            return
        self.refresh_data()
        self.notify(f"undid: {done}", timeout=4, markup=False)

    # --- a card's name and menu ------------------------------------------------------------

    def on_rename_project(self, event: RenameProject) -> None:
        """A card's name field was saved: write the nickname, then the codename its name
        gives, as ``aisquare project rename``.

        The nickname on this thread, as every sidebar gesture's write is (:meth:`_layout`):
        one row, and the card already says the new name. A refusal says why and reopens the
        field with what was typed, to correct. The codename and the tmux session in a
        worker (:meth:`_follow_name`): it asks tmux and writes the boards, and the UI never
        waits on either.
        """
        project = self.snapshot.project(event.project_id) if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        try:
            renamed = project_service.set_nickname(project, event.typed)
        except KeyError:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            self.refresh_data()
            return
        except Exception as exc:  # too long, a control character, or the store said no
            self.notify(f"not renamed: {exc}", severity="error", timeout=6, markup=False)
            self.refresh_data()  # the card says the stored name again
            self.sidebar.open_rename(project.id, event.typed)
            return
        self.post_message(ProjectRenamed(renamed))
        self._follow_name(renamed)

    def _follow_name(self, project: ProjectInfo) -> None:
        """The codename half of a card's rename, off the UI thread (:func:`fleet.follow_name`);
        :meth:`_codename_followed` says what it did. Per project and never ``exclusive``: a
        cancelled worker's thread runs on regardless, and its answer would go unsaid."""
        before = project.codename

        def follow() -> _CodenameFollowed:
            notes: list[str] = []
            after = fleet_service.follow_name(project, notes=notes)
            works = bool(before) and fleet_service.old_codename_works(after.id, before or "")
            return _CodenameFollowed(before, after, notes, works)

        self.run_worker(
            follow,
            name=PROJECT_CODENAME_WORKER,
            group=f"{PROJECT_CODENAME_WORKER}:{project.id}",
            thread=True,
            exit_on_error=False,
        )

    def _codename_followed(self, event: Worker.StateChanged) -> None:
        """A toast naming the codename a card's rename gave (and the old one that still
        works), a warning for each note; a failure says the nickname stands and why the
        codename did not follow it."""
        if event.state is WorkerState.ERROR:
            self.notify(
                f"the name is saved, but the fleet codename was not changed: {event.worker.error}",
                severity="warning",
                timeout=8,
                markup=False,
            )
            return
        result = event.worker.result
        if event.state is not WorkerState.SUCCESS or not isinstance(result, _CodenameFollowed):
            return
        after = result.after
        if after.codename is not None and after.codename != result.before:
            # The new codename, and the old one it replaced; the tmux session and the
            # `--project` spellings are the shell's to know, not asq's to say (R13).
            was = f" — was {result.before}" if result.before else ""
            self.notify(
                f"✓ {project_service.display_name(after)} · fleet codename {after.codename}{was}",
                timeout=8,
                markup=False,
            )
            self.post_message(ProjectRenamed(after))
        elif after.codename is not None and not result.notes:
            self.notify(
                f"✓ {project_service.display_name(after)} · fleet codename {after.codename}",
                timeout=5,
                markup=False,
            )
        for note in result.notes:
            self.notify(note, severity="warning", timeout=10, markup=False)

    def on_rename_agent(self, event: RenameAgent) -> None:
        """An agent row's name field was saved: ``fleet relabel``, off the UI thread.

        The rename also asks tmux to rename the agent's window, which may wait on a busy
        server, so it runs in a worker (:data:`AGENT_RENAME_WORKER`), never on this thread. The
        row shows the old label until the frame after it lands.
        """
        project = self.snapshot.project(event.project_id) if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        target, label, typed = project, event.label, event.typed
        worker = self.run_worker(
            lambda: fleet_service.relabel(target, label, typed, actor="user"),
            name=AGENT_RENAME_WORKER,
            group=AGENT_RENAME_WORKER,
            thread=True,
            exit_on_error=False,  # a refusal is an answer to show, not a crash
        )
        # Before the worker can report: its state change is handled on this thread.
        self._relabels[worker] = event

    def _agent_renamed(self, event: Worker.StateChanged) -> None:
        """Say what the agent is called now, or why not, and reopen the field with what was
        typed on a refusal, to correct."""
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return
        asked = self._relabels.pop(event.worker, None)
        result = event.worker.result
        if event.state is WorkerState.SUCCESS and isinstance(result, fleet_service.RelabelReceipt):
            said = "\n".join([result.said, *result.notes])
            self.notify(said, title="renamed", timeout=8, markup=False)
        elif event.state is WorkerState.ERROR:
            error = event.worker.error
            self.notify(
                _why_unread(error) if error is not None else "the rename did not finish",
                title="not renamed",
                severity="error",
                timeout=8,
                markup=False,
            )
            if asked is not None:
                self.sidebar.open_agent_rename(asked.agent_id, asked.typed)
        self.refresh_data()

    def on_project_renamed(self, event: ProjectRenamed) -> None:
        """A nickname was written — a card, its menu, a Settings tab: every name says it now."""
        self.refresh_data()

    def on_open_project_menu(self, event: OpenProjectMenu) -> None:
        """⋯, ``.`` or a right-click on a card: its menu, then what was chosen in it."""
        project = self.snapshot.project(event.project_id) if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        project_id = project.id

        def chosen(choice: str | None) -> None:
            if choice == RENAME:
                # Once the menu has gone: closing it hands the focus back to the sidebar.
                self.call_after_refresh(self.sidebar.open_rename, project_id)
            elif choice == PIN:
                self.on_toggle_pin(TogglePin("project", project_id))
            elif choice == SETTINGS:
                self.call_later(self._open_settings, project_id)
            elif choice in (PAUSE, RESUME):
                self.post_message(BulkAsked("pause" if choice == PAUSE else "resume", project_id))
            elif choice == ADD_MANAGER:
                self.post_message(AddManager(project_id))
            elif choice == FRESH:
                self.post_message(StartFresh(project_id))
            elif choice == REMOVE:  # pressed twice in the menu, which asked in place
                self._remove_project(project_id)

        agents = self.snapshot.agents.get(project_id) if self.snapshot else None
        signal_on = self.snapshot is not None and project_id in self.snapshot.fleet_paused
        can = applicable(agents, fleet_paused=signal_on)
        self.push_screen(ProjectMenu(project, event.anchor, can), chosen)

    def on_open_agent_menu(self, event: OpenAgentMenu) -> None:
        """⋯, ``.`` or a right-click on an agent's row (R17): its menu, then what was chosen.

        Pause, Resume and Restart are the header's own presses when the agent's view is open
        (``AgentView.act``: its box, its worker, its greyed buttons); with no view, the same
        box and the same service call, pinned to the row, run here. Stop is the shell's Stop,
        as the header's and ``x`` are; Rename is the row's own field."""
        status = self.snapshot.agent(event.project_id, event.agent_id) if self.snapshot else None
        if status is None:
            self.notify("that agent is no longer listed", severity="warning", timeout=4)
            return
        from aisquare.cli.ui.agent_menu import RENAME as AGENT_RENAME
        from aisquare.cli.ui.agent_menu import RESUME as AGENT_RESUME
        from aisquare.cli.ui.agent_menu import AgentMenu

        project_id, agent_id = event.project_id, event.agent_id
        refusal = rename_refusal_words(status.agent)

        def chosen(choice: str | None) -> None:
            if choice == AGENT_RENAME:
                # Once the menu has gone: closing it hands the focus back to the sidebar.
                self.call_after_refresh(self._rename_from_menu, agent_id)
            elif choice == STOP:
                self.post_message(StopAgent(project_id, agent_id))
            elif choice in (AGENT_PAUSE, AGENT_RESUME, RESTART):
                self._agent_action(status, choice)
            elif choice is not None:  # a limited agent's Move or Wait (#14)
                from aisquare.cli.ui.views.agent import from_menu

                from_menu(self, status, choice, menu.offer)

        menu = AgentMenu(
            status,
            event.anchor,
            pausable=pausable(status),
            rename_refusal=refusal,
            # With an agent of its running, Stop asks about those (``_ask_how_to_stop``).
            removes=only_removes(status) and not self._own_running(status),
        )
        self.push_screen(menu, chosen)

    def on_restart_unlisted(self, event: RestartUnlisted) -> None:
        """*Restart…* on a project's page, of a manager that runs in a window these files know
        nothing of: as its row's menu restarts it."""
        self._agent_action(event.status, RESTART)

    def _rename_from_menu(self, agent_id: str) -> None:
        refusal = self.sidebar.open_agent_rename(agent_id)
        if refusal is not None:
            self.notify(f"not renamed: {refusal}", severity="warning", timeout=6, markup=False)

    def _agent_action(self, status: FleetAgentStatus, kind: str) -> None:
        """An agent menu's Pause, Resume or Restart: the open view's own press, or the same
        box and call run here."""
        agent = status.agent
        view = open_view(self.content, agent.id)
        if view is not None:
            view.act(kind)
            return
        from aisquare.cli.ui.agent_menu import RESUME as AGENT_RESUME

        if kind == AGENT_RESUME:
            self._menu_start(agent, AGENT_RESUME)
        elif kind == AGENT_PAUSE:
            pause_box: ConfirmActionScreen[bool] = ConfirmActionScreen(
                AGENT_PAUSE, pause_question(status, self._own_running(status))
            )
            ask_first(self, pause_box, lambda: self._menu_start(agent, AGENT_PAUSE))
        elif kind == RESTART:
            restart_box: ConfirmActionScreen[bool] = ConfirmActionScreen(
                RESTART, restart_question(status), always=status.runs_unlisted
            )
            press = restart_press(status)
            ask_first(self, restart_box, lambda: self._menu_start(agent, RESTART, press=press))

    def _menu_start(
        self, agent: FleetAgent, kind: str, *, press: fleet_service.PersonsPress | None = None
    ) -> None:
        """One pause or restart of ``agent`` at a time from its menu: a second press while the
        first runs does nothing. ``press``: a *Spawn anyway* over the hold of a restart (AD1)."""
        if agent.id in {row.id for row in self._menu_actions.values()}:
            return
        group = f"agent-menu-{agent.id}"
        worker = (
            start_pause(self, agent, group=group)
            if kind == AGENT_PAUSE
            else start_restart(self, agent, group=group, press=press)
        )
        self._menu_actions[worker] = agent

    def restarting_pane(self, server: TmuxServer | None, pane_id: str | None) -> bool:
        """Whether a restart or a pause an agent's menu started here (no view of it open: a
        project's Manager tab may show it) is stopping the agent at ``pane_id`` on ``server``:
        that pane then says nothing of going (``TerminalPane._replaced_by_restart``)."""
        return any(
            worker.name in (PAUSE_WORKER, RESTART_WORKER)
            and not worker.is_finished
            and agent.pane_id == pane_id
            and server is not None
            and agent.tmux_socket == server.socket
            for worker, agent in self._menu_actions.items()
        )

    def _menu_action_answered(self, event: Worker.StateChanged) -> None:
        """A pause or restart an agent's menu started here answered: toasted as the header's
        are, the restart through :class:`AgentRestarted`, and the frame read again."""
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return
        agent = self._menu_actions.pop(event.worker, None)
        if agent is None or event.state is WorkerState.CANCELLED:
            return
        if event.worker.name == PAUSE_WORKER:
            said_paused(self, agent, event)
        elif event.state is WorkerState.ERROR:
            if not said_held_restart(
                self,
                agent,
                event.worker.error,
                lambda press: self._menu_start(agent, RESTART, press=press),
            ):
                self.notify(
                    f"could not restart {agent.label}: {event.worker.error}",
                    severity="error",
                    timeout=8,
                    markup=False,
                )
        elif isinstance(event.worker.result, fleet_service.RestartReceipt):
            self.post_message(AgentRestarted(event.worker.result))
        self.refresh_data()

    def on_bulk_asked(self, event: BulkAsked) -> None:
        """*Pause agents…* / *Resume agents…*, from a card's menu or a Settings tab: ask
        (:class:`ConfirmBulk`, which reads that project's agents), then ``fleet pause`` or
        ``fleet resume`` of the project on what it showed, off the UI thread, a toast per agent
        as it is done and one that sums it up — Settings ▸ Fleet's, for one project. Never
        beside another restart, stop, pause or resume of many agents, the *Quit…* menu's
        included (``fleet_bulk.may_not_start``)."""
        project = self.snapshot.project(event.project_id) if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        if may_not_start(self):
            return
        action, target = event.action, project

        def confirmed(plan: fleet_service.BulkPlan | None) -> None:
            if plan is None or not plan.acts or may_not_start(self):
                return
            # A resume is a person's press, for the question about the project's own code.
            press = fleet_service.PersonsPress(via=RESUME_VIA) if action == "resume" else None
            self._run_bulk(target, plan, press)

        self.push_screen(ConfirmBulk(action, project), confirmed)

    def _run_bulk(
        self,
        project: ProjectInfo,
        plan: fleet_service.BulkPlan,
        press: fleet_service.PersonsPress | None,
    ) -> None:
        """A card's pause or resume of ``project``'s agents, on the plan its dialog showed."""
        action = plan.action

        def tell(receipt: fleet_service.BulkReceipt) -> None:
            with contextlib.suppress(Exception):  # a toast lost as asq quits, not an agent
                self.call_from_thread(agent_toast, self, receipt, action)

        self._bulk_action, self._bulk_of = action, (project, plan)
        self.run_worker(
            lambda: fleet_service.bulk(
                action,
                managers_only=plan.managers_only,
                shown=plan,
                on_receipt=tell,
                projects=[project],
                press=press,
            ),
            name=BULK_WORKER,
            group=BULK_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _bulk_done(self, event: Worker.StateChanged) -> None:
        """A card's pause or resume is done: its summary, and the frame read again. A resume
        that waits for the person's answer about the project's own code asks it, and goes on."""
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return
        report_toast(self, event, self._bulk_action)
        self.refresh_data()
        report = event.worker.result
        if self._bulk_of is not None and isinstance(report, fleet_service.BulkReport):
            project, plan = self._bulk_of
            ask_and_start_the_rest(
                self, report, plan, lambda rest, press: self._run_bulk(project, rest, press)
            )

    def on_start_fresh(self, event: StartFresh) -> None:
        """*Start fresh…*, from a card's menu or a Settings tab: ask (:class:`ConfirmFresh`,
        which reads the plan), then :meth:`_start_fresh` with what was chosen."""
        project = self.snapshot.project(event.project_id) if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        if self._fresh_running(project):
            return

        def chosen(choice: FreshChoice | None) -> None:
            if choice is not None:
                self._start_fresh(choice)

        self.push_screen(ConfirmFresh(project, self._fresh_asked.pop(project.id, None)), chosen)

    def _start_fresh(self, choice: FreshChoice) -> None:
        """*Start fresh…*, confirmed: ``services.fresh.start_fresh``, off the UI thread. It
        plans again before it acts, so a refusal found since (a hub's reader started, work
        nobody agreed to discard) is a toast, with nothing cleared."""
        project = self.snapshot.project(choice.project_id) if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        if self._fresh_running(project):
            return
        target = project
        self._fresh_choices[target.id] = choice
        self.run_worker(
            lambda: fresh_service.start_fresh(
                target,
                memory=choice.memory,
                prompts=choice.prompts,
                branches=choice.branches,
                discard=choice.discard,
            ),
            name=PROJECT_FRESH_WORKER,
            group=_fresh_group(target.id),
            thread=True,
            exit_on_error=False,
        )

    def _fresh_running(self, project: ProjectInfo) -> bool:
        """Whether a Start fresh of ``project`` is still running, said when it is: a second
        run beside it would stop what the first just spawned, and both would start a manager.
        Refused here, at the menu, the Settings button and the confirmation alike: this is
        the guard. The worker is not ``exclusive``, which guards nothing: it cancels the run
        in flight, whose thread goes on regardless, and drops its report (review of #429,
        round 2)."""
        group = _fresh_group(project.id)
        if not any(worker.group == group and not worker.is_finished for worker in self.workers):
            return False
        self.notify(
            f"{project_service.display_name(project)} is starting fresh already — wait for it "
            "to finish",
            severity="warning",
            timeout=6,
            markup=False,
        )
        return True

    def _project_freshened(self, event: Worker.StateChanged) -> None:
        """What a Start fresh did: a toast of what was cleared and the new manager, a warning
        for what was kept or refused; then the sidebar, and the project's board, read again."""
        result = event.worker.result
        if event.state is WorkerState.SUCCESS and isinstance(result, FreshReport):
            name = project_service.display_name(result.project)
            cleared = ", ".join(fresh_service.cleared_words(result))
            session = (result.manager.session_id or "")[:8] if result.manager else ""
            manager = f"; a new manager started (session {session})" if result.manager else ""
            if result.sessions_killed or result.sessions_gone:
                manager = f"; its tmux session ended{manager}"
            self.notify(
                f"✓ {name} started fresh — cleared {cleared}{manager}", timeout=10, markup=False
            )
            for kept in result.kept:
                where = str(kept.path) if kept.path is not None else f"branch {kept.branch}"
                self.notify(
                    f"kept {where}: {kept.reason}", severity="warning", timeout=10, markup=False
                )
            if result.manager_error is not None:
                hint = fresh_service.manager_hint(result)
                self.notify(
                    f"no manager started: {result.manager_error} — {hint}",
                    severity="error",
                    timeout=12,
                    markup=False,
                )
            self._read_boards(result.project.id)
            self.refresh_data()
        elif event.state is WorkerState.ERROR:
            error = event.worker.error
            known = (fresh_service.FreshRefused, fresh_service.FreshIncomplete)
            found = getattr(error, "plan", None) if isinstance(error, known) else None
            if isinstance(found, FreshPlan):
                # Work found since the dialog read its plan, which nobody agreed to discard:
                # the CLI's flag means nothing here (tester-fresh-ui at 8b66e535), and the
                # dialog opens again on it (review of #429, M1).
                if isinstance(error, fresh_service.FreshIncomplete):
                    said = fresh_service.found_after_stop(
                        found, way=UNPUSHED_IN_THE_UI, limit=TOAST_PLACES, brief=True
                    )
                else:
                    said = fresh_service.unpushed_refusal(
                        found, way=UNPUSHED_IN_THE_UI, limit=TOAST_PLACES, brief=True
                    )
                self._ask_again(found.project.id)
            elif isinstance(error, known):
                said = str(error)
            else:
                said = f"could not start it fresh: {type(error).__name__}: {error}"
            self.notify(said, title="not started fresh", severity="error", timeout=12, markup=False)
            if isinstance(error, fresh_service.FreshIncomplete):
                self.refresh_data()  # its agents were stopped: the sidebar says so

    def _ask_again(self, project_id: str) -> None:
        """Open Start fresh… again for ``project_id``, its extras ticked as the run's were,
        once the run that found work nobody agreed to discard has ended."""
        choice = self._fresh_choices.get(project_id)
        if choice is not None:
            self._fresh_asked[project_id] = choice
        self.call_after_refresh(self.post_message, StartFresh(project_id))

    def _read_boards(self, project_id: str) -> None:
        """Every open board of the project, hidden ones too, starts over
        (``BoardPanel.start_over``): its feed forgets the events the reset deleted and reads
        the board from its start. Read again only past its cursor, it kept listing them."""
        for panel in self.query(BoardPanel):
            if panel.project is not None and panel.project.id == project_id:
                panel.start_over()

    async def _open_settings(self, project_id: str) -> None:
        """The menu's *Open settings*: the project's page, on its Settings tab."""
        await self.on_project_selected(ProjectSelected(project_id))
        try:
            view = self.content.get_child_by_id(f"project-{project_id}")
        except NoMatches:
            return
        if isinstance(view, ProjectView):
            view.active = "tab-settings"

    def _remove_project(self, project_id: str) -> None:
        """*Remove from fleet*, pressed twice: ``aisquare project forget``, off the UI thread.

        Refused (``ProjectBusyError``) while the project has live agents; the toast
        names them and the way out.
        """
        project = self.snapshot.project(project_id) if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        target = project
        self.run_worker(
            lambda: project_service.forget_project(target),
            name=PROJECT_REMOVE_WORKER,
            group=PROJECT_REMOVE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _project_removal(self, event: Worker.StateChanged) -> None:
        result = event.worker.result
        if event.state is WorkerState.SUCCESS and isinstance(result, ProjectForgetReport):
            removed = result.project
            self.notify(
                f"✓ {project_service.display_name(removed)} removed from the fleet — "
                "its folder and history are kept; + in the sidebar adds it back",
                timeout=8,
                markup=False,
            )
            self.call_later(self._forget_views, removed.id)
        elif event.state is WorkerState.ERROR:
            error = event.worker.error
            said = (
                str(error)
                if isinstance(error, project_service.ProjectBusyError)
                else (f"could not remove it: {type(error).__name__}: {error}")
            )
            self.notify(said, title="not removed", severity="error", timeout=12, markup=False)

    async def _forget_views(self, project_id: str) -> None:
        """A removed project leaves the screen with the frame read after its removal: its
        card, its page and its agents' panes. What was open on it moves to the next project
        in the list, else the one before it, else Welcome — the next that FRAME lists.

        Read off that frame (``refresh_data(then=)``), not the one shown: the read is off
        the UI thread, and right after ``refresh_data()`` the snapshot is still the frame
        from before the removal, which lists what someone else removed meanwhile (review
        of #272).
        """
        order = [card.project.id for card in self.sidebar.query(ProjectCard)]
        self.refresh_data(then=lambda: self._leave_forgotten(project_id, order))

    async def _leave_forgotten(self, project_id: str, order: list[str]) -> None:
        """:meth:`_forget_views` once the frame after the removal is in."""
        views = [
            view
            for view in self.content.children
            if view.id == f"project-{project_id}"
            or (isinstance(view, AgentView) and view.status.agent.project_id == project_id)
        ]
        if self.current_view() in views:
            at = order.index(project_id) if project_id in order else len(order)
            nearby = [*order[at + 1 :], *reversed(order[:at])]
            listed = [pid for pid in nearby if self.snapshot and self.snapshot.project(pid)]
            if listed:
                await self.on_project_selected(ProjectSelected(listed[0]))
            else:
                await self.action_welcome()
        await self._remove_views(views)

    def on_paste(self, event: events.Paste) -> None:
        """A paste no focused widget took (#288): into the one live pane on screen.

        Textual hands a paste to the focused widget alone, and a terminal hands a dropped
        file over as a paste, so a file dropped while the sidebar had the keyboard reached
        no agent. Here, on the main screen, it goes to the one live ``TerminalPane`` on
        screen (an agent, the manager, a sign-in), which takes the keyboard too; with none,
        or more than one, it goes nowhere and one toast says which. An input or a dialog
        keeps its own paste: it stops the event, or is a screen of its own; a text area
        takes it without stopping it, so it is named here. Nor does it go to an agent that
        took a project's Manager tab by itself (``ManagerTab.changed_hands``, NM1): it was
        meant for the one that left, and the Enter after it would send it.
        """
        log_paste(event.text, self.focused)
        if self.screen is not self.screen_stack[0]:
            return  # a dialog is open: what it did not take is not the pane's behind it
        if isinstance(self.focused, TextArea):
            return  # it took the paste; the event bubbled on all the same
        live = [
            pane
            for pane in self.screen.query(TerminalPane)
            if pane.pane_id is not None and pane.is_on_screen and not pane.hidden_away
        ]  # on screen as last drawn, and not hidden since
        if not live:
            self.notify("nothing to paste into — open an agent first", timeout=4)
            return
        if len(live) > 1:  # which one is the user's to say, not the router's to guess
            self.notify(
                f"{len(live)} panes on screen — click the one to paste into, then paste again",
                timeout=4,
            )
            return
        (pane,) = live
        tab = next((node for node in pane.ancestors if isinstance(node, ManagerTab)), None)
        if tab is not None and tab.changed_hands:
            self.notify(
                f"not pasted: {pane.label or 'another agent'} is here now — click its pane, "
                "then paste again",
                severity="warning",
                timeout=6,
                markup=False,
            )
            return
        pane.focus()
        pane.paste_text(event.text)

    def on_spawn_agent(self, event: SpawnAgent) -> None:
        """*Spawn agent*: the Spawn dialog, on the project asked for — else the open view's,
        else the first listed — with every listed project in its Project field, in the
        sidebar's order.

        The open view's when the highlight names no project: reached by the arrows, *Spawn
        agent* holds the highlight itself, and the dialog opened on the first project listed
        while the user was looking at another's view — passed over a folded group, or under
        key repeat that skipped the rows between (review of #458).
        """
        snapshot = self.snapshot
        listed = self.sidebar.ordered_projects() or (snapshot.projects if snapshot else [])
        if event.project_id is None:
            if not listed:
                self.notify("No projects yet — press + to onboard one", timeout=4)
                return
            shown = self._shown_project_id()
            project: ProjectInfo | None = next((p for p in listed if p.id == shown), listed[0])
        else:
            project = snapshot.project(event.project_id) if snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=4)
            return
        from aisquare.cli.ui.spawn import SpawnDialog, default_role

        # Role opens on manager for a project with no active manager, else on (none) (OA7).
        self.push_screen(
            SpawnDialog(
                project,
                projects=listed,
                accounts=self._accounts,
                role_default=default_role,
                managers=self.sidebar.managers,
                manager=self.sidebar.selected_seat(),
            ),
            callback=self.spawn_finished,
        )

    def _shown_project_id(self) -> str | None:
        """The project of the view the right pane shows: a project's, or an agent's (the
        captain's is the home's, never a listed project); ``None`` for any other page."""
        view = self.current_view()
        if isinstance(view, ProjectView):
            return view.project.id
        if isinstance(view, AgentView):
            return view.status.agent.project_id
        return None

    def spawn_finished(self, receipt: fleet_service.SpawnReceipt | None) -> None:
        """The dialog closed: toast the receipt and its notes, then show the new agent.

        The Project view's Start-manager toasts, word for word. ``markup=False``
        on every one: a note can carry a path or a branch with brackets in it.
        """
        if receipt is None:
            return
        agent = receipt.agent
        # Named as a restart's toast names it: no agent id, tmux session or pane, which are
        # nobody's words but tmux's (0.10.1's exploratory test).
        project = self.snapshot.project(agent.project_id) if self.snapshot else None
        named = agent_name(names.shown_as(agent), project)
        self.notify(f"✓ spawned {named}", timeout=6, markup=False)
        for note in receipt.notes:
            self.notify(note, severity="warning", timeout=8, markup=False)
        # Selected off a frame read after the spawn (``refresh_data(then=)``): the read is
        # off the UI thread, and the frame shown has no row for the new agent yet.
        here = self.content.current
        self.refresh_data(then=lambda: self._show_spawned(agent, here))

    def _show_spawned(self, agent: FleetAgent, here: str | None) -> None:
        """Open the agent a spawn started, off the frame read after it (:meth:`spawn_finished`).

        Not once the user has gone elsewhere: ``here`` is what showed at the spawn, and a
        read that hung for seconds moved the view and the focus off where they went, as
        :meth:`_show_restarted` never did (review of #272, m2). A frame without its row
        says it comes on the next refresh, as a restart's does: that read found the store
        unreadable, or the captain's read failed on the first frame that would have had
        its home, and "that agent is no longer listed" was said of an agent that runs
        (m1, m3).
        """
        if self.content.current != here:
            return  # the user is elsewhere: nothing of theirs moves
        if self.snapshot is None or self.snapshot.agent(agent.project_id, agent.id) is None:
            self.notify(
                f"{names.shown_as(agent)} spawned — its row appears on the next refresh",
                timeout=5,
                markup=False,
            )
            return
        self.post_message(AgentSelected(agent.project_id, agent.id))

    def on_stop_agent(self, event: StopAgent) -> None:
        """The agent view's Stop button, or ``x`` on the selected row: one question first —
        or, with ``[ui] confirm_stop`` off (the dialog's *Don't ask again*), the stop at
        once (:meth:`_stop_at_once`). The captain's ``open_stop`` always asks (``event.ask``).

        ``board``, not ``project``: the captain's row stops against the home board,
        which is no listed project (T2).

        A frame whose read of the agent's project failed lists none of its agents
        (``refresh_data`` fails open with the cost shown), and Stop was then refused as
        "no longer listed" for an agent that still ran (review of #240, "also confirmed":
        Stop after a failed refresh). Its open view still holds the status it last
        showed, and the dialog asks the service about that row, which decides.
        """
        project = self.snapshot.board(event.project_id) if self.snapshot else None
        status = self.snapshot.agent(event.project_id, event.agent_id) if self.snapshot else None
        if (
            status is None
            and self.snapshot is not None
            and event.project_id in self.snapshot.notices
        ):
            shown = self.current_view()
            view = None if shown is None else open_view(shown, event.agent_id)
            if view is not None:  # its own, or the one a project with no manager shows (NM1)
                status = view.status
        if project is None or status is None:
            self.notify("that agent is no longer listed", severity="warning", timeout=4)
            return
        seat, several = self._seated(status)
        if seat is not None and (several or seat.wrapping_up):
            self._ask_how_to_stop(project, status, seat, ask=event.ask)
            return
        self._ask_to_stop(project, status, ask=event.ask)

    def _ask_to_stop(self, project: ProjectInfo, status: FleetAgentStatus, *, ask: bool) -> None:
        """The Stop dialog, or the stop at once where the person said not to ask."""
        # Read at the press (R17): a box ticked in another asq on this home holds here at once.
        self.confirm_stop = settings_service.asks_first(STOP)
        if self.confirm_stop or ask:
            from aisquare.cli.ui.stop import StopAgentScreen

            self.push_screen(
                StopAgentScreen(project, status, self._own_running(status)),
                callback=self.stop_finished,
            )
            return
        self._stop_at_once(project, status.agent)

    def _stop_at_once(self, project: ProjectInfo, agent: FleetAgent) -> None:
        """``[ui] confirm_stop`` is off: the stop the dialog's Stop runs, with no dialog.

        Graceful (its agent's exit command, ``fleet_service.exit_command_for``, no Force),
        every agent alike — the manager and the captain too (the owner's decision,
        2026-10-30) — off the UI thread and pinned to the row (:func:`stop.start_stop`). A
        second press for the same row while it runs does nothing: the first is already doing
        what it asks, and its ``stopping …`` toast says so until the stop answers. A timeout
        would say it for less than the grace alone (review of #477, m1), so the toast is held
        and taken down with the answer.
        """
        if agent.id in {row.id for row, _toast in self._quick_stops.values()}:
            return
        from aisquare.cli.ui.stop import start_stop

        said = f"stopping {names.shown_as(agent)} …"
        toast = Notification(said, timeout=STOPPING_TOAST_CAP)
        self.post_message(Notify(toast))
        self._quick_stops[start_stop(self, project, agent, force=False)] = (agent, toast)

    def _stopped_at_once(self, event: Worker.StateChanged) -> None:
        """A stop :meth:`_stop_at_once` started answered: the dialog's ending
        (:meth:`stop_finished`), or a warning in the service's words where the dialog would
        have kept them on its status line."""
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return
        stopping = self._quick_stops.pop(event.worker, None)
        if stopping is None:
            return
        agent, toast = stopping
        # Textual's own Toast takes itself down on a click with this; there is no public way.
        self._unnotify(toast)
        if event.state is WorkerState.CANCELLED:
            return
        from aisquare.cli.ui.stop import stop_answer, warn_release_failed

        answer = stop_answer(event.worker, event.state)
        if isinstance(answer, fleet_service.StopReceipt):
            warn_release_failed(self, answer)
            self.stop_finished(answer.agent)
            return
        self.notify(
            answer, title=f"{agent.label} not stopped", severity="warning", timeout=10, markup=False
        )

    def stop_finished(self, agent: FleetAgent | None, said: str | None = None) -> None:
        """The dialog closed, or a stop made with no dialog ended (:meth:`_stopped_at_once`):
        toast the ended row, re-read, and leave the view it stopped.

        ``None`` is Cancel, or a refusal the dialog is still showing — nothing
        happened, so nothing is said. Its own view would otherwise keep polling
        a pane that is gone, so the shell goes back to the project the way a
        click on the project's title does.

        The captain's board is no project (T2): going back to it opened a
        project page of ``$AISQUARE_HOME``. There is no page to go back to, so
        the shell goes back to where it starts — the welcome page, nothing
        selected, nothing to reopen at the next launch.

        ``said`` stands for the toast's own words: a manager stopped with its agents.
        """
        if agent is None:
            return
        words = said or f"✓ stopped {names.shown_as(agent)} ({agent.id})"
        self.notify(words, timeout=6, markup=False)
        self.refresh_data()
        view = self.current_view()
        if not (isinstance(view, AgentView) and view.status.agent.id == agent.id):
            return
        if self._is_the_captain(agent):
            self.call_later(self._show, "welcome", self._new_welcome, counted=False)
            self.sidebar.select(None)
            self._remember_selection(None)
        else:
            self.post_message(ProjectSelected(agent.project_id))

    def on_spawn_completed(self, event: SpawnCompleted) -> None:
        """A Spawn dialog opened from a persona's *Attach to new*: the same receipt path."""
        self.spawn_finished(event.receipt)

    async def on_new_account_requested(self, event: NewAccountRequested) -> None:
        """The picker's *+ New account*: the Accounts page, the add-account flow of the agent
        it names started (``event.agent``: the Spawn dialog's), and the way back once it lands
        (``event.return_to``)."""
        await self.on_accounts_selected(AccountsSelected(return_to=event.return_to))
        view = self.query_one("#accounts", AccountsView)
        view.begin_new_account(event.agent)

    def _content_switched(self, current: str | None) -> None:
        """Any other page than Accounts drops the way back: the user went elsewhere first. A
        Project or Agent view opened or gone back to, of a project the last frame did not
        read, has it read at once."""
        if current != "accounts":
            self.after_sign_in = None
        self._fleet_viewed = self._viewed_projects()  # what a read held for a hand-over reads
        snapshot = self.snapshot
        if snapshot is not None and self._fleet_viewed - snapshot.agents.keys():
            self.refresh_data()

    async def on_sign_in_landed(self, event: SignInLanded) -> None:
        """A sign-in landed: back to where it was started from, used once — or, from
        nowhere in particular, the one step after it on the Accounts page (#286). An account
        that waits to be enabled has that step first, unless the picker or the Spawn dialog
        names it: *Start manager* and Welcome's start name none."""
        back, self.after_sign_in = self.after_sign_in, None
        if event.held is not None and (back is None or back.kind == "welcome"):
            self.after_sign_in = back
            self.query_one("#accounts", AccountsView).show_next_step(enable_step(event))
        elif back is None:
            self._say_next_step()
        elif back.kind == "welcome":
            await self.action_welcome()
            from aisquare.cli.ui.views.welcome import WelcomeView

            self.query_one(WelcomeView).back_from_sign_in()
        elif back.kind == "picker":
            self._reopen_picker(back, event.ref)
        else:
            self._reopen_spawn(back, event.ref)

    def on_sign_in_abandoned(self, event: SignInAbandoned) -> None:
        """No login landed: nothing is reopened, and the one toast says so. Welcome still is,
        where the account of an earlier sign-in waits to be enabled: that leads there."""
        back = self.after_sign_in
        waits = self.query_one("#accounts", AccountsView).offers_enable
        if waits and back is not None and back.kind == "welcome":
            return
        self.after_sign_in = None
        if back is not None:
            where = {"welcome": "Welcome", "picker": "the picker", "spawn": "the Spawn dialog"}
            self.notify(f"no sign-in landed — {where[back.kind]} was not reopened", timeout=6)

    async def on_welcome_requested(self, event: WelcomeRequested) -> None:
        await self.action_welcome()

    def on_board_panel_agent_wanted(self, event: BoardPanel.AgentWanted) -> None:
        """The board's needs-you row: the agent it names, selected in the sidebar. Its live row
        when it has one, else the label's newest row the frame keeps, which a need may name: a
        crashed agent's (RA4) or a down manager's (RA5), its ◌ window still standing, or a
        hand-over's that could not start its replacement (RA6). That row is where Restart is."""
        rows = self.snapshot.agents.get(event.project_id, []) if self.snapshot else []
        named = [s.agent for s in rows if s.agent.label == event.label]
        agent = next((row for row in named if row.ended_at is None), None) or max(
            named, key=lambda row: row.created_at, default=None
        )
        if agent is None:
            self.notify(f"no agent is labelled {event.label}", timeout=4, markup=False)
            return
        self.post_message(AgentSelected(agent.project_id, agent.id))

    def _say_next_step(self) -> None:
        snapshot = self.snapshot
        projects = snapshot.projects if snapshot is not None else []
        managed = {
            project_id
            for project_id, rows in (snapshot.agents.items() if snapshot is not None else ())
            if any(_live_manager(status) for status in rows)
        }
        self.query_one("#accounts", AccountsView).show_next_step(next_step(projects, managed))

    def _reopen_picker(self, back: ReturnTo, slot: str) -> None:
        """The persona picker again, from the Personas tab that opened it, the new slot
        highlighted (#215): what it is chosen for stays that tab's. ``slot`` is its number,
        or ``codex:5`` where two agents' accounts hold it (``SignInLanded.ref``). No project
        view has that tab since R27, and the Settings page attaches nothing: a path for the
        0.10.2 clean-up, which answers that the project is no longer open."""
        from aisquare.cli.ui.views.personas_tab import PersonasTab

        try:
            tab = self.query_one(f"#project-{back.project_id}").query_one(PersonasTab)
        except NoMatches:
            self.notify("the picker's project is no longer open", severity="warning", timeout=6)
            return
        form = back.form
        tab.open_picker(
            str(form.get("persona", "")),
            "existing" if form.get("intent") == "existing" else "new",
            select=f"account:{slot}",
            filter_text=str(form.get("filter", "")),
        )

    def _reopen_spawn(self, back: ReturnTo, slot: str) -> None:
        """The Spawn dialog again, as it was typed, on the new account (#286)."""
        project = self.snapshot.project(back.project_id or "") if self.snapshot else None
        if project is None:
            self.notify("that project is no longer listed", severity="warning", timeout=6)
            return
        from aisquare.cli.ui.spawn import SpawnDialog

        dialog = SpawnDialog(project, accounts=self._accounts, **{**back.form, "account": slot})
        self.push_screen(dialog, callback=self.spawn_finished)

    async def on_settings_selected(self, event: SettingsSelected) -> None:
        """*⚙ Settings*: the hub, with the keyboard on its first link when it came from the
        keyboard (the sidebar had it) — Enter, not an arrow passing over the row."""
        if self._moved_on(event, SETTINGS_KEY):
            return
        from aisquare.cli.ui.views.settings_hub import SettingsHubView

        from_keyboard = self.focused is self.sidebar and not event.browsing
        if not await self._open_row(
            SETTINGS_KEY,
            "settings-hub",
            lambda: SettingsHubView(id="settings-hub"),
            browsing=event.browsing,
        ):
            return
        self._show_doctor_findings()  # a hub built just now has not been told yet
        self._remember_selection("settings")
        if from_keyboard and self.sidebar.selected_key == SETTINGS_KEY:
            self.query_one("#settings-hub", SettingsHubView).focus_first()

    # --- the ⬆ row: a newer aisquare, and the one-click update ------------------------------

    def check_release(self) -> None:
        """Ask, off the UI thread, whether a newer aisquare is out
        (``updates.check_for_release``): at the start, and from the housekeeping tick every
        hour after (:meth:`_housekeeping`). PyPI is asked only once the last answer is a day
        old, and a lookup that failed is tried again on the next hour's ask. One at a time."""
        check = self._release_check
        if check is None or any(
            worker.name == CHECK_WORKER and not worker.is_finished for worker in self.workers
        ):
            return
        self._release_asked_at = time.monotonic()
        self.run_worker(
            check, name=CHECK_WORKER, group=CHECK_WORKER, thread=True, exit_on_error=False
        )

    def _release_checked(self, event: Worker.StateChanged) -> None:
        """Show the ⬆ row for the release the check found, or take it away; the first time a
        release is found, one toast says so. A check that failed changes nothing, silently."""
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return
        if self._release_stale:
            # Asked before the switch was saved: its answer is for the setting that was.
            self._release_stale = False
            if not self._release_off:
                self.check_release()
            return
        if event.state is not WorkerState.SUCCESS:
            return
        offer = event.worker.result
        if offer is not None and not isinstance(offer, updates_service.Offer):
            return
        if offer is not None:
            offer = self._kept_from_the_dialog(offer)
        self.release = offer
        if offer is None:
            self.sidebar.show_update(None)
            return
        self.sidebar.show_update(
            offer.version, runnable=offer.runnable, home=offer.home_only, tray=_tray_row(offer)
        )
        if offer.announce:
            how = "restarts rlx to update" if offer.runnable else "says how to update this install"
            self.notify(
                f"{release_name(offer.version)} is out (you run {offer.current}) — ⬆ in the "
                f"sidebar {how}",
                timeout=10,
                markup=False,
            )

    def _kept_from_the_dialog(self, offer: updates_service.Offer) -> updates_service.Offer:
        """``offer`` as the check found it, with what the update dialog learned since kept: the
        newer of the two releases (a check that read before the dialog's ask wrote its answer
        put the older back), and the dialog plan's word on whether asq can run the update
        (the route alone undid it at the next check; review of #301, n4)."""
        shown = self.release
        if (
            shown is not None
            and lifecycle_service.newer_release(shown.version, offer.version) is True
        ):
            offer = replace(offer, version=shown.version, announce=False)
        planned = self._planned_runnable
        if planned is not None and planned[0] == offer.version:
            offer = replace(offer, runnable=planned[1])
        return offer

    def on_update_selected(self, event: UpdateSelected) -> None:
        """The ⬆ row: read how this install updates, off the UI thread; the dialog opens on
        the answer (:meth:`_update_planned`). Pressed again while an update's hand-over waits
        for the reads running, it is Doctor's second press: past the wait, it calls it off."""
        if self.hand_off is not None:
            self.on_doctor_view_hand_off(DoctorView.HandOff(self.hand_off))
            return
        offer = self.release
        busy = {PLAN_WORKER, PRESS_WORKER}
        if (
            offer is None
            or isinstance(self.screen, UpdateScreen)
            or any(worker.name in busy and not worker.is_finished for worker in self.workers)
        ):
            # One dialog at a time, and none once a press is writing down the agents: a
            # second dialog opened then would hand over twice (review of #301).
            return
        known = install_route.LatestRelease(offer.version)
        self._refreshed = None
        self.run_worker(
            lambda: lifecycle_service.upgrade_plan(known_latest=known),
            name=PLAN_WORKER,
            group=PLAN_WORKER,
            thread=True,
            exit_on_error=False,
        )
        # An earlier dialog's ask can still be out: opened, closed with Esc and opened again,
        # its answer enabled Restart while this one's was out (review of #301, m4).
        self._let_go_of_refresh()
        self._refresh_worker = ask = self.run_worker(
            updates_service.refresh_latest,
            name=REFRESH_WORKER,
            group=REFRESH_WORKER,
            thread=True,
            exit_on_error=False,
        )
        # The loop's own timer, not a Textual one: on Windows a pending Textual timer holds a
        # thread of asyncio's default executor (``_housekeeping`` has the story), and stopping
        # it takes another. The deadline's took the runner's last; the dialog closing on
        # "nothing newer" waited on it, and its toast never showed (windows-latest, run
        # 40104926701). Posted to the app, it runs after an answer already queued.
        self._refresh_deadline = asyncio.get_running_loop().call_later(
            REFRESH_DEADLINE_SECONDS, self.call_later, self._refresh_overdue, ask
        )

    def _let_go_of_refresh(self) -> None:
        """Count no answer of the dialog's ask from here on, and cancel its deadline."""
        self._refresh_worker = None
        if self._refresh_deadline is not None:
            self._refresh_deadline.cancel()
            self._refresh_deadline = None

    def _refresh_overdue(self, ask: Worker[str | None]) -> None:
        """``REFRESH_DEADLINE_SECONDS`` passed with ``ask`` unanswered: it found no answer, as
        a lookup that failed finds none. The lookup's own timeout is per read, so a server
        trickling its answer held *Restart & update* off for 36 s (review of #301, m5)."""
        if ask is not self._refresh_worker:
            return  # answered, or its dialog closed
        self._let_go_of_refresh()
        self._refreshed = (None,)
        if isinstance(self.screen, UpdateScreen):
            self.screen.show_latest(None)

    def _update_refreshed(self, event: Worker.StateChanged) -> None:
        """PyPI's answer to the dialog's ask: the number the dialog and the row show. An ask
        that failed leaves the last check's number, said as unconfirmed. The answer to an ask
        let go (:meth:`_let_go_of_refresh`) is dropped.

        An answer that nothing is newer than the version that runs takes the row away and
        says so, and closes the dialog, or keeps it from opening (:meth:`_update_planned`
        opens none without an offer): before the plan was read, the click opened nothing and
        the row went in silence (review of #301, m2). But not with agents a move of the home
        left paused (#31), or the tray extra this install lacks (PL15): the dialog and the row
        stay, as the resume or the tray alone."""
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR):
            return
        if event.worker is not self._refresh_worker:
            return
        self._let_go_of_refresh()
        result = event.worker.result if event.state is WorkerState.SUCCESS else None
        found = result if isinstance(result, str) else None
        self._refreshed = (found,)
        offer = self.release
        screen = self.screen if isinstance(self.screen, UpdateScreen) else None
        current = offer.current if offer is not None else screen.plan.current if screen else None
        home = offer.home_move if offer is not None else screen.plan.home_move if screen else None
        # The tray extra this install lacks is the update with nothing newer too (PL15).
        tray = (
            offer.tray is not None if offer is not None else screen.plan.tray if screen else False
        )
        if found is not None and current is not None:
            newer = lifecycle_service.newer_release(found, current) is True
            if not newer and (home is not None or tray):
                if offer is not None and not install_route.same_version(
                    offer.version, offer.current
                ):
                    self.release = offer = replace(offer, version=current, announce=False)
                    self.sidebar.show_update(
                        current,
                        runnable=offer.runnable,
                        home=offer.home_only,
                        tray=_tray_row(offer),
                    )
            elif not newer:
                self.release = None
                self.sidebar.show_update(None)
                if screen is not None:
                    screen.dismiss(False)
                self.notify(
                    f"{release_name(current)} is the newest release — nothing to update",
                    timeout=8,
                    markup=False,
                )
                return
            elif offer is not None and found != offer.version:
                self.release = replace(offer, version=found)
                self.sidebar.show_update(found, runnable=offer.runnable)
                if self._planned_runnable is not None:
                    self._planned_runnable = (found, self._planned_runnable[1])
        if screen is not None:
            screen.show_latest(found)
            self._announced(found)

    def _live_agents(self) -> list[FleetAgent]:
        """Every agent alive in the frame on screen (``ALIVE_STATES``): the ones an update keeps."""
        if self.snapshot is None:
            return []
        return [
            status.agent
            for statuses in self.snapshot.agents.values()
            for status in statuses
            if status.state in ALIVE_STATES
        ]

    def _update_planned(self, event: Worker.StateChanged) -> None:
        """Open the update dialog on the plan read for it, or say why it could not be read.

        Not once a hand-over waits (``hand_off``, Doctor's Update or Uninstall pressed while
        the plan was read): the click checks it, and the dialog opened over the hand-over all
        the same (review of #301, n3)."""
        if event.state in (WorkerState.SUCCESS, WorkerState.ERROR) and self.hand_off is not None:
            self._let_go_of_refresh()  # no dialog opens to take its answer
            return
        offer = self.release
        if event.state is WorkerState.ERROR:
            self._let_go_of_refresh()  # no dialog opens to take its answer
            self.notify(
                f"could not read how rlx updates here: {event.worker.error}",
                severity="error",
                timeout=8,
                markup=False,
            )
            return
        plan = event.worker.result
        if event.state is not WorkerState.SUCCESS or offer is None:
            return
        if not isinstance(plan, lifecycle_service.UpgradePlan):
            return
        self._planned_runnable = (offer.version, plan.runnable)
        if plan.runnable != offer.runnable:
            # The row was decided from the install's route alone; the dialog's plan has the
            # last word (uv gone from PATH since, say), and the row says what it says.
            self.release = offer = replace(offer, runnable=plan.runnable)
            self.sidebar.show_update(
                offer.version, runnable=plan.runnable, home=offer.home_only, tray=_tray_row(offer)
            )
        screen = UpdateScreen(plan, len(self._live_agents()), offer.version)
        self._update_screen = screen
        if self._refreshed is not None:
            screen.show_latest(self._refreshed[0])  # PyPI answered before the plan was read
            self._announced(self._refreshed[0])
        self.push_screen(screen, self._update_answered)

    def _announced(self, version: str | None) -> None:
        """The dialog shows ``version``: it is announced, and the next hourly ask toasts it no
        more (``updates.mark_announced``). Only once a dialog shows it: recorded by the ask
        itself, a release whose dialog never opened (a plan error, a hand-off pending, an
        answer let go of) was never toasted (review of #401, n3)."""
        if version is not None:
            updates_service.mark_announced(version)

    def _update_answered(self, confirmed: bool | None) -> None:
        """*Restart & update*: read the agents alive now and write them down, off the UI
        thread (:meth:`_update_pressed` hands over once that is done). Cancel, Escape and Close
        change nothing.

        Read again rather than taken from the frame on screen, which is up to a refresh old:
        an agent that exited since would have been restarted after the reopen (review of
        #301, m1). The projects asked of are the frame's, the ones the dialog counted from.
        Closed either way, the dialog's ask is let go: its answer, landing later, is dropped.
        """
        self._let_go_of_refresh()
        screen, self._update_screen = self._update_screen, None
        if not confirmed or any(
            worker.name == PRESS_WORKER and not worker.is_finished for worker in self.workers
        ):
            return
        self._resuming_only = screen is not None and screen.resumes_only
        snapshot = self.snapshot
        project_ids: set[str] = set()
        if snapshot is not None:
            project_ids = {project.id for project in snapshot.projects}
            if snapshot.home is not None:
                project_ids.add(snapshot.home.id)
        seen = self._live_agents()
        # The reopen says whether the tray extra this install lacked was added (PL15).
        tray = self.release is not None and self.release.tray is not None
        self._press_worker = self.run_worker(
            lambda: updates_service.record_press(
                updates_service.agents_alive_now(project_ids, seen), tray=tray
            ),
            name=PRESS_WORKER,
            group=PRESS_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _update_pressed(self, event: Worker.StateChanged) -> None:
        """Hand the terminal over as Doctor's Update does (:meth:`on_doctor_view_hand_off`),
        once the agents alive at the press are written down. Without that record the reopen
        could not restart an agent that went, so a record that could not be written refuses
        the update; a hand-over refused (a writer still running) leaves no record behind
        (review of #301, m3). Only the read this dialog started hands over."""
        if event.worker is not self._press_worker:
            return
        if event.state is WorkerState.ERROR:
            self.notify(
                f"could not write down the running agents ({event.worker.error}): nothing was "
                "updated",
                severity="error",
                timeout=8,
                markup=False,
            )
            return
        if event.state is not WorkerState.SUCCESS:
            return
        if not isinstance(event.worker.result, updates_service.Press):
            return
        self.on_doctor_view_hand_off(DoctorView.HandOff(UPDATE_HAND_OFF))
        if self.hand_off != UPDATE_HAND_OFF:
            self._forget_press()

    def _forget_press(self) -> None:
        """Drop the press's record: the update it was for did not start. A store that will not
        take it leaves a record only ``ui --after-update`` reads, and the next press rewrites."""
        try:
            updates_service.forget_press()
        except Exception:
            return

    def _start_the_service(self) -> None:
        """asq's start: a watcher of an older release replaced (``watch.renew``), and the one line
        where it is left as it is (:meth:`_watcher_renewed`). And (SV2) rlx's service started, off
        the UI thread, when it is meant to run and none does, as the next login would start it, so
        the menu bar icon shows now; through the OS where its login item is set up, which loads one
        launchd has not loaded yet. Once per start, quietly: no toast, no bell, no need (rlx healing
        itself is no need). One that will not start is the Doctor's service row's to say, with its
        start button."""
        if self._renew_the_watcher is not None:
            self.run_worker(
                self._renew_the_watcher,
                name=WATCHER_WORKER,
                group=WATCHER_WORKER,
                thread=True,
                exit_on_error=False,
            )
        if self._service_start is None:
            return
        self.run_worker(
            self._service_start,
            name=SERVICE_START_WORKER,
            group=SERVICE_START_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _watcher_renewed(self, event: Worker.StateChanged) -> None:
        """What a person has to do about a watcher that the start left as it was: one toast."""
        if event.state is WorkerState.SUCCESS and isinstance(event.worker.result, str):
            self.notify(event.worker.result, severity="warning", timeout=12, markup=False)

    def _service_started(self, event: Worker.StateChanged) -> None:
        """The start's outcome, said nowhere but the Doctor: read there again after a start that
        started it or failed (``service_host.last_start_why``), as the start-up checks may have
        read the service before the start ended."""
        if event.state is not WorkerState.SUCCESS:
            return
        outcome = event.worker.result
        if isinstance(outcome, service_host.AtStart) and (outcome.started or outcome.why_not):
            self.run_doctor()

    def _reattach(self) -> None:
        """Opened by the one-click update: look at the agents the press recorded, off the UI
        thread, restarting any that is gone (``updates.reattach_after_update``)."""
        self.run_worker(
            updates_service.reattach_after_update,
            name=REATTACH_WORKER,
            group=REATTACH_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _say_restart_after_update(self) -> None:
        """At the first start after an update into 0.10.3, with agents running that the release
        before started: say once that they need a restart to read files in board commands
        (:data:`RESTART_AFTER_UPDATE`, ``updates.restart_after_update``), however the update
        came. A calm toast: nothing failed, so never the bell or the needs-you lane (RELAX).
        Alive is what the first frame shows, read with it on this thread: an agent it lists
        running, or its header's count of live agents (``live_total``), which is the whole
        home's. The start records the release for the whole home, so a start scoped to some
        projects (``ui --project``/``--group``) with none running there still says it when an
        agent runs elsewhere: counted from the scoped cards alone, it recorded the release
        silently and no later start said it (UP1 review, MINOR 1)."""
        if self._restart_check is None:
            return
        snapshot = self.snapshot
        alive = snapshot is not None and (
            self.sidebar.live_total > 0
            or any(
                status.state in fleet_service.PROCESS_STATES
                for statuses in snapshot.agents.values()
                for status in statuses
            )
        )
        if self._restart_check(alive):
            self.notify(RESTART_AFTER_UPDATE, severity="information", timeout=12, markup=False)
            if self._star is not None:
                self._star.star_updated(RESTART_AFTER_UPDATE)  # its ask after this note, not beside

    def _reattached(self, event: Worker.StateChanged) -> None:
        """Say what the reopen found of the agents the press kept, and show the restarts.

        No record to take is said too: a hand-over held past ten minutes by a read that hung
        left the record too old, and the reopen said nothing at all, so an agent gone in the
        update stayed down unnamed (review of #301, n2).

        The star engine hears each end (``StarAsk.reattach_said``): its update's ask waits for
        this word, and none follows a warning or an error (ST1 review, MINOR 2)."""
        if event.state is WorkerState.ERROR:
            self._star_reattach(trouble=True)
            self.notify(
                f"could not look at the agents the update kept: {event.worker.error}",
                severity="error",
                timeout=10,
                markup=False,
            )
            return
        outcome = event.worker.result
        if event.state is WorkerState.CANCELLED:
            self._star_reattach(trouble=True)
        if event.state is not WorkerState.SUCCESS:
            return
        if outcome is None:
            self._star_reattach(trouble=True)
            self.notify(
                NO_PRESS_TO_TAKE,
                severity="warning",
                timeout=12,
                markup=False,
            )
            return
        if not isinstance(outcome, updates_service.Reattached):
            self._star_reattach(trouble=True)
            return
        # A press for the tray alone is said calmly whichever way it went: the one line names
        # it, and the ⬆ row still offers it (PL15). One that left the home's move unfinished is
        # a warning, as a press for the move always was (review of #748, MINOR 4).
        trouble = (
            bool(outcome.failed)
            or outcome.home_left
            or not (outcome.updated or outcome.tray is not None)
        )
        self._star_reattach(trouble=trouble)
        self.notify(
            outcome.toast(),
            severity="warning" if trouble else "information",
            timeout=12,
            markup=False,
        )
        if outcome.restarted or outcome.left:  # a row left was ended as it was judged
            self.refresh_data()

    def _star_reattach(self, *, trouble: bool) -> None:
        """Tell the star engine, if this app has one, how the update's reopen went."""
        if self._star is not None:
            self._star.reattach_said(trouble)

    async def on_app_settings_selected(self, event: AppSettingsSelected) -> None:
        """The hub's *App settings*: the machine-wide settings, under *⚙ Settings*, on the
        tab the link names (*Remote control*'s, *Captain*'s), else as it was left."""
        several = any(grouped(seats) for seats in self.sidebar.managers.values())
        await self._show(
            "app-settings",
            lambda: AppSettingsView(id="app-settings", several_managers=several),
        )
        self.query_one("#app-settings", AppSettingsView).show_tab(event.tab)
        self.sidebar.select(SETTINGS_KEY)
        self._remember_selection("app-settings")

    async def on_accounts_selected(self, event: AccountsSelected) -> None:
        """The Accounts page — from the hub or the status line; *⚙ Settings* stays the
        highlighted row either way, the page being one of Settings' own. One asked for with
        a way back keeps it for the sign-in started there (:attr:`after_sign_in`)."""
        await self._show(
            "accounts", lambda: AccountsView(escape_key=self.escape_key, id="accounts")
        )
        if event.return_to is not None:
            self.after_sign_in = event.return_to
        self.sidebar.select(SETTINGS_KEY)
        self._remember_selection("accounts")
        view = self.query_one("#accounts", AccountsView)
        if self.accounts_overview is not None:
            view.show(self.accounts_overview)
        if event.sign_in is not None:
            # Welcome's step 2 or a Doctor fix: that slot's sign-in, open in the page's pane.
            view.begin_claude_sign_in(event.sign_in)

    def _sweep_usage(self) -> None:
        """Sweep the transcripts, unless a sweep is already running (and it throttles itself)."""
        if any(
            worker.name == USAGE_SWEEP_WORKER and not worker.is_finished for worker in self.workers
        ):
            return
        self.run_worker(
            usage_service.maybe_sweep,
            name=USAGE_SWEEP_WORKER,
            group=USAGE_SWEEP_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _ship_usage(self) -> None:
        """Send the usage shipment if sharing is on and one is due: off the UI thread, nothing
        at all when it is off or forced off (the first thing the worker looks at, and the tick
        does not even start it then)."""
        if not usage_share_core.enabled():
            return
        from aisquare.cli.ui.views import usage_sharing  # sharing is on: in use (#45)

        if any(
            worker.name == usage_sharing.SHIP_WORKER and not worker.is_finished
            for worker in self.workers
        ):
            return
        ship = (self._sharing or usage_sharing.Sharing()).ship_due
        self.run_worker(
            ship,
            name=usage_sharing.SHIP_WORKER,
            group=usage_sharing.SHIP_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _maybe_ask_sharing(self) -> None:
        """Ask once whether to share anonymous usage: after onboarding (there is a project to
        be working in), where nothing forces sharing off, if it was not answered before, and
        never over another dialog."""
        if self._sharing_asked or len(self.screen_stack) > 1:
            return
        snapshot = self.snapshot
        if snapshot is None or not snapshot.projects:
            return
        # Never mid-setup (Q6): the question waits for "Your manager is up", a listed project's
        # manager running (``first_run.fleet_is_up``; ON1: it starts the coders itself),
        # whichever page rlx opened on; then while Welcome starts a manager or its pane's
        # trust question is open, or the sign-in it started is open. It comes at the next page
        # change after that.
        from aisquare.services import first_run

        if not any(first_run.fleet_is_up(snapshot.agents.get(p.id, [])) for p in snapshot.projects):
            return
        if _opened(WELCOME_MODULE):
            from aisquare.cli.ui.views.welcome import WelcomeView

            if any(view.holds_the_sharing_ask() for view in self.query(WelcomeView)):
                return
        if self.after_sign_in is not None and self.after_sign_in.kind == "welcome":
            return
        self._sharing_asked = True
        if usage_share_core.forced_off_reason() is not None:
            return
        self.run_worker(
            _sharing_question_due if self._sharing is None else self._sharing.consent_due,
            name=CONSENT_DUE_WORKER,
            group=CONSENT_DUE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _consent_due(self, event: Worker.StateChanged) -> None:
        """The read of whether the question is still due came back: ask it, if so."""
        asked = event.state is WorkerState.SUCCESS and event.worker.result is True
        if asked and len(self.screen_stack) == 1:
            from aisquare.cli.ui.views import usage_sharing

            self.push_screen(usage_sharing.ConsentDialog(self._sharing), self._consent_answered)

    def _consent_answered(self, answer: str | None) -> None:
        """Record the answer (``None`` is a dialog closed some other way: *No thanks*) and, on a
        yes, send the first shipment."""
        from aisquare.cli.ui.views import usage_sharing  # its dialog asked: imported

        yes = answer == "share"
        sharing = self._sharing or usage_sharing.Sharing()
        self.run_worker(
            lambda: sharing.answer(yes),
            name=CONSENT_WORKER,
            group=CONSENT_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _consent_saved(self, event: Worker.StateChanged) -> None:
        if event.state is WorkerState.ERROR:
            self.notify(
                f"could not record the answer: {event.worker.error}",
                severity="warning",
                timeout=8,
                markup=False,
            )
            return
        if event.state is not WorkerState.SUCCESS:
            return
        from aisquare.cli.ui.views import usage_sharing  # its dialog asked: imported

        for box in self.query(usage_sharing.SharingBox):
            box.refresh_status()
        # The answer is all this says. Whether the first shipment went is nothing a person is
        # told: sharing fails silently, and the days go whenever the server answers.
        if isinstance(event.worker.result, ShipReport):  # a yes: a no returns nothing
            self.notify("sharing is on: thank you", timeout=5, markup=False)

    def _usage_swept(self, event: Worker.StateChanged) -> None:
        """A sweep recorded sessions: the Usage & stats page, if it is the one showing, reads
        again so that its figures follow."""
        report = event.worker.result
        if event.state is not WorkerState.SUCCESS or not isinstance(
            report, usage_service.SweepReport
        ):
            return
        if report.skipped or not (report.sessions_new or report.sessions_updated):
            return
        if self.content.current == "usage-stats":
            from aisquare.cli.ui.views.usage_stats import UsageStatsView

            self.query_one("#usage-stats", UsageStatsView).reload()

    async def on_usage_stats_selected(self, event: UsageStatsSelected) -> None:
        """The hub's *Usage & stats*: the page of what the Claude Code sessions on this machine
        spent; *⚙ Settings* stays the highlighted row, the page being one of Settings' own."""
        from aisquare.cli.ui.views.usage_stats import UsageStatsView

        await self._show(
            "usage-stats", lambda: UsageStatsView(sharing=self._sharing, id="usage-stats")
        )
        self.sidebar.select(SETTINGS_KEY)
        self._remember_selection("usage-stats")

    async def on_your_week_selected(self, event: YourWeekSelected) -> None:
        """The hub's *Your week*, or the one rlx pointed out (SHR1): what got done in it, and the
        card of it; *⚙ Settings* stays the highlighted row."""
        from aisquare.cli.ui.views.your_week import VIEW_ID, YourWeekView

        when = event.when or "this-week"
        await self._show(VIEW_ID, lambda: YourWeekView(when=when, id=VIEW_ID))
        if event.when is not None:
            self.query_one(f"#{VIEW_ID}", YourWeekView).when = event.when
        self.sidebar.select(SETTINGS_KEY)
        self._remember_selection("settings")

    def on_project_trusted(self, event: ProjectTrusted) -> None:
        """A person's yes to a project's own code, given here: they are told once it is kept."""
        event.stop()
        if self._trust is not None:
            self._trust.yes_given(event.yes)

    def on_maker_started(self, event: MakerStarted) -> None:
        """*Make it your own* started their agent: its row read now, and what it hands in watched
        for (``ShareAsk.watch_for_made``)."""
        event.stop()
        self.refresh_data()
        if self._share is not None:
            self._share.watch_for_made()

    async def on_personas_selected(self, event: PersonasSelected) -> None:
        """The hub's *Personas*: yours and the bundled ones, for every project, on a page of
        Settings' own (R27: no longer a tab of each project). Built when first opened, as it
        reads the catalogue; read again each later time, as the disk may have changed."""
        from aisquare.cli.ui.views.personas_tab import PersonasTab

        kept = next(iter(self.content.query_children(PersonasTab)), None)
        await self._show("personas", lambda: PersonasTab(id="personas"))
        if kept is not None:
            kept.reload()
        self.sidebar.select(SETTINGS_KEY)
        self._remember_selection("personas")

    async def on_resources_selected(self, event: ResourcesSelected) -> None:
        """The hub's *Agent resources*: what each live agent consumes, sampled while it shows
        (``views.resources``); *⚙ Settings* stays the highlighted row, as for Usage & stats."""
        from aisquare.cli.ui.views.resources import ResourcesView

        await self._show("resources", lambda: ResourcesView(id="resources"))
        self.sidebar.select(SETTINGS_KEY)
        self._remember_selection("resources")

    def watch_app_focus(self, focused: bool) -> None:
        """asq has the terminal's focus again (the terminal said so, or a key or a click landed
        while it was away): the person may have signed in or out in another terminal
        meanwhile. Each account's Keychain item is read once more, by the frame this asks
        for, and the status line follows it (AC4). The two-second frame
        reads none by itself: a read stands until something can have changed the item
        (``core.claude_accounts.forget_keychain_reads``). A locked or refused answer stands
        (``forget_keychain_logins``): asked again, the Keychain's unlock dialog would take the
        focus, and its Cancel give it back, once per slot on every focus-in (RR1, MAJOR 3).
        *↻ Refresh usage*, which its row says, asks it again."""
        if not focused:
            return
        accounts_core.forget_keychain_logins()
        if self._accounts is None:
            return
        self._headroom_due = True
        self.refresh_accounts()

    def on_accounts_changed(self, event: AccountsChanged) -> None:
        """The page added, removed or signed in something: the status line follows once the
        frame that shows it is read (a slot signed out or in counts in the ⚠ from it)."""
        if self._accounts is None:
            self.refresh_headroom()
            return
        self._headroom_due = True
        self.refresh_accounts()

    def on_ui_settings_changed(self, event: UiSettingsChanged) -> None:
        """App settings saved, reloaded or reset: the sidebar's directory lines follow now, and
        the release check. Switched off, the ⬆ row goes at once; switched on, the check asks
        at once. Both waited for the hourly ask, up to an hour, while the switch's own line
        said "no ⬆ row", and the row still opened its dialog (review of #301, m2).

        Or the Stop dialog saved *Don't ask again* (no ``updates``): Stop and ``x`` stop at
        once from now on, and App settings, kept alive once opened, shows its switch off.

        Counted (:attr:`_ui_saves`): a fleet read begun before it is older than it."""
        self._ui_saves += 1
        self.confirm_stop = event.ui.confirm_stop
        if icons.draw_style(event.ui.icons) | names.draw(settings_service.called_now()):
            self.icons_switched()
        for settings in self.query(AppSettingsView):
            settings.follow_ui(event.ui)  # a box's save: the reset's line reads it now
        self._show_display(event.ui)
        always = event.ui.always_show_project_path
        if always != self.always_show_project_path:
            self.always_show_project_path = always
            self.sidebar.show_paths(always)
        if event.updates is None:
            return
        was_off, self._release_off = self._release_off, not event.updates.check
        if was_off == self._release_off:
            return
        if any(worker.name == CHECK_WORKER and not worker.is_finished for worker in self.workers):
            self._release_stale = True
        if self._release_off:
            self.release = None
            self.sidebar.show_update(None)
        else:
            self.check_release()

    def icons_switched(self) -> None:
        """The person chose another set of marks (``[ui] icons``, IC1), or other names for the
        roles (``[ui] names``, NT1, read from ``names``): everything drawn repaints as for a theme
        change, by its own signal, which every surface that draws a mark follows
        (the sidebar's rows, cards, groups and footer, the agent header, the Board's team
        block and Stream, the Settings hub and the Remote chip). Each reads the mark from
        ``icons`` as it paints, and its paint is keyed by the set drawn."""
        self.theme_changed_signal.publish(self.current_theme)

    @property
    def shown_usage(self) -> Mapping[accounts_service.AccountKey, float]:
        """The accounts' session use the info lines show: none while Display ▸ *Account usage
        next to agents* is off (``[ui] show_usage``)."""
        return self.session_usage if self.ui_shown.show_usage else {}

    def _show_usage_in_views(self) -> None:
        """Every open info line's use, as :attr:`shown_usage` says. Asked of the switcher that
        holds the views, as ``_forget_views`` does, whatever screen is on top (review of #267,
        2)."""
        content = self.content
        for view in content.query(AgentView):
            view.show_usage(self.shown_usage)
        for project_view in content.query(ProjectView):
            project_view.show_usage(self.shown_usage)

    def _show_display_on_sidebar(self, ui: UiSettings) -> None:
        self.sidebar.show_display(
            usage=ui.show_usage,
            marks=ui.show_agent_marks,
            live_count=ui.show_live_count,
            silence=ui.silenced,
            critical=ui.critical_while_silenced,
            power_toggle=ui.show_power_saver_toggle,
            manager_line=ui.manager_line,
        )

    def _show_display(self, ui: UiSettings) -> None:
        """App settings ▸ Display (R17), applied now, each switch only where ``ui`` changed it
        from what the shell last applied: the usage after agents, their marks, the live count,
        the fade, silence mode (the bell, read as it rings, and every needs-you mark: OA2), the
        board's autoscroll."""
        before, self.ui_shown = self.ui_shown, ui
        self._show_display_on_sidebar(ui)
        if ui.silenced != before.silenced:
            self._show_silence()
        if ui.show_usage != before.show_usage:
            self._show_usage_in_views()
        if ui.fade_unfocused != before.fade_unfocused:
            self.query_one(Panes).mark_focus()
        if ui.board_autoscroll != before.board_autoscroll:
            for panel in self.query(BoardPanel):
                if panel.autoscroll != ui.board_autoscroll:
                    panel.action_toggle_autoscroll()

    @property
    def silenced(self) -> bool:
        """Silence mode (OA2): ``[ui] bell`` off, the one switch the bottom bar's toggle and
        App settings ▸ Display both turn. No terminal bell (:meth:`bell`), and no needs-you mark
        drawn anywhere: each surface asks ``theme.silenced``, which reads this."""
        return self.ui_shown.silenced

    @property
    def silence(self) -> Silence:
        """How silent rlx is (``UiSettings.silence``): off, silence's critical-only choice
        (SM1), or silence (OA2). What the project's needs-you dot and :meth:`need_bell` still
        hear (``needs.heard_kinds``): each surface asks ``theme.silence_level``, which reads
        this."""
        return self.ui_shown.silence

    def bell(self) -> None:
        """The terminal bell, unless silence mode is on (:attr:`silenced`). Every bell asq
        sounds comes through here: the sidebar's for an agent that needs the person
        (:meth:`need_bell`), and Textual's own (a disabled key, an error). Silence's
        critical-only choice (SM1) lets a need's through, which the sidebar's bell rang for a
        kind it hears (``needs.heard_kinds``); Textual's own stay silent in it."""
        if not self.silenced or (self._ringing_for_a_need and self.silence != SILENCE_ALL):
            super().bell()

    def need_bell(self) -> None:
        """The bell for a need the sidebar's bell heard (``needs.Bell``, given the kinds
        :attr:`silence` hears): :meth:`bell`, told it is a need's, so a critical need rings
        through silence's critical-only choice (SM1), and nothing rings through silence."""
        self._ringing_for_a_need = True
        try:
            self.bell()
        finally:
            self._ringing_for_a_need = False

    def _show_silence(self) -> None:
        """Silence mode turned on or off (OA2): every open view's needs-you marks again, from
        what each holds; the sidebar's follow :meth:`Sidebar.show_display`. Nothing rings:
        the bell compares the rows as they are, silence or not, so a need it saw while silent
        is no new one now."""
        for agent_view in self.content.query_children(AgentView):
            agent_view.show_silence()
        for project_view in self.content.query_children(ProjectView):
            project_view.show_silence()

    def _follow_bell(
        self, silence: settings_service.SilenceSetting | None, saves: int | None = None
    ) -> None:
        """``[ui] bell`` and ``[ui] critical_while_silenced`` as a frame's read found the file
        (:attr:`_FleetRead.silence`): silence mode, or its critical-only choice (SM1), turned in
        another asq on this home (or in the file) is applied here, as this asq's own toggle
        applies it, before the frame's rows can ring; an open App settings ▸ Display shows it
        too. Only these two follow: asq's other Display switches change at its own saves, as
        before. ``None`` (an unreadable file) keeps what is shown.

        Nor a read this asq saved ``[ui]`` after the start of (``saves``, its
        :attr:`_ui_saves` then): a toggle click or a Display save landing between the read and
        its frame is newer than what the read found, which would undo it for that frame
        (clicked on, one bell and the dots; clicked off, that frame's need never rang: tester
        #7687). The next read, begun after the save, is followed as any is, so another asq's
        change after it is not missed."""
        if silence is None:
            return
        bell, critical = silence
        if (bell, critical) == (self.ui_shown.bell, self.ui_shown.critical_while_silenced):
            return
        if saves is not None and saves != self._ui_saves:
            return
        ui = self.ui_shown.model_copy(update={"bell": bell, "critical_while_silenced": critical})
        for settings in self.query(AppSettingsView):
            settings.follow_ui(ui)
        self._show_display(ui)

    def on_silence_toggled(self, event: SilenceToggled) -> None:
        """The bottom bar's silence toggle (OA2): ``[ui] bell`` saved the other way, and
        applied as a Display switch's save is (:meth:`on_ui_settings_changed`), so App settings
        ▸ Display shows it too. An unreadable file is not written over: nothing changes, and a
        toast says why."""
        event.stop()
        quiet = not self.silenced
        try:
            ui = settings_service.set_display_choice("bell", not quiet)
        except Exception as exc:
            self.notify(f"not saved: {exc}", severity="warning", timeout=8, markup=False)
            return
        self.post_message(UiSettingsChanged(ui))
        if not quiet:
            said = SILENCE_OFF_SAID
        else:
            said = SILENCE_CRITICAL_SAID if ui.critical_while_silenced else SILENCE_ON_SAID
        self.notify(said, timeout=4, markup=False)

    def person_pressed(self) -> None:
        """A key, a press or a paste: the person is here, which Your week's card waits for (SHR1,
        ``ShareAsk.person_is_here``) and *What's new* gives way to (WN1)."""
        if self._share is not None:
            self._share.person_is_here()
        if self._whats_new is not None:
            self._whats_new.person_is_here()

    def on_share_offer_off(self, event: ShareOfferOff) -> None:
        """Your week's *Don't ask again* (SHR1): ``[ui] offer_your_week`` saved off and applied
        as its Display switch is, which then shows it off too; said in the card itself."""
        event.stop()
        problem = None
        try:
            self.post_message(
                UiSettingsChanged(settings_service.set_display_choice("offer_your_week", False))
            )
        except Exception as exc:
            problem = str(exc)
        if self._share is not None:
            self._share.offer_is_off(problem)

    def on_usage_read(self, event: UsageRead) -> None:
        """The Accounts page read usage (a tick, or *↻ Refresh usage*): the dot reads the
        same cache now, at no request, rather than up to a minute later (review of #261, m3)."""
        self.refresh_headroom()

    async def on_doctor_selected(self, event: DoctorSelected) -> None:
        """Open the Doctor page and run the checks — opening it is what asks for them.

        About ``event.project_id``, or, when that is ``None``, the project most
        recently selected (the machine's checks when there is none).
        """
        scope = event.project_id if event.project_id is not None else self.doctor_scope
        await self._show("doctor")
        self.sidebar.select(SETTINGS_KEY)
        self.doctor_scope = scope
        self._remember_selection(f"doctor:{scope or ''}")
        self.run_doctor()

    def on_doctor_view_rerun(self, event: DoctorView.Rerun) -> None:
        """The Doctor page's Re-run: the checks again, for :attr:`doctor_scope` — the scope
        the page's report is about, since opening the page is what last set it."""
        event.stop()
        self.run_doctor()

    def on_project_onboarded(self, event: ProjectOnboarded) -> None:
        """Open the project just onboarded, once a frame that lists it has painted."""
        # Asked BEFORE the switch, which hides whatever the content pane had focused:
        # only a keyboard still on the Onboard view (or nowhere) is handed on.
        from aisquare.cli.ui.views.onboard import OnboardView  # it posted this: imported

        focused = self.focused
        onboarding = focused is None or any(isinstance(n, OnboardView) for n in focused.ancestors)
        self.refresh_data(then=lambda: self._open_onboarded(event.project_id, onboarding))

    async def _open_onboarded(self, project_id: str, onboarding: bool) -> None:
        await self.on_project_selected(ProjectSelected(project_id))
        if onboarding:
            self.call_after_refresh(self._hand_on_after_onboarding, f"project-{project_id}")

    def _hand_on_after_onboarding(self, view_id: str) -> None:
        """The Onboard view kept the keyboard on its path box, hidden now: give it the next step.

        Keys typed there went nowhere anyone could see, and the footer had nothing
        to offer. The project's *Start manager* takes it, else the sidebar. Only
        asked when the keyboard was on the Onboard view as onboarding finished; one
        the user has put on a visible widget since then is left where it is.
        """
        chain = self.screen.focus_chain
        if self.focused is not None and self.focused in chain:
            return
        try:
            view = self.content.get_child_by_id(view_id)
        except NoMatches:
            view = None
        start = (
            next((w for w in view.query("#start-manager") if w in chain), None) if view else None
        )
        (start or self.sidebar).focus()

    def on_onboard_failed(self, event: OnboardFailed) -> None:
        # markup=False: the message carries a path the user chose, and a toast
        # parses markup by default — ``/home/me/[archive]/repo`` would reach the
        # screen as ``/home/me//repo`` and name a directory that did not fail.
        self.notify(f"{event.path}: {event.reason}", severity="error", timeout=8, markup=False)

    def action_add_project(self) -> None:
        """``+`` from the sidebar: what a click on the ``+`` beside Fleet does."""
        self.post_message(AddProject())

    async def action_welcome(self) -> None:
        """``w`` from the sidebar: back to the Welcome page, with nothing selected."""
        from aisquare.cli.ui.views.welcome import WelcomeView

        await self._show("welcome", self._new_welcome)
        self.sidebar.select(None)
        self._remember_selection(None)
        # The page says which project step 1 is on from its ``on_show``, but Textual sends
        # ``Show`` by comparing one layout with the next: a page hidden and shown again
        # before the next layout pass is sent none, and the doctor kept the scope of the
        # page just left (~1 in 6 runs of the welcome tests). Asked here as well.
        self.query_one(WelcomeView).tell_chosen()

    def _new_welcome(self) -> Widget:
        """The Welcome page, built when it is first shown (#45): at the start of a home with
        no project, or when asked for (``w``, a sign-in it started, the captain's stop)."""
        from aisquare.cli.ui.views.welcome import WelcomeView

        return WelcomeView(escape_key=self.escape_key, id="welcome")

    def on_welcome_view_progress(self, event: WelcomeView.Progress) -> None:
        """Welcome added a project or started an agent: the sidebar shows it now."""
        self.refresh_data()

    def on_welcome_view_connected(self, event: WelcomeView.Connected) -> None:
        """Welcome ran the doctor's Connect: the checks run again, as after a Doctor-view fix."""
        self.run_doctor()

    def on_welcome_view_chosen(self, event: WelcomeView.Chosen) -> None:
        """While Welcome is shown, the Doctor answers for the project its step 2 answers for."""
        if self.content.current == "welcome":
            self.doctor_scope = event.project_id

    async def action_quit_anywhere(self) -> None:
        """``ctrl+q``: :meth:`action_quit`, from wherever focus is but an agent's pane
        (:meth:`check_action`)."""
        await self.action_quit()

    async def action_quit(self) -> None:
        """``q`` and ``ctrl+q``: quit, unless a restart, stop, pause or resume of many agents
        (Settings ▸ Fleet's, a card's) still runs, which is refused with a toast as Update and
        Uninstall refuse it.

        A quit cannot stop its thread: the screen went, ``asyncio.run`` joined the thread
        with the terminal blank for as long as the rest of the agents took, minutes for a
        restart of all, and each agent's toast after the quit was lost (review of #266,
        round 3). An agent view's own Stop or Restart, a few seconds, is left to the quit.
        """
        from aisquare.cli.ui.views.fleet_bulk import BULK_WORKER

        writers = _writing_workers()
        many = (BULK_WORKER, *_quit_menu_words())
        running = self._work_running({name: writers[name] for name in many})
        if running is not None:
            self.notify(f"{running} is still running — quit when it ends", severity="warning")
            return
        self.quit_line = quit_line(len(self._live_agents()))
        await super().action_quit()

    def action_whats_new(self) -> None:
        """The palette's *What's new* (WN1), as Settings' link opens it."""
        from aisquare.cli.ui import whats_new

        whats_new.open_again(self)

    def action_quit_menu(self) -> None:
        """``Q`` and the palette's *Quit…*: quit rlx, quit rlx and stop agents, or restart the
        agents (QR1, ``cli.ui.quit_menu``). ``q`` keeps its meaning: this is the second step."""
        from aisquare.cli.ui import quit_menu

        quit_menu.open_menu(self, self.action_quit)

    quit_line: str | None = None
    """What the terminal is told once the screen is gone (Q12): the agents that go on running
    without rlx, counted off the frame on screen; ``None`` when none does."""

    hand_off: tuple[str, ...] | None = None
    """The ``aisquare`` command this terminal goes to when asq quits (``run_ui``)."""

    quit_asked_by: instances.QuitRequest | None = None
    """The asq that asked this one to quit (:class:`QuitAsked`), for ``run_ui`` to say so in
    this terminal once the screen is gone."""

    async def on_quit_asked(self, event: QuitAsked) -> None:
        """Another asq, of another release, asked this one to quit to start in its place
        (#17): quit as ``q`` does, its refusals included (a restart of the fleet still
        running), which the asker waits out and then says."""
        self.notify(
            f"{event.request.who} asked this rlx to quit, to start in its place",
            severity="warning",
            timeout=10,
            markup=False,
        )
        await self.action_quit()
        if self._exit:  # not when the quit was refused: a quit later is the person's own
            self.quit_asked_by = event.request

    def _doctor_manager(self, cwd: Path | None) -> tuple[ProjectInfo, FleetAgent] | None:
        """The manager *Ask the manager* asks (ruling Q2), from the frame on screen (no read):
        the live manager of the project the report is about, else, for the machine's own
        report, the first project's that has one."""
        snapshot = self.snapshot
        if snapshot is None:
            return None
        projects = list(snapshot.projects)
        if cwd is not None:
            projects = [p for p in projects if p.root == cwd]
        for project in projects:
            for status in snapshot.agents.get(project.id, []):
                if _live_manager(status):
                    return project, status.agent
        return None

    def _doctor_manager_name(self, cwd: Path | None) -> str | None:
        found = self._doctor_manager(cwd)
        if found is None:
            return None
        return f"{project_service.display_name(found[0])}'s manager"

    def on_doctor_view_ask_manager(self, event: DoctorView.AskManager) -> None:
        """Hand the row's fix to the manager (ruling Q2): typed into it when it waits, else a
        board note to it, as ``fleet tell`` does; never asq's person at a command line."""
        found = self._doctor_manager(event.cwd)
        if found is None:
            self.notify(
                "no manager runs to ask — start one from a project's "
                f"{names.called('manager')} tab",
                severity="warning",
                markup=False,
            )
            return
        project, manager = found
        check, text = shown_name(event.check.name), ask_text(event.check)

        def ask() -> None:
            try:
                fleet_service.tell(project, manager.label, text, agent_id=manager.id)
            except Exception as exc:
                self.call_from_thread(
                    self.notify, f"{check}: the manager was not asked — {exc}",
                    severity="error", markup=False,
                )  # fmt: skip
                return
            name = project_service.display_name(project)
            self.call_from_thread(
                self.notify, f"asked {name}'s manager to fix {check}", markup=False
            )

        self.run_worker(ask, thread=True, name=ASK_WORKER, exit_on_error=False)

    def on_doctor_view_hand_off(self, event: DoctorView.HandOff) -> None:
        """Update or Uninstall in the Doctor view: quit, and let ``run_ui`` hand over.

        Never under work that is still writing, which quitting would cut off (asyncio.run
        then joins its thread with the terminal blank, and the hand-over can replace the
        install under it): any worker :func:`_writing_workers` names, in any view, shown
        or not (rounds 15 and 16 of #257), is refused with a toast.

        Every other worker still running is waited out instead (:meth:`_holding_the_quit`):
        the reads asq starts on its own schedule, the accounts read on every two-second
        tick. Refused for them, Update and Uninstall were refused for much of the time,
        and a retry had the same odds (round 20). Waited for by default, not by a list of
        the reads that write: rounds 19 to 22 each found a read, filed as one that writes
        nothing, that opened the store or wrote a cache. None starts once ``hand_off`` is
        set (:class:`_WorkerThreads` holds them), so none can start between the last look
        and the quit either.

        A read that never ends (a store on a hung mount) would hold the quit for good, with
        nothing on screen after the first toast: past ``_HAND_OFF_PATIENCE`` the wait names
        what still runs, and a second press calls the hand-over off (round 23).
        """
        if self.hand_off is not None:
            if self._hand_off_overdue:
                self._call_off_hand_off()
            return  # already handing over, once the reads running end
        running = self._work_running(_writing_workers())
        if running is not None:
            self.notify(f"{running} is still running — try again when it ends", severity="warning")
            return
        # The button pressed: the ⬆ dialog's hands over as Doctor's Update does, and is
        # not named so (REVIEW-RC092-MI, nit 4).
        if event.args == UPDATE_HAND_OFF:
            button = "Restart & update"
        else:
            button = _HANDED_OVER.get(event.args[0], event.args[0])
        # The others as the registration's beat thread last read them: the UI thread reads no
        # folder (review of #462). An asq that started since is the command's to refuse.
        registration = instances.this_registration()
        others = (
            ()
            if registration is None
            # What a move of the home left paused, brought back: nothing is installed under
            # another rlx window (0.10.2.1).
            or (event.args == UPDATE_HAND_OFF and self._resuming_only)
            # A move of rlx's files closes the other windows itself, and said so in its dialog.
            or event.args[0] == "move-home"
            # Not the rlx service: the command stops it, and the upgrade starts it again, itself
            # (``lifecycle.running_asqs`` leaves it out the same way; #32, #1743).
            else tuple(i.label for i in registration.others if i.kind != "service")
        )
        refusal = lifecycle_service.asqs_refusal(
            event.args[0], others, again=f"press {button} again"
        )
        if refusal is not None:
            # Refused here as the command refuses it (#17), before this asq quits for nothing.
            self.notify(refusal, severity="warning", timeout=10, markup=False)
            return
        self.hand_off = event.args
        self._hand_off_since = _hand_off_clock()
        self._hand_off_overdue = False
        if self._holding_the_quit():
            self.notify("rlx quits once the reads running end", timeout=4)
        self._exit_when_read()

    def _exit_when_read(self) -> None:
        """Quit once no worker holds the quit; until then, look again shortly.

        The writers are waited for here too: one started from a page while the reads
        were waited out is cut off by a quit as much as any.

        A hand-over called off ends the polling here, not only by the timer's stop: the timer
        queues each poll (``set_timer`` goes by ``call_next``), and a poll already queued when
        the second press was handled would quit asq with nothing to hand over (round 24).
        """
        if self.hand_off is None:
            return  # called off (_call_off_hand_off): a poll queued before the press ends here
        running = self._holding_the_quit()
        if not running:
            self._worker_threads.drop_held()
            if self.hand_off[:1] == ("uninstall",) and self._remote is not None:
                # Off, not only stopped as a quit leaves it: every phone signed out (its
                # farewell drained before the exec, run_ui) and the switch saved off. Stopped,
                # remote.json kept the devices, the link and the passphrase past an Uninstall
                # without --purge, and the first asq after a reinstall brought Remote back,
                # its phones let in by their cookies (review of #259, remote focus, 12/12).
                # An Update's asq --reopen brings it back, read-only.
                self._remote.turn_off(wait=False)
            self.exit()
            return
        waited = _hand_off_clock() - self._hand_off_since
        if not self._hand_off_overdue and waited >= _HAND_OFF_PATIENCE:
            self._hand_off_overdue = True
            again = "the ⬆ row" if self.hand_off == UPDATE_HAND_OFF else "Update or Uninstall"
            self.notify(
                f"Still waiting for {_in_words(running)} after {waited:.0f} s. Press {again} "
                "again to stay in rlx; quit, and it runs once they end.",
                severity="warning",
                timeout=10,
            )
        self._hand_off_poll = self.set_timer(_QUIT_POLL, self._exit_when_read)

    def _call_off_hand_off(self) -> None:
        """Stay in asq: stop waiting, and start the reads held meanwhile, once each.

        Until round 23 a hand-over always ended in a quit, so a read held back lost
        nothing. Now asq carries on, and a page left as the wait found it showed the old
        project's doctor report under the new one's name, a Settings tab with no slot to
        pick, Welcome's path box never judged and an empty Project Doctor tab (round 24 of
        #257). Each held read starts once, for a node still in the app
        (:meth:`_WorkerThreads.release`); the ticks go on as they did. One that cannot start
        is said, and the rest still start (round 25).
        """
        if self._hand_off_poll is not None:
            self._hand_off_poll.stop()
        if self.hand_off == UPDATE_HAND_OFF:
            self._forget_press()  # the ⬆ update that recorded it will not run
        self.hand_off = None
        self._hand_off_overdue = False
        self.notify("Called off: rlx carries on", timeout=4)
        for name, exc in self._worker_threads.release():
            self.notify(
                f"could not start {_in_words([name])} again: {exc}",
                severity="warning",
                timeout=6,
                markup=False,
            )

    def _holding_the_quit(self) -> list[str]:
        """The workers a quit would cut off that still run, by name: any thread worker but
        Textual's own and those :func:`_cut_off_workers` names, whether it is still to start,
        running, or cancelled with its thread still running (:class:`_WorkerThreads`).

        A quit cannot stop a thread worker: Textual's cancel leaves its callable running,
        asyncio.run joins its thread with the terminal blank, and the hand-over can replace
        the install under it. A task worker is cancelled at its next await, and Textual's
        own include one that never ends (the Onboard view's ``DirectoryTree`` loader), so
        those are left to the quit, as is the thread that loader starts for each folder.
        Every worker the UI starts is a thread worker (tests/test_ui_writing_workers.py);
        the hand-over tests run both kinds.
        """
        return sorted(self._worker_threads.still_running() - _cut_off_workers())

    def _work_running(self, named: dict[str, str]) -> str | None:
        """What work of ``named`` still runs, in the toast's words, else ``None``."""
        return next(
            (named[w.name] for w in self.workers if w.name in named and not w.is_finished),
            None,
        )

    def on_doctor_refreshed(self, event: DoctorRefreshed) -> None:
        """A view re-ran the doctor after a one-click fix — follow it.

        Without this the sidebar keeps the pre-fix ✓/⚠/✗ counts and the old
        worst-findings lines until the user presses ``r``. A report about the
        scope we are showing is adopted as it is (no second run of the checks);
        one about another root — the Onboard view's, for the project it just
        registered — means our own report is stale, so we re-run ours.
        """
        if event.cwd == self._doctor_root:
            self.show_doctor(list(event.checks))
        else:
            self.run_doctor()

    # --- for tests and callers --------------------------------------------------------

    def current_view(self) -> Widget | None:
        """The widget the right pane shows right now."""
        return self.content.visible_content

    @staticmethod
    def projects() -> list[ProjectInfo]:
        with store_session() as store:
            return store.list_projects()


def _quit_menu_words() -> dict[str, str]:
    """The *Quit…* menu's writing workers (QR1), in a toast's words: its stop and restart of
    every agent, and the start's return of the agents its last quit stopped."""
    from aisquare.cli.ui import quit_menu

    return quit_menu.WORKER_WORDS


def _writing_workers() -> dict[str, str]:
    """Every worker that writes when someone asks it to, by name, in a toast's words.

    One rule on the app's worker manager, where views kept a flag each (a bool, a set, a
    property) and the next writer was missed: the Project tab's Start manager, an agent's
    Stop and Restart all quit under an Update (round 16 of #257; Explainability's writes
    were on the list until its view went dormant). The views' own name constants, imported
    here so the import block stays as it is. The AISquare sign-in is left out
    (:func:`_cut_off_workers`).

    Every other thread worker is waited out rather than refused
    (``FleetApp._holding_the_quit``), so a writer missing here is still never cut off;
    listed, it is refused with its name, before asq stops starting its reads.
    """
    from aisquare.cli.ui import (
        kimi_dialog,
        manager_dialogs,
        persona_dialogs,
        project_code,
        provider_dialog,
        remote_workers,
        spawn,
        stop,
        suspended_bar,
        trust_notice,
    )
    from aisquare.cli.ui.views import (
        accounts,
        agent,
        captain,
        clone,
        doctor,
        fleet_bulk,
        onboard,
        personas_tab,
        project,
        settings,
        settings_files,
        settings_tray,
        start_at_login,
        tmux_page,
        usage_sharing,
        welcome,
        your_week,
    )

    return {
        settings_files.DELETE_WORKER: "deleting the older copy of rlx's files",
        start_at_login.WRITE_WORKER: "the login item's change",
        ANSWER_WORKER: "Your week's answer",
        your_week.REMEMBER_WORKER: "Your week's count",
        your_week.MAKER_WORKER: "the start of your agent",
        your_week.KEEP_WORKER: "your card's choices",
        your_week.PLACE_WORKER: "the place you chose",
        SERVICE_START_WORKER: "the start of rlx's service",
        WATCHER_WORKER: "the watcher's restart",
        settings_tray.SERVICE_START_WORKER: "the start of rlx's service",
        doctor.FIX_WORKER: "a fix",
        doctor.ASK_WORKER: "a question to the manager",
        onboard.ONBOARD_WORKER: "a folder's setup",
        clone.CLONE_WORKER: "a repository's clone",
        welcome.worker_name("onboard"): "a folder's setup",
        welcome.worker_name("connect"): "Connect",
        welcome.worker_name("choose"): "the default agent's save",
        welcome.worker_name("sign-in"): "a sign-in's start",
        welcome.worker_name("manager"): "a manager start",
        project.SPAWN_WORKER: "a manager start",
        settings.NICKNAME_WORKER: "a project's rename",
        stop.STOP_WORKER: "an agent's stop",
        spawn.SPAWN_WORKER: "an agent's spawn",
        persona_dialogs.IMPORT_WORKER: "a persona's import",
        personas_tab.ATTACH_WORKER: "a persona's attachment",
        personas_tab.MIGRATE_WORKER: "the one-time copy of the project personas to yours",
        captain.TELL_WORKER: "a line to the captain",
        captain.VOICE_WORKER: "the captain's speaker switch",
        remote_workers.TOKEN_WORKER: "Settings ▸ Remote's save of the ngrok token",
        agent.RESTART_WORKER: "an agent's restart",
        agent.PAUSE_WORKER: "an agent's pause",
        agent.MOVE_WORKER: "an agent's move to another account",
        suspended_bar.RESUME_WORKER: "a suspended agent's resume",
        project_code.TAKE_BACK_WORKER: "an answer about a project's own code",
        trust_notice.TRUST_ANSWER_WORKER: "an answer about a project's own code",
        fleet_bulk.BULK_WORKER: "a restart, stop, pause or resume of many agents",
        **_quit_menu_words(),
        tmux_page.ACT_WORKER: "Settings ▸ tmux's close or adopt of a window",
        accounts.SIGN_OUT_WORKER: "an AISquare sign-out",
        accounts.COMPLETE_WORKER: "a Claude sign-in",
        accounts.ABANDON_WORKER: "a Claude sign-in's discard",
        accounts.REMOVE_WORKER: "an account's removal",
        accounts.ARRANGE_WORKER: "an account change",
        accounts.RENAME_WORKER: "an account's rename",
        accounts.ADOPT_WORKER: "a conversation's adoption",
        kimi_dialog.ADD_WORKER: "a Kimi account's add",
        provider_dialog.ERGO_ADD_WORKER: "an Amazon Ergo account's add",
        usage_sharing.SHARE_WORKER: "the usage-sharing switch",
        usage_sharing.PING_WORKER: "the daily active ping's switch",
        CONSENT_WORKER: "the answer to the usage-sharing question",
        MANAGER_WORKER: "a manager's stop, or its wrap-up",
        manager_dialogs.ADD_WORKER: "a manager start",
        PROJECT_REMOVE_WORKER: "a project's removal",
        PROJECT_FRESH_WORKER: "a project's fresh start",
        PROJECT_CODENAME_WORKER: "a project's new codename",
        AGENT_RENAME_WORKER: "an agent's rename",
        REATTACH_WORKER: "the update's restart of the agents it kept",
        PRESS_WORKER: "the update's record of the running agents",
    }


def _waited_reads() -> dict[str, str]:
    """Every read a hand-over waits out, by name, in a toast's words.

    What the overdue toast names (``FleetApp._exit_when_read``), in the voice of the
    refusal's :func:`_writing_workers`: it listed the workers by name, ``doctor``,
    ``shell-accounts``, ``welcome-validate`` (round 24 of #257). tests/test_ui_writing_workers.py
    checks that every read the UI starts is here.
    """
    from aisquare.cli.ui import (
        attach,
        board,
        fresh,
        home_gone,
        move_files,
        one_model_block,
        persona_dialogs,
        quit_menu,
        remote_workers,
        spawn,
        terminal,
        trust_notice,
        whats_new,
        wrapped,
    )
    from aisquare.cli.ui.views import (
        accounts,
        agent,
        app_settings,
        captain,
        doctor,
        fleet_bulk,
        resources,
        settings_files,
        settings_power_saver,
        settings_tray,
        start_at_login,
        tmux_page,
        welcome,
        your_week,
    )

    return {
        home_gone.LOOK_WORKER: "the look for rlx's files",
        settings_files.READ_WORKER: "where rlx's files are",
        move_files.COUNT_WORKER: "how much rlx's files take",
        move_files.TIDY_WORKER: "what rlx could free first",
        move_files.CHECK_WORKER: "the look at the folder you named",
        move_files.OLDER_SIZE_WORKER: "how much the older copy takes",
        start_at_login.READ_WORKER: "whether rlx starts at login",
        settings_tray.DETECT_WORKER: "which terminal app is yours",
        settings_tray.SERVICE_READ_WORKER: "whether rlx's service runs",
        settings_power_saver.MACHINE_WORKER: "the machine's size, for power saver's limits",
        settings_power_saver.NOW_WORKER: "rlx's share of the machine now",
        settings_power_saver.FILE_WORKER: "power saver's switch, as the file holds it",
        trust_notice.TRUST_LOOK_WORKER: "the look at the projects you trust",
        _DOCTOR_WORKER: "the doctor's checks",
        FLEET_WORKER: "the sidebar's read of the fleet",
        CHECK_WORKER: "the release check",
        PLAN_WORKER: "how rlx updates here",
        REFRESH_WORKER: "the update dialog's ask of PyPI",
        ACCOUNTS_WORKER: "the accounts' read",
        HEADROOM_WORKER: "the accounts' headroom",
        POWER_SAVER_WORKER: "power saver's tick",
        NET_WORKER: "the network check",
        FLUSH_WORKER: "the DNS flush",
        REVIVE_WORKER: "bringing back agents killed from outside rlx",
        doctor.ROUTE_WORKER: "how rlx was installed",
        accounts.USAGE_WORKER: "the accounts' usage",
        accounts.CREDITS_WORKER: "the workspaces' credits",
        accounts.SESSIONS_WORKER: "the sessions on this machine",
        accounts.AUTO_USAGE_WORKER: "automatic usage management's line",
        one_model_block.ROWS_WORKER: "the one model for every agent",
        accounts.ADOPT_LIST_WORKER: "the conversations to adopt",
        accounts.LOGIN_OPEN_WORKER: "a Claude log-in's stored login",
        accounts.LOGIN_POLL_WORKER: "a Claude sign-in's check",
        agent.LABELS_WORKER: "an agent's account names",
        agent.TASK_WORKER: "an agent's task",
        agent.OFFER_WORKER: "the account a limited agent can move to",
        board.LABELS_WORKER: "a board's account names",
        board.HISTORY_WORKER: "a board's task history",
        MANAGER_LOOK_WORKER: "the look at what a manager still has",
        wrapped.CONVERSATION_WORKER: "a conversation that is over",
        fleet_bulk.PLAN_WORKER: "Settings ▸ Fleet's read of the running agents",
        quit_menu.PLAN_WORKER: "the Quit menu's read of the running agents",
        resources.SAMPLE_WORKER: "Agent resources' read of the agents",
        tmux_page.READ_WORKER: "Settings ▸ tmux's read of the windows",
        app_settings.ACCOUNTS_WORKER: "App settings' accounts",
        app_settings.SIZE_WORKER: "App settings' disk size",
        welcome.worker_name("look"): "Welcome's checks",
        welcome.worker_name("candidates"): "Welcome's folder list",
        welcome.worker_name("validate"): "Welcome's folder check",
        spawn.ACCOUNTS_WORKER: "the Spawn dialog's accounts",
        spawn.ROLE_AGENT_WORKER: "the Spawn dialog's agent for its Binary",
        spawn.DEFAULT_WORKER: "the Spawn dialog's default account",
        attach.TARGETS_WORKER: "the persona target picker's list",
        persona_dialogs.SKILLS_WORKER: "the Import dialog's skill list",
        captain.BAR_WORKER: "the captain's bar",
        captain.MIC_WORKER: "the captain's microphone check",
        remote_workers.CHECK_WORKER: "what Remote needs",
        remote_workers.RESTORE_WORKER: "Remote's wait for the one turning off",
        terminal.WSLPATH_WORKER: "a pasted Windows path's conversion",
        fresh.PLAN_WORKER: "Start fresh's read of the project",
        STAR_WORKER: "the GitHub star ask's look at gh",
        whats_new.WHATS_NEW_WORKER: "the look for what's new in this release",
        SHARE_WORKER: "the look at your weeks",
        your_week.PICTURE_WORKER: "the card's picture",
        your_week.SHOW_WORKER: "the folder's window",
        MADE_WORKER: "the look at what your agent made",
        your_week.ACCOUNT_WORKER: "the account your agent would run on",
        your_week.LOOK_WORKER: "the look at your card's choices",
    }


def _in_words(names: list[str]) -> str:
    """``names``, workers a hand-over waits for, as the toast says them: a read or a writer
    in its words (:func:`_waited_reads`, :func:`_writing_workers`), any other as "a read"."""
    words = {**_waited_reads(), **_writing_workers()}
    said = list(dict.fromkeys(words.get(name, "a read") for name in names))
    return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"


def _cut_off_workers() -> frozenset[str]:
    """The workers a hand-over leaves to the quit, which loses nothing of theirs.

    The AISquare sign-in: it waits for the browser until a token arrives, a quit
    cancels that wait (``AccountsView.on_unmount``) and nothing is stored past a cancel.
    Waited for, it held Update and Uninstall for the device code's lifetime, 10 to 15
    minutes (round 16 of #257). Welcome's wait for the manager's folder-trust answer, for the
    same reason: it waits on a human for up to half an hour and writes nothing (the coders
    then start in a worker of their own, which is waited for). And the usage sweep and the
    Usage & stats page's read, and Your week's of its figures:
    the sweep records each session in a transaction of its own and resumes from where
    the record stopped, so a quit mid-way costs the sessions not yet read and nothing
    else, while a first sweep over a long history can take half a minute. Every other
    thread worker is waited for, a new one too.
    """
    from aisquare.cli.ui.views import accounts, usage_sharing, usage_stats, welcome, your_week

    return frozenset(
        {
            your_week.LOAD_WORKER,
            accounts.SIGN_IN_WORKER,
            welcome.TRUST_WORKER,
            USAGE_SWEEP_WORKER,
            usage_stats.LOAD_WORKER,
            usage_stats.SWEEP_WORKER,
            usage_sharing.SHIP_WORKER,
            usage_sharing.PREVIEW_WORKER,
            usage_sharing.USAGE_WORKER,
            CONSENT_DUE_WORKER,
        }
    )


REMOTE_QUIT_QUIET_SECONDS = 0.5
"""How long ``run_ui`` waits for a Remote still stopping before it says that it is."""

_HANDED_OVER = {
    "upgrade": "Update",
    "uninstall": "Uninstall",
    "ui": "Opening rlx again",
    "move-home": "The move of rlx's files",
}
"""The Doctor's button for each command it hands over (``doctor.HAND_OFFS``), and what the page
of a home that went away does once it is back (``FleetApp._home_answered``)."""

_ASQS_OWN_FLAGS = frozenset({"--reopen", "--one-click"})
"""The hidden flags asq hands over with, to open it again afterwards: never in a command
a person is told to type."""


def _hand_off_undone(hand_off: tuple[str, ...]) -> str:
    """What a Ctrl-C in the quit's waits says of the hand-over it ends: that the Update or
    Uninstall did not run, and the command that runs it, with this process's global flags.

    The Ctrl-C ends the process at once (``remote_server._remote_quit_now``), and said
    nothing of it: a user who pressed it to hurry the upgrade along could not tell that
    ``aisquare upgrade`` never ran (round 4 of #259). ``--reopen`` and ``--one-click`` are
    asq's own, to open it again once the command is done, and not asked of a command typed
    in a shell.
    """
    from aisquare.core import selfcli

    args = [arg for arg in hand_off if arg not in _ASQS_OWN_FLAGS]
    button = _HANDED_OVER.get(args[0], args[0]) if args else "the hand-over"
    command = install_route.command_line([prog.word(), *selfcli.global_flags(), *args])
    return f"⚠ {button} did not run: rlx quit at the Ctrl-C — `{command}` runs it"


def restart_word(receipt: fleet_service.RestartReceipt) -> str:
    """``resumed`` when the row the restart replaced was a paused one (Resume, from its header,
    its menu or Resume all), else ``restarted``: after Resume the toast read "✓ restarted"
    (0.10.1's exploratory test). The service's own test of a paused row, on the receipt."""
    replaced = receipt.replaced
    paused = replaced.ended_at is not None and replaced.paused_at is not None
    return "resumed" if paused else "restarted"


def quit_line(live: int) -> str | None:
    """The line a quit leaves in the terminal (Q12 of the UX audit): quitting rlx stops no
    agent, and a person who quit to stop them was told nothing. ``None`` for none running."""
    if live == 0:
        return None
    return f"rlx quit: {'1 agent keeps' if live == 1 else f'{live} agents keep'} running"


def run_ui(**options: Any) -> None:
    """Run the fleet UI until the user quits; then say what its last saves could not land,
    see out a phone's write that still runs, saying so (a Ctrl-C there quits at once), and
    hand the terminal to the command Update or Uninstall asked for, if one did, once the R
    panel's own writes of ``remote.json`` have landed and the pushes sent to the phones have
    gone out.

    A Remote that was on stops on a thread of its own at quit (``on_unmount``), so the
    screen did not freeze while uvicorn and ngrok wound down; the process waits for
    them here, with the terminal back, and never ends before its ngrok. A Ctrl-C in
    that wait quits at once as well, its ngrok stopped first: a phone's write still
    running is what holds a stop up (uvicorn waits for the request), and raised out of
    here the Ctrl-C was Click's "Aborted!", after which Python's exit waited for the
    write all the same, silently. What the quit could not save is said before either
    wait, so a quit at once keeps it; an Update or Uninstall it drops is said as it quits
    (:func:`_hand_off_undone`). A hangup or a SIGTERM ends the process as ever, its ngrok
    first (``ngrok_ends_with``).

    Before anything, the instance gate (``instance_gate.admit``, #17): beside a live asq of
    another release this one starts nothing, unless that one quits on a yes. Passed, it is
    registered until the waits above are over, and leaves the registry before a hand-over.
    """
    from aisquare.cli.ui import instance_gate

    registration = instance_gate.admit()
    try:
        hand_off = _run_registered(registration, options)
    finally:
        if registration is not None:
            registration.deregister()
    # The terminal is ours again, and Remote, its ngrok, the panel's writes, the phones' and
    # the pushes are done: give it to the command, whose exec skips what an exit would run.
    if hand_off is not None:
        from aisquare.core import selfcli

        selfcli.exec_self(hand_off)


def renew_the_watcher() -> str | None:
    """``watch.renew_at_the_apps_start``, its module loaded off the UI thread."""
    from aisquare.services import watch

    return watch.renew_at_the_apps_start()


def _run_registered(
    registration: instances.Registration | None, options: dict[str, Any]
) -> tuple[str, ...] | None:
    """:func:`run_ui` once the gate is passed: the app, run, and the waits after it; the
    command it hands over to, if one."""
    # A home whose Remote was set up before Remote had a switch has it written on, once,
    # before the app reads it (#46: no one is cut off by the upgrade).
    experimental.settle_remote()
    # The terminal asq opened in, for the tray's Open rlx, whose service has none (#94).
    from aisquare.core import terminal_app

    terminal_app.remember()
    # The release check runs in the asq a person opens, never in an app a test builds unless
    # the test passes one: each FleetApp started a check worker and an hourly ask, one more
    # thread worker beside the reads the UI tests time (Windows CI on bff5c05e). So does the
    # start's record of the release it runs, which says once after an update to restart agents,
    # the start of rlx's service when it is meant to run and none does (SV2), and the star
    # engine (ST1), whose look asks gh: no test asks it unless it passes one. So does the
    # return of the agents rlx's last quit stopped (QR1), which restarts agents.
    from aisquare.services import quit_choices

    app = FleetApp(
        **{
            "release_check": updates_service.check_for_release,
            "restart_check": updates_service.restart_after_update,
            "star": True,
            "whats_new": True,
            "service_start": service_host.start_when_meant,
            # The agents a "Quit rlx and stop agents" stopped come back (QR1).
            "bring_back": quit_choices.bring_back_waiting,
            "renew_the_watcher": renew_the_watcher,
            **options,
        }
    )
    if registration is not None:
        registration.start()  # the heartbeat, and the look for another asq's quit request
    # A hangup or a SIGTERM ends the ngrok of a Remote up here first, one turned on later
    # included (``FleetApp.remote_guard``); Remote off, nothing of it is loaded for this (#46).
    guard = getattr(app, "remote_guard", None)
    if guard is None:
        guard = contextlib.ExitStack()
    if hasattr(app, "ends_ngrok_on_signals"):
        app.ends_ngrok_on_signals = True
    if getattr(app, "remote", None) is not None:
        from aisquare.cli.ui.remote_control import ngrok_ends_with

        guard.enter_context(ngrok_ends_with())
    with guard:
        app.run()
        # Read with getattr so an app still needs only `run()`, `unsaved` and `remote` to be
        # run here.
        hand_off = getattr(app, "hand_off", None)
        undone = None if hand_off is None else _hand_off_undone(hand_off)
        asked = getattr(app, "quit_asked_by", None)
        if asked is not None:
            stderr_console().print(
                f"rlx quit: {asked.who} asked it to, to start in its place",
                markup=False,
                highlight=False,
            )
        said = getattr(app, "quit_line", None)
        if said is not None:
            stderr_console().print(said, markup=False, highlight=False)
        for line in app.unsaved:
            stderr_console().print(f"⚠ {line}", markup=False, highlight=False)
        # Remote, and any turned off while rlx ran and still stopping (#46); none while off.
        remotes = [
            remote
            for remote in (getattr(app, "remote", None), *getattr(app, "remotes_stopping", ()))
            if remote is not None
        ]
        remote_server = sys.modules.get("aisquare.services.remote_server")
        try:
            for remote in remotes:
                if not remote.wait_until_off(REMOTE_QUIT_QUIET_SECONDS):
                    stderr_console().print("stopping Remote (its server and ngrok)…", markup=False)
                    remote.wait_until_off()
                if hand_off is not None:
                    # The R panel's writes of remote.json (the write switch, a revoke) run on a
                    # thread an exit joins and the exec skips; the stop above waited for them
                    # only when this asq served Remote (round 4 of #259).
                    remote.writes_done()
        except KeyboardInterrupt:
            try:  # the thread that would stop ngrok ends with the process
                for remote in remotes:
                    remote.stop_tunnel_now()
            finally:
                if remote_server is None:  # nothing of Remote here: the Ctrl-C as ever
                    raise
                remote_server._remote_quit_now(undone)
        # A phone's write still running would hold the exit as long as it runs: said, not silent.
        if remote_server is not None:
            remote_server.remote_wait_for_writes(undone)
        if hand_off is not None:
            # The "Remote is off" a turn-off or the quit's auto-off sent the phones goes out on
            # a daemon thread, which an exit waits for (`push_drain`, at exit) and the exec
            # would kill mid-send (round 5 of #259).
            pushes = sys.modules.get("aisquare.services.remote_push")  # loaded by all that push
            try:
                if pushes is not None:
                    pushes.push_drain()
                # A copy made just before the press is still queued or being written on the
                # clipboard thread: `flush` runs at exit, and the exec runs no exit handler,
                # so pbcopy got it cut short or never (review of #266, round 3).
                clipboard.flush()
            except KeyboardInterrupt:
                if remote_server is None:
                    raise
                remote_server._remote_quit_now(undone)
    return hand_off
