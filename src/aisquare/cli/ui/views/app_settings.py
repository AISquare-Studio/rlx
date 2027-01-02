"""App settings: the machine-wide settings, whatever project is open.

Four tabs. *Agent settings* (shown first) is everything ``~/.rlx/config.toml``
holds that is not about one project: the user's coding agent, then the agent,
permission, worktree, persona and account per role, the fleet's escape key, agent cap,
worktree root and native-teams switch, how launches pick an account, what a usage limit
does, whether finished agents are stopped and after how long idle (``[fleet]
auto_stop_finished`` and ``auto_stop_idle_minutes``, QT1), what the accounts share and each
role's binding (``team bind``). *User preferences*
holds ``[updates]``, *Check for a new release daily* (``updates.check``), and in its
*Advanced*, *Confirmations*: the actions whose box was ticked *Don't ask again*
(``ui.dont_ask``, R17), and *Ask again before every action*, which empties it at once.
*Display* (R17) is ``[ui]``'s on/off switches for what ``asq`` shows (account usage, agent
marks, the live count, the fade, the bell, power saver's quick toggle, the board's autoscroll,
the project directory):
each applies and is saved as it is ticked (``settings.set_display_choice``). *Remote* is a
way into Remote control, one page that ``R`` opens too (``views.remote``, Q17). Save, Reload
and Reset all sit under the tabs and act on the first two; they hide on *Display* and
*Remote*, whose every control acts at once.

**What shows, and what is folded** (#41, the owner's D8: the bare minimum that works in
view, the rest a click away). *Agent settings* shows how launches pick an account and what
a usage limit does; its *Advanced* holds the user's coding agent, the roles, the fleet, the
rest of the accounts' rules and the role bindings; and last, under it, the *Captain
(experimental)* box (``views.settings_captain``: it saves at once), which topped the tab
until Q18. *User preferences* shows its switch, and
folds *Confirmations* and the note on setting one from a shell. *Display*'s rows are one
line each, so all of them fit an 80x24 tab. *Remote* says whether Remote is on, with *Open
Remote control*. A Save refused for a folded field opens that *Advanced*, so the reason is
never out of sight. The project's own
Settings tab keeps what IS the project's (its nickname). Written through
``core.config.save_config`` — the one writer, which keeps only what the person set,
a choice of the default's own value included (CF1) — and re-read
after every save so the form shows what the file holds. ctrl+z of the first change ever
made to a setting takes it back to not set (``services.settings.added_since``), so it
follows the system default again. Precedence: a per-spawn
flag beats this file beats the system default; no value here is read from the
environment.

Every tab is built of the settings kit (``cli.ui.settings_kit``, SU1): sections, and rows of a
label column and a control column, every control at one x and one line tall. *Search settings*
sits on the page's title line: it lists the rows whose label or help holds what is typed, as
``Tab / Section / Setting``, and Enter or a click goes to one (its *Advanced* opened, its control
focused). It searches the rows themselves, so a new row is found with no other change. What a
setting does is said in one place, the two-line panel over Reset all (SU2,
``settings_kit.HelpPanel``): for the row under the mouse, else the one the keyboard is on. Under
a row only what is so now is drawn (a status, a refusal).

Reset all settings to default asks first, in place (``ui.confirm_button``): its first
press arms it and puts the backup it will keep in the note line under the buttons; a
second press moves the file aside (``services.settings.reset_settings``) and names the
backup it kept; moving it back undoes the reset.

Model and effort per role are NOT here on purpose: they live in ``team harness`` and
``AISQUARE_MODEL_<ROLE>`` / ``AISQUARE_EFFORT_<ROLE>``, one home per concept, the rule
that deleted ``bins`` in #56. #98 asked to reverse that; the proposed default, kept until
the owner decides, is that they stay out. The binary is a binding's, and bindings ARE here
(#98): the *Presets* section (*Role bindings* until Q15), last in *Agent settings*'
Advanced, lists each role ``team bind`` bound, with its binary, its environment (its
agent's home variable and its temp-files variable called out with their values, any other
variable by name only, since a value may be a token) and its args. *Edit* opens the bind
form on it, *Unset key…* and *Clear* are ``team bind --unset`` and ``--clear`` (*Clear*
asks in place, and the note line under the buttons says the whole binding goes); each
writes at once through ``services.settings``, the writers ``team bind`` uses, apart from
the form's Save. The
``[team]`` values here are the AGENT and the ACCOUNT per role (#145): the selects beside each role
write ``team.profiles.<role>.agent`` and ``.account`` — exactly what ``aisquare
team bind <role> --agent/--account`` write — through the same one writer. The
account is the middle rung of the account ladder a launch walks (``--account`` >
role binding > project default > machine default), and it is an account of the
role's agent. The user's coding agent (``[agents] default``) is the first row: the
fallback a launch runs when no account is usable; otherwise the agent of the first
account with room in the Accounts page's one order runs.

Permission is ONE value per role, for every agent: ``fleet.roles.<role>.permission``,
``WRITE:APPROVALS`` (``workspace:auto``…), which each agent's adapter maps to its own
flags. Left unset ("each agent's own"), the agent-specific row under it applies:
Claude Code's ``permission_mode``, Codex's ``sandbox``, ``approval_policy`` and
``approve_for_me``. Under each role, the flags its next ``fleet spawn`` passes
(:func:`launch_line`, ``services.fleet.permission_flags``) — for every agent when the
role has one permission — so a value is never saved without its meaning shown, or the
refusal a spawn would meet.

The persona per role (docs/plans/spawn-personas.md §3.8, P4) writes
``[fleet.roles.<role>].persona``, a machine-wide default, so the select lists the
personas every project can resolve: the user layer and the bundled ones
(``core.personas.catalogue(None)``), never one project's own. A configured name the
list lacks is shown as ``<name> (custom)``, so saving the form never silently drops
it; ``fleet spawn`` refuses it where it does not resolve, naming the key.

Save writes only the fields changed on the form since it was read, on either tab: the
file as it is then holds the rest, a ``config set`` or ``config reset`` made from a shell
meanwhile included.

Every re-read of the file (Save, Reload, Reset all) posts :class:`UiSettingsChanged`, so
the app, which holds ``[ui]`` for the sidebar rather than reading the file every tick,
follows at once. The Stop dialog posts it too when it saves *Don't ask again*, and the app
hands it back here (:meth:`AppSettingsView.follow_ui`): the page is kept alive once opened,
and its switch would otherwise read on over a file that says off.

Reached from *⚙ Settings ▸ App settings*: the Settings hub opens
``AppSettingsView(id="app-settings")``.
"""

from __future__ import annotations

import re
import shlex
import sys
import textwrap
from collections.abc import Collection, Iterable, Mapping
from typing import Any, ClassVar, Literal, NamedTuple, get_args

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.message import Message
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widget import Widget
from textual.widgets import (
    Button,
    Checkbox,
    Collapsible,
    Input,
    Label,
    Select,
    Static,
    Switch,
    TabbedContent,
    TabPane,
    Tabs,
)
from textual.widgets._select import SelectCurrent, SelectOverlay
from textual.worker import Worker, WorkerState

from aisquare.cli.ui import icons, names
from aisquare.cli.ui.attach import NewBindScreen
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.confirm_button import ConfirmButton
from aisquare.cli.ui.dont_ask import ASK_AGAIN, EVERY_ACTION_ASKS, said_not_asking
from aisquare.cli.ui.managers import RAIL_NAMES, RailPart
from aisquare.cli.ui.names_dialog import OwnNamesScreen
from aisquare.cli.ui.save_model import UNDO_BINDING, UNDO_SAID, CommitInput, SavesAsYouGo
from aisquare.cli.ui.settings_kit import (
    ButtonRow,
    DurationInput,
    ExplainsSettings,
    HelpPanel,
    Note,
    RowGroup,
    Section,
    SettingRow,
    SettingsSearch,
    duration_text,
    whole_number,
)
from aisquare.cli.ui.sidebar import rail_text, short_path
from aisquare.cli.ui.theme import icon_ink, rich_ink, role_ink
from aisquare.cli.ui.views.settings_captain import ExperimentalSection
from aisquare.cli.ui.views.start_at_login import StartAtLogin
from aisquare.core import claude_accounts as accounts_core
from aisquare.core import experimental, paths, personas, role_names
from aisquare.core.agent_adapters import (
    adapters,
    claude_provider,
    get_adapter,
    registered,
    requested_adapter,
)
from aisquare.core.agent_adapters.codex import APPROVAL_POLICIES
from aisquare.core.agent_adapters.types import (
    AgentAdapter,
    Approvals,
    PermissionIntent,
    WriteScope,
    fleet_extra_args,
    staged_label,
    store_dir,
)
from aisquare.core.config import (
    CLAUDE_PERMISSION_MODES,
    DEFAULT_ICON_STYLE,
    DEFAULT_MANAGER_LINE,
    ICON_STYLES,
    MANAGER_LINES,
    AccountsSettings,
    AppConfig,
    FleetRoleSettings,
    FleetSettings,
    Key,
    PowerSaverSettings,
    RoleLaunchProfile,
    TidySettings,
    UiSettings,
    UpdatesSettings,
    load_config,
    save_config,
)
from aisquare.models import BOSSMAN, ClaudeAccount
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from aisquare.services import one_model
from aisquare.services import settings as settings_service

PERMISSION_MODES: tuple[tuple[str, str], ...] = (
    *((mode, mode) for mode in CLAUDE_PERMISSION_MODES),
    ("(no flag)", ""),
)
"""Claude Code's ``--permission-mode`` choices (``core.config``), plus "pass no flag"."""
INTENTS: tuple[str, ...] = tuple(
    str(PermissionIntent(write, approvals))
    for write in get_args(WriteScope)
    for approvals in get_args(Approvals)
)
"""Every ``WRITE:APPROVALS`` a role's one permission can be (``PermissionIntent``)."""
INTENT_OPTIONS: tuple[tuple[str, str], ...] = (
    ("each agent's own (below)", ""),
    *((intent, intent) for intent in INTENTS),
)
"""``fleet.roles.<role>.permission``: unset, or one value mapped per agent."""

DEFAULT_ESCAPE_KEY = FleetSettings().escape_key
DEFAULT_WORKTREE_DIR = FleetSettings().worktree_dir
DEFAULT_MAX_AGENTS = str(FleetSettings().max_agents_per_project)
PICK_MODES: tuple[tuple[str, str], ...] = (
    ("the default account", "default"),
    ("the account with the most room left", "headroom"),
)
"""``[accounts] pick`` (#146): how a launch chooses when nothing names an account."""
ON_LIMIT_MODES: tuple[tuple[str, str], ...] = (
    ("wait for the reset, on the same account", "wait"),
    ("switch to the account with the most room left", "switch"),
)
"""``[accounts] on_limit``: what the fleet does when an agent's turn ends on a usage limit.
Said of every agent alike: what an agent does at the reset is its own (Claude Code goes on
by itself; a Codex agent waits for its next prompt), so no option names one."""
BEFORE_LIMIT_MODES: tuple[tuple[str, str], ...] = (
    ("do nothing until the limit", "off"),
    ("say so on the board", "warn"),
    ("switch to an account under the line", "switch"),
)
"""``[accounts] before_limit`` (F2 of #400): what the fleet does when an agent's account goes
over ``switch_at`` before a limit (``services.hooks.check_before_limit``). Before SL-6 only the
config file reached it, and the ``switch_at`` row beside it, read as *switch at*, was taken for
it."""
PREFER_MODES: tuple[tuple[str, str], ...] = (
    ("the most left, plan and week", "priority"),
    ("the week that resets soonest", "reset-soonest"),
    ("automatic usage management", "auto"),
)
"""``[accounts] prefer`` (#277): which account under ``switch_at`` a pick takes. The default's
word is still ``priority`` in the file, from when it took the first in the order: since 0.10.2
the balanced pick weighs each account's plan and week, and the order settles ties
(``services.claude_accounts.balanced_pick``). The third, always listed, is the Accounts page's
tick (OA10, ``[accounts] auto_usage``): the select shows it chosen while the tick is on;
choosing it turns the tick on, and another choice turns it off (``_form_accounts``)."""
_ORDER_SELECTS = ("accounts-pick", "accounts-prefer")
"""The selects automatic usage management shows through: while it is on, launches pick by
room and the order is its own (``AccountsSettings.by_room``, ``AccountsSettings.order``), so
each can turn it off, and Undo puts back all three settings (``_put_order_back``)."""
PREFER_HELP = (
    "For most coders. Managers: the longest week; testers and reviewers: the soonest reset."
)
"""Said of ``prefer``'s row: whose account it decides (``claude_accounts.agent_tier``)."""
AUTO_PREFER_HELP = "Every role alike: each coding agent uses first its account that resets soonest."
"""Said there instead while the row shows automatic usage management, which weighs no role."""
PREFER_ROW = "accounts-prefer-row"


def prefer_help(order: object) -> str:
    """What ``prefer``'s row says of ``order``, the value its select shows."""
    return AUTO_PREFER_HELP if order == "auto" else PREFER_HELP


_ID_KEPT = re.compile(r"[A-Za-z0-9-]")
"""The characters of a role name its widget ids keep as they are (:func:`widget_suffix`)."""
SANDBOX_OPTIONS = [
    ("Role default", ""),
    *[(s, s) for s in ("read-only", "workspace-write", "danger-full-access")],
]
APPROVAL_OPTIONS = [("Native default", ""), *[(s, s) for s in APPROVAL_POLICIES]]
"""Codex's ``--ask-for-approval`` values (0.162.1 has no ``untrusted``; one saved by an
older version still shows, as ``(custom)``, and a spawn names why it refuses it)."""
APPROVE_FOR_ME_OPTIONS: list[tuple[str, str]] = [
    ("approve-for-me: role default", ""),
    ("approve-for-me: on", "on"),
    ("approve-for-me: off", "off"),
]
"""``fleet.roles.<role>.approve_for_me``: unset (on for every role but a reviewer's seats,
unless a sandbox or approval is chosen), or set either way."""
_APPROVE_VALUES: dict[str, bool | None] = {"": None, "on": True, "off": False}
ACCOUNTS_WORKER = "app-settings-accounts"
"""The worker that reads the slots the account selects offer."""
ROLE_SELECTS = ("family", "intent", "sandbox", "approval", "afm")
"""The per-role selects beside permission mode, worktree and account, by the ``kind`` of
their :func:`role_widget_id`: the role's agent, its one permission, and each agent's own
(Codex's sandbox, approval policy and ``approve_for_me``)."""
_INPUTS = (
    "auto-stop-idle",
    "escape-key",
    "max-agents",
    "worktree-dir",
    "accounts-switch-at",
    "accounts-wait-minutes",
    "tidy-limit-gb",
)
_SELECTS = (
    "default-agent",
    "accounts-pick",
    "accounts-on-limit",
    "accounts-prefer",
    "accounts-before-limit",
    "tidy-limit",
)
_SAID = {
    "default-agent": "the fallback coding agent",
    "auto-stop": "auto-stop",
    "auto-stop-idle": "the idle time before a stop",
    "escape-key": "the escape key",
    "max-agents": "max agents per project",
    "worktree-dir": "the worktree root",
    "native-teams": "native agent teams off",
    "accounts-pick": "how launches pick",
    "accounts-on-limit": "what a usage limit does",
    "accounts-switch-at": "the line new agents pick under",
    "accounts-before-limit": "what an agent does before a limit",
    "accounts-prefer": "under the line, prefer",
    "accounts-wait-minutes": "wait if reset within",
    "accounts-cross-agent": "hand off across agents",
    "accounts-share-trust": "share folder trust",
    "accounts-share-settings": "share settings.json",
    "updates-check": "the daily release check",
    "ui-show-whats-new": "what's new after an update",
    "tidy-limit": "the size rlx's folders may take",
    "tidy-limit-gb": "the size rlx's folders may take",
}
"""How "Saved <what> · Undo" names each of the form's fields beside the per-role rows (M5)."""
_ROLE_SAID = {
    "family": "agent",
    "intent": "permission",
    "worktree": "worktree",
    "persona": "persona",
    "acct": "account",
    "perm": "permission mode",
    "sandbox": "sandbox",
    "approval": "approval",
    "afm": "approve for me",
}
"""How it names a role's field, after the role's name: ``coder's permission``."""

CROSS_AGENT_TIP = (
    "When every account of an agent is full, hand its work to another agent's account "
    "instead of waiting. A conversation cannot move between agents, so the other agent "
    "starts fresh with a brief of the work: the task, the board, the tree and the newest of "
    "the conversation, which goes to that agent's vendor with credentials scrubbed out "
    "first, unless redaction is off: then as typed, with any password, key or token in it. "
    "With this switch off, a hand-over stays on its agent."
)
"""Said on the switch and its label. A tooltip is markup to Textual, which eats a ``[section]``:
no square bracket is written in one (tests/test_ui_app_settings.py pins what it renders)."""

PICK_LINE_TIP = (
    "New agents and hand-overs skip an account used over this much of its fuller window."
)
"""Said on ``switch_at``'s row (SL-6): the line every pick counts an account full at, which its
old label, *switch at*, did not say. No square bracket: a tooltip is markup."""
BEFORE_LIMIT_TIP = (
    "A working agent's account past the line: switch at its turn end, or only note it."
)
"""Said on ``before_limit``'s row (SL-6): ``core.config.AccountsSettings`` says what each choice
does, and ``services.hooks.check_before_limit`` does it."""

FALLBACK_AGENT_TIP = (
    "Runs only when no account is usable; a role's, project's or Spawn's agent wins."
)
"""The form's fields beside the per-role rows, by id: what :meth:`AppSettingsView._changed`
compares with what they showed when the form was read."""
_ACCOUNT_SWITCHES = {
    "accounts-cross-agent": "cross_agent_handover",
    "accounts-share-trust": "share_trust",
    "accounts-share-settings": "share_settings",
}
"""``[accounts]``'s switches, by id → field: whether a hand-over may cross agents once its
own agent's accounts are all full (``services.handoff``), and what the accounts share
(``core.claude_sharing``)."""
UPDATES_CHECK = "updates-check"
"""``[updates] check``'s switch: asq's daily release check (``services.updates``)."""
TIDY_LIMIT = "tidy-limit"
"""``[tidy] limit_gb``'s pick (OA6): Automatic, one of :data:`LIMIT_SIZES`, the file's own size,
or Never."""
TIDY_LIMIT_GB = "tidy-limit-gb"
"""``[tidy] limit_gb``'s field for a size the pick does not offer, in GB."""
TIDY_LIMIT_ROW = "tidy-limit-row"
"""The pick's row: its help says what Automatic comes to (:meth:`AppSettingsView.disk_words`)."""
HELP_PANEL = "settings-help"
"""The page's :class:`~aisquare.cli.ui.settings_kit.HelpPanel`: what a setting does (SU2)."""
LIMIT_SIZES = (10, 25, 50, 100)
"""The sizes the pick offers, in GB."""
PICK_LABEL_CELLS = 18
"""How many cells of its label a closed pick (``Select``, 26 wide) draws on its one row: past
them the label wraps, or is cut."""
SIZE_WORKER = "app-settings-size"
"""The worker that reads the free space the automatic limit is a tenth of (``tidy.size_reading``:
the store and a ``statvfs``), off the UI thread."""


def limit_value(setting: float | str) -> str:
    """``[tidy] limit_gb`` as the pick's value: ``auto``, or the size in GB as a person writes it
    (``40``, ``2.5``); ``0`` is Never."""
    return "auto" if setting == "auto" else f"{float(setting):g}"


def limit_options(setting: float | str, automatic: int | None) -> list[tuple[str, str]]:
    """What the size pick offers: Automatic (with what it comes to now, once the worker has read
    the free space), :data:`LIMIT_SIZES`, the file's own size where it is another, and Never. In
    words, never the key (R13).

    Automatic's row is ``Automatic: 25.0 GB`` and never longer than :data:`PICK_LABEL_CELLS`,
    what the closed pick draws of a label on one row (``Select { width: 26; }``): a last
    ``now`` was cut there (tester #8282), and ``Automatic: 999.9 MB`` would wrap onto a second
    row, so a figure of 100 MB or more under 1 GB is said in whole MB. That Automatic moves
    with the free space is said under the pick (:attr:`AppSettingsView.LIMIT_ABOUT`)."""
    from aisquare.services.tidy import size_text

    said = "Automatic"
    if automatic is not None:
        said = f"Automatic: {size_text(automatic)}"
        if len(said) > PICK_LABEL_CELLS:
            said = f"Automatic: {automatic // 10**6} MB"
    options = [(said, "auto"), *[(f"{gb} GB", str(gb)) for gb in LIMIT_SIZES]]
    value = limit_value(setting)
    if value not in {"0", *(offered for _, offered in options)}:
        options.append((f"{value} GB", value))
    return [*options, ("Never", "0")]


def limit_typed(setting: float | str) -> str:
    """What the size field shows: the file's size where the pick has no row of its own for it,
    else nothing."""
    value = limit_value(setting)
    offered = {"auto", "0", *(str(gb) for gb in LIMIT_SIZES)}
    return "" if value in offered else value


SHOW_WHATS_NEW = "ui-show-whats-new"
_UI_SWITCHES: dict[str, str] = {SHOW_WHATS_NEW: "show_whats_new"}
"""*User preferences*' ``[ui]`` switches, by id → field: what's new after an update (WN1), beside
the release check. The *Display* tab's are its own (:data:`DISPLAY_CHOICES`), and full: at 80x24
one more row there pushes the last off the screen."""
DISPLAY_CHOICES = {
    "ui-show-usage": "show_usage",
    "ui-show-agent-marks": "show_agent_marks",
    "ui-show-live-count": "show_live_count",
    "ui-fade-unfocused": "fade_unfocused",
    "ui-bell": "bell",
    "ui-critical-while-silenced": "critical_while_silenced",
    "ui-show-power-saver-toggle": "show_power_saver_toggle",
    "ui-board-autoscroll": "board_autoscroll",
    "ui-always-show-path": "always_show_project_path",
    "ui-ask-for-star": "ask_for_star",
    "ui-offer-your-week": "offer_your_week",
}
"""*Display*'s switches, by id → ``[ui]`` field, in the tab's order."""
DISPLAY_LABELS = {
    "ui-show-usage": "Account usage next to agents",
    "ui-show-agent-marks": "Agent marks in a mixed fleet",
    "ui-show-live-count": "Live count in the sidebar's title",
    "ui-fade-unfocused": "Fade the side without the keyboard",
    "ui-bell": "Bell and needs-you dots",
    "ui-critical-while-silenced": "Critical needs still show while silenced",
    "ui-show-power-saver-toggle": "Show the power saver toggle",
    "ui-board-autoscroll": "Follow the board's live feed",
    "ui-always-show-path": "Always show project directory",
    "ui-ask-for-star": "Ask for a GitHub star now and then",
    "ui-offer-your-week": "Point out a week worth a look",
}
"""Each *Display* switch's words: what it shows, said on. The marks' switch names the marks
themselves, the adapters' own (:func:`display_label`), never spelled here. The bell's is silence
mode's too (OA2): off, the bottom bar's toggle shows its muted ♪, and a click there turns this
switch. The one under it is silence's critical-only choice (SM1), off by default: silence as it
was. Then power saver's quick toggle beside silence's (QT1), on by default: off hides it, and power
saver is left as it is."""

CRITICAL_WHILE_SILENCED_TIP = (
    "Silenced: failures you must act on still show, most ring once; waiting agents don't."
)
"""What *Critical needs still show while silenced* lets through (``services.needs.CRITICAL``),
said as its tooltip. No square bracket: a tooltip is markup to Textual."""
DISPLAY_TIPS = {"ui-critical-while-silenced": CRITICAL_WHILE_SILENCED_TIP}
"""The *Display* switches whose label needs a word more, by id: said as their tooltip."""


def power_saver_toggle_about() -> str:
    """*Show the power saver toggle*'s words in the panel (SU2): what it shows, with its mark as
    the sidebar draws it (``icons.POWER_SAVER_ICON``, read as it is said), and that off leaves
    power saver alone; on native Windows, where the toggle never shows, that it does not."""
    if sys.platform == "win32":
        return "Not shown on native Windows, where power saver does nothing."
    mark = icons.POWER_SAVER_ICON
    return (
        f"The {mark} on the Settings row: a click turns power saver on or off. "
        f"Off hides only the {mark}."
    )


AUTO_STOP = "auto-stop"
"""``[fleet] auto_stop_finished``'s switch (QT1): stop each agent whose work is done."""
AUTO_STOP_IDLE = "auto-stop-idle"
"""``[fleet] auto_stop_idle_minutes``'s field: how long a finished agent sits idle first."""
AUTO_STOP_IDLE_ROW = "auto-stop-idle-row"
"""The field's row, shown only while the switch is on, as power saver's limits are."""
AUTO_STOP_LABEL = "stop when done"
AUTO_STOP_IDLE_LABEL = "after idle for"
"""Auto-stop's two labels, short and lower case as their neighbours are, each one line in the
label column at 80x24 (16 cells there) and wider: the panel says what done means."""
AUTO_STOP_ABOUT = (
    "Auto-stop: a coder whose PR is in review, a tester that has posted its verdict, a reviewer "
    "once no task waits in review. Never a manager or the captain."
)
AUTO_STOP_IDLE_ABOUT = (
    "Stopped, it keeps its session and wakes when told. Nothing it still runs is cut off."
)
"""What auto-stop does, in the panel (SU2), over its two rows: which agents and which never
(``core.config.FleetSettings``, ``services.autostop``); then, under the idle time its label
names, what a stop keeps and that it waits on what the agent still runs. The switch's words
name more than the panel's two lines hold at 80x24 (45 cells there): cut with an ellipsis,
whole in its tooltip and on a wider terminal, as *hand off across agents*' are; the idle
time's fit. The idle time is 1 min to 24 h (:data:`AUTO_STOP_RANGE`): a slider was too coarse
over it, so a duration field (``settings_kit.DurationInput``)."""
AUTO_STOP_RANGE = (1.0, 24 * 60.0)
"""The idle time's range in App settings, in minutes: a minute to a day."""

MAX_AGENTS_RANGE = (1, 100)
"""*max agents per project*'s numbers in App settings (SF1): a hundred agents in one project is
past what any machine runs, each a coding agent's process of hundreds of MB. ``auto`` is the
field's other value. The file's model takes any number of at least 1 (``config set``'s)."""
MAX_AGENTS_REFUSED = (
    "max agents per project is auto or a whole number, at least "
    f"{MAX_AGENTS_RANGE[0]} and at most {MAX_AGENTS_RANGE[1]}"
)
SWITCH_AT_RANGE = (1, 100)
"""*new agents pick under (% used)*: a percentage of a usage window, as ``[accounts]
switch_at`` holds it."""
SWITCH_AT_REFUSED = (
    "the line new agents pick under must be between 1 and 100 (a percentage of a usage window)"
)
WAIT_MINUTES_RANGE = (0, 31 * 24 * 60)
"""*wait if reset within (min)* (SF1): none to 31 days, the longest usage window rlx reads (a
Kimi Code plan's monthly limit, ``models.MONTH_WINDOW``). Every reset is within it."""
WAIT_MINUTES_REFUSED = (
    "wait if reset within is a whole number of minutes, from "
    f"{WAIT_MINUTES_RANGE[0]} to {WAIT_MINUTES_RANGE[1]} (31 days)"
)
NUMBER_SETTINGS: dict[str, tuple[str, str]] = {
    "max-agents": ("fleet", "max_agents_per_project"),
    AUTO_STOP_IDLE: ("fleet", "auto_stop_idle_minutes"),
    "accounts-switch-at": ("accounts", "switch_at"),
    "accounts-wait-minutes": ("accounts", "wait_if_reset_within_minutes"),
}
"""Each ranged number field's setting, by the field's id: what its Undo puts back as the file
held it (:meth:`AppSettingsView._put_number_back`), never through the field's range. A value
set elsewhere past it (150 agents, which 0.10.4's field took) is the person's (SF1)."""
LIMIT_GB_HIGH = 100_000
"""The largest size typed for rlx's folders, in GB (SF1): 100 TB, past any disk rlx runs on.
A pasted number of 300 digits read as a size of 1e299 GB, which the pick then offered."""
LIMIT_GB_REFUSED = (
    f"the size is a number of GB, at most {LIMIT_GB_HIGH} (0 for no limit), or pick one in the list"
)


def _shown_pick(accounts: AccountsSettings) -> str:
    """How launches pick, as the select shows it: by room while automatic usage management is
    on (``AccountsSettings.by_room``), whatever ``pick`` holds."""
    return "headroom" if accounts.by_room else accounts.pick


def display_label(wid: str) -> str:
    """A *Display* switch's words: *Agent marks* with the marks each adapter declares
    (``AgentAdapter.mark``: ``✻ >_`` today), so a new agent's mark is named with no edit
    here (tests/test_no_agent_literals.py's rule)."""
    words = DISPLAY_LABELS[wid]
    if wid != "ui-show-agent-marks":
        return words
    glyphs = " ".join(adapter.mark.glyph for adapter in adapters() if adapter.mark is not None)
    return f"Agent marks ({glyphs}) in a mixed fleet" if glyphs else words


ICONS_CHOICE = "ui-icons"
"""*Display*'s *Icons* (``[ui] icons``, IC1): the look of the app's own marks, applied at once."""
ICONS_LABEL = "Icons"
ICONS_TIP = "The look of rlx's own marks (roles, groups, projects, Settings); applies at once."
ICON_SAMPLE: tuple[str, ...] = ("manager", "coder", "tester", "reviewer")
"""The roles whose marks each *Icons* choice shows, so its look is seen before it is chosen."""


def icon_style_prompt(style: str, theme: Theme | None = None) -> Text:
    """*Icons*' choice for ``style``: its name (the default's says so) and a few of its own marks,
    each in its role's ink under ``theme``, as the sidebar draws them; with no ``theme``, in the
    text's own colour (the highlight bar's, :class:`IconStyleSelect`)."""
    chosen = icons.SETS[icons.STYLES[style]]
    name = icons.STYLE_NAMES[style]
    text = Text(f"{name} (default)" if style == DEFAULT_ICON_STYLE else name)
    text.append(" ")
    for role in ICON_SAMPLE:
        ink = rich_ink(role_ink(theme, role)) if theme is not None else ""
        text.append(" ")
        text.append(chosen.roles[role], style=ink)
    return text


class LookSelect(Select[str]):
    """A select whose choices are looks, each shown as it looks. On the open list's highlight bar a
    choice is in the bar's own text colour, as every mark on a bar is (the role inks read 1.0 to
    3.9:1 on it: tester of IC1, #9022/#9023; the group picker's rule, review of IC1). Painted
    again as the highlight moves and on a theme change; the closed select's value in the theme's
    inks."""

    def __init__(self, value: str, *, id: str | None = None) -> None:
        super().__init__(
            [(self.said(look), look) for look in self.looks()],
            value=value,
            allow_blank=False,
            id=id,
        )

    def looks(self) -> tuple[str, ...]:
        """The values it offers, in order."""
        raise NotImplementedError

    def said(self, look: str, theme: Theme | None = None) -> Text:
        """``look`` on the closed select, in one line; with no ``theme`` in the text's colour."""
        raise NotImplementedError

    def offered(self, look: str, theme: Theme | None) -> Text:
        """``look`` in the open list."""
        return self.said(look, theme)

    def on_mount(self) -> None:
        self.watch(self.query_one(SelectOverlay), "highlighted", self._paint_choices)
        self.watch(self, "value", self._paint_choices)
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._paint_choices())

    def _paint_choices(self, _changed: object = None) -> None:
        overlay, looks = self.query_one(SelectOverlay), self.looks()
        if overlay.option_count != len(looks):  # before Select lists its options
            return
        theme = self.app.current_theme
        for index, look in enumerate(looks):
            on_bar = index == overlay.highlighted
            overlay.replace_option_prompt_at_index(
                index, self.offered(look, None if on_bar else theme)
            )
        if isinstance(self.value, str):
            self.query_one(SelectCurrent).update(self.said(self.value, theme))


class IconStyleSelect(LookSelect):
    """*Icons*' select: each choice its name and a few of its own marks (:func:`icon_style_prompt`),
    the marks in their role inks, as the sidebar draws them."""

    def looks(self) -> tuple[str, ...]:
        return ICON_STYLES

    def said(self, look: str, theme: Theme | None = None) -> Text:
        return icon_style_prompt(look, theme)


LINE_CHOICE = "ui-manager-line"
"""*Display*'s *Managers' line* (``[ui] manager_line``, MM2), applied at once."""
LINE_LABEL = "Managers' line"
LINE_TIP = "The line from each manager to its agents, where there are several; applies at once."
LINE_SAMPLE: tuple[tuple[RailPart, str, str], ...] = (
    ("top", "manager", "docs"),
    ("middle", "coder", "coder"),
    ("end", "tester", "tester"),
)
"""The small group each *Managers' line* choice is shown on: each row's place on the line, its role
and its name."""


NAMES_CHOICE = "ui-names"
"""*Display*'s *Names* (``[ui] names``, NT1): what the roles are called, applied at once."""
NAMES_LABEL = "Names"
NAMES_TIP = "What you call your agents. Only the names change, never how they work."
OWN_NAMES_BUTTON = "ui-own-names"
"""*Change…*, on the row under *Names* while *Your own* is picked: the form again."""
THEME_TITLES: Mapping[str, str] = {
    **{key: theme.title for key, theme in role_names.THEMES.items()},
    role_names.OWN: role_names.OWN_TITLE,
}


class Look(NamedTuple):
    """A *Display* pick among looks."""

    key: str
    """Its key under ``[ui]``."""
    label: str
    names: Mapping[str, str]
    """What each of its values is called."""


LOOKS: Mapping[str, Look] = {
    ICONS_CHOICE: Look("icons", ICONS_LABEL, icons.STYLE_NAMES),
    LINE_CHOICE: Look("manager_line", LINE_LABEL, RAIL_NAMES),
    NAMES_CHOICE: Look("names", NAMES_LABEL, THEME_TITLES),
}
"""*Display*'s picks among looks, by their selects' ids: each saved alone as it is chosen."""


def _line_named(line: str) -> str:
    return f"{RAIL_NAMES[line]} (default)" if line == DEFAULT_MANAGER_LINE else RAIL_NAMES[line]


class ManagerLineSelect(LookSelect):
    """*Managers' line*'s select: each choice on a small group of its own (:data:`LINE_SAMPLE`),
    drawn as the sidebar draws one. Closed, its name and the group's first row."""

    def looks(self) -> tuple[str, ...]:
        return MANAGER_LINES

    def said(self, look: str, theme: Theme | None = None) -> Text:
        return Text.assemble(f"{_line_named(look)}  ", self._row(look, theme, *LINE_SAMPLE[0]))

    def offered(self, look: str, theme: Theme | None) -> Text:
        room = max(len(_line_named(line)) for line in self.looks()) + 2
        rows = [self._row(look, theme, *row) for row in LINE_SAMPLE]
        return Text(f"\n{'':{room}}").join(
            [Text.assemble(_line_named(look).ljust(room), rows[0]), *rows[1:]]
        )

    @staticmethod
    def _row(look: str, theme: Theme | None, part: RailPart, role: str, name: str) -> Text:
        ink = rich_ink(role_ink(theme, role)) if theme is not None else ""
        icon = (icons.role_icon(role), ink)
        return Text.assemble(rail_text(look, part, theme), icon, f" {name}")


def names_listed(names: Mapping[str, str]) -> str:
    """Six names in one line, an arrow from each who leads to those it leads: Grandma, Mom, Big
    Sis, then Kid, Baby and Auntie side by side."""
    leads = [names[role] for role in role_names.ROLES if role in role_names.LEADS]
    others = [names[role] for role in role_names.ROLES if role not in role_names.LEADS]
    return " \u203a ".join([*leads, ", ".join(others)])


LIST_BAR = 2
"""The open list's scroll bar, beside its choices."""
LIST_LEAST = 16
"""The least room its lines are wrapped to, before the select has a size."""


class NamesSelect(LookSelect):
    """*Names*' select: each theme with its six names under it. Closed, the theme and as many of
    its names as fit."""

    def __init__(self, value: str, own: Mapping[str, str], *, id: str | None = None) -> None:
        self.own = dict(own)
        """The person's own names, for *Your own*'s line."""
        super().__init__(value, id=id)

    def looks(self) -> tuple[str, ...]:
        return role_names.CHOICES

    def said(self, look: str, theme: Theme | None = None) -> Text:
        return Text.assemble(self._title(look), "  ", (self._names(look), self._ink(theme)))

    def offered(self, look: str, theme: Theme | None) -> Text:
        """The theme, and its names under it, each line of them set in and no name cut in two.
        A ``Text`` still, which is what typing into the open list searches."""
        whole = self._names(look)
        if "\u203a" in whole:  # six names: a line ends after a comma or an arrow alone
            whole = whole.replace(" ", "\xa0").replace(",\xa0", ", ")
            whole = whole.replace("\u203a\xa0", "\u203a ")
        room = max(self.size.width - LIST_BAR, LIST_LEAST)
        said = textwrap.fill(
            whole, room, initial_indent="  ", subsequent_indent="  ", break_on_hyphens=False
        ).replace("\xa0", " ")
        return Text.assemble(self._title(look), "\n", (said, self._ink(theme)))

    @staticmethod
    def _ink(theme: Theme | None) -> str:
        """The names' own, under their theme's title: muted, and readable in a light theme too, as
        Rich's ``dim`` is not (2.3:1 in solarized-light)."""
        return icon_ink(theme) if theme is not None else ""

    def on_resize(self) -> None:
        self._paint_choices()

    def show_own(self, own: Mapping[str, str]) -> None:
        self.own = dict(own)
        self._paint_choices()

    @staticmethod
    def _title(look: str) -> str:
        title = THEME_TITLES[look]
        return f"{title} (default)" if look == role_names.PLAIN else title

    def _names(self, look: str) -> str:
        names = role_names.names_of(look, self.own, settings_service.fleet_roles())
        if look == role_names.OWN and not names.names:
            return "a name of your own for each"
        return names_listed({role: names.called(role) for role in role_names.ROLES})


ASK_AGAIN_BUTTON = "ui-ask-again"
"""*Ask again before every action*'s id."""
NOT_ASKING_LINE = "ui-not-asking"
"""The line beside it: which actions no longer ask."""
AGENT_TAB = "tab-agent-settings"
"""The *Agent settings* tab's pane id: roles, the fleet, accounts. Shown first."""
PREFERENCES_TAB = "tab-user-preferences"
"""The *User preferences* tab's pane id: ``[ui]``, and ``[updates]`` below it."""
REMOTE_TAB = "tab-remote"
"""The *Remote* tab's pane id: a way into the Remote page (``views.remote``), no Save."""
EXPERIMENTAL = "experimental"
"""Where the hub's *Experimental* lands (:meth:`AppSettingsView.show_tab`): *Agent settings*,
scrolled to its last section, *Experimental* (Q18; the Captain box's place before #46)."""
DISPLAY_TAB = "tab-display"
"""The *Display* tab's pane id: ``[ui]``'s switches, each saved as it is ticked (no Save)."""
AGENT_ADVANCED = "agent-settings-advanced"
"""*Agent settings*' fold: the roles, the fleet and the rest of the accounts' rules."""
PREFERENCES_ADVANCED = "user-preferences-advanced"
"""*User preferences*' fold: *Confirmations* (``[ui] dont_ask`` and its reset), and the note
on setting a preference from a shell."""


BINDING_ID_PREFIX = "binding-"
"""What every widget id of a role binding's row starts with: never ``role-`` (the per-role
fields', :data:`ROLE_ID_PREFIX`) and never a fixed id (those are ``bindings-…``)."""
CALLED_OUT = tuple(
    dict.fromkeys(
        name
        for adapter in registered()
        if adapter.accounts is not None
        for name in accounts_core.account_vars(adapter.accounts)
    )
)
"""The binding variables the section shows with their values: which directory the role's
agent runs (each agent's home variable, and its accounts' ``home_paths``) and where it keeps
its temp files (their ``extra_env``): the doctor's ``role bindings`` row names the same. Every
agent's this build has (``registered``), one behind an experimental switch that is off too: a
binding that names its home is that agent's whatever the switch says, and a table built at
import asks no switch (that reads the config)."""


def binding_widget_id(kind: str, role: str) -> str:
    """The id of ``role``'s binding ``kind`` widget (``row``, ``edit``, ``unset``,
    ``clear``): ``binding-<kind>-<suffix>``, one to one as :func:`role_widget_id` is."""
    return f"{BINDING_ID_PREFIX}{kind}-{widget_suffix(role)}"


def binding_text(role: str, profile: RoleLaunchProfile) -> Text:
    """One binding as the section shows it. Built by appending, never markup: a role name
    and a value are data."""
    text = Text(role, style="bold")
    text.append(f"  {profile.bin}" if profile.bin else "  (the role's own binary)")
    for key in CALLED_OUT:
        if key in profile.env:
            text.append(f"\n  {key} = ")
            text.append(profile.env[key])
    named = [key for key in profile.env if key not in CALLED_OUT]
    if named:
        text.append(f"\n  env {', '.join(named)}", style="dim")
    if profile.env_files:
        text.append(f"\n  read from a file: {', '.join(sorted(profile.env_files))}", style="dim")
    if profile.args:
        text.append(f"\n  args {shlex.join(profile.args)}")
    if profile.account:
        text.append(f"\n  account {profile.account}", style="dim")
    return text


class UnsetKeyScreen(ModalScreen[str | None]):
    """``team bind <role> --unset KEY`` as a question: which variable; dismisses with it."""

    DEFAULT_CSS = """
    UnsetKeyScreen { align: center middle; }
    UnsetKeyScreen > Vertical { width: 64; height: auto; border: round $accent; padding: 1 2; }
    UnsetKeyScreen Horizontal { height: auto; margin-top: 1; }
    UnsetKeyScreen Button { margin-right: 1; }
    """
    BINDINGS: ClassVar = [("escape", "cancel", "cancel")]

    def __init__(self, role: str, keys: list[str]) -> None:
        super().__init__()
        self.role = role
        self.keys = keys

    def compose(self) -> ComposeResult:
        with Vertical():
            question = Text("Unset a variable of ", style="bold")
            question.append(self.role, style="bold")
            yield Static(question)
            yield Select(
                [(key, key) for key in self.keys],
                value=self.keys[0],
                allow_blank=False,
                id="unset-key",
            )
            with Horizontal():
                # Guarded: with three bindings or more, the page can be scrolled so that the
                # first role's *Unset key…* sits under this button, and a double-click on it
                # unset the variable selected first (REVIEW-RC092-MI round 3, MAJOR 1).
                yield GuardedButton("Unset", id="unset-confirm", variant="warning")
                yield Button("Cancel", id="unset-cancel")

    @on(Button.Pressed, "#unset-confirm")
    def _confirm(self) -> None:
        self.dismiss(str(self.query_one("#unset-key", Select).value))

    @on(Button.Pressed, "#unset-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


def parse_max_agents(raw: str) -> int | Literal["auto"]:
    """The max-agents field as ``[fleet] max_agents_per_project`` takes it: ``auto``, the
    default (an empty field too), or a whole number in :data:`MAX_AGENTS_RANGE`.
    ``ValueError`` says why anything else is not, never echoing it (a 400-digit paste, SF1)."""
    text = raw.strip().lower()
    if text in ("", "auto"):
        return "auto"
    return whole_number(text, *MAX_AGENTS_RANGE, MAX_AGENTS_REFUSED)


_ABSENT = object()
"""A setting a config does not hold (a role's profile that is not there)."""


def _leaves(config: AppConfig) -> dict[tuple[str, ...], object]:
    """Every setting in ``config`` by its path (``("fleet", "escape_key")``): what Reset all's
    Undo compares, one setting at a time. A table is never a setting itself: an empty one
    (``team.profiles`` after a reset) has none, so putting the file back never takes a whole
    table away after the bindings in it were put back (reviewer of #24, round 3)."""
    found: dict[tuple[str, ...], object] = {}

    def walk(node: object, path: tuple[str, ...]) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, (*path, str(key)))
        else:
            found[path] = node

    walk(config.model_dump(), ())
    return found


def _put_leaf(data: dict[str, Any], path: tuple[str, ...], value: object) -> None:
    """``value`` at ``path`` in ``data`` (a config's dump), the tables above it made as
    needed; :data:`_ABSENT` takes it out, and makes none (an empty role table reads as a
    declared role)."""
    *parents, last = path
    node = data
    for key in parents:
        if value is _ABSENT and not isinstance(node.get(key), dict):
            return  # nothing there to take out
        node = node.setdefault(key, {})
    if value is _ABSENT:
        node.pop(last, None)
    else:
        node[last] = value


def role_order(fleet: FleetSettings, *, several_managers: bool = False) -> list[str]:
    """The fleet's roles first, in their order; any bound extra roles after, sorted. Bossman's
    after the manager's, while a project has ``several_managers`` for it to talk to."""
    if BOSSMAN in fleet.roles or several_managers:
        others = {role: each for role, each in fleet.roles.items() if role != BOSSMAN}
        order = role_order(fleet.model_copy(update={"roles": others}))
        at = order.index(fleet_service.MANAGER_ROLE) + 1
        return [*order[:at], BOSSMAN, *order[at:]] if several_managers else order
    known = [role for role in fleet_service.FLEET_ROLES if role in fleet.roles]
    extra = sorted(role for role in fleet.roles if role not in fleet_service.FLEET_ROLES)
    missing = [role for role in fleet_service.FLEET_ROLES if role not in fleet.roles]
    return known + missing + extra


def widget_suffix(role: str) -> str:
    """A role name as the tail of a widget id, one to one. Ids allow ``[A-Za-z0-9_-]`` only,
    so any other character, and ``_`` itself, is written ``_<code point in hex>_``.

    Each such character was ``-``, so ``qa.ui`` and ``qa-ui`` had one id, and so did
    ``测试`` and ``审查``. Every lookup found the first row's widgets: the second row was
    shown and never read, and Save wrote the first row's values to both roles (review of
    #259, round 22)."""
    return "".join(ch if _ID_KEPT.fullmatch(ch) else f"_{ord(ch):x}_" for ch in role)


ROLE_ID_PREFIX = "role-"
"""What every per-role widget id starts with, and no other id on the form does."""


def role_widget_id(kind: str, role: str) -> str:
    """The id of ``role``'s ``kind`` widget (``perm``, ``worktree``, ``persona``, ``acct``,
    one of :data:`ROLE_SELECTS`, or ``launch``, the line of the flags its spawn passes):
    ``role-<kind>-<suffix>``, :func:`widget_suffix` making the role part one to one.

    Under :data:`ROLE_ID_PREFIX`, so no role name can spell a fixed id. Written
    ``<kind>-<suffix>``, a role named ``dir`` gave its worktree switch the id
    ``worktree-dir``, the worktree root's ``Input``. The two sit in different rows, so
    Textual raised no ``DuplicateIds``, and ``query_one("#worktree-dir", Input)`` found
    the role's ``Switch`` first: ``WrongType`` out of ``on_mount``, and the fleet UI went
    down at App settings (review of #259, round 23)."""
    return f"{ROLE_ID_PREFIX}{kind}-{widget_suffix(role)}"


def permission_options(current: str) -> list[tuple[Text, str]]:
    """The mode list, with a value the list does not know appended so it still shows.

    Each prompt is :class:`Text`: a mode written by hand is free text, and a ``str`` prompt
    is read as markup, so ``x[/y]`` raised ``MarkupError`` when the row rendered (review of
    #259, round 23), as the role's own name did."""
    return _options(current, list(PERMISSION_MODES))


def _options(current: str, options: list[tuple[str, str]]) -> list[tuple[Text, str]]:
    """``options`` with ``current`` appended as ``(custom)`` when they do not hold it, each
    prompt :class:`Text` (:func:`permission_options`)."""
    if current not in {value for _, value in options}:
        options = [*options, (f"{current} (custom)", current)]
    return [(Text(label), value) for label, value in options]


def _agent_choices() -> list[tuple[str, str]]:
    """The agent selects' choices: "Use default" (the next rung decides), then each agent, a
    beta one's name with its mark (``types.stage_mark``)."""
    return [("Use default", ""), *((staged_label(a), a.id) for a in adapters())]


def agent_options(current: str) -> list[tuple[Text, str]]:
    """The agent selects' options with ``current`` among them: the role rows', and the
    captain's (``views.settings_captain``)."""
    return _options(current, _agent_choices())


def approve_value(setting: bool | None) -> str:
    """``approve_for_me`` as its select's value."""
    return "" if setting is None else "on" if setting else "off"


def launch_line(role: str, agent: str, settings: FleetRoleSettings) -> Text:
    """What ``fleet spawn <role>`` passes for permission on ``agent`` with ``settings``.

    ``services.fleet.permission_flags``, the mapping the spawn itself makes, with no
    per-spawn flag: the role's ``permission`` (one value, mapped per agent) when it has
    one, and then each agent's flags for it, the role's own agent first; otherwise the
    agent's own settings — Claude Code the role's ``permission_mode``, an agent with
    sandboxed permissions (Codex) its ``sandbox``, ``approval_policy`` and
    ``approve_for_me``, never Claude's mode. The label's flag is left out (it is the
    agent's label, not its permission). A combination an agent refuses reads as that
    refusal, which is what the spawn would say. What a permission sets in the agent's
    environment comes first, as a shell writes it (``AISQUARE_KIMI_READ_ONLY=1 --auto``).
    An agent whose experimental switch is off reads as the spawn's refusal of it too, with
    how to turn it on, never as flags no spawn would pass.
    """
    text = Text(f"  {role} → ", style="dim")
    try:
        adapter = requested_adapter(agent)
    except experimental.ExperimentalAgentOff as exc:
        text.append(f"{get_adapter(agent).label}: refused at spawn — {exc}", style="red")
        return text
    except ValueError:
        text.append(f"{agent} is not an agent this version knows", style="yellow")
        return text
    shown = [adapter]
    if settings.permission:
        text.append(f"{settings.permission}: ", style="dim")
        shown += [other for other in adapters() if other.id != adapter.id]
    for index, each in enumerate(shown):
        if index:
            text.append(" · ", style="dim")
        _append_flags(text, role, each, settings)
    return text


def _append_flags(
    text: Text, role: str, adapter: AgentAdapter, settings: FleetRoleSettings
) -> None:
    role_args = fleet_extra_args(adapter, settings.extra_args, settings.agent_args)
    said: list[str] = []
    env: dict[str, str] = {}
    try:
        flags, _recorded = fleet_service.permission_flags(
            adapter, role, role, settings, native=role_args, notes=said, env=env
        )
    except fleet_service.FleetError as exc:
        text.append(f"{adapter.label}: refused at spawn — {exc}", style="red")
        return
    labelled = list(adapter.label_args(role).args)
    if labelled and flags[-len(labelled) :] == labelled:
        flags = flags[: -len(labelled)]
    shown, store = _without_store_access(adapter, flags)
    # What the permission sets in its environment, as a shell writes it before a command
    # (a read-only Kimi Code agent's, which no flag of its says: ``PermissionArgs.env``).
    shown = [*(f"{name}={value}" for name, value in env.items()), *shown, *role_args]
    text.append(f"{adapter.label} ", style="dim")
    text.append(shlex.join(shown) if shown or store else "(no permission flag)", style="dim")
    if store:
        text.append(
            f" + the rlx store, read-only in its {store} sandbox (board calls through its broker)",
            style="dim",
        )
    for note in said:  # what the spawn's receipt will say of them (an ``auto`` run as ``ask``)
        text.append(f" · {note}", style="dim")


def _without_store_access(adapter: AgentAdapter, flags: list[str]) -> tuple[list[str], str]:
    """``flags`` less the run that opens the agent's sandbox to the aisquare store
    (``AgentAdapter.store_access``: long, and the same for every role), and the write
    scope it was for, ``""`` when there is none."""
    for write in get_args(WriteScope):
        access = adapter.store_access(write, store_dir())
        for at in range(len(flags) - len(access) + 1) if access else ():
            if flags[at : at + len(access)] == access:
                return flags[:at] + flags[at + len(access) :], write
    return flags, ""


NO_ACCOUNT = ""
"""The select's value for "this role expresses no preference" — the binding's ``account = None``."""


def account_options(
    accounts: list[ClaudeAccount], current: str | None, agent: str = accounts_core.AGENT
) -> list[tuple[Text, str]]:
    """``(label, value)`` per account, plus the no-binding row first; ``current`` always shows.

    ``agent`` is the role's: a slot of another agent says whose it is, because a launch
    refuses it for this role.

    Values are SLOT NUMBERS as strings: the binding stores a reference the
    resolver reads, and the slot is the one spelling that cannot be renamed
    out from under it. A binding written by hand as an alias or an email is
    shown as its own row (``work (as written)``) so the form never silently
    rewrites what the operator typed just by being opened and saved. Prompts are
    :class:`Text`, as :func:`permission_options`' are: an alias and a binding written by
    hand are free text.
    """
    options: list[tuple[str, str]] = [("(no preset account)", NO_ACCOUNT)]
    for account in accounts:
        identity = accounts_core.identity(account)
        who = f" · {identity.email}" if identity else " · not signed in"
        # A provider's slot by its kind, as the add menu names it: `4 · Amazon Ergo (beta)`.
        provider = claude_provider.provider_of(account) if identity else None
        if provider is not None:
            who = f" · {provider.spec.shown}"
        # Another agent's slot says whose it is: a launch refuses one for the wrong agent.
        if account.agent != agent:
            who += f" · {accounts_core.agent_label(account.agent)}"
        # Named as the Accounts page names it (Q1): the alias, then the email; never ``account 2``.
        alias = f" · {account.alias}" if account.alias else ""
        options.append((f"{account.slot}{alias}{who}", str(account.slot)))
    if current and current not in {value for _, value in options}:
        options.append((f"{current} (as written)", current))
    return [(Text(label), value) for label, value in options]


NO_PERSONA = ""
"""A role's ``(none)``: no ``persona`` key is written for it."""


def persona_options(current: str | None, names: Iterable[str]) -> list[tuple[Text, str]]:
    """``(none)`` and the persona names, with a configured name they lack appended so it
    shows. Prompts are :class:`Text`, as :func:`permission_options`' are: a name written
    by hand is free text."""
    options = [("(none)", NO_PERSONA), *((name, name) for name in names)]
    if current and current not in {value for _, value in options}:
        options.append((f"{current} (custom)", current))
    return [(Text(label), value) for label, value in options]


class RoleRow(NamedTuple):
    """The four fields of one role's row: permission mode, worktree, persona, account."""

    permission: Select[str]
    worktree: Switch
    persona: Select[str]
    account: Select[str]


class UiSettingsChanged(Message):
    """App settings re-read the file — after a Save, a Reload or a Reset all: ``[ui]`` as
    it now holds it, for the app, which holds what the sidebar reads of it, and ``[updates]``,
    whose release check the app stops or asks again at once (review of #301, m2)."""

    def __init__(self, ui: UiSettings, updates: UpdatesSettings | None = None) -> None:
        super().__init__()
        self.ui = ui
        self.updates = updates


def clear_note(role: str) -> Text:
    """What a role binding's *Clear* does, in the note line under the buttons while it is
    armed: the whole binding goes first, where the line's ellipsis cannot cut it."""
    text = Text("The whole preset of ", style="bold")
    text.append(role, style="bold")
    text.append(
        " goes: its binary, environment, args and account; the role then launches with no preset."
    )
    return text


def reset_note() -> Text:
    """What *Reset all* keeps, in the note line under the buttons while it is armed."""
    config = paths.config_path()
    return Text(
        f"Yours are kept as {config.name}.bak-<UTC date and time> beside {short_path(config)}; "
        "every setting goes back to its default, and moving that file back undoes it.",
        style="bold",
    )


class AppSettingsView(SavesAsYouGo, ExplainsSettings, Vertical):
    """The machine-wide settings in four tabs — *Agent settings* (accounts, roles, fleet, and
    the captain last), *User preferences* (``[ui]``, ``[updates]``), *Display* and *Remote* —
    under them, on every tab, the panel that says what a setting does (SU2), and under the
    first two Reset all.

    Every control is kept as it is changed (M5, ``cli.ui.save_model``): a switch or a pick at
    once, a text field on Enter or on leaving it, each alone, and ctrl+z takes the last one
    back. A value the form refuses is said under its field and nothing is written."""

    BINDINGS: ClassVar = [UNDO_BINDING]

    DEFAULT_CSS = """
    AppSettingsView { padding: 1 1 0 1; }
    AppSettingsView #app-settings-tabs { height: 1fr; }
    AppSettingsView #app-settings-tabs > ContentSwitcher { height: 1fr; }
    AppSettingsView #app-settings-tabs TabPane { height: 1fr; padding: 0; }
    AppSettingsView .tab-body { height: 1fr; scrollbar-gutter: stable; }
    AppSettingsView #settings-personas-unavailable { display: none; color: $warning; height: auto; }
    AppSettingsView #settings-personas-unavailable.shown { display: block; }
    AppSettingsView #settings-one-model { display: none; color: $text-muted; height: auto; }
    AppSettingsView #settings-one-model.shown { display: block; }
    AppSettingsView .launch-line { height: auto; }
    AppSettingsView #settings-config-error { color: $error; height: auto; }
    AppSettingsView .advanced { margin-top: 1; padding: 0; border: none; }
    AppSettingsView .advanced > Contents { padding: 0; }
    AppSettingsView #settings-buttons { height: 1; }
    AppSettingsView #settings-buttons Button { min-width: 0; margin-right: 1; }
    AppSettingsView #settings-note {
        color: $text-muted; height: 1; text-wrap: nowrap; text-overflow: ellipsis;
    }
    AppSettingsView #role-bindings { height: auto; }
    AppSettingsView .binding { height: auto; margin-bottom: 1; }
    AppSettingsView .binding Static { height: auto; }
    """
    # Under the tabs, only what both tabs need, one line each: compact buttons and the
    # note. They sat there three and eleven lines tall, and at 80x24 left the tabs two
    # to four rows — the User preferences switch off screen (tester, PR #302). What the
    # note said about the roles is the Agent settings tab's last line now
    # (``#agent-settings-note``).
    ROLE_SECTION: ClassVar[tuple[str, str]] = (
        "Roles",
        "agent, permission, worktree, persona and account per role",
    )
    FLEET_SECTION: ClassVar[tuple[str, str]] = (
        "Fleet",
        "when finished agents stop, the escape key, the agent cap, where worktrees go",
    )
    ACCOUNTS_SECTION: ClassVar[tuple[str, str]] = (
        "Accounts",
        "how launches pick one, what a usage limit does",
    )
    MORE_ACCOUNTS_SECTION: ClassVar[tuple[str, str]] = (
        "Accounts",
        "when to switch, how long to wait, what they share",
    )

    @staticmethod
    def bindings_section() -> tuple[str, str]:
        """The Presets section's title and line: a role's binding is a *preset*, as the Spawn
        dialog's Preset row and its picker name it (Q15, finding 6 of #4295)."""
        return ("Presets", "binary, environment and args per role, each written at once")

    ALWAYS_SHOW_PATH_ABOUT: ClassVar[str] = (
        "Each project's path under its name in the sidebar. Off: only when two share a name."
    )
    CONFIRMATIONS_SECTION: ClassVar[tuple[str, str]] = (
        "Confirmations",
        "the actions whose box says Don't ask again",
    )
    DISPLAY_SECTION: ClassVar[tuple[str, str]] = ("Display", "each applies as you tick it")
    UPDATES_SECTION: ClassVar[tuple[str, str]] = (
        "Updates",
        "looking for a new release, and what came with it",
    )
    # One line: at 80x24, beside the sidebar, three pushed the tab's Advanced one scroll down.
    UPDATES_CHECK_ABOUT: ClassVar[str] = "Off: no PyPI lookup, no ⬆ row in the sidebar."
    SHOW_WHATS_NEW_ABOUT: ClassVar[str] = (
        "Once, after an update. Off: it opens only from Settings ▸ What's new."
    )
    DISK_SECTION: ClassVar[tuple[str, str]] = (
        "Disk",
        "where rlx's files are, and how much its folders may take",
    )
    LIMIT_LABEL: ClassVar[str] = "Free space by itself when rlx's folders take more than"
    LIMIT_TYPED_LABEL: ClassVar[str] = "or another size, in GB"
    LIMIT_ABOUT: ClassVar[str] = (
        "Automatic: a tenth of the free space, at most 25 GB. The Doctor says how much rlx takes."
    )
    """OA6's row in words (R13: never the key): what Automatic comes to, and where the size
    against the limit is said. What a pass frees by the limit, and whom it asks about the rest
    (OA6 PR 2), the label over the pick promises and the Doctor's row and ``rlx tidy`` say."""
    LIMIT_LABEL_REPORTS: ClassVar[str] = "Say the size of rlx's folders against a limit of"
    """:attr:`LIMIT_LABEL` on native Windows, where tidy deletes nothing (``tidy.DELETES``):
    rlx frees nothing by itself there, so the label promises no freeing (tester #8386, MINOR 3)."""
    LIMIT_ABOUT_REPORTS: ClassVar[str] = (
        "Automatic: 10% of free space up to 25 GB; rlx frees none of it by itself on native "
        "Windows."
    )
    """:attr:`LIMIT_ABOUT` on native Windows: it ends as the Doctor's disk row does there
    (``tidy.FREES_NOTHING_HERE``), which leaves 40 cells before it on the panel's two lines at
    80x24. Its *it* is the size the row's label names (:attr:`LIMIT_LABEL_REPORTS`)."""
    PREFERENCES_FROM_OUTSIDE: ClassVar[str] = (
        "A preference changed outside rlx shows when you next open this page, or when rlx "
        "next starts; not live."
    )
    """The tab's note: ``asq`` holds ``[ui]`` and takes it from this page, so a change made
    elsewhere while it runs waits for one or the other (the page re-reads the file each time
    it is opened, :meth:`AppSettingsView.on_show`). It names no command (R13)."""

    def __init__(self, *, id: str | None = None, several_managers: bool = False) -> None:
        super().__init__(id=id)
        self.several_managers = several_managers
        """Whether a project has more than one, as the page opens: Bossman has a row then."""
        self._config_error = ""
        self._config_reason = ""
        """Why the file could not be read, for the Reload's warning; ``""`` when it was."""
        config = self._read_config()
        self._config = config
        self.fleet = config.fleet
        self.accounts = config.accounts
        self.updates = config.updates
        self.tidy: TidySettings = config.tidy
        self._automatic_limit: int | None = None
        """What Automatic comes to now, in bytes, once :meth:`_load_size`'s worker has read it."""
        self.ui = config.ui
        self._roles: list[str] = role_order(self.fleet, several_managers=self.several_managers)
        self._account_bindings: dict[str, str] = settings_service.role_account_bindings(config)
        self._role_bindings: dict[str, RoleLaunchProfile] = dict(config.team.profiles)
        """Every role's binding as the section shows it (``team.profiles``)."""
        self._accounts: list[ClaudeAccount] = []
        """The slots the account selects offer — filled by :meth:`_load_accounts`'s worker."""
        self._shown: dict[str, object] = {}
        """What each field showed when the form was (re)read: what is on disk, so a field
        showing anything else was changed by the person, and is kept alone (M5)."""
        self._left = False
        """The page was switched away from: shown again, it re-reads the file."""
        self._persona_names, self._personas_unavailable = self._read_persona_names()

    @staticmethod
    def _read_persona_names() -> tuple[list[str], str | None]:
        """The machine-wide persona names — or none, and the reason, which the form shows.

        No project: a role's default is machine-wide, so a persona only one project holds
        would refuse every other project's spawn of that role. ``catalogue`` never raises
        for one bad directory, so whatever reaches the ``except`` is a real failure (an
        unreadable layer, a bug). It costs the list, never the form.
        """
        try:
            found, _invalid = personas.catalogue(None)
        except Exception as exc:
            return [], f"personas unavailable — {type(exc).__name__}: {exc}"
        return [persona.name for persona in found], None

    def _read_config(self) -> AppConfig:
        """The file, read ONCE for every section on the form; unreadable reads as the defaults.

        The form read it three times over — ``[fleet]``, ``[accounts]`` and the
        role bindings each opened it (review of #205, fourth round) — with the
        same fail-open each: a broken ``config.toml`` costs the customisation,
        never the tab. Why it could not be read is kept for the form's first line
        (``_config_error``), so defaults shown for a broken file are not saved over it
        unknowingly.
        """
        try:
            config = load_config()
            self._config_error = self._config_reason = ""
        except Exception as exc:
            config = AppConfig()
            self._config_reason = str(exc)
            self._config_error = (
                f"Cannot read {paths.config_path()}: {exc}. Showing defaults; "
                "repair the file and reload before saving."
            )
        return config

    @staticmethod
    def _read_accounts() -> list[ClaudeAccount]:
        try:
            return accounts_service.list_accounts()
        except Exception:  # no accounts to offer is a form with one row, not a crash
            return []

    def _load_accounts(self) -> None:
        """Read the slots for the account selects OFF the UI thread.

        ``list_accounts`` opens ``context.db`` (a busy timeout of seconds), scans
        the account directories and may write the reconcile, and the form did
        it in its constructor, on the event loop (review of #205, fourth round)
        — work the Accounts page and the agent header keep in thread workers.
        The selects compose with the bindings alone and gain the slots when the
        worker answers (:meth:`_accounts_read`).
        """
        self.run_worker(
            self._read_accounts,
            name=ACCOUNTS_WORKER,
            group=ACCOUNTS_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    @on(Worker.StateChanged)
    def _accounts_read(self, event: Worker.StateChanged) -> None:
        if event.worker.group != ACCOUNTS_WORKER:
            return
        if event.state is WorkerState.SUCCESS and isinstance(event.worker.result, list):
            self._accounts = event.worker.result
            self._fill_account_selects()

    def _fill_account_selects(self) -> None:
        """Offer the slots the worker read, keeping what each select shows.

        Before the first answer a select offers "no binding" and the binding
        itself (``account_options`` keeps a value it does not know), and both
        survive the new options, so what the operator picked meanwhile stays.
        A slot picked from an earlier answer that this one no longer has — it
        was removed in between — falls back to the binding rather than being
        set as a value the select would refuse.
        """
        for role in self._roles:
            row = self._role_row(role)
            if row is None:
                continue
            select = row.account
            shown = select.value
            bound = self._account_bindings.get(role)
            options = account_options(self._accounts, bound, self._role_agent(role))
            select.set_options(options)
            offered = {value for _label, value in options}
            select.value = shown if shown in offered else (bound or NO_ACCOUNT)

    def _role_row(self, role: str) -> RoleRow | None:
        """``role``'s row on the form — or ``None`` for a role the file gained since the
        form was composed (a ``[fleet.roles.<role>]`` written by hand, then Reload or
        Save), which a reopen shows. Every reader of a role row goes through here: Save
        looked such a role's widgets up unguarded, and the ``NoMatches`` it raised out of
        the button handler took the fleet UI down (review of #259, round 21)."""
        try:
            return RoleRow(
                self.query_one(f"#{role_widget_id('perm', role)}", Select),
                self.query_one(f"#{role_widget_id('worktree', role)}", Switch),
                self.query_one(f"#{role_widget_id('persona', role)}", Select),
                self.query_one(f"#{role_widget_id('acct', role)}", Select),
            )
        except NoMatches:
            return None

    def _role_select(self, kind: str, role: str) -> Select[str] | None:
        """``role``'s ``kind`` select (one of :data:`ROLE_SELECTS`), ``None`` for a role with
        no row on the form (:meth:`_role_row`)."""
        try:
            return self.query_one(f"#{role_widget_id(kind, role)}", Select)
        except NoMatches:
            return None

    @property
    def first_stop(self) -> Widget | None:
        """Where the keyboard lands as the page opens on its own (one side at a time,
        ``Panes._focus_content``): the tab strip, not *Search settings* above it, which would
        take the footer's one-key shortcuts as typing. ``None`` before the page is composed:
        the caller's ``getattr`` default catches no ``NoMatches``."""
        try:
            return self.query_one("#app-settings-tabs", TabbedContent).query_one(Tabs)
        except NoMatches:
            return None

    # --- layout ----------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        # The search on the title's line: it costs the tabs no row at 80x24 (SU1).
        yield SettingsSearch(
            "#app-settings-tabs",
            title=Static(Text("App settings", style="bold"), id="settings-title"),
            id="settings-search-box",
        )
        with TabbedContent(id="app-settings-tabs", initial=AGENT_TAB):
            with (
                TabPane("Agent settings", id=AGENT_TAB),
                VerticalScroll(id="agent-settings", classes="tab-body"),
            ):
                # Why the file could not be read, on top (#41): the defaults shown for a
                # broken file are not saved over it unknowingly.
                yield Static(Text(self._config_error), id="settings-config-error")
                yield from self._compose_accounts()
                with Collapsible(
                    title="Advanced", collapsed=True, id=AGENT_ADVANCED, classes="advanced"
                ):
                    yield from self._compose_agent()
                    yield from self._compose_roles()
                    yield from self._compose_fleet()
                    yield from self._compose_more_accounts()
                    yield from self._compose_bindings()
                # Last (Q18): the experimental switches, not what a new user opens App
                # settings for (the captain's topped the tab, #41; Remote joined it, #46).
                yield ExperimentalSection(id="settings-experimental")
            with (
                TabPane("User preferences", id=PREFERENCES_TAB),
                VerticalScroll(id="user-preferences", classes="tab-body"),
            ):
                yield from self._compose_preferences()
            with (
                TabPane("Display", id=DISPLAY_TAB),
                VerticalScroll(id="display-settings", classes="tab-body"),
            ):
                yield from self._compose_display()
            # Only while Remote is on (#46): off, nothing of it is loaded to show.
            if bool(getattr(self.app, "remote_on", experimental.remote_enabled())):
                yield self._remote_pane()
        # What the setting under the mouse, or the keyboard, does (SU2): every tab's, two lines
        # that never move the tabs, over Reset all and the saved note.
        yield HelpPanel(id=HELP_PANEL)
        # No Save and no Reload (M5): each control is kept as it changes, and the page re-reads
        # the file when it is opened. Reset all stays: it acts on every setting, armed twice.
        with Horizontal(id="settings-buttons"):
            yield ConfirmButton(
                "Reset all settings to default",
                armed_label="Reset all? click again",
                note=reset_note(),
                note_in="#settings-note",
                id="reset-settings",
                variant="error",
                compact=True,
            )
        saved = (
            f"Saved to {short_path(paths.config_path())} as you change it · {UNDO_SAID} undoes "
            "· only what you change · a per-spawn flag still wins"
        )
        note = Static(Text(saved), id="settings-note")
        note.tooltip = saved  # cut short with an ellipsis on a narrow terminal
        yield note

    def _compose_agent(self) -> ComposeResult:
        """The user's coding agent: the fallback a role with none of its own runs when no
        account is usable (#113). Otherwise the agent of the best account in the Accounts
        page's one order runs (``claude_accounts.agent_pick``)."""
        config = self._config
        label = Label("fallback coding agent")
        label.tooltip = FALLBACK_AGENT_TIP
        yield SettingRow(
            label,
            Select(
                agent_options(config.agents.default or ""),
                value=config.agents.default or "",
                allow_blank=False,
                id="default-agent",
            ),
        )

    def _compose_roles(self) -> ComposeResult:
        config = self._config
        yield Section(*self.ROLE_SECTION)
        yield Static(
            Text(self._personas_unavailable or ""),
            id="settings-personas-unavailable",
            classes="shown" if self._personas_unavailable else "",
        )
        one = one_model.settings_line()
        yield Static(Text(one), id="settings-one-model", classes="shown" if one else "")
        for role in self._roles:
            settings = self.fleet.roles.get(role, FleetRoleSettings())
            binding = config.team.profiles.get(role, RoleLaunchProfile())
            bound = self._account_bindings.get(role)
            # One label and one field a line, as every other row: on one line the role's
            # four fields were 146 columns, cut at the tab's edge at any usual width, and
            # at 80x24 the permission select's arrow went with them (#302; #44, m4).
            with RowGroup(classes="role"):
                # Not markup: role names are free TOML keys, `qa[x]` showed as `qa` and
                # `a[/b]c` raised MarkupError out of the render (review of #259, round 23).
                yield SettingRow(
                    Label(names.beside(role), classes="role-name", markup=False),
                    Select(
                        agent_options(binding.agent or ""),
                        value=binding.agent or "",
                        allow_blank=False,
                        id=role_widget_id("family", role),
                    ),
                )
                for field, control, wide in (
                    (
                        "permission",
                        Select(
                            _options(settings.permission or "", list(INTENT_OPTIONS)),
                            value=settings.permission or "",
                            allow_blank=False,
                            id=role_widget_id("intent", role),
                        ),
                        False,
                    ),
                    (
                        "worktree",
                        Switch(settings.worktree, id=role_widget_id("worktree", role)),
                        False,
                    ),
                    (
                        "persona",
                        Select(
                            persona_options(settings.persona, self._persona_names),
                            value=settings.persona or NO_PERSONA,
                            allow_blank=False,
                            id=role_widget_id("persona", role),
                        ),
                        False,
                    ),
                    (
                        "account",
                        Select(
                            account_options(self._accounts, bound, self._config_agent(role)),
                            value=bound or NO_ACCOUNT,
                            allow_blank=False,
                            id=role_widget_id("acct", role),
                            classes="account-select",
                        ),
                        True,
                    ),
                    # Each agent's own words, which `permission` replaces when it is set.
                    (
                        "permission mode",
                        Select(
                            permission_options(settings.permission_mode),
                            value=settings.permission_mode,
                            allow_blank=False,
                            id=role_widget_id("perm", role),
                        ),
                        False,
                    ),
                    (
                        "sandbox",
                        Select(
                            _options(settings.sandbox or "", SANDBOX_OPTIONS),
                            value=settings.sandbox or "",
                            allow_blank=False,
                            id=role_widget_id("sandbox", role),
                        ),
                        False,
                    ),
                    (
                        "approval",
                        Select(
                            _options(settings.approval_policy or "", APPROVAL_OPTIONS),
                            value=settings.approval_policy or "",
                            allow_blank=False,
                            id=role_widget_id("approval", role),
                        ),
                        False,
                    ),
                    (
                        "approve for me",
                        Select(
                            _options(
                                approve_value(settings.approve_for_me), APPROVE_FOR_ME_OPTIONS
                            ),
                            value=approve_value(settings.approve_for_me),
                            allow_blank=False,
                            id=role_widget_id("afm", role),
                        ),
                        False,
                    ),
                ):
                    yield SettingRow(
                        Label(field, classes="role-field"), control, wide=wide, nested=True
                    )
                yield Static(id=role_widget_id("launch", role), classes="launch-line")

    def _compose_fleet(self) -> ComposeResult:
        yield Section(*self.FLEET_SECTION)
        yield from self._compose_auto_stop()
        yield SettingRow(
            "escape key",
            CommitInput(
                value=self.fleet.escape_key, placeholder=DEFAULT_ESCAPE_KEY, id="escape-key"
            ),
        )
        yield SettingRow(
            "max agents per project",
            CommitInput(
                value=str(self.fleet.max_agents_per_project),
                placeholder=f"{DEFAULT_MAX_AGENTS} (default) or a number",
                id="max-agents",
            ),
        )
        yield SettingRow(
            "worktree root",
            CommitInput(
                value=self.fleet.worktree_dir, placeholder=DEFAULT_WORKTREE_DIR, id="worktree-dir"
            ),
            wide=True,
        )
        yield SettingRow(
            "native agent teams off",
            Switch(self.fleet.disable_native_agent_teams, id="native-teams"),
        )

    def _compose_auto_stop(self) -> ComposeResult:
        """Auto-stop (QT1; AS1, AS1b): its switch, and under it, while it is on, the idle time,
        a duration field (``settings_kit.DurationInput``), as power saver's limits show only
        while it is on. Off, the row is hidden, and *Search settings* lists it not."""
        yield SettingRow(
            AUTO_STOP_LABEL,
            Switch(self.fleet.auto_stop_finished, id=AUTO_STOP),
            help=AUTO_STOP_ABOUT,
        )
        low, high = AUTO_STOP_RANGE
        idle = SettingRow(
            AUTO_STOP_IDLE_LABEL,
            DurationInput(
                self.fleet.auto_stop_idle_minutes,
                low=low,
                high=high,
                what="the idle time",
                id=AUTO_STOP_IDLE,
            ),
            help=AUTO_STOP_IDLE_ABOUT,
            nested=True,
            id=AUTO_STOP_IDLE_ROW,
        )
        idle.display = self.fleet.auto_stop_finished
        yield idle

    def _show_auto_stop(self) -> None:
        """The idle time's row shown while auto-stop's switch is on, as it shows now (the
        file's, a re-read's, or a refusal's put back)."""
        on = self.query_one(f"#{AUTO_STOP}", Switch).value
        self.query_one(f"#{AUTO_STOP_IDLE_ROW}", SettingRow).display = on

    def _compose_accounts(self) -> ComposeResult:
        yield Section(*self.ACCOUNTS_SECTION)
        yield SettingRow(
            "launches pick",
            Select(
                PICK_MODES, value=_shown_pick(self.accounts), allow_blank=False, id="accounts-pick"
            ),
            wide=True,
        )
        yield SettingRow(
            "on a usage limit",
            Select(
                ON_LIMIT_MODES,
                value=self.accounts.on_limit,
                allow_blank=False,
                id="accounts-on-limit",
            ),
            wide=True,
        )

    def _compose_more_accounts(self) -> ComposeResult:
        yield Section(*self.MORE_ACCOUNTS_SECTION)
        line = Label("new agents pick under (% used)")
        line.tooltip = PICK_LINE_TIP
        threshold = CommitInput(
            value=str(self.accounts.switch_at), type="integer", id="accounts-switch-at"
        )
        threshold.tooltip = PICK_LINE_TIP
        yield SettingRow(line, threshold)
        before = Label("before a usage limit")
        before.tooltip = BEFORE_LIMIT_TIP
        choice = Select(
            BEFORE_LIMIT_MODES,
            value=self.accounts.before_limit,
            allow_blank=False,
            id="accounts-before-limit",
        )
        choice.tooltip = BEFORE_LIMIT_TIP
        yield SettingRow(before, choice, wide=True)
        yield SettingRow(
            "under the line, prefer",
            Select(
                PREFER_MODES, value=self.accounts.order, allow_blank=False, id="accounts-prefer"
            ),
            help=prefer_help(self.accounts.order),
            wide=True,
            id=PREFER_ROW,
        )
        yield SettingRow(
            "wait if reset within (min)",
            CommitInput(
                value=str(self.accounts.wait_if_reset_within_minutes),
                type="integer",
                id="accounts-wait-minutes",
            ),
        )
        cross = Label("hand off across agents")
        cross.tooltip = CROSS_AGENT_TIP
        switch = Switch(self.accounts.cross_agent_handover, id="accounts-cross-agent")
        switch.tooltip = CROSS_AGENT_TIP
        yield SettingRow(cross, switch)
        yield SettingRow(
            "share folder trust", Switch(self.accounts.share_trust, id="accounts-share-trust")
        )
        yield SettingRow(
            "share settings.json",
            Switch(self.accounts.share_settings, id="accounts-share-settings"),
        )
        # Where each thing is set in rlx: the page's own rows, never a command (R13).
        yield Note(
            "Each role's preset (binary, environment, args) is under Presets below, "
            "and its account in the select beside it. The machine and project account "
            "defaults are on the Accounts page. No value on this tab is read from the "
            "environment.",
            id="agent-settings-note",
        )

    def _compose_bindings(self) -> ComposeResult:
        yield Section(*self.bindings_section())
        with Vertical(id="role-bindings"):
            yield from self._binding_rows()
        yield ButtonRow(Button("+ New preset", id="bindings-new"))

    def _binding_rows(self) -> Iterable[Vertical | Static]:
        """One block per bound role — its binding, then Edit, Unset key… and Clear."""
        if not self._role_bindings:
            yield Note("no presets — + New preset makes one", id="bindings-empty")
            return
        for role, profile in sorted(self._role_bindings.items()):
            yield Vertical(
                Static(binding_text(role, profile)),
                ButtonRow(
                    Button("Edit", id=binding_widget_id("edit", role)),
                    Button(
                        "Unset key…",
                        id=binding_widget_id("unset", role),
                        disabled=not (profile.env or profile.env_files),
                    ),
                    # Its note in the line under Reset all, as Reset all's: always in sight,
                    # where a line under the row could be scrolled out of it.
                    ConfirmButton(
                        "Clear",
                        armed_label="Clear? click again",
                        note=clear_note(role),
                        note_in="#settings-note",
                        id=binding_widget_id("clear", role),
                        variant="error",
                    ),
                ),
                id=binding_widget_id("row", role),
                classes="binding",
            )

    async def reload_bindings(self) -> None:
        """Show the bindings the file holds now: after this page's own write, on Reload,
        and each time the page is shown, so one a shell wrote meanwhile shows (review of
        #334: the page is built once and kept).

        On this view's own message queue (``call_later``, ``on_show``), never a worker: one
        rebuild ends before the next begins, which two at once would not (a row's id
        mounted twice), and the read is the one file the form reads on this thread too.
        """
        self._role_bindings = dict(self._read_config().team.profiles)
        rows = self.query_one("#role-bindings", Vertical)
        await rows.remove_children()
        await rows.mount_all(list(self._binding_rows()))

    def on_hide(self) -> None:
        self._left = True

    async def on_show(self) -> None:
        """Opened again, the whole form re-reads the file (there is no Reload, M5), so a change
        made outside rlx meanwhile shows; its first showing is the form as just read."""
        if self._left:
            self._left = False
            self.reload_form()  # the bindings with it, on this queue
            return
        await self.reload_bindings()

    def _binding_role(self, button_id: str | None, kind: str) -> str | None:
        """The bound role a binding button belongs to, by its id."""
        return next(
            (role for role in self._role_bindings if binding_widget_id(kind, role) == button_id),
            None,
        )

    def _compose_preferences(self) -> ComposeResult:
        # Power saver (PS1) first, in sight as the tab opens: the owner turns it on as a
        # meeting starts (the design's place for it). Off, it is its title and one row,
        # so at 80x24 the release check and the fold below still show. Its own module, as the
        # tray's.
        from aisquare.cli.ui.views.settings_power_saver import PowerSaverSection

        yield PowerSaverSection(id="settings-power-saver")
        yield Section(*self.UPDATES_SECTION)
        # Packed, and a label of one line there: a blank line between them, or a second one of
        # the label's on Linux, where power saver says a line more, pushes a row off at 80x24.
        yield RowGroup(
            SettingRow(
                "Check for a new release daily",
                Switch(self.updates.check, id=UPDATES_CHECK),
                help=self.UPDATES_CHECK_ABOUT,
            ),
            SettingRow(
                "Show what's new",
                Switch(self.ui.show_whats_new, id=SHOW_WHATS_NEW),
                help=self.SHOW_WHATS_NEW_ABOUT,
            ),
        )
        with Collapsible(
            title="Advanced", collapsed=True, id=PREFERENCES_ADVANCED, classes="advanced"
        ):
            # Folded: a box's toast names the way here when Don't ask again is saved.
            yield Section(*self.CONFIRMATIONS_SECTION)
            # The line on its own row, the button under it: beside each other in a narrow pane
            # the line gave its every cell to the button and read "…".
            yield Note(said_not_asking(self.ui.dont_ask), id=NOT_ASKING_LINE)
            yield ButtonRow(Button(ASK_AGAIN, id=ASK_AGAIN_BUTTON, disabled=not self.ui.dont_ask))
            yield Note(self.PREFERENCES_FROM_OUTSIDE, id="preferences-from-a-shell")
        # Under Advanced, which three more lines above pushed a scroll down at 80x24: the rlx
        # service's login item (S2, #33), the OS's, not the file's, so a widget of its own.
        yield StartAtLogin(id="settings-start-at-login")
        from aisquare.cli.ui.views.settings_tray import TrayToggle  # its own module (#34)

        yield TrayToggle(id="settings-tray")
        # The size limit on rlx's folders (OA6), under them for the same reason: above
        # Advanced, its lines pushed the fold off an 80x24 screen.
        label, about = self.disk_words()
        yield Section(*self.DISK_SECTION)
        from aisquare.cli.ui.views.settings_files import FilesPlace  # its own module

        yield FilesPlace(id="settings-files")
        # What Automatic comes to, the words under the field before SU2: the panel's for both.
        yield SettingRow(
            Label(label, classes="limit-words"),
            Select(
                limit_options(self.tidy.limit_gb, None),
                value=limit_value(self.tidy.limit_gb),
                allow_blank=False,
                id=TIDY_LIMIT,
            ),
            help=about,
            id=TIDY_LIMIT_ROW,
        )
        yield SettingRow(
            Label(self.LIMIT_TYPED_LABEL, classes="limit-words"),
            CommitInput(value=limit_typed(self.tidy.limit_gb), type="number", id=TIDY_LIMIT_GB),
            help=about,
        )

    @classmethod
    def disk_words(cls) -> tuple[str, str]:
        """The Disk section's label over the size pick and its words under the field. Where tidy
        deletes nothing (native Windows, ``tidy.DELETES``), neither promises freeing: rlx reads
        the size there and frees none of it by itself (tester #8386, MINOR 3)."""
        from aisquare.services import tidy

        if tidy.DELETES:
            return cls.LIMIT_LABEL, cls.LIMIT_ABOUT
        return cls.LIMIT_LABEL_REPORTS, cls.LIMIT_ABOUT_REPORTS

    def _compose_display(self) -> ComposeResult:
        yield Section(*self.DISPLAY_SECTION)
        # How the app looks, packed as one list like the switches below it: with a blank line
        # between each, the last two switches fell off an 80x24 tab.
        yield RowGroup(*self._display_looks(), id="display-looks")
        # One line each, the box carrying its words, packed as one list: all of them fit an
        # 80x24 tab.
        yield RowGroup(*self._display_choices(), id="display-choices")

    def _display_looks(self) -> list[SettingRow]:
        icons_label, line_label, names_label = (
            Label(ICONS_LABEL),
            Label(LINE_LABEL),
            Label(NAMES_LABEL),
        )
        icons_label.tooltip = ICONS_TIP
        line_label.tooltip = LINE_TIP
        names_label.tooltip = NAMES_TIP
        own_row = SettingRow(
            "Your own names",
            Button("Change…", id=OWN_NAMES_BUTTON),
            help="A name for each role; one left empty keeps its plain name.",
            nested=True,
            id="ui-own-names-row",
        )
        own_row.display = self.ui.names == role_names.OWN
        return [
            SettingRow(
                icons_label,
                IconStyleSelect(self.ui.icons, id=ICONS_CHOICE),
                wide=True,
                id="ui-icons-row",
            ),
            SettingRow(
                line_label,
                ManagerLineSelect(self.ui.manager_line, id=LINE_CHOICE),
                wide=True,
                id="ui-manager-line-row",
            ),
            SettingRow(
                names_label,
                NamesSelect(self.ui.names, self.ui.own_names.model_dump(), id=NAMES_CHOICE),
                help=NAMES_TIP,
                wide=True,
                id="ui-names-row",
            ),
            own_row,
        ]

    def _display_choices(self) -> list[SettingRow]:
        rows: list[SettingRow] = []
        for wid, key in DISPLAY_CHOICES.items():
            box = Checkbox(
                display_label(wid), getattr(self.ui, key), id=wid, classes="display-choice"
            )
            box.tooltip = DISPLAY_TIPS.get(wid)
            hint = {
                "ui-always-show-path": self.ALWAYS_SHOW_PATH_ABOUT,
                "ui-show-power-saver-toggle": power_saver_toggle_about(),
            }.get(wid)
            rows.append(SettingRow(None, box, help=hint, id=f"{wid}-row"))
        return rows

    def on_mount(self) -> None:
        # Each text field's writer as the page goes (M5): set here, not where the fields are
        # composed, which code far from any page also has a function named for.
        for text_field in self.query(CommitInput):
            text_field.leaving = self._app_settings_keep_left_field
        self._shown = self._field_values()
        names.follow(self, self._names_changed)
        self._load_accounts()
        self._load_size()
        self._paint_launch_lines()

    def _names_changed(self) -> None:
        """Each role's row by its name now, the role itself beside it (NT1)."""
        rows = self.query(".role-name").results(Label)
        for role, label in zip(self._roles, rows, strict=False):
            label.update(names.beside(role))

    # --- what a spawn would pass -------------------------------------------------------

    def _selected(self, selector: str) -> str | None:
        """A select's value, ``None`` when it has none (blank, or not on the form)."""
        try:
            value = self.query_one(selector, Select).value
        except Exception:
            return None
        return value if isinstance(value, str) else None

    def _config_agent(self, role: str) -> str:
        """The agent the file says ``role`` runs on: its own pick, the user default, or
        Claude Code — what the form shows before it is mounted."""
        family = self._config.team.profiles.get(role, RoleLaunchProfile()).agent
        return family or self._config.agents.default or accounts_core.AGENT

    def _role_agent(self, role: str) -> str:
        """The agent the form says ``role`` runs on: its own pick, the user default, or
        Claude Code. (A project default or ``AISQUARE_CODING_AGENT`` can still say otherwise
        at a launch; ``aisquare team harness`` shows the whole ladder.)"""
        family = self._selected(f"#{role_widget_id('family', role)}")
        if family is None:
            family = self._config.team.profiles.get(role, RoleLaunchProfile()).agent or ""
        default = self._selected("#default-agent")
        if default is None:
            default = self._config.agents.default or ""
        return family or default or accounts_core.AGENT

    def _form_role(self, role: str) -> FleetRoleSettings:
        """``role``'s settings as the form holds them now."""
        settings = self.fleet.roles.get(role, FleetRoleSettings())
        intent = self._selected(f"#{role_widget_id('intent', role)}")
        mode = self._selected(f"#{role_widget_id('perm', role)}")
        sandbox = self._selected(f"#{role_widget_id('sandbox', role)}")
        approval = self._selected(f"#{role_widget_id('approval', role)}")
        approve = self._selected(f"#{role_widget_id('afm', role)}")
        return settings.model_copy(
            update={
                "permission": settings.permission if intent is None else (intent or None),
                "permission_mode": settings.permission_mode if mode is None else mode,
                "sandbox": settings.sandbox if sandbox is None else (sandbox or None),
                "approval_policy": (
                    settings.approval_policy if approval is None else (approval or None)
                ),
                "approve_for_me": (
                    settings.approve_for_me if approve is None else _APPROVE_VALUES.get(approve)
                ),
            }
        )

    def _paint_launch_lines(self) -> None:
        one = one_model.settings_line()
        said = self.query_one("#settings-one-model", Static)
        said.update(Text(one))
        said.set_class(bool(one), "shown")
        for role in self._roles:
            try:
                line = self.query_one(f"#{role_widget_id('launch', role)}", Static)
            except NoMatches:  # a role bound since this form was composed
                continue
            line.update(launch_line(role, self._role_agent(role), self._form_role(role)))

    def _paint_prefer_help(self) -> None:
        """``prefer``'s row says what the order its select shows does, in the panel at once
        while the mouse or the keyboard is on the row."""
        row = self.query_one(f"#{PREFER_ROW}", SettingRow)
        words = prefer_help(self.query_one("#accounts-prefer", Select).value)
        if row.help != words:
            row.help = words
            self.explain_now()

    @on(Select.Changed)
    def _form_changed(self, event: Select.Changed) -> None:
        """A pick is kept at once (M5); it changes what a spawn passes, and an agent pick
        changes whose accounts fit."""
        if not self.is_mounted or event.select.id in LOOKS:  # Display's: saved alone
            return
        self._keep_control(event.select)
        self._paint_launch_lines()
        self._paint_prefer_help()
        control = event.select.id or ""
        if control == "default-agent" or control.startswith(f"{ROLE_ID_PREFIX}family-"):
            self._fill_account_selects()

    @staticmethod
    def _remote_pane() -> TabPane:
        """The *Remote* tab: a way into the Remote page (``views.remote``), loaded with it."""
        from aisquare.cli.ui.views.settings_remote import RemoteLink

        return TabPane(
            "Remote",
            VerticalScroll(
                RemoteLink(id="settings-remote"), id="remote-settings", classes="tab-body"
            ),
            id=REMOTE_TAB,
        )

    async def show_remote(self, on: bool) -> None:
        """Remote turned on or off while the page is open (#46): its tab added after
        *Display*, or taken away (the tab before it shown, if it was the one shown)."""
        tabs = self.query_one("#app-settings-tabs", TabbedContent)
        there = bool(tabs.query(f"#{REMOTE_TAB}"))
        if on and not there:
            await tabs.add_pane(self._remote_pane(), after=DISPLAY_TAB)
        elif not on and there:
            if tabs.active == REMOTE_TAB:
                tabs.active = DISPLAY_TAB
            await tabs.remove_pane(REMOTE_TAB)

    def show_tab(self, tab: str | None) -> None:
        """Bring ``tab`` (:data:`AGENT_TAB`, :data:`PREFERENCES_TAB`, :data:`REMOTE_TAB`) to
        the front, or for :data:`EXPERIMENTAL` *Agent settings* scrolled to that section, its
        last section: where the hub's *Captain* link lands. ``None``: the page as it was.

        Any but :data:`EXPERIMENTAL` lets go of a scroll that link still owes: the page was
        left before it was laid out (a page never laid out takes no Hide to drop it on), and
        this opening asks for something else."""
        if tab == EXPERIMENTAL:
            self.query_one("#app-settings-tabs", TabbedContent).active = AGENT_TAB
            # In the layout that lays the tab out: from another tab, a scroll before it had no
            # region to reach.
            self.query_one(ExperimentalSection).come_into_view()
            return
        self.query_one(ExperimentalSection).keep_the_view()
        if tab is None:
            return
        self.query_one("#app-settings-tabs", TabbedContent).active = tab
        if tab == AGENT_TAB:
            self.query_one("#agent-settings", VerticalScroll).scroll_home(animate=False)

    @on(TabbedContent.TabActivated, "#app-settings-tabs")
    def _tab_shown(self, event: TabbedContent.TabActivated) -> None:
        """Reset all, and the note on where a change is saved, are the first two tabs':
        *Display* and *Remote* have their own words, and nothing for Reset to do. Another tab
        than *Agent settings* at the front lets go of a scroll the *Captain* link still owed:
        the tab at the front as this runs, not the one the message names, which may be the
        tab before the link's (picked, then the link handled before its message came)."""
        if self.query_one("#app-settings-tabs", TabbedContent).active != AGENT_TAB:
            self.query_one(ExperimentalSection).keep_the_view()  # gone elsewhere: none owed
        forms = event.pane.id not in (REMOTE_TAB, DISPLAY_TAB)
        self.query_one("#settings-buttons").display = forms
        self.query_one("#settings-note").display = forms

    def _field_values(self) -> dict[str, object]:
        """Every field's value by its id — not the account selects, which keep their own
        record of what they were read with (``_account_bindings``)."""
        values: dict[str, object] = {}
        for role in self._roles:
            row = self._role_row(role)
            if row is None:
                continue
            values[role_widget_id("perm", role)] = row.permission.value
            values[role_widget_id("worktree", role)] = row.worktree.value
            for kind in ROLE_SELECTS:
                select = self._role_select(kind, role)
                if select is not None:
                    values[role_widget_id(kind, role)] = select.value
            values[role_widget_id("persona", role)] = row.persona.value
        for wid in _INPUTS:
            values[wid] = self.query_one(f"#{wid}", Input).value
        for wid in _SELECTS:
            values[wid] = self.query_one(f"#{wid}", Select).value
        values["native-teams"] = self.query_one("#native-teams", Switch).value
        values[AUTO_STOP] = self.query_one(f"#{AUTO_STOP}", Switch).value
        for wid in (*_ACCOUNT_SWITCHES, *_UI_SWITCHES):
            values[wid] = self.query_one(f"#{wid}", Switch).value
        values[UPDATES_CHECK] = self.query_one(f"#{UPDATES_CHECK}", Switch).value
        return values

    def _changed(self) -> set[str]:
        """The ids of the fields the operator changed since the form was (re)read.

        Save applies these and nothing else to the file as it is NOW. Applying the whole
        form, a form left open undid what a shell wrote meanwhile: a ``config set``, or
        a ``config reset`` whose every value came back from the form (review of #261, m7).
        """
        now = self._field_values()
        return {wid for wid, value in now.items() if value != self._shown.get(wid, value)}

    # --- reading -----------------------------------------------------------------------

    def reload_form(self, *, keep_pending: bool = True, saved: Collection[str] = ()) -> None:
        """Show what the file holds (the roles list can change with it), and tell the app what
        ``[ui]`` holds now (:class:`UiSettingsChanged`): after each change kept, Undo, Reset
        all, and when the page is opened again.

        A control showing what is not kept yet keeps showing it (its change is on its way, or
        refused and said so under its field), unless ``keep_pending`` is off (Reset all): a
        change kept elsewhere, or ctrl+z pressed in a field being typed, takes no change away.
        ``saved`` are the fields just written, which show the file's value now.

        An unreadable file reads as the defaults, as at the first open, and the Captain off
        (``experimental.captain_enabled``'s rule) — said, since every field then resets
        (#274 delta review 2, n2), and on the form's first line (``_config_error``)."""
        pending = self._pending(saved) if keep_pending else {}
        config = self._read_config()
        self._config = config
        if self._config_error:
            self.notify(
                f"config unreadable — showing the defaults, nothing saved: {self._config_reason}",
                severity="warning",
                timeout=8,
                markup=False,
            )
        self.fleet = config.fleet
        self.query_one("#settings-config-error", Static).update(Text(self._config_error))
        default_agent = self.query_one("#default-agent", Select)
        default_agent.set_options(agent_options(config.agents.default or ""))
        default_agent.value = config.agents.default or ""
        self._roles = role_order(self.fleet, several_managers=self.several_managers)
        self._account_bindings = settings_service.role_account_bindings(config)
        self._persona_names, self._personas_unavailable = self._read_persona_names()
        unavailable = self.query_one("#settings-personas-unavailable", Static)
        unavailable.update(Text(self._personas_unavailable or ""))
        unavailable.set_class(bool(self._personas_unavailable), "shown")
        self.query_one("#escape-key", Input).value = self.fleet.escape_key
        self.query_one("#max-agents", Input).value = str(self.fleet.max_agents_per_project)
        self.query_one("#worktree-dir", Input).value = self.fleet.worktree_dir
        self.query_one("#native-teams", Switch).value = self.fleet.disable_native_agent_teams
        self.query_one(f"#{AUTO_STOP}", Switch).value = self.fleet.auto_stop_finished
        self.query_one(f"#{AUTO_STOP_IDLE}", Input).value = duration_text(
            self.fleet.auto_stop_idle_minutes
        )
        self._show_auto_stop()
        self.accounts = config.accounts
        self.query_one("#accounts-pick", Select).value = _shown_pick(self.accounts)
        self.query_one("#accounts-switch-at", Input).value = str(self.accounts.switch_at)
        self.query_one("#accounts-on-limit", Select).value = self.accounts.on_limit
        self.query_one("#accounts-prefer", Select).value = self.accounts.order
        self.query_one("#accounts-wait-minutes", Input).value = str(
            self.accounts.wait_if_reset_within_minutes
        )
        self.query_one("#accounts-before-limit", Select).value = self.accounts.before_limit
        for wid, key in _ACCOUNT_SWITCHES.items():
            self.query_one(f"#{wid}", Switch).value = getattr(self.accounts, key)
        self.updates = config.updates
        self.query_one(f"#{UPDATES_CHECK}", Switch).value = self.updates.check
        self.tidy = config.tidy
        self._show_limit()
        self.query_one(f"#{TIDY_LIMIT_GB}", Input).value = limit_typed(self.tidy.limit_gb)
        self.ui = config.ui
        for wid, key in _UI_SWITCHES.items():
            self.query_one(f"#{wid}", Switch).value = getattr(self.ui, key)
        self._show_ui(self.ui)
        self.query_one(ExperimentalSection).reread(config)
        from aisquare.cli.ui.views.settings_tray import TrayToggle  # its own module (#34)

        self.query_one(TrayToggle).reread(config)
        from aisquare.cli.ui.views.settings_power_saver import PowerSaverSection

        self.query_one(PowerSaverSection).reread(config)
        for role in self._roles:
            row = self._role_row(role)
            if row is None:
                continue
            settings = self.fleet.roles.get(role, FleetRoleSettings())
            row.permission.set_options(permission_options(settings.permission_mode))
            row.permission.value = settings.permission_mode
            row.worktree.value = settings.worktree
            family = config.team.profiles.get(role, RoleLaunchProfile()).agent or ""
            for kind, value, options in (
                ("family", family, _agent_choices()),
                ("intent", settings.permission or "", list(INTENT_OPTIONS)),
                ("sandbox", settings.sandbox or "", SANDBOX_OPTIONS),
                ("approval", settings.approval_policy or "", APPROVAL_OPTIONS),
                ("afm", approve_value(settings.approve_for_me), APPROVE_FOR_ME_OPTIONS),
            ):
                control = self._role_select(kind, role)
                if control is not None:
                    control.set_options(_options(value, options))
                    control.value = value
            row.persona.set_options(persona_options(settings.persona, self._persona_names))
            row.persona.value = settings.persona or NO_PERSONA
            bound = self._account_bindings.get(role)
            row.account.set_options(account_options(self._accounts, bound, self._role_agent(role)))
            row.account.value = bound or NO_ACCOUNT
        self._shown = self._field_values()
        for wid in _INPUTS:  # what each field shows is on disk now: no line under it
            text_field = self.query_one(f"#{wid}", CommitInput)
            text_field.kept = text_field.value
            if wid not in pending:
                self.accept(text_field)
        for wid, held in pending.items():
            for widget in self.query(f"#{wid}"):  # gone with its role: nothing to keep
                self._put_shown(widget, held)
        self._paint_launch_lines()
        self._paint_prefer_help()
        self._load_accounts()  # the slots as they are now, off the UI thread
        self._load_size()  # what Automatic comes to now, off it too
        self.call_later(self.reload_bindings)
        self.post_message(UiSettingsChanged(self.ui, self.updates))

    def follow_power_saver(self, settings: PowerSaverSettings) -> None:
        """Power saver as the bottom bar's toggle just saved it (QT1): *User preferences*'
        switch shows it at once (SF1), not at its section's next read of the file
        (``settings_power_saver.FILE_EVERY``)."""
        from aisquare.cli.ui.views.settings_power_saver import PowerSaverSection

        for section in self.query(PowerSaverSection):
            section.follow_power_saver(settings)

    def follow_ui(self, ui: UiSettings) -> None:
        """``[ui]`` as a save made elsewhere left it — the Stop dialog's *Don't ask again*:
        each switch the file changed under the form shows the file now, as if just read.

        A switch the file did not change is left as the operator set it, so an edit not yet
        saved survives; and a re-read of this form's own posts back what it shows, which
        changes nothing.
        """
        for wid, key in _UI_SWITCHES.items():
            value = getattr(ui, key)
            if value == self._shown.get(wid, value):
                continue
            self.query_one(f"#{wid}", Switch).value = value
            self._shown[wid] = value
        self.ui = ui
        self._show_ui(ui)

    def _show_ui(self, ui: UiSettings) -> None:
        """*Display*'s switches and *Confirmations*' line as ``ui`` says: the file's, re-read
        or saved elsewhere. Set here, a switch's own change saves nothing (it equals ``ui``)."""
        for wid, key in DISPLAY_CHOICES.items():
            box = self.query_one(f"#{wid}", Checkbox)
            if box.value != getattr(ui, key):
                box.value = getattr(ui, key)
        for wid, look in LOOKS.items():
            select = self.query_one(f"#{wid}", Select)
            if select.value != getattr(ui, look.key):
                select.value = getattr(ui, look.key)
        self._show_own_names(ui)
        self.query_one(f"#{NOT_ASKING_LINE}", Static).update(Text(said_not_asking(ui.dont_ask)))
        self.query_one(f"#{ASK_AGAIN_BUTTON}", Button).disabled = not ui.dont_ask

    @on(Checkbox.Changed, ".display-choice")
    def _display_ticked(self, event: Checkbox.Changed) -> None:
        """A *Display* switch, saved alone at once and applied (``UiSettingsChanged``); one set
        to what the file already holds (a re-read's) writes nothing. An unreadable file is not
        written over: the switch goes back, and a toast says why."""
        event.stop()
        key = DISPLAY_CHOICES.get(event.checkbox.id or "")
        if key is None or getattr(self.ui, key) == event.value:
            return
        held = settings_service.held_keys()
        if not self._tick(event.checkbox, key, event.value):
            return
        said = f"{event.checkbox.label}: {'on' if event.value else 'off'}"
        box, back = event.checkbox, not event.value
        added = settings_service.added_since(held)

        self.kept(said, lambda: self._tick(box, key, back, unset=added))

    def _show_own_names(self, ui: UiSettings) -> None:
        """*Your own*'s names on *Names*' select, and the row that changes them while it is
        picked."""
        self.query_one(f"#{NAMES_CHOICE}", NamesSelect).show_own(ui.own_names.model_dump())
        self.query_one("#ui-own-names-row").display = ui.names == role_names.OWN

    @on(Select.Changed, f"#{NAMES_CHOICE}")
    def _names_chosen(self, event: Select.Changed) -> None:
        """*Names*: a theme is kept as *Icons* is (:meth:`_look_chosen`); *Your own* opens its form
        first, and nothing changes until that is saved."""
        event.stop()
        theme = event.value
        if not isinstance(theme, str) or theme == self.ui.names:
            return
        if theme == role_names.OWN:
            self._ask_own_names()
        else:
            self._keep_names(theme)

    @on(Button.Pressed, f"#{OWN_NAMES_BUTTON}")
    def _own_names_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._ask_own_names()

    def _ask_own_names(self) -> None:
        def answered(typed: dict[str, str] | None) -> None:
            if typed is None:
                self._show_pick(NAMES_CHOICE, self.ui.names)
            else:
                self._keep_names(role_names.OWN, typed)

        self.app.push_screen(OwnNamesScreen(self.ui.own_names.model_dump()), answered)

    def _keep_names(self, theme: str, own: Mapping[str, str] | None = None) -> None:
        """Save *Names* as ``theme``, with the person's own where they typed them; ctrl+z puts back
        both."""
        before, before_own = self.ui.names, self.ui.own_names.model_dump()
        held = settings_service.held_keys()
        if not self._choose_names(theme, own):
            return
        added = settings_service.added_since(held)
        put_back = None if own is None else before_own
        self.kept(
            f"{NAMES_LABEL}: {THEME_TITLES[theme]}",
            lambda: self._choose_names(before, put_back, unset=added),
        )

    def _choose_names(
        self,
        theme: str,
        own: Mapping[str, str] | None = None,
        *,
        unset: frozenset[Key] = frozenset(),
    ) -> bool:
        """As :meth:`_choose_look`, for the names."""
        try:
            self.ui = settings_service.set_names(theme, own, unset=unset)
        except Exception as exc:
            self._show_pick(NAMES_CHOICE, self.ui.names)
            self.notify(f"not saved: {exc}", severity="warning", timeout=8, markup=False)
            return False
        self._show_pick(NAMES_CHOICE, self.ui.names)
        self._show_own_names(self.ui)
        self.post_message(UiSettingsChanged(self.ui))
        return True

    def _show_pick(self, wid: str, look: str) -> None:
        """``look`` on the select ``wid``, which is no pick of the person's."""
        select = self.query_one(f"#{wid}", Select)
        if select.value != look:
            with select.prevent(Select.Changed):
                select.value = look

    @on(Select.Changed, f"#{ICONS_CHOICE}, #{LINE_CHOICE}")
    def _look_chosen(self, event: Select.Changed) -> None:
        """*Icons* or *Managers' line*, saved alone at once and drawn at once
        (``UiSettingsChanged``: the shell repaints what draws it); one set to what the file
        already holds (a re-read's) writes nothing. An unreadable file is not written over: the
        choice goes back, and a toast says why."""
        event.stop()
        wid, look = event.select.id or "", event.value
        key, label, names = LOOKS[wid]
        before = getattr(self.ui, key)
        if not isinstance(look, str) or look == before:
            return
        held = settings_service.held_keys()
        if self._choose_look(wid, look):
            added = settings_service.added_since(held)
            self.kept(
                f"{label}: {names[look]}", lambda: self._choose_look(wid, before, unset=added)
            )

    def _choose_look(self, wid: str, look: str, *, unset: frozenset[Key] = frozenset()) -> bool:
        """Save the pick of the select ``wid`` as ``look``, shown on it, and apply it; said and put
        back when the file would not take it. ``unset``: what an Undo takes back to not set
        (CF1)."""
        try:
            if wid == ICONS_CHOICE:
                self.ui = settings_service.set_icon_style(look, unset=unset)
            else:
                self.ui = settings_service.set_manager_line(look, unset=unset)
        except Exception as exc:
            self._show_pick(wid, getattr(self.ui, LOOKS[wid].key))
            self.notify(f"not saved: {exc}", severity="warning", timeout=8, markup=False)
            return False
        self._show_pick(wid, look)
        self.post_message(UiSettingsChanged(self.ui))
        return True

    def _tick(
        self, box: Checkbox, key: str, on: bool, *, unset: frozenset[Key] = frozenset()
    ) -> bool:
        """Save a *Display* switch (``key``) as ``on``, shown on ``box``, and apply it; said
        and put back when the file would not take it. ``unset``: what an Undo of a first change
        takes back to not set (CF1)."""
        try:
            self.ui = settings_service.set_display_choice(key, on, unset=unset)
        except Exception as exc:
            with box.prevent(Checkbox.Changed):
                box.value = getattr(self.ui, key)
            self.notify(f"not saved: {exc}", severity="warning", timeout=8, markup=False)
            return False
        if box.value != on:
            with box.prevent(Checkbox.Changed):
                box.value = on
        self.post_message(UiSettingsChanged(self.ui))
        return True

    @on(Button.Pressed, f"#{ASK_AGAIN_BUTTON}")
    def _ask_again_pressed(self, event: Button.Pressed) -> None:
        """*Ask again before every action*: every kind leaves ``[ui] dont_ask`` at once, those
        a later release added too; the shell is told, and the line says every action asks."""
        event.stop()
        quiet = list(self.ui.dont_ask)
        try:
            self.ui = settings_service.ask_first_again()
        except Exception as exc:
            self.notify(f"not saved: {exc}", severity="warning", timeout=8, markup=False)
            return
        self._show_ui(self.ui)
        self.post_message(UiSettingsChanged(self.ui))
        self.notify(f"{EVERY_ACTION_ASKS} again.", timeout=6, markup=False)
        self.kept("Ask again before every action", lambda: self._stop_asking(quiet))

    def _stop_asking(self, kinds: list[str]) -> bool:
        """Undo of *Ask again*: each of ``kinds`` stops asking first again, as before."""
        try:
            for kind in kinds:
                self.ui = settings_service.stop_asking_first(kind)
        except Exception as exc:
            self.notify(f"not undone: {exc}", severity="warning", timeout=8, markup=False)
            return False
        self._show_ui(self.ui)
        self.post_message(UiSettingsChanged(self.ui))
        return True

    # --- writing -----------------------------------------------------------------------

    def _form_fleet(self, current: FleetSettings, changed: set[str]) -> FleetSettings | str:
        """``current`` with the form's ``changed`` fields applied — or why they are not valid."""
        update: dict[str, object] = {}
        if "max-agents" in changed:
            raw = self.query_one("#max-agents", Input).value.strip()
            try:
                update["max_agents_per_project"] = parse_max_agents(raw)
            except ValueError as exc:
                return str(exc)
        roles = dict(current.roles)
        for role in self._roles:
            row = self._role_row(role)
            if row is None:
                continue
            role_update: dict[str, object] = {}
            value = row.permission.value
            if role_widget_id("perm", role) in changed and isinstance(value, str):
                role_update["permission_mode"] = value
            if role_widget_id("worktree", role) in changed:
                role_update["worktree"] = row.worktree.value
            # "each agent's own", "Role default" and "Native default" are "": unset. A select
            # with no value (``Select.NULL``) keeps the file's.
            for kind, field in (
                ("intent", "permission"),
                ("sandbox", "sandbox"),
                ("approval", "approval_policy"),
            ):
                picked = self._changed_pick(kind, role, changed)
                if picked is not None:
                    role_update[field] = picked or None
            approve = self._changed_pick("afm", role, changed)
            if approve is not None:
                role_update["approve_for_me"] = _APPROVE_VALUES.get(approve)
            chosen = row.persona.value
            if role_widget_id("persona", role) in changed and isinstance(chosen, str):
                role_update["persona"] = chosen or None
            if role_update:
                existing = current.roles.get(role, FleetRoleSettings())
                roles[role] = existing.model_copy(update=role_update)
        update["roles"] = roles
        if "escape-key" in changed:
            escape = self.query_one("#escape-key", Input).value.strip()
            update["escape_key"] = escape or DEFAULT_ESCAPE_KEY
        if "worktree-dir" in changed:
            root = self.query_one("#worktree-dir", Input).value.strip()
            update["worktree_dir"] = root or DEFAULT_WORKTREE_DIR
        if "native-teams" in changed:
            update["disable_native_agent_teams"] = self.query_one("#native-teams", Switch).value
        if AUTO_STOP in changed:
            update["auto_stop_finished"] = self.query_one(f"#{AUTO_STOP}", Switch).value
        if AUTO_STOP_IDLE in changed:
            try:
                idle = self.query_one(f"#{AUTO_STOP_IDLE}", DurationInput).minutes
            except ValueError as exc:  # words it cannot read, or off 1 min to 24 h
                return str(exc)
            update["auto_stop_idle_minutes"] = idle
        return current.model_copy(update=update)

    def _changed_pick(self, kind: str, role: str, changed: set[str]) -> str | None:
        """``role``'s ``kind`` select's value when the operator changed it and it holds one;
        ``None`` otherwise, which leaves the file's value as it is."""
        if role_widget_id(kind, role) not in changed:
            return None
        select = self._role_select(kind, role)
        value = select.value if select is not None else None
        return value if isinstance(value, str) else None

    def _apply_agents(self, config: AppConfig, changed: set[str]) -> None:
        """Fold the agent selects the operator CHANGED into ``config``: the user's coding agent
        (``[agents] default``) and each role's (``team.profiles.<role>.agent``, the one
        ``team bind --agent`` writes). A select left alone keeps what the file holds now."""
        default = self._selected("#default-agent")
        if "default-agent" in changed and default is not None:
            config.agents.default = default or None
        for role in self._roles:
            family = self._changed_pick("family", role, changed)
            if family is None:
                continue
            profile = config.team.profiles.get(role)
            if family:
                config.team.profiles[role] = (profile or RoleLaunchProfile()).model_copy(
                    update={"agent": family}
                )
            elif profile is not None:
                profile.agent = None
                # Cleared, a profile holding nothing else goes, as a cleared account's does
                # (:meth:`_apply_account_bindings`): an empty table reads as a declared role.
                if profile.account is None and not profile.carries_launch:
                    config.team.profiles.pop(role, None)

    def _form_accounts(
        self, current: AccountsSettings, changed: set[str]
    ) -> AccountsSettings | str:
        """``current`` with the ``[accounts]`` fields ``changed`` applied — or why they are not
        valid. Each number field is read inside its range (:data:`SWITCH_AT_RANGE`,
        :data:`WAIT_MINUTES_RANGE`), and only when it changed: a file's value set elsewhere
        holds no other field's save back (SF1)."""
        switch_at, wait_minutes = current.switch_at, current.wait_if_reset_within_minutes
        try:
            if "accounts-switch-at" in changed:
                switch_at = whole_number(
                    self.query_one("#accounts-switch-at", Input).value,
                    *SWITCH_AT_RANGE,
                    SWITCH_AT_REFUSED,
                )
            if "accounts-wait-minutes" in changed:
                wait_minutes = whole_number(
                    self.query_one("#accounts-wait-minutes", Input).value,
                    *WAIT_MINUTES_RANGE,
                    WAIT_MINUTES_REFUSED,
                )
        except ValueError as exc:
            return str(exc)
        update: dict[str, object] = {
            "switch_at": switch_at,
            "wait_if_reset_within_minutes": wait_minutes,
        }
        for wid, key in (
            ("accounts-pick", "pick"),
            ("accounts-on-limit", "on_limit"),
            ("accounts-prefer", "prefer"),
            ("accounts-before-limit", "before_limit"),
        ):
            value = self.query_one(f"#{wid}", Select).value
            if wid in changed and isinstance(value, str):
                update[key] = value
        # Automatic usage management (OA10) shows as the third prefer and as picking by room:
        # chosen there it is ticked on, the stored prefer kept for when it goes off; another
        # prefer, or the default account, ticks it off.
        if update.get("prefer") == "auto":
            update["prefer"] = current.prefer
            update["auto_usage"] = True
        elif "prefer" in update or update.get("pick") == "default":
            update["auto_usage"] = False
        for wid, key in _ACCOUNT_SWITCHES.items():
            if wid in changed:
                update[key] = self.query_one(f"#{wid}", Switch).value
        return current.model_copy(update=update)

    def _form_tidy(self, current: TidySettings, changed: set[str]) -> TidySettings | str:
        """``current`` with the size limit ``changed`` applied (OA6): the pick's, or a size
        typed in the field, or why it is not one."""
        limit: object = current.limit_gb
        if TIDY_LIMIT in changed:
            picked = self.query_one(f"#{TIDY_LIMIT}", Select).value
            if isinstance(picked, str):
                limit = picked
        if TIDY_LIMIT_GB in changed:
            limit = self.query_one(f"#{TIDY_LIMIT_GB}", Input).value.strip()
        try:
            tidy = TidySettings.model_validate({**current.model_dump(), "limit_gb": limit})
        except ValueError:
            return LIMIT_GB_REFUSED
        typed = tidy.limit_gb
        if TIDY_LIMIT_GB in changed and typed != "auto" and float(typed) > LIMIT_GB_HIGH:
            return LIMIT_GB_REFUSED  # a size no disk holds: a paste of hundreds of digits (SF1)
        return tidy

    def _show_limit(self) -> None:
        """The size pick showing what the file holds, offering what Automatic comes to now."""
        pick = self.query_one(f"#{TIDY_LIMIT}", Select)
        pick.set_options(limit_options(self.tidy.limit_gb, self._automatic_limit))
        pick.value = limit_value(self.tidy.limit_gb)

    def _load_size(self) -> None:
        """Read what Automatic comes to now OFF the UI thread: ``tidy.size_reading`` opens the
        store for the roots and asks each volume's free space."""
        self.run_worker(
            self._read_size,
            name=SIZE_WORKER,
            group=SIZE_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    @staticmethod
    def _read_size() -> int | None:
        from aisquare.services import tidy

        return tidy.limit_bytes("auto", tidy.size_reading().free)

    @on(Worker.StateChanged)
    def _size_read(self, event: Worker.StateChanged) -> None:
        """Automatic's row says what it comes to, the pick keeping what it shows: a size picked
        and not kept yet stays picked.

        The closed pick says it too, not only the open list. ``set_options`` leaves the value
        as it was (Automatic, the first option), and Textual's Select (8.2.8) relabels only on
        a change of value, so the pick on screen read "Automatic" with no figure (tester
        #8243): its value is marked changed, which redraws its label."""
        if event.worker.group != SIZE_WORKER or event.state is not WorkerState.SUCCESS:
            return
        result = event.worker.result
        self._automatic_limit = result if isinstance(result, int) else None
        pick = self.query_one(f"#{TIDY_LIMIT}", Select)
        showing = pick.value
        with pick.prevent(Select.Changed):
            pick.set_options(limit_options(self.tidy.limit_gb, self._automatic_limit))
            offered = {value for _, value in limit_options(self.tidy.limit_gb, None)}
            pick.value = showing if showing in offered else limit_value(self.tidy.limit_gb)
            pick.mutate_reactive(type(pick).value)

    def _form_ui(self, current: UiSettings, changed: set[str]) -> UiSettings:
        """``current`` with the *User preferences* fields ``changed`` applied."""
        update = {
            key: self.query_one(f"#{wid}", Switch).value
            for wid, key in _UI_SWITCHES.items()
            if wid in changed
        }
        return current.model_copy(update=update)

    def _apply_account_bindings(self, config: AppConfig, changed: set[str]) -> None:
        """Fold the account selects the operator CHANGED, of those ``changed`` names, into
        ``config.team.profiles``.

        A role whose select says "no binding" and whose profile holds nothing
        else has its profile REMOVED, not emptied: `team bind --clear` is one
        pop for the same reason, and an empty ``[team.profiles.coder]`` table
        would make ``_declared_roles`` think the operator declared a role.

        A select still showing the binding the form was read with is left
        alone: ``config`` is the file as it is NOW, and the form's copy may be
        stale. Written back regardless, it undid every binding changed since
        the tab was read — among them the re-pointing ``accounts remove`` does
        (``_retarget_bindings``) so that a removed slot's number is not
        inherited by the next login in that slot, run from the Accounts page
        of this same app, which the kept-alive tab never hears about. The next
        ``add`` reuses the slot, and the role launched on a stranger's login
        without a word (final review of #203, accounts F3).
        """
        for role in self._roles:
            row = self._role_row(role)
            if row is None or role_widget_id("acct", role) not in changed:
                continue
            value = row.account.value
            chosen = value if isinstance(value, str) and value != NO_ACCOUNT else None
            if chosen == self._account_bindings.get(role):
                continue  # untouched on the form: the file's binding stands
            profile = config.team.profiles.get(role)
            if chosen is None:
                if profile is None:
                    continue
                profile.account = None
                # The role's agent is a binding too: a cleared account leaves it bound.
                if not profile.carries_launch and profile.agent is None:
                    config.team.profiles.pop(role, None)
            else:
                if profile is None:
                    profile = config.team.profiles.setdefault(role, RoleLaunchProfile())
                profile.account = chosen

    # --- kept as it changes (M5) ----------------------------------------------------

    @on(Switch.Changed)
    def _switch_moved(self, event: Switch.Changed) -> None:
        self._keep_control(event.switch)
        if event.switch.id == AUTO_STOP:
            self._show_auto_stop()  # as kept: a switch the file refused is back as it was

    @on(CommitInput.Committed)
    def _field_committed(self, event: CommitInput.Committed) -> None:
        self._keep_control(event.field)

    def _shown_value(self, wid: str) -> object:
        """What ``wid`` showed when the form was read: what the file holds. An account select's
        is the binding it was read with (``_account_bindings``)."""
        for role in self._roles:
            if wid == role_widget_id("acct", role):
                return self._account_bindings.get(role) or NO_ACCOUNT
        return self._shown.get(wid)

    def _said(self, wid: str, value: object) -> str:
        """How "Saved <what> · Undo" names ``wid`` set to ``value``."""
        what = _SAID.get(wid)
        if what is None:
            what = next(
                (
                    f"{role}'s {words}"
                    for role in self._roles
                    for kind, words in _ROLE_SAID.items()
                    if wid == role_widget_id(kind, role)
                ),
                wid,
            )
        if isinstance(value, bool):
            return f"{what}: {'on' if value else 'off'}"
        return what

    def _keep_control(self, control: Widget) -> None:
        """A control the person changed, kept alone, with how to take it back. One that shows
        what the file holds (a re-read's, or Undo's, value arriving) writes nothing."""
        wid = control.id
        if not self.is_mounted or wid is None:
            return
        if wid not in self._shown and not wid.startswith(f"{ROLE_ID_PREFIX}acct-"):
            return  # not one of the form's fields: the Captain box's, a binding row's
        now, before = getattr(control, "value", None), self._shown_value(wid)
        if now == before:
            return
        if isinstance(control, DurationInput) and control.holds(before):
            # ``90`` typed over ``1 h 30 min``: the same time, nothing to save; shown as kept.
            control.keep(str(before), over_typing=True)
            self.accept(control)
            return
        # What the file held before: an Undo of the first change ever made to a setting takes
        # it back to not set, so it follows the system default again (CF1).
        held = settings_service.held_keys()
        if wid in (TIDY_LIMIT, TIDY_LIMIT_GB):
            # Two controls, one setting: Undo puts the setting back, never the field's own
            # last text (an empty size field is no size, and the form would refuse it).
            limit = self.tidy.limit_gb
            if self._save_fields({wid}):
                added = settings_service.added_since(held)
                self.kept(self._said(wid, now), lambda: self._put_limit_back(limit, added))
            return
        if wid in NUMBER_SETTINGS:
            # Undo puts the setting back as the file held it, not the field's text through its
            # range, which a value set elsewhere is past (reviewer of SF1).
            section, key = NUMBER_SETTINGS[wid]
            held_value = getattr(getattr(self, section), key)
            if self._save_fields({wid}):
                added = settings_service.added_since(held)
                self.kept(
                    self._said(wid, now), lambda: self._put_number_back(wid, held_value, added)
                )
            return
        was = self.accounts
        if not self._save_fields({wid}):
            return
        added = settings_service.added_since(held)
        if wid in _ORDER_SELECTS:
            self.kept(self._said(wid, now), lambda: self._put_order_back(wid, before, was, added))
            return
        self.kept(self._said(wid, now), lambda: self._put_back(wid, before, added))

    def _put_number_back(
        self, wid: str, value: object, unset: frozenset[Key] = frozenset()
    ) -> bool:
        """Undo of a number field (:data:`NUMBER_SETTINGS`): its setting as the file held it,
        written as it was, and shown; not set again, when the change was its first (``unset``).
        As the size's Undo (:meth:`_put_limit_back`), not through the form: the field's range
        refused a value set elsewhere past it (150 agents, a wait of 60 days), and the field
        and the file then disagreed (reviewer of SF1)."""
        section, key = NUMBER_SETTINGS[wid]
        try:
            config = load_config()
            setattr(config, section, getattr(config, section).model_copy(update={key: value}))
            save_config(config, unset=unset)
        except Exception as exc:  # an unreadable or unwritable file: said, nothing changed
            self.notify(
                f"could not put {self._said(wid, value)} back: {exc}",
                severity="error",
                timeout=8,
                markup=False,
            )
            return False
        self.reload_form(saved={wid})
        return True

    def _put_limit_back(self, limit: float | str, unset: frozenset[Key] = frozenset()) -> bool:
        """Undo of the size: ``[tidy] limit_gb`` as it was on disk again, and on screen; not
        set again, when the change was its first (``unset``)."""
        try:
            config = load_config()
            config.tidy = TidySettings.model_validate(
                {**config.tidy.model_dump(), "limit_gb": limit}
            )
            save_config(config, unset=unset)
        except Exception as exc:  # an unreadable or unwritable file: said, nothing changed
            self.notify(
                f"could not put the size back: {exc}", severity="error", timeout=8, markup=False
            )
            return False
        self.reload_form(saved={TIDY_LIMIT, TIDY_LIMIT_GB})
        return True

    def _put_back(self, wid: str, value: object, unset: frozenset[Key] = frozenset()) -> bool:
        """Undo: ``wid`` shows ``value`` again, and it is on disk again; whether it is. The keys
        ``unset`` names (what the change set for the first time ever) leave the file."""
        control = self.query_one(f"#{wid}")
        if isinstance(control, CommitInput):
            control.value = str(value)
        elif isinstance(control, Select):
            with control.prevent(Select.Changed):
                control.value = value
        elif isinstance(control, Switch):
            with control.prevent(Switch.Changed):
                control.value = bool(value)
        return self._save_fields({wid}, unset=unset)

    def _put_order_back(
        self, wid: str, value: object, was: AccountsSettings, unset: frozenset[Key] = frozenset()
    ) -> bool:
        """Undo of how launches pick, or of which account goes first: ``wid`` shows ``value``
        again, and pick, prefer and automatic usage management are on disk as they were
        (``was``), since either select can tick it off; not set again, those the change set
        first (``unset``). Whether they are."""
        control = self.query_one(f"#{wid}", Select)
        with control.prevent(Select.Changed):
            control.value = value
        try:
            config = load_config()
            config.accounts = config.accounts.model_copy(
                update={"pick": was.pick, "prefer": was.prefer, "auto_usage": was.auto_usage}
            )
            save_config(config, unset=unset)
        except Exception as exc:  # an unreadable file, or one the filesystem would not take
            self.notify(f"not undone: {exc}", severity="error", timeout=8, markup=False)
            self._show_file_value({wid})
            return False
        self.reload_form(saved={wid})
        return True

    def _app_settings_keep_left_field(self, field: CommitInput) -> None:
        """rlx quitting with ``field`` typed and not left: written now, alone, showing nothing
        (``CommitInput.leaving``, set in :meth:`on_mount`). A value the form would refuse is not
        written."""
        if field.id is not None:
            self._save_fields({field.id}, shown=False)

    def _save_fields(
        self, changed: set[str], *, shown: bool = True, unset: frozenset[Key] = frozenset()
    ) -> bool:
        """Write the ``changed`` fields (each control is one) through the one config writer,
        onto the file as it is NOW, then show what landed: whether it was written. A value the
        form refuses is said under its field, and nothing is written; a control the file would
        not take shows the file's value again. Not ``shown`` (the page going), nothing is said
        or re-read: the write alone. ``unset``: keys taken out of the file (an Undo's)."""
        try:
            config: AppConfig = load_config()
        except Exception as exc:  # a broken config.toml: say so, change nothing
            if shown:
                self.notify(
                    f"config unreadable — nothing saved: {exc}",
                    severity="error",
                    timeout=8,
                    markup=False,
                )
                self._show_file_value(changed)
            return False
        result = self._form_fleet(config.fleet, changed)
        if isinstance(result, str):
            if shown:
                self._refused(result, changed)
            return False
        config.fleet = result
        self._apply_agents(config, changed)
        self._apply_account_bindings(config, changed)
        accounts = self._form_accounts(config.accounts, changed)
        if isinstance(accounts, str):
            if shown:
                self._refused(accounts, changed)
            return False
        config.accounts = accounts
        if UPDATES_CHECK in changed:
            check = self.query_one(f"#{UPDATES_CHECK}", Switch).value
            config.updates = config.updates.model_copy(update={"check": check})
        tidy = self._form_tidy(config.tidy, changed)
        if isinstance(tidy, str):
            if shown:
                self._refused(tidy, changed)
            return False
        config.tidy = tidy
        config.ui = self._form_ui(config.ui, changed)
        try:
            save_config(config, unset=unset)
        except OSError as exc:  # the operator's filesystem saying no — the foreseeable failure
            if shown:
                self.notify(
                    f"could not write the config: {exc}",
                    severity="error",
                    timeout=8,
                    markup=False,
                )
                self._show_file_value(changed)
            return False
        if shown:
            self.reload_form(saved=changed)
        return True

    def _show_file_value(self, changed: set[str]) -> None:
        """A switch or a pick the file did not take shows what it holds again; a text field
        keeps what was typed, to try again."""
        for wid in changed:
            control = self.query_one(f"#{wid}")
            if isinstance(control, CommitInput):
                control.release()  # committed again, to try again (#53)
            else:
                self._put_shown(control, self._shown_value(wid))

    @staticmethod
    def _put_shown(control: Widget, value: object) -> None:
        """``control`` shows ``value``, posting no change of its own."""
        if isinstance(control, CommitInput):
            with control.prevent(Input.Changed):
                control.value = str(value)
        elif isinstance(control, Select):
            with control.prevent(Select.Changed):
                control.value = value
        elif isinstance(control, Switch):
            with control.prevent(Switch.Changed):
                control.value = bool(value)

    def _pending(self, saved: Collection[str]) -> dict[str, object]:
        """Each control showing what the file did not hold when the form was read, by id, but
        those ``saved`` just now: the person's changes not kept yet."""
        if not self._shown:
            return {}
        pending = {
            wid: value
            for wid, value in self._field_values().items()
            if wid not in saved and value != self._shown.get(wid, value)
        }
        for role in self._roles:
            wid = role_widget_id("acct", role)
            row = self._role_row(role)
            if row is not None and wid not in saved and row.account.value != self._shown_value(wid):
                pending[wid] = row.account.value
        return pending

    def _refused(self, why: str, changed: set[str]) -> None:
        """The form said no: why, in a line under the field (every field a save can refuse is
        a text field: in *Agent settings*' Advanced the agent cap, the line new agents pick
        under and wait-if-reset-within; in *User preferences* the size typed for rlx's
        folders), which keeps what was typed. Nothing was written."""
        for wid in changed:
            control = self.query_one(f"#{wid}")
            if isinstance(control, CommitInput):
                self.refuse(control, f"not saved: {why}")
                return
        self.notify(why, severity="error", timeout=6, markup=False)
        self._show_file_value(changed)

    # --- role bindings (#98) -----------------------------------------------------------

    @on(Button.Pressed, "#bindings-new")
    def _new_binding(self) -> None:
        self.app.push_screen(NewBindScreen([]), self._binding_saved)

    @on(Button.Pressed)
    def _binding_button(self, event: Button.Pressed) -> None:
        button = event.button.id
        if not button or not button.startswith(BINDING_ID_PREFIX):
            return
        event.stop()
        if (role := self._binding_role(button, "edit")) is not None:
            # The binding as the file holds it now: Save writes it whole, so one opened on
            # what the section last read would write a shell's later `team bind` away.
            current = self._read_config().team.profiles.get(role)
            if current != self._role_bindings.get(role):
                self.call_later(self.reload_bindings)
            if current is None:
                self.notify(f"{role} has no preset now (changed outside this page)", markup=False)
                return
            self.app.push_screen(NewBindScreen([], editing=(role, current)), self._binding_saved)
        elif (role := self._binding_role(button, "unset")) is not None:
            profile = self._role_bindings[role]
            keys = [*profile.env, *sorted(profile.env_files)]
            self.app.push_screen(
                UnsetKeyScreen(role, keys), lambda key, role=role: self._unset(role, key)
            )
        elif (role := self._binding_role(button, "clear")) is not None:
            self._clear(role)  # its Clear asked in place: this is the press that confirmed

    def _binding_saved(self, seat: str | None) -> None:
        if seat is not None:
            self.notify(f"preset {seat} — saved to {paths.config_path()}", markup=False)
            self.call_later(self.reload_bindings)

    def _unset(self, role: str, key: str | None) -> None:
        if key is None:
            return
        try:
            settings_service.bind_role(role, unset=[key])
        except Exception as exc:  # the file could not be written: say so, change nothing shown
            self.notify(f"{key} not unset: {exc}", severity="error", markup=False)
            return
        self.notify(f"{role}: {key} unset", markup=False)
        self.call_later(self.reload_bindings)

    def _clear(self, role: str) -> None:
        try:
            settings_service.clear_role_binding(role)
        except Exception as exc:
            self.notify(f"{role}'s preset not cleared: {exc}", severity="error", markup=False)
            return
        self.notify(f"{role}: preset cleared", markup=False)
        self.call_later(self.reload_bindings)

    # --- reset -------------------------------------------------------------------------

    @on(Button.Pressed, "#reset-settings")
    def _reset_all_pressed(self) -> None:
        """Every setting back to its default — on the second press of *Reset all*, which the
        first armed in place with what it keeps (:func:`reset_note`). ctrl+z writes the
        settings it replaced back."""
        try:
            before: AppConfig | None = load_config()
        except Exception:  # unreadable: nothing to put back but the backup Reset keeps
            before = None
        held = settings_service.held_keys() or frozenset()
        try:
            backup = settings_service.reset_settings()
        except OSError as exc:  # the operator's filesystem saying no: nothing moved
            self.notify(
                f"could not reset the settings: {exc}", severity="error", timeout=8, markup=False
            )
            return
        self.reload_form(keep_pending=False)
        if backup is None:
            self.notify(
                "nothing to reset: every setting was at its default already",
                timeout=5,
                markup=False,
            )
        else:
            self.notify(
                f"✓ every setting is back to its default; yours are kept in {backup}",
                timeout=8,
                markup=False,
            )
            if before is not None:
                after = load_config()
                self.kept(
                    "every setting at its default",
                    lambda: self._reset_all_undone(before, after, held),
                )

    def _reset_all_undone(
        self, before: AppConfig, after: AppConfig, held: frozenset[Key] = frozenset()
    ) -> bool:
        """Undo of *Reset all*: each setting it changed back as it was, onto the file as it is
        now, but one written since (a + New binding, a shell's ``config set``), which stands:
        the whole of ``before`` written back undid those (reviewer of #24). Whether it was.
        Every key the file ``held`` is set again, one at its default included (CF1)."""
        try:
            now = load_config()
        except Exception as exc:
            self.notify(f"not undone: {exc}", severity="error", timeout=8, markup=False)
            return False
        was, reset, data = _leaves(before), _leaves(after), now.model_dump()
        current = _leaves(now)
        # In one order, the shorter paths first: nothing hangs on a set's hash order.
        for path in sorted(was.keys() | reset.keys(), key=lambda path: (len(path), path)):
            if was.get(path, _ABSENT) == reset.get(path, _ABSENT):
                continue  # the reset did not change it
            if current.get(path, _ABSENT) != reset.get(path, _ABSENT):
                continue  # changed since the reset: that write stands
            _put_leaf(data, path, was.get(path, _ABSENT))
        try:
            save_config(AppConfig.model_validate(data), chosen=held)
        except (OSError, ValueError) as exc:
            self.notify(f"not undone: {exc}", severity="error", timeout=8, markup=False)
            return False
        self.reload_form()
        return True
