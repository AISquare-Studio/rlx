"""The left pane, two sections: Fleet ▸ projects (alternating background) ▸ agents, then ⚙ Settings.

docs/plans/fleet-tui.md §4.1. One ``ProjectCard`` per registered project, each
with a disclosure, its name (the nickname, else the basename — renamed in place),
chips (agents alive · ● while an agent needs you), a ⋯ menu, and a dim subtitle — the path when
two projects share a name, and the fleet codename when it is not the one the name gives
(:func:`project_subtitle`); under it one ``AgentRow`` per fleet agent (role icon,
label, state chip, exit status). The Fleet header counts the agents live across the fleet
(:func:`fleet_title`); above the projects, one *actions* block under it
— *▶ Start captain* (the captain's own row while one is live) and *Spawn agent*, whose
dialog asks which project — and under the separator, one
row, *⚙ Settings* (the Settings hub: App settings, Accounts, Doctor), under it the
⬆ row while a newer aisquare is out (:func:`update_row_text`), and under that
one dim status line (:func:`status_line_text`): every agent's accounts in one count, their
headroom as a dot (``● Accounts: 9 · 75% left``). A click on that line opens
Accounts, where the AISquare sign-in is: the sidebar does not show it (owner, 2026-11-17).

Two rules shape the code more than the layout does:

- **Rebuilds update in place.** The app re-reads the store every two seconds
  and calls ``show_projects`` with the whole frame. Cards and rows are keyed by
  project and agent id and mutated, not re-created, so the one highlight (the
  mouse's and the keyboard's), a collapsed card and the scroll position survive
  every tick, and nothing flickers. Only a project or agent that appeared or
  vanished mounts or unmounts a widget.
- **Rows post messages; the app decides.** ``AddProject``, ``ProjectSelected``,
  ``AgentSelected``, ``SpawnAgent``, ``SettingsSelected``, ``AccountsSelected``,
  ``UpdateSelected``, ``FreeMemorySelected``, ``RenameProject``, ``RenameAgent``,
  ``OpenProjectMenu`` and the bottom
  bar's quick toggles' (``SilenceToggled``, ``PowerSaverToggled``) are the whole
  contract between this pane and the shell, with the groups' gestures (``ui.groups``, a group
  header's ``OpenGroupMenu`` and ``RenameGroup`` among them; the Settings hub posts
  ``AppSettingsSelected``, ``AccountsSelected`` and ``DoctorSelected``). Nothing here opens
  a view or writes the store.

Every visible string is a ``rich.text.Text`` built with ``append`` — a project
called ``[archive]`` must reach the screen as ``[archive]`` (CONTRIBUTING: no
markup in data).
"""

from __future__ import annotations

import contextlib
import sys
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, NamedTuple

from rich.cells import cell_len
from rich.terminal_theme import TerminalTheme
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult, RenderResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.css.query import NoMatches
from textual.geometry import Region
from textual.message import Message
from textual.theme import Theme
from textual.widget import Widget
from textual.widgets import Input, Static

from aisquare.cli.ui import icons, names
from aisquare.cli.ui.groups import (
    DragState,
    DropGroup,
    DropProject,
    GroupProjects,
    MoveRow,
    OpenGroupMenu,
    RenameGroup,
    ToggleCollapse,
    TogglePin,
    UndoLayout,
)
from aisquare.cli.ui.instances_chip import InstancesChip
from aisquare.cli.ui.managers import (
    MANAGER_ROLE,
    RAIL_CELLS,
    RAILS,
    ManagerSeat,
    Place,
    RailPart,
    arranged,
    seat_of,
)
from aisquare.cli.ui.power_saver_mark import PowerSaverMark
from aisquare.cli.ui.terminal import InPlaceField
from aisquare.cli.ui.theme import (
    ACTION_VARIABLE,
    BAND_ACCENT_MARKED_VARIABLE,
    BAND_ACCENT_VARIABLE,
    BAND_VARIABLE,
    HIGHLIGHT_TEXT_VARIABLE,
    HIGHLIGHT_VARIABLE,
    KEYBOARD_CLASS,
    MARK_STYLE,
    MARKED_SHARE,
    NEEDS_YOU_FALLBACK,
    SELECTED_TEXT_VARIABLE,
    MarkStatic,
    icon_ink,
    needs_you_colour,
    rail_ink,
    readable_on,
    rich_ink,
    role_ink,
    silence_level,
    silenced,
    state_inks,
    theme_tones,
)
from aisquare.cli.ui.views.accounts import agent_mark
from aisquare.core import experimental, file_events
from aisquare.core.agent_adapters import adapters, default_binary, recorded_adapter
from aisquare.core.config import DEFAULT_MANAGER_LINE, PowerSaverSettings
from aisquare.core.version import PRODUCT_LOGO
from aisquare.models import (
    FleetAgent,
    FleetAgentStatus,
    HeadroomSummary,
    ProjectGroup,
    ProjectInfo,
)
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from aisquare.services import needs as needs_model
from aisquare.services.project import NICKNAME_MAX, display_name
from aisquare.services.project_groups import Arrangement, GroupEntry, arrange

if TYPE_CHECKING:
    from aisquare.cli.ui.attach import ReturnTo
    from aisquare.core.agent_adapters.types import AgentAdapter
    from aisquare.core.instances import Instance


DONE_TIP = (
    "done · wakes when told: it had finished, so rlx stopped it. Its task, worktree and session "
    "are kept; telling it, a note to it or its task reopened wakes it with its session."
)
"""The tooltip of an agent's row auto-stop parked (AS1, ``FleetAgentStatus.done``): what its
``✓ done`` means, the words a narrow row has no room for."""


class StateChips(Mapping[str, tuple[str, str]]):
    """Each state's mark and fallback style, its marks from ``icons`` (the person's set) as it
    is read: a table, never a copy of a mark taken at import (IC1)."""

    _CHIPS: ClassVar[dict[str, tuple[str, str]]] = {
        "working": ("▶", "green"),
        # One meaning per mark (Q4): ‖ is paused, as Pause's own button and menu entry draw it,
        # and waiting, an agent at rest at its prompt, is a muted mark, not a second yellow pause.
        "waiting": ("◦", "dim"),
        # One calm dot, no bell and no count (OA3): the theme's error, muted (``state_styles``).
        "attention": (needs_model.MARK, NEEDS_YOU_FALLBACK),
        "limited": ("LIMITED_ICON", "magenta"),
        "exited": ("EXITED_ICON", "dim"),
        "lost": ("✗", "red"),
        "paused": ("PAUSED_ICON", "cyan"),
        "unknown": ("·", "dim"),
    }
    """Each state's mark, or the ``icons`` name it is read by, and its fallback style."""

    def __getitem__(self, state: str) -> tuple[str, str]:
        mark, style = self._CHIPS[state]
        return (getattr(icons, mark) if mark.endswith("_ICON") else mark), style

    def __iter__(self) -> Iterator[str]:
        return iter(self._CHIPS)

    def __len__(self) -> int:
        return len(self._CHIPS)


STATE_CHIP: Mapping[str, tuple[str, str]] = StateChips()
"""Each state's mark, and a style for where no theme is at hand (a test's text, the help). The
sidebar draws each mark in its theme's tone instead (:data:`STATE_TONE`). The marks that were
emoji are the app's own (``ui.icons``, IC1): one cell, in the tone, on every OS, read from the
set drawn now."""

STATE_TONE: dict[str, str] = {
    "working": "success",
    "waiting": "muted",
    "attention": "error",
    "limited": "warning",
    "exited": "muted",
    "lost": "error",
    "paused": "accent",
    "unknown": "muted",
}
"""The tone (``theme.TONES``) each state's mark is drawn in on a theme, readable on its ground
at 4.5:1 or more (M8: Rich's named colours fell to 1.96:1 on textual-light)."""


END_WORDS = frozenset({"exited", "paused"})
"""The states a row says in a word of their own (:func:`agent_row_text`): never suspended."""


SUSPENDED_WORD = "suspended"
"""What a suspended agent's row says beside its mark, and its header in its state's place."""


def says_suspended(status: FleetAgentStatus) -> bool:
    """Whether ``status`` is shown suspended (CZ1): the listing found the agent itself stopped,
    its pane's first process (``FleetAgentStatus.suspended``), and neither a failed hand-over
    nor an end says something else first. Never for a program it runs stopped
    (``program_stopped``): that agent still reads its keys, and its own state, needs-you first,
    is what its row says (review of #914). The one test the row's mark (:func:`row_mark`), the
    row's word (:func:`agent_row_text`) and the agent's header (``views.agent.info_line``) all
    read, so no two of them disagree."""
    return status.suspended and not status.handover_failed and status.state not in END_WORDS


def row_mark(status: FleetAgentStatus) -> tuple[str, str]:
    """The mark ``status``'s row draws, and the state whose ink it is drawn in
    (:func:`state_styles`): its state's (:data:`STATE_CHIP`), but an agent whose hand-over
    failed (``FleetAgentStatus.handover_failed``) draws the needs-you lane's mark for that need
    (``icons.NOT_MOVED_ICON``, ⊘) in ``attention``'s ink, in place of its limited mark (RA11).
    So the row says what the card shows it for: the needs-you mark (``needs.MARK``), and not its
    limited count (:func:`project_chips_text`). A suspended agent (:func:`says_suspended`, CZ1)
    draws ``icons.SUSPENDED_ICON`` (☾) in ``paused``'s ink, whatever its board says: stopped,
    it reads nothing, and nothing rlx failed at; its pane offers Resume. An agent auto-stop
    parked once it finished (``FleetAgentStatus.done``, AS1) draws ``icons.DONE_ICON`` (✓) in
    an ended row's ink."""
    if status.handover_failed:
        return icons.NOT_MOVED_ICON, "attention"
    if says_suspended(status):
        return icons.SUSPENDED_ICON, "paused"
    if status.done:
        # Finished and parked by auto-stop (AS1): a quiet ✓ in an ended row's muted ink.
        return icons.DONE_ICON, "exited"
    state = status.state if status.state in STATE_CHIP else "unknown"
    return STATE_CHIP[state][0], state


WORDS = "words"
"""The key of :func:`state_styles`'s style for a row's words beside its mark (`` exited``,
``#1·``): the theme's muted tone, where Rich's ``dim`` fell under 3:1 on light themes."""

DRAWN_BEFORE: dict[str, str] = {
    state: style for state, (_, style) in STATE_CHIP.items() if state != "attention"
}
DRAWN_BEFORE["waiting"] = "yellow"
"""How 0.10.1 drew each state's mark: no mark reads worse than that on any theme (the manager's
call on #6), and where it read well enough it is drawn as it was (``theme.state_inks``). Not
``attention``'s: 0.10.1 drew a bell emoji there, in its own colours, and its dot has an ink of
its own (``theme.needs_you_colour``, OA3)."""

OWN_TONE_ONLY = frozenset({"waiting"})
"""The states whose mark may not keep its 0.10.1 style however well it read: waiting's was a
yellow ⏸ (Q4), and it is a muted mark now, as readable as that yellow."""


def state_styles(theme: Theme, terminal: TerminalTheme) -> dict[str, str]:
    """Each state's style under ``theme`` and the app's ANSI theme (``theme.state_inks``), the
    needs-you dot's its own calm ink (``theme.needs_you_colour``, OA3), and the row's words
    (:data:`WORDS`) in the muted tone. Under a theme of the terminal's own colours,
    :data:`STATE_CHIP`'s styles and ``dim``. None is bold: the one that was, the bell's, was
    the loudest thing on the sidebar."""
    inks: dict[str, str | None] = {
        **state_inks(
            theme,
            terminal,
            {
                state: (
                    STATE_TONE.get(state, "muted"),
                    DRAWN_BEFORE[state],
                    state not in OWN_TONE_ONLY,
                )
                for state in DRAWN_BEFORE
            },
        ),
        "attention": needs_you_colour(theme),
    }
    styles = {WORDS: theme_tones(theme).get("muted", "dim")}
    for state, (_mark, fallback) in STATE_CHIP.items():
        styles[state] = inks.get(state) or fallback
    return styles


ALIVE_STATES: frozenset[str] = fleet_service.PROCESS_STATES
"""States that count toward the card's "agents alive" chip — a limited agent is
alive and parked (#146), not gone. The fleet's own set, which Stop and ``--all`` act on:
a third copy of it could count as alive what they leave, or the reverse (review of #266,
round 3)."""
STOP_STATES: frozenset[str] = ALIVE_STATES | {"exited", "paused"}
"""Where **Stop** is offered — the agent view's button and the sidebar's ``x`` ask
this one constant, never a copy of it: a process to stop (``ALIVE_STATES``), or an
exited agent's dead window — `remain-on-exit` keeps it for the last screen, and Stop
on the ◌ row removes it, which takes the row off the listing (``fleet stop`` on an
ended row, #138). A ✗ lost row has neither: it is ``fleet reap``'s business. A ‖ paused
agent's Stop ends its pause for good: its kept claims go back to the board, and
``fleet resume`` leaves it (``fleet stop`` of a paused agent)."""


class AddProject(Message):
    """The + beside Fleet ▸ *From this computer*, or the ``+`` key: the folder picker."""


class CloneProject(Message):
    """The + beside Fleet ▸ *Clone from GitHub* (``views.clone``)."""


class HomeRequested(Message):
    """Esc in the sidebar with no marks to clear: home, as the logo and the Home key go (L1;
    ``FleetApp.go_home``)."""


class ToggleActiveOnly(Message):
    """The ○/● after the +, or ``l`` in the sidebar: list only the projects with a live agent,
    or every project again. The app flips it and remembers it."""


class CaptainRequested(Message):
    """*▶ Start captain* in the actions block: the captain's view, or a start when there is none
    (T4)."""


class ViewSelected(Message):
    """A view asked for by its row: a project's, an agent's, or the Settings hub.

    Posted by the row itself (a click, Enter, an arrow landing on it) or by the shell on the
    row's behalf (a restored selection, the ui receiver, the captain's insignia).
    """

    from_row = False
    """The row posted it, and the sidebar put its one highlight on that row as it did. The
    shell leaves the highlight alone then — and opens nothing once the highlight has moved
    on to another row, whose own message is queued behind this one: an answer landing late
    pulled the highlight back, and each row the arrows passed built its view, an agent's
    pane attach included."""

    browsing = False
    """An arrow landed on the row: its view opens as a click opens it, but the keyboard
    stays in the sidebar, so the next arrow moves on rather than typing into a pane."""


class ProjectSelected(ViewSelected):
    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        super().__init__()


class AgentSelected(ViewSelected):
    def __init__(self, project_id: str, agent_id: str, *, board: bool = False) -> None:
        self.project_id = project_id
        self.agent_id = agent_id
        self.board = board
        """On its Board tab: one of several managers' (``b``)."""
        super().__init__()


class SpawnAgent(Message):
    """*Spawn agent*, or the receiver's ``open_spawn``: the Spawn dialog.

    ``project_id`` is the project the dialog opens on — the sidebar's selection, which the
    dialog's Project field can change — or ``None``: the open view's project, else the first
    listed (the shell's to say: the sidebar does not know the view).
    """

    def __init__(self, project_id: str | None = None) -> None:
        self.project_id = project_id
        super().__init__()


class StopAgent(Message):
    """Stop this agent, please: the agent view's button, or ``x`` on the selected row.

    Both controls ask the SHELL rather than calling the service, because the
    shell is what holds the :class:`ProjectInfo` a stop needs (``on_spawn_agent``
    resolves a project the same way) and what owns the dialog.

    With ``[ui] confirm_stop`` off the shell stops at once, with no dialog — unless
    ``ask``: the captain's ``open_stop`` ui action sets it, since that action opens a
    question for the owner and stops nothing itself (``receiver.py``).
    """

    def __init__(self, project_id: str, agent_id: str, *, ask: bool = False) -> None:
        self.project_id = project_id
        self.agent_id = agent_id
        self.ask = ask
        super().__init__()


class DoctorSelected(Message):
    def __init__(self, project_id: str | None) -> None:
        self.project_id = project_id
        super().__init__()


class AccountsSelected(Message):
    """The Accounts page: the AISquare sign-in and the coding agents' accounts.

    ``sign_in`` asks the page to open that slot's sign-in as it shows (Welcome's step 2
    for a Codex login, the Doctor's *Sign in* fix); ``None`` only shows the page.
    ``return_to`` is where to go back once a sign-in started there lands: Welcome's
    *Sign in* asks to come back to Welcome (#286). Every other way in carries none."""

    def __init__(self, return_to: ReturnTo | None = None, *, sign_in: int | None = None) -> None:
        self.sign_in = sign_in
        self.return_to = return_to
        super().__init__()


class PersonasSelected(Message):
    """The hub's *Personas*: yours and the bundled ones, for every project (R27): no project's
    own layer, which asq no longer offers."""


class UsageStatsSelected(Message):
    """The Usage & stats page: what this machine's Claude Code sessions spent, by range."""


class YourWeekSelected(Message):
    """*Your week* (SHR1): what got done in it, or in a month, and a card of it. ``when`` is the
    period it opens on (``views.your_week.WHEN``'s ids); ``None`` the one it was left on."""

    def __init__(self, when: str | None = None) -> None:
        super().__init__()
        self.when = when


class ResourcesSelected(Message):
    """The Agent resources page: what each live agent consumes, read again while it shows."""


class SettingsSelected(ViewSelected):
    """*⚙ Settings*: the Settings hub, with its links to App settings, Accounts and Doctor."""


class AppSettingsSelected(Message):
    """The hub's *App settings*: the machine-wide settings page — on ``tab`` when given (the
    hub's *Remote control* and *Captain* open it on theirs), else on the tab it shows."""

    def __init__(self, tab: str | None = None) -> None:
        self.tab = tab
        super().__init__()


class UpdateSelected(Message):
    """The ⬆ row: the dialog that updates aisquare to the release it offers, or says how."""


class FreeMemorySelected(Message):
    """The ⚠ row that gives macOS's memory back was chosen (FS2)."""


class SilenceToggled(Message):
    """The bottom bar's silence toggle was clicked (OA2): silence mode on if it was off, off if
    it was on. The app saves it (``[ui] bell``) and applies it everywhere."""


class PowerSaverToggled(Message):
    """The bottom bar's power saver toggle was clicked (QT1): power saver on if the toggle showed
    it off, off if on (``on``). The app turns it through the switch App settings' and the tray's
    turn (``services.settings.set_power_saver``), with the limits App settings holds."""

    def __init__(self, on: bool) -> None:
        self.on = on
        super().__init__()


class RenameProject(Message):
    """A card's name field was saved: call ``project_id`` ``typed`` (blank: its folder's name)."""

    def __init__(self, project_id: str, typed: str) -> None:
        self.project_id = project_id
        self.typed = typed
        super().__init__()


class RenameAgent(Message):
    """An agent row's name field was saved: rename ``agent_id``, labelled ``label``, to the label
    ``typed`` becomes (``fleet relabel``)."""

    def __init__(self, project_id: str, agent_id: str, label: str, typed: str) -> None:
        self.project_id = project_id
        self.agent_id = agent_id
        self.label = label
        self.typed = typed
        super().__init__()


class ProjectRenamed(Message):
    """A nickname was written — by a card, its menu or a Settings tab: repaint."""

    def __init__(self, project: ProjectInfo) -> None:
        self.project = project
        super().__init__()


class OpenProjectMenu(Message):
    """⋯ on a card, ``.`` or a right-click on its title: the card's menu, under ``anchor``."""

    def __init__(self, project_id: str, anchor: Region) -> None:
        self.project_id = project_id
        self.anchor = anchor
        super().__init__()


class OpenAgentMenu(Message):
    """⋯ on an agent's row, a right-click on it, or ``.`` on it (R17): the agent's menu
    (``cli/ui/agent_menu.py``), under ``anchor``."""

    def __init__(self, project_id: str, agent_id: str, anchor: Region) -> None:
        self.project_id = project_id
        self.agent_id = agent_id
        self.anchor = anchor
        super().__init__()


RESIZE_STEP = 4
"""Columns one keyboard step moves the partition (#137)."""


class ResizeSidebar(Message):
    """The keyboard asks for the partition to move ``delta`` columns; ``None`` puts it back.

    Posted by the sidebar, handled by the container that owns both it and the
    divider (``app.Panes``): the two are siblings, and a bubbled message reaches
    their parent, never each other.
    """

    def __init__(self, delta: int | None) -> None:
        self.delta = delta
        super().__init__()


# --- pure helpers (unit-testable without a running app) -----------------------------


def project_name(project: ProjectInfo) -> str:
    """The display name: the nickname, the root's basename, else the id (§5.7)."""
    return display_name(project)


def agent_name(name: str, project: ProjectInfo | None) -> str:
    """``coder-1 (alpha)``: an agent's name (``names.shown_as``; in an error its label), with the
    project that tells one ``manager`` from another; the name alone when the project is not known.
    The one way a toast names an agent across projects: the agent view's restart and Settings ▸
    Fleet's alike."""
    return f"{name} ({project_name(project)})" if project is not None else name


def short_path(path: Path, home: Path | None = None) -> str:
    """``~/work/api`` for a path under the home directory; the path itself otherwise."""
    home = Path.home() if home is None else home
    try:
        return "~/" + path.relative_to(home).as_posix()
    except ValueError:
        return str(path)


def project_subtitle(project: ProjectInfo, names: Counter[str], *, always: bool) -> str | None:
    """The dim line under a card's name: the project's directory (:func:`short_path`) when
    ``always`` — ``[ui] always_show_project_path`` — or when another listed project shares
    its name (``names`` counts the listed projects by :func:`project_name`); ``None``, no
    line, otherwise.

    Never the fleet codename (Q3 of the UX audit): it is tmux's and the command line's
    spelling of the project, and the card named it beside a name that is the person's. The
    title's tooltip still says it (:func:`project_title_tooltip`)."""
    return short_path(project.root) if always or names[project_name(project)] > 1 else None


def project_title_tooltip(project: ProjectInfo) -> str:
    """The card name's tooltip: its fleet codename, whether the card says it or not, with the
    tmux session it names, then the gestures."""
    gestures = "double-click or F2 to rename · right-click or . for the menu"
    codename = project.codename
    if codename is None:
        return f"no fleet codename yet (the first agent gives it one) · {gestures}"
    # The tmux session and the `--project` spelling are the shell's; asq names none (R13).
    return f"fleet codename {codename} · {gestures}"


def ordered_agents(statuses: Iterable[FleetAgentStatus]) -> list[FleetAgentStatus]:
    """Manager first, then by ``created_at`` (§4.1) — whatever order the service used."""
    return sorted(
        statuses, key=lambda s: (s.agent.role != "manager", s.agent.created_at, s.agent.label)
    )


def row_name(agent: FleetAgent) -> str:
    """What an agent's row calls it: its own label, or the name its person gave the role where the
    label is only that (``names``, NT1). Bossman, of whom a project has one, is always the name."""
    if agent.is_bossman:
        return names.alone(agent.role)
    return names.labelled(agent.label, agent.role)


LABEL_WIDTH = 13
"""The cells an agent row gives its label when there is room, so the chips line up on rows
that fit: every icon and every chip is one cell (``ui.icons``, IC1). A row that would not fit
gives cells back from its label, the ``#N·NN%`` held whole at the right: a long chip
(``◌ exited(N)``) or ``100%`` sits further left."""
BADGE_KEEP = 5
"""The fewest cells a cut persona badge keeps — `` · s…``, one letter of the name; with
fewer left it is dropped rather than shown as a bare ``·``."""


def persona_badge(status: FleetAgentStatus) -> Text:
    """`` · skeptic``, dim: the persona the row was spawned with, or else the one its session
    runs as; empty for none. A sidebar row and the agent info line both end with it, and
    both drop it first, by :data:`BADGE_KEEP`."""
    agent = status.agent
    persona = agent.persona or (status.session.persona if status.session is not None else None)
    return Text(f" · {persona}", style="dim") if persona else Text()


def agent_row_text(
    status: FleetAgentStatus,
    percent: float | None = None,
    *,
    width: int | None = None,
    mark: Text | None = None,
    usage: bool = True,
    styles: Mapping[str, str] | None = None,
    selected: bool = False,
    role_style: str | None = None,
    after: Text | None = None,
    word: str | None = None,
) -> Text:
    """``◇ manager       ▶ #1·42% · skeptic`` — icon, label, state chip, the account's slot
    and the session use on it, exit status when exited, persona.

    The icon is the role's (``icons.role_icon``), one cell, in ``role_style``: the role's ink
    under the theme (``theme.role_ink``, the Board's colour of it, BF13), and the bar's own text
    colour on the highlight bar, as the rest of the row. ``None``: the text colour.

    ``#<slot>`` is ``FleetAgent.account_slot`` and ``percent`` that account's window that
    limits, percent USED (:func:`used_percent_text`); with no percent the slot alone,
    with no slot neither. An exited row shows ``◌ exited(N)`` instead: it no longer draws
    on the account, and at the default width the two did not fit beside each other.

    ``width`` is the row's content width once it has one. The label gives way first,
    ellipsised (*Kid 1* in its name, never its number: ``names.cut``), so the chip and the
    ``#N·NN%`` after it are never what is cut.

    The persona badge is the row's (what the agent was spawned with) or, for an
    agent the row does not know one for, its session's (what it launched as) —
    docs/plans/spawn-personas.md §0 item 9. It comes last, and on a row too narrow for
    everything the owner's order holds (review of #267's merge, M-F1): the label's padding
    gives way first, then the badge is ellipsised, and dropped once fewer than
    :data:`BADGE_KEEP` cells are left for it; only then is the label cut. The row is built
    to its width, so its own ellipsis never reaches the chip or the ``#N·NN%`` while the
    width holds the icon, two cells of label and the tail; a row narrower than that (under
    14 cells, with ``◔ #1·100%``) is cut at its end, figure included (review of #267's
    delta, m1).

    ``mark``: the agent's mark (``views.accounts.agent_mark``: ``✻`` for Claude Code, ``>_``
    for Codex, in its colour, two cells), after the icon, in a fleet of more than one
    agent's (:attr:`Sidebar.agents_marked`); its cells and a space come off the label's
    room. It gives way first: a row whose label would keep less than two cells beside it
    (an exited row, ``◌ exited(0)``, or ``◔ #1·100%``, in a 24-cell sidebar) is drawn with
    none, so the chip and the figure are never cut; the rows it fits keep theirs. ``None``
    draws the row as before (live mixed run, LIVE PASS 11884 F3).

    ``usage`` off (Display ▸ *Account usage next to agents*, ``[ui] show_usage``, R17) leaves
    the ``#N·NN%`` out, slot and use both; the label has its cells.
    """
    agent = status.agent
    chip, ink = row_mark(status)
    style = STATE_CHIP[ink][1]
    words = "dim"
    on_bar = styles is not None and selected
    if styles is not None:
        style = styles.get(ink, styles.get("unknown", style))
        words = styles.get(WORDS, words)
    if on_bar:
        # On the highlight bar the whole row takes the bar's own text colour, which reads on
        # it (``theme.highlight_colours``): the mark, and its words, ``#1·42%`` and the persona
        # too. A tone read on the sidebar's ground fell to 1.01:1 for the mark and 1.02 for
        # the words on catppuccin-latte's bar (the manager's call on #6: text at 4.5:1 on the
        # keyboard's side, 3:1 faded; marks at 3:1 everywhere).
        style = ""
        words = ""
        role_style = None
    if status.done and not on_bar:
        role_style = words  # a dim row: finished, nothing of it runs (AS1)
    icon = Text(icons.role_icon(agent.role), style=role_style or "")
    icon.append(" ")
    tail = Text()
    tail.append(chip, style=style)
    wakes = Text()
    if status.done:
        # `✓ done · wakes when told`: the last words only where the label keeps its length.
        tail.append(" done", style=words)
        if status.detail == fleet_service.DONE_DETAIL:
            wakes = Text(" · wakes when told", style=words)
    elif status.state == "exited":
        # The mark alone read as "sleeping" (#138); the word says what happened.
        tail.append(" exited", style=words)
        if agent.exit_status is not None:
            tail.append(f"({agent.exit_status})", style=words)
    elif status.state == "paused":
        # Not exited: `fleet pause` stopped it, and `fleet resume` brings it back.
        tail.append(" paused", style=words)
    elif word is not None:
        tail.append(f" {word}", style=words)  # a manager told to wrap up says so
    elif says_suspended(status):
        # Its process stopped (CZ1): the word says so, as paused's does, and its pane resumes it.
        tail.append(f" {SUSPENDED_WORD}", style=words)
    elif agent.account_slot is not None and usage:
        tail.append(f" #{agent.account_slot}" + ("·" if percent is not None else ""), style=words)
        if percent is not None:
            used = used_percent_text(percent)
            if on_bar:  # the figure, in the bar's colour; its own colour off the bar
                used = Text(used.plain)
            tail.append_text(used)
    badge = persona_badge(status)
    if on_bar:
        badge = Text(badge.plain)
    whole = width
    if after is not None and width is not None:
        width -= after.cell_len  # what a folded manager's row says of its agents, held whole
    label = Text(row_name(agent), style=words if status.done and not on_bar else "")
    if wakes.cell_len and (
        width is None
        or width
        - icon.cell_len
        - (mark.cell_len + 1 if mark is not None else 0)
        - 1
        - tail.cell_len
        - wakes.cell_len
        >= label.cell_len
    ):
        tail.append_text(wakes)
    if (
        mark is not None
        and width is not None
        and width - icon.cell_len - mark.cell_len - 1 - 1 - tail.cell_len < 2
    ):
        # The mark gives way first: the chip and ``#N·NN%`` are never cut, and with the mark
        # the label would have less than its two cells (a 24-cell sidebar's exited row,
        # R16-E verify seq 11952). This row is drawn as it is with no mark.
        mark = None
    marked = mark.cell_len + 1 if mark is not None else 0
    room = (
        LABEL_WIDTH if width is None else max(2, width - icon.cell_len - marked - 1 - tail.cell_len)
    )
    if width is None:
        label.pad_right(LABEL_WIDTH - label.cell_len)
    elif label.cell_len <= room:
        left = room - label.cell_len  # the cells after the label's own, the badge's to take
        if badge.cell_len > left:
            if left >= BADGE_KEEP:
                badge.truncate(left, overflow="ellipsis")
            else:
                badge = Text()
        label.pad_right(min(LABEL_WIDTH, room - badge.cell_len) - label.cell_len)
    else:
        label = Text(names.cut(label.plain, room), style=label.style)
        badge = Text()
    if after is not None:
        name = Text(label.plain.rstrip(), style=label.style)
        name.append_text(after)
        # Its state stands where the other rows' do: the count takes the label's own spare cells.
        column = LABEL_WIDTH
        if whole is not None:
            column = min(column, room + after.cell_len - badge.cell_len)
        name.pad_right(max(0, column - name.cell_len))
        label = name
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append_text(icon)
    if mark is not None:
        text.append_text(mark)
        text.append(" ")
    text.append_text(label)
    text.append(" ")
    text.append_text(tail)
    text.append_text(badge)
    return text


LABEL_FIELD_MAX = 80
"""What an agent row's name field holds: free text, which the label it becomes cuts to 24
(``fleet_service.label_from_text``)."""


def relabel_preview(typed: str, agent: FleetAgent, taken: Collection[str] = ()) -> Text:
    """``→ login-fix``: the label an agent row's field makes of ``typed``, shown under it while
    it is typed — what ``fleet relabel`` will call the agent. ``taken`` is the labels of the
    other live agents the card shows: one of them is suffixed, as the rename suffixes it
    (``login-fix-2``). Text that makes no label, or a reserved one, says why instead."""
    try:
        wanted = fleet_service.label_from_text(typed, agent.role)
    except fleet_service.FleetError:
        return Text("✗ needs 2 letters or digits", style="red")
    if wanted in (fleet_service.MANAGER_LABEL, fleet_service.CAPTAIN_LABEL):
        return Text(f"✗ {wanted} is reserved", style="red")
    if wanted == agent.label:
        return Text(f"→ {wanted} (as it is)", style="dim")
    picked = fleet_service.free_label(wanted, taken)
    text = Text("→ ", style="dim")
    text.append(picked, style="bold")
    if picked != wanted:
        text.append(f" ({wanted} is taken)", style="dim")
    return text


def project_title_text(project: ProjectInfo, icon_style: str | None = None) -> Text:
    """``▢ Auth rewrite`` — the name a person gave it (else the folder's), and nothing else
    but a pinned project's mark after it (``▢ Auth rewrite ★``, PN1).

    The codename is not on the card (Q3), only in the title's tooltip. The chips are their own
    widget (:func:`project_chips_text`), so a long name is cut before them, not them. The icon
    (``icons.PROJECT_ICON``, one cell; none where the set draws none) and the mark
    (:func:`pinned_mark`) in ``icon_style``: the muted ink (:func:`icon_ink`), the bar's text
    colour on the highlight bar.
    """
    return keep_the_mark(*project_title_parts(project, icon_style))


def project_title_parts(project: ProjectInfo, icon_style: str | None = None) -> tuple[Text, Text]:
    """:func:`project_title_text` in two: the icon and the name, and the pinned mark, so that a
    title cut to its width cuts the name and keeps the mark (:func:`keep_the_mark`)."""
    text = Text(no_wrap=True, overflow="ellipsis")
    if icons.PROJECT_ICON:
        text.append(icons.PROJECT_ICON, style=icon_style or "")
        text.append(" ")
    text.append(project_name(project))
    return text, pinned_mark(project.pinned_at is not None, icon_style)


def pinned_mark(pinned: bool, style: str | None = None) -> Text:
    """`` ★`` after a pinned group's or project's name (``icons.PINNED_ICON``, PN1), one space
    before it, in ``style``: the muted ink its icon takes (:func:`icon_ink`), else ``dim``.
    Nothing for a row that is not pinned. It took the place of a "Pinned" heading line."""
    if not pinned or not icons.PINNED_ICON:
        return Text()
    return Text.assemble(" ", (icons.PINNED_ICON, "dim" if style is None else style))


def keep_the_mark(head: Text, mark: Text, tail: Text | None = None, width: int = 0) -> Text:
    """``head``, ``mark`` and ``tail`` on one line, for a row ``width`` cells wide. A row with
    no mark, or one that fits, is the whole line: the row's own ellipsis cuts it, at its end.
    A pinned row too long for its width is cut here, so the mark is never what is cut (PN1):
    the tail goes first, as the ellipsis at the end has always cut it (with no cell left for
    that ellipsis, the name and the mark fill the row, the tail gone); then the head (a name)
    gives up its cells, an ellipsis where it was cut, and the mark stays after it."""
    line = Text.assemble(head, mark, tail or Text(), no_wrap=True, overflow="ellipsis")
    if not mark or width <= mark.cell_len or line.cell_len <= width:
        return line
    if head.cell_len + mark.cell_len < width:
        # The tail's first cell, at least, is the ellipsis's: the mark keeps its own.
        line.truncate(width, overflow="ellipsis")
        return line
    cut = head.copy()
    cut.truncate(width - mark.cell_len, overflow="ellipsis")
    return Text.assemble(cut, mark, no_wrap=True, overflow="ellipsis")


def rings_the_bell(status: FleetAgentStatus) -> bool:
    """Whether ``status`` alone puts the needs-you mark on its card: whether the needs model
    (``services.needs``, the rule the board's lane reads too) finds a need in it — an agent
    waiting on the person (``attention``), one at its usage limit whose automatic hand-over
    failed with no reset to resume at (#104), or one lost or crashed (RA4). That failed
    hand-over's row draws ⊘, not ◔ (:func:`row_mark`, RA11), and the card's ◔ counts it no
    more. The card reads :func:`bells_of`, which reads the rows together."""
    return needs_model.agent_need(status) is not None


NEEDS_YOU_TIP = f"{needs_model.MARK} this project {needs_model.WORDS}"
"""What the card's needs-you mark says, as its tooltip: the mark alone has no words beside it
(OA3). True of every need the mark shows (:func:`bells_of`): an agent's (waiting, a failed turn,
one not restarted, lost or crashed, a failed hand-over) and the project's own, where no agent is
the one in need (the manager down, tmux not answering). "An agent here" said those wrong (OA3b)."""

GROUP_NEEDS_YOU_TIP = f"{needs_model.MARK} a project here {needs_model.WORDS}"
"""What a group header's needs-you mark says, before :data:`GROUP_TIP`: one of the group's
projects needs the person, whatever the need (OA3b)."""


def bells_of(statuses: Iterable[FleetAgentStatus], heard: Collection[str] | None = None) -> int:
    """How many needs ``statuses`` hold: the needs model's, one per need. A row's, and a
    project's once (RA5: a manager down with none to replace it, tmux not answering), so it is
    the lane's rows (a question to the owner is none, RA7), and a crash a restart took on counts
    no more. The needs-you mark shows while there is any: one dot, never the count (OA3).
    ``heard``: only the kinds silence still hears (``needs.heard_kinds``): the critical ones in
    its critical-only choice (SM1), none in silence; every kind when not given."""
    needs = needs_model.agent_needs(statuses)
    if heard is None:
        return len(needs)
    return sum(1 for need in needs if need.kind in heard)


def project_chips_text(
    project: ProjectInfo,
    statuses: list[FleetAgentStatus],
    styles: Mapping[str, str] | None = None,
    *,
    quiet: bool = False,
    heard: Collection[str] | None = None,
    on_bar: bool = False,
) -> Text:
    """``  captured  3 · ● · ◔2`` — what follows the name: captured, agents alive, the needs-you
    mark while an agent or the project needs the person (:func:`bells_of`; one dot, however
    many: OA3), and the ◔ count of agents at a usage limit (M1 of the UX audit: a limited agent
    is alive and parked, and the card said nothing of it until its row was found). The ◔
    counts the rows that draw it (:func:`row_mark`): a limited agent whose hand-over failed
    draws ⊘, and shows in the needs-you mark alone (RA11). ``styles``, :func:`state_styles`:
    each mark in its theme's ink, else :data:`STATE_CHIP`'s: the ◔ in its state's tone, as a
    limited agent's row draws it, its count bold (it was all bold, in the text's colour:
    tester of IC1, #8998). ``quiet``: silence mode (OA2), no mark. ``heard``: the kinds whose
    need draws it (:func:`bells_of`): in silence's critical-only choice the critical ones alone
    (SM1). ``on_bar``: the card's header is the highlight (SB1), and every chip takes the line's
    own text colour, which reads on it, as an agent's row does (:func:`agent_row_text`): a
    tone read on the sidebar's ground fell to 1.00:1 for the ● on catppuccin-macchiato's bar."""
    text = Text(no_wrap=True)
    faint = "" if on_bar else "dim"
    if project.onboarded_at is None:
        # Listed only while the shell shows captured directories (#139).
        text.append("  captured", style=f"{faint} italic".strip())
    alive = sum(1 for s in statuses if s.state in ALIVE_STATES)
    bells = 0 if quiet else bells_of(statuses, heard)
    limited = sum(1 for s in statuses if row_mark(s)[1] == "limited")
    counts: list[Text] = []
    if alive:
        counts.append(Text(str(alive), style="bold"))
    if bells:
        dot, style = _needs_you_mark(styles)
        counts.append(Text(dot, style="" if on_bar else style))
    if limited:
        mark, fallback = STATE_CHIP["limited"]
        chip = Text(mark, style="" if on_bar else (styles or {}).get("limited", fallback))
        chip.append(str(limited), style="bold")
        counts.append(chip)
    for place, count in enumerate(counts):
        text.append("  " if place == 0 else " · ", style=None if place == 0 else faint)
        text.append_text(count)
    return text


def _needs_you_mark(styles: Mapping[str, str] | None) -> tuple[str, str]:
    """The needs-you mark and its style: ``styles``' (:func:`state_styles`), else the fallback."""
    mark, fallback = STATE_CHIP["attention"]
    return mark, (styles or {}).get("attention", fallback)


SETTINGS_KEY = "settings"
"""The Settings row's selection key: highlighted while the hub or any page it opens shows."""

UPDATE_KEY = "update"
"""The ⬆ row's key: the arrows highlight it and open nothing — it opens a dialog, not a
page, on Enter or a click, which leaves the highlight where it was."""

FREE_MEMORY_KEY = "free-memory"
"""The ⚠ memory row's key: highlighted by the arrows, acted on by Enter or a click, as ⬆ is."""

UPDATE_ICON = "\u2b06\ufe0e"
"""⬆ in its text presentation (VS15): a monotone arrow, never the coloured emoji."""

GREEN, YELLOW, ORANGE_RED, RED = "#3fb950", "#e6c200", "#ff5f00", "#dc143c"
"""The status line's dot colours, as truecolor: an ANSI name is the THEME's to paint.
Textual paints ``yellow`` through the theme's ANSI palette — textual-dark's is an
orange, #fd971f — so the 25-50 % dot sat beside the 5-25 % one's #ff8700 and the
two read as one (validator of PR #261). Neighbouring bands are ΔE 42 or more apart."""

HEADROOM_DOT: dict[str, tuple[str, str]] = {
    "good": ("●", GREEN),
    "fair": ("●", YELLOW),
    "low": ("●", ORANGE_RED),
    "critical": ("●", RED),
    "empty": ("💀", ""),
    "unknown": ("●", "grey50"),
}
"""The Claude dot per ``HeadroomSummary.level``: over 50 % left green, 25-50 % yellow,
5-25 % orange-red, under 5 % red, nothing left a skull, not read yet grey."""

SESSION_WARN_FROM = 70
"""From this share of an account's window that limits USED, its figure is yellow."""
SESSION_HIGH_FROM = 90
"""From this share USED, red: the account is close to its session limit."""


def used_percent_text(percent: float) -> Text:
    """``42%`` — an account's window that limits, percent USED, in the colour of how close it is.

    Green below :data:`SESSION_WARN_FROM`, yellow up to :data:`SESSION_HIGH_FROM`, red from
    there: the one format the sidebar's agent rows and the agent info line share. The
    colour is the shown figure's, so ``70%`` is never green for a 69.6 read. The window
    that limits (``HeadroomSummary.limit_by_slot``, ``claude_accounts.limit_by_account``): the
    five-hour one unless the week, or another window of the agent's, is fuller.
    """
    shown = round(percent)
    colour = RED if shown >= SESSION_HIGH_FROM else YELLOW if shown >= SESSION_WARN_FROM else GREEN
    return Text(f"{shown}%", style=colour)


TIMES = "\N{MULTIPLICATION SIGN}"
"""The ``x`` in ``3x claude``."""


def headroom_dot(
    headroom: HeadroomSummary | None, *, every_needs_login: bool = False
) -> tuple[str, str]:
    """The Claude dot and its colour. Red when no account is usable because EVERY enabled
    account needs a login (signed out, its token expired or refused) — ``every_needs_login``,
    which the shell counts against its frame: something to do, not "not read". Grey, never
    the skull, when nothing could be READ otherwise: ``empty`` with no ``percent_left`` is
    offline, a locked Keychain or no usable account — not a fleet at 0 %, and not red because
    a spare beside them is signed out (review of #261, N2).
    """
    if headroom is not None and headroom.usable == 0 and every_needs_login:
        return ("●", RED)
    if headroom is None or (headroom.level == "empty" and headroom.percent_left is None):
        return HEADROOM_DOT["unknown"]
    return HEADROOM_DOT[headroom.level]


class AgentHeadroom(NamedTuple):
    """One agent's accounts in the status line's count: the word its binary goes by
    (``codex``), by which the line finds its mark, the room left across them, and whether
    every enabled one needs a login."""

    name: str
    headroom: HeadroomSummary
    every_needs_login: bool = False


ACCOUNTS_WORD = "Accounts"
"""What the status line calls every agent's accounts together."""


class StatusPalette(NamedTuple):
    """The status line's colours under a theme (M8): its words in the theme's muted tone, its
    ``⚠`` in its warning tone, and each figure in its band's colour made readable (``ink``):
    catppuccin-latte drew the words at 2.80:1 and the green figure at 2.25:1. A band's dot keeps
    its colour, which tells the bands apart (ΔE 35, ``HEADROOM_DOT``); the grey of nothing read
    takes the muted tone, where dracula drew it at 2.85:1."""

    muted: str
    warning: str
    ink: Callable[[str], str]


def status_palette(theme: Theme) -> StatusPalette:
    """:class:`StatusPalette` under ``theme``."""
    tones = theme_tones(theme)  # none under an ANSI theme: the line's own Rich styles
    return StatusPalette(
        muted=tones.get("muted", "dim"),
        warning=tones.get("warning", "yellow"),
        ink=lambda colour: readable_on(colour, theme),
    )


def accounts_dot(
    listed: Sequence[HeadroomSummary], *, every_needs_login: bool = False
) -> tuple[str, str]:
    """The status line's one dot over every agent's accounts (``listed``, a summary an agent),
    and its colour.

    No mean across agents: a Kimi plan's room is nothing to a Claude Code agent. The dot is
    :func:`headroom_dot` of the agent whose accounts have the LEAST room left, the one whose
    agents stop first. Red when no account of any agent is usable because every enabled one
    needs a login (``every_needs_login``, over them all); grey when nothing was read of any.
    With one agent's accounts it is that agent's :func:`headroom_dot`."""
    if every_needs_login and listed and not any(each.usable for each in listed):
        return ("●", RED)
    read = [each for each in listed if each.percent_left is not None]
    if not read:
        return HEADROOM_DOT["unknown"]
    return headroom_dot(min(read, key=lambda each: each.percent_left or 0.0))


def status_line_text(
    headroom: HeadroomSummary | None,
    *,
    every_needs_login: bool = False,
    name: str | None = None,
    more: Sequence[AgentHeadroom] = (),
    width: int | None = None,
    palette: StatusPalette | None = None,
    marks: bool = True,
    dark: bool = True,
    one_line: bool = True,
) -> Text:
    """``● Accounts: ✻6 80% >_1 10%``, under *⚙ Settings*: every agent's accounts in one line.

    One line, not a line an agent (it read ``● Claude: 6
    accounts`` over ``● Codex: 1 account`` over ``● Kimi: 0 accounts``). ``headroom`` is one
    agent's accounts, ``name`` the word its binary goes by (the default agent's unless given),
    and ``more`` every other agent's. ``headroom`` is ``None`` until the first summary lands:
    the word alone.

    **No figure blends two agents' quotas.** Each agent's accounts keep their own count and
    their own figure, the share LEFT across them (#287) in its own band's colour, under the
    agent's mark (``AgentAdapter.mark``, in its colour for a theme of that darkness,
    ``dark``): ``✻6 80%``. A figure that stands on an old reading (``HeadroomSummary.stale``:
    an account whose token has expired, counted with what was last read of it) is drawn as
    one, ``~80%`` in the words' tone. With one agent's accounts the line is that agent's, in
    words: ``● Accounts: 6 · 80% left``.

    The dot is :func:`accounts_dot`: the band of the agent with the least room. A ``⚠``
    follows when an account of any agent needs a login.

    ``width``, the cells the line has. With several agents' accounts, what gives way, in
    order: the figures (``● Accounts: ✻6 >_1 ⬢2``, each agent's count alone), then the marks
    (``● Accounts: 9``, the one count). The one count is all the line says where Display ▸
    *Agent marks* is off (``marks``) or an agent has no mark of its own: a figure with no mark
    beside it would be nobody's. With one agent's: `` left``, then the figure. Never the ``⚠``
    (something to do), nor a number cut in two. In the sidebar's 28 cells two
    agents' figures fit (``● Accounts: ✻6 80% >_1 10% ⚠``); three agents' do not, and the
    line's hover says them (:func:`status_line_tooltip`).

    ``one_line`` off: the line as 0.10.5 draws it, a line an agent (:func:`_append_agent`),
    which is what rlx shows while native Kimi Code is off (``StatusLine``, KM1): the one line
    came with it, and a person who has not turned it on sees 0.10.5's sidebar.
    """
    text = Text(no_wrap=True, overflow="ellipsis")
    if not one_line:
        _append_agent(text, name or default_binary(), headroom, every_needs_login, width, palette)
        for other in more:
            text.append("\n")
            _append_agent(text, other.name, other.headroom, other.every_needs_login, width, palette)
        return text
    words = palette.muted if palette is not None else "dim"
    listed = [AgentHeadroom(name or default_binary(), headroom), *more] if headroom else []
    dot, colour = accounts_dot(
        [each.headroom for each in listed], every_needs_login=every_needs_login
    )
    text.append(f"{dot} ", style=_toned(colour, palette))
    if not listed:
        text.append(ACCOUNTS_WORD, style=words)
        return text
    text.append(f"{ACCOUNTS_WORD}:", style=words)
    warning = " ⚠" if any(each.headroom.needs_login for each in listed) else ""
    shapes = _line_shapes(listed, words, palette, marks=marks, dark=dark)
    fits = (
        shape
        for shape in shapes
        if width is None or text.cell_len + shape.cell_len + cell_len(warning) <= width
    )
    text.append_text(next(fits, shapes[-1]))
    if warning:
        text.append(warning, style=palette.warning if palette is not None else "yellow")
    return text


def _append_agent(
    text: Text,
    name: str,
    headroom: HeadroomSummary | None,
    every_needs_login: bool,
    room: int | None,
    palette: StatusPalette | None = None,
) -> None:
    """One agent's line in words (Q8 of the UX audit), at the end of ``text``'s last line:
    ``● Claude: 2 accounts · 58% left ⚠``, its dot, the agent, its usable accounts, the room
    LEFT across them in the dot's colour, and a ``⚠`` when one needs a login. ``room`` is the
    cells the line has: `` left`` gives way first, then the figure, never the ``⚠`` (something to
    do). Before the first reading, the agent's name alone."""
    line = Text()
    dot, colour = headroom_dot(headroom, every_needs_login=every_needs_login)
    words = palette.muted if palette is not None else "dim"
    figured = palette.ink(colour) if palette is not None else colour
    dotted = colour
    if palette is not None and colour and not colour.startswith("#"):
        # The grey of nothing read, no band of its own: the muted tone, which reads (dracula's
        # grey was 2.85:1). A band's dot keeps its colour, ΔE 35 from the next band's.
        dotted = figured = palette.muted
    line.append(f"{dot} ", style=dotted)
    word = name[:1].upper() + name[1:]
    if headroom is None:
        line.append(word, style=words)
        text.append_text(line)
        return
    accounts = "account" if headroom.usable == 1 else "accounts"
    line.append(f"{word}: {headroom.usable} {accounts}", style=words)
    warning = " ⚠" if headroom.needs_login else ""
    if headroom.percent_left is not None:
        # The figure the dot's band stands for (#287): percent LEFT, in the dot's colour.
        figure = f"{round(headroom.percent_left)}%"
        for said in (" left", ""):
            if room is None or line.cell_len + cell_len(f" · {figure}{said}{warning}") <= room:
                line.append(" · ", style=words)
                line.append(figure, style=figured)
                line.append(said, style=words)
                break
    if warning:
        line.append(warning, style=palette.warning if palette is not None else "yellow")
    text.append_text(line)


def _toned(colour: str, palette: StatusPalette | None, *, figure: bool = False) -> str:
    """``colour`` as the line paints it under ``palette``: a band's dot keeps its colour, which
    tells the bands apart (ΔE 35 from the next band's); a figure takes it made readable
    (``ink``); and the grey of nothing read, no band of its own, is the muted tone, which reads
    (dracula's grey was 2.85:1)."""
    if palette is None:
        return colour
    if colour and not colour.startswith("#"):
        return palette.muted
    return palette.ink(colour) if figure else colour


def _figure(headroom: HeadroomSummary, words: str, palette: StatusPalette | None) -> Text | None:
    """One agent's share LEFT as the line draws it: ``80%`` in its own band's colour (#287);
    ``~80%`` in the words' tone, never a band's, where it stands on an old reading
    (``HeadroomSummary.stale``); ``None`` before a reading."""
    if headroom.percent_left is None:
        return None
    figure = f"{round(headroom.percent_left)}%"
    if headroom.stale:
        return Text(f"~{figure}", style=words)
    return Text(figure, style=_toned(headroom_dot(headroom)[1], palette, figure=True))


def _line_shapes(
    listed: Sequence[AgentHeadroom],
    words: str,
    palette: StatusPalette | None,
    *,
    marks: bool,
    dark: bool,
) -> list[Text]:
    """What the line says after ``Accounts:``, the fullest first; the line takes the first
    that fits (:func:`status_line_text`), and the last, the one count, where none does."""
    total = Text(f" {sum(each.headroom.usable for each in listed)}", style=words)
    if len(listed) == 1:
        figure = _figure(listed[0].headroom, words, palette)
        if figure is None:
            return [total]
        shapes: list[Text] = []
        for said in (" left", ""):
            shape = total.copy()
            shape.append(" · ", style=words)
            shape.append_text(figure)
            shape.append(said, style=words)
            shapes.append(shape)
        return [*shapes, total]
    glyphs = [_mark_of(each, dark) for each in listed] if marks else []
    if not glyphs or any(glyph is None for glyph in glyphs):
        return [total]
    with_figures, counts = Text(), Text()
    figured = False
    for each, glyph in zip(listed, glyphs, strict=True):
        assert glyph is not None
        for shape in (with_figures, counts):
            shape.append(" ")
            shape.append_text(glyph)
            shape.append(str(each.headroom.usable), style=words)
        figure = _figure(each.headroom, words, palette)
        if figure is not None:
            figured = True
            with_figures.append(" ")
            with_figures.append_text(figure)
    return [*([with_figures] if figured else []), counts, total]


def _agent_named(name: str) -> AgentAdapter | None:
    """The agent the status line was given by ``name``: its id, or the word its binary goes
    by (``claude``, as ``FleetApp`` names an agent's accounts); ``None`` for one unknown here."""
    return next((each for each in adapters() if name in (each.id, each.binary)), None)


def _mark_of(each: AgentHeadroom, dark: bool) -> Text | None:
    """The agent's own mark in its colour (``✻``, ``>_``, ``⬢``); ``None`` where it has none
    (an agent of a later release, a fake one): the line says the one count then."""
    adapter = _agent_named(each.name)
    if adapter is None or adapter.mark is None:
        return None
    return Text(adapter.mark.glyph, style=adapter.mark.colour(dark))


def status_line_tooltip(
    headroom: HeadroomSummary | None, name: str | None, more: Sequence[AgentHeadroom]
) -> str:
    """The line's hover: each agent's accounts in words, which the line says under marks and
    only where they fit (``Claude Code: 6 accounts, 80% left · Codex: 1 account, 10% left``),
    an old figure as one (``about 97% left when last read``), then what a click does."""
    opens = "Click to open Accounts."
    if headroom is None or not more:
        return opens
    said: list[str] = []
    for each in [AgentHeadroom(name or default_binary(), headroom), *more]:
        adapter = _agent_named(each.name)
        count = each.headroom.usable
        part = (
            f"{adapter.label if adapter is not None else each.name}: "
            f"{count} {'account' if count == 1 else 'accounts'}"
        )
        if each.headroom.percent_left is not None:
            left = f"{round(each.headroom.percent_left)}% left"
            part += f", about {left} when last read" if each.headroom.stale else f", {left}"
        said.append(part)
    return f"{' · '.join(said)}. {opens}"


HOME_MOVE_ROW = "Move rlx's home"
"""The ⬆ row's words for the move of a home from before 0.10.2 alone (#31): no command (R13)."""


def update_row_text(
    version: str, *, runnable: bool = True, home: bool = False, tray: str | None = None
) -> Text:
    """``⬆ 0.8.3 · restart to update`` — the row under *⚙ Settings* while a newer release is
    out. An install asq does not update itself (Homebrew, pip) is told how instead, so the
    row says that: its dialog shows the command and no restart. ``home``: no newer release,
    and a home from before 0.10.2 to move (``updates.Offer.home_only``): ``⬆ Move rlx's home``.
    ``tray``: no newer release, and the icon the tray extra this install lacks shows
    (``updates.Offer.tray_only``, PL15): ``⬆ Add rlx's menu bar icon``."""
    text = Text(no_wrap=True, overflow="ellipsis")
    if home:
        text.append(f"{UPDATE_ICON} {HOME_MOVE_ROW}", style=f"bold {GREEN}")
        return text
    if tray is not None:
        text.append(f"{UPDATE_ICON} Add rlx's {tray}", style=f"bold {GREEN}")
        return text
    text.append(f"{UPDATE_ICON} {version}", style=f"bold {GREEN}")
    text.append(" · restart to update" if runnable else " · how to update", style="dim")
    return text


def free_memory_text(held: int, *, asking: bool = False) -> Text:
    """``⚠ Free 1.2 GB of memory``: what pressing the row does, in the sidebar's 28 cells. While
    macOS's administrator dialog is up (``asking``), that it waits for it."""
    text = Text(no_wrap=True, overflow="ellipsis")
    if asking:
        text.append("… waiting for macOS", style="dim")
        return text
    text.append(f"⚠ Free {file_events.size_said(held)} of memory", style="bold")
    return text


def free_memory_tooltip(held: int) -> str:
    """Why the ⚠ row is there, and what pressing it does."""
    return (
        f"macOS's file-event service ({file_events.SERVICE}) holds {file_events.size_said(held)} "
        "it does not need, and takes more until it restarts: a known macOS problem. Press to "
        "restart it. macOS asks for an administrator first, and rlx never sees the password. "
        "Spotlight or Time Machine may look over the disk again."
    )


# --- rows -------------------------------------------------------------------------


HOLDS_HIGHLIGHT = "-holds-highlight"
"""The class of the line a highlighted row is one widget of (a card's header, the *Settings*
bar): the line draws the band and its accent, edge to edge (SB1). Not a marked card's header
(:data:`HIGHLIGHT_IN_TINT`)."""

HIGHLIGHT_IN_TINT = "-highlight-in-tint"
"""The class of a marked card's header while its title is the highlight (SB1): the tint stays
the line's ground, the title draws the band, or the keyboard's bar, on its own cells, and the
line draws the band's accent made to read on the tint (``theme.BAND_ACCENT_MARKED_VARIABLE``).
Drawn across the line, the band or the bar hid the tint, or the tint them, and ``m`` on the
highlighted card showed no change, or no highlight (:meth:`ProjectCard.show_marked`)."""

MARKED = "marked"
"""The class of a card in the multi-selection (shift+click, ``m``): its header's tint."""

KEYBOARD_STYLED = (
    f"Activatable.selected, .{HOLDS_HIGHLIGHT}, .{HOLDS_HIGHLIGHT} > Static, .{HIGHLIGHT_IN_TINT}"
)
"""What a side restyles when the keyboard comes or goes (``app.Panes``): the highlighted row
and its line are a coloured bar while the sidebar holds the keyboard (R16), the band otherwise
(SB1), and so is all the line draws. A widget draws its ground from its parents' through a style
it caches until its own restyle (Textual's ``Widget.visual_style``): a card's ▾ and chips, left
out, kept the band's ground inside the bar after the card was marked and unmarked. The ⋯ and
♪, in their own colours, take the bar's text colour on it. Not the card's name field, hidden
but while it is open (an ``Input``, not drawn on the line). A marked card's header changes its
accent (:data:`HIGHLIGHT_IN_TINT`)."""


class Activatable(Static):
    """A sidebar line the user can click or press Enter on.

    ``selection_key`` names what it stands for (``project:<id>``,
    ``agent:<id>``, ``settings``) so the sidebar can re-apply the highlight
    after a rebuild without holding widget references.

    The sidebar has ONE highlight (``.selected``), and the mouse and the keyboard move the
    same one. A row that stands for a view (its message a :class:`ViewSelected`) takes it
    when clicked or entered, and the arrows open it as they land on it. The others act —
    ``+`` onboards, *Spawn agent*, *Start captain* and ⬆ open a dialog, a group header
    folds: the arrows only highlight them, and Enter (or a click) acts. Passing over one
    never pops a dialog.
    """

    # ``text-wrap`` / ``text-overflow`` live HERE, not on the Rich ``Text`` the rows
    # are handed. Every row's Text is built ``no_wrap=True, overflow="ellipsis"``
    # and Textual drops both: ``Content.from_rich_text`` keeps the plain text and
    # the spans, and the widget's CSS decides how the line is fitted. The default
    # is ``text-wrap: wrap``, so a name wider than the row broke onto a second line
    # that ``height: 1`` then clipped — the selected project row showed its glyph
    # and an empty highlighted band. Measured 2026-09-05 against the reporter's
    # store: a 27-cell basename in the 25-cell title composited as
    # ``'🗂                        '`` while ``visual.plain`` held the whole title,
    # in textual-dark, textual-light, nord and gruvbox alike.
    #
    # The highlight is the band (SB1, ``theme.BAND_VARIABLE``), edge to edge: the band, the
    # accent, the lines and the keyboard's bar are ``Sidebar``'s rules (a widget's own CSS is
    # scoped to it), as the band's variables are the shell's. A row drawn by another app (a
    # test's host) takes Textual's own ``$primary``: an undefined variable raises.
    DEFAULT_CSS = """
    Activatable { height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    Activatable.selected { text-style: bold; background: $primary 35%; }
    """

    selection_key: str = ""

    IN_A_LINE: ClassVar[bool] = False
    """Whether the row is one widget of a line (its parent): the line then draws the highlight's
    band and accent, edge to edge (:data:`HOLDS_HIGHLIGHT`), not the row alone."""

    def show_selected(self, selected: bool) -> None:
        """Take the sidebar's one highlight, or leave it: the class, and its line's band, whose
        chips take the line's own colour while it is the highlight (:class:`CardChips`)."""
        self.set_class(selected, "selected")
        line = self.parent
        if self.IN_A_LINE and isinstance(line, Widget):
            marked = isinstance(line.parent, ProjectCard) and line.parent.has_class(MARKED)
            line.set_class(selected and not marked, HOLDS_HIGHLIGHT)
            line.set_class(selected and marked, HIGHLIGHT_IN_TINT)
            for chips in line.query_children(CardChips):
                chips.paint(layout=False)

    def message(self) -> Message:  # pragma: no cover - every subclass overrides
        """The message this line stands for."""
        raise NotImplementedError

    def activate(self) -> None:
        """Post the row's message, from the row.

        The sender is pinned to this row on purpose. Textual stops a message
        from bubbling past the widget that SENT it (``MessagePump._dispatch_message``:
        "parent is sender, so we stop propagation after parent"), and activation
        arrives from three places — a click on the row, Enter in the sidebar, a
        click on a containing section. Left implicit, the sender would be
        whichever of those was handling its own event, and a message posted by a
        section onto its title would never reach the app.

        A row that opens a view takes the sidebar's highlight here, before the shell has
        read its message (:attr:`ViewSelected.from_row`): an arrow pressed in between goes
        on from this row, not from the one highlighted before the click.
        """
        self._post(self.message(), browsing=False)

    @property
    def opens_view(self) -> bool:
        """Whether the row stands for a view (its message a :class:`ViewSelected`): the arrows
        open it as they land on it, and its message follows whenever it takes the highlight."""
        return isinstance(self.message(), ViewSelected)

    def arrive(self) -> None:
        """An arrow landed here: open the row's view, as a click would, the keyboard staying
        in the sidebar. A row that acts rather than shows does nothing more than take the
        highlight the sidebar has put on it."""
        message = self.message()
        if isinstance(message, ViewSelected):
            self._post(message, browsing=True)

    def _post(self, message: Message, *, browsing: bool) -> None:
        if isinstance(message, ViewSelected):
            sidebar = self._sidebar()
            if sidebar is not None:
                sidebar.select(self.selection_key)
                message.from_row = True
            message.browsing = browsing
        self.post_message(message.set_sender(self))

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.activate()

    def on_mount(self) -> None:
        sidebar = self._sidebar()
        if sidebar is not None:
            self.show_selected(self.selection_key == sidebar.selected_key)

    def _sidebar(self) -> Sidebar | None:
        for node in self.ancestors:
            if isinstance(node, Sidebar):
                return node
        return None


class AddButton(Activatable):
    """The ``+`` beside Fleet: its menu (``add_menu``, the owner's sandbox feedback F on
    0.10.2), *From this computer* (the folder picker onboarding uses, ``views.onboard``, which
    the app's ``+`` key opens at once) or *Clone from GitHub* (``views.clone``). *Adopt a
    conversation…* is not offered here: it stays on the Accounts page, on Settings ▸ tmux and
    in ``fleet adopt``."""

    DEFAULT_CSS = """
    AddButton { width: 3; text-style: bold; color: $accent; }
    """

    def __init__(self) -> None:
        super().__init__(Text(" + "), id="add-project")
        # The arrows highlight it like any row; once onboarding opens, no row is.
        self.selection_key = "add"

    def message(self) -> Message:
        return AddProject()

    def activate(self) -> None:
        """A click on the ``+``, or Enter on it: its menu, under it."""
        from aisquare.cli.ui.add_menu import AddMenu

        self.app.push_screen(AddMenu(self.region), self._chosen)

    def _chosen(self, choice: str | None) -> None:
        from aisquare.cli.ui.add_menu import CLONE_FROM_GITHUB, FROM_THIS_COMPUTER

        if choice == FROM_THIS_COMPUTER:
            super().activate()  # AddProject, from this row, as the + posted it on its own
        elif choice == CLONE_FROM_GITHUB:
            # From this row, as ``Activatable.activate`` posts: it bubbles up to the app.
            self.post_message(CloneProject().set_sender(self))


ACTIVE_ONLY_EMPTY = "No active projects — press l to show all."
"""The projects' empty line while the active-only filter hides every project there is."""

NO_PROJECTS = "No projects yet — press + to onboard one."
"""The projects' empty line with nothing onboarded."""


class ActiveOnlyButton(Activatable):
    """The ○ after the ``+``: on (●, the accent), the sidebar lists only the projects with a
    live agent (:meth:`Sidebar.show_projects`). ``l`` from the sidebar does the same."""

    DEFAULT_CSS = """
    ActiveOnlyButton { width: 3; color: $text-muted; }
    ActiveOnlyButton.-on { color: $accent; text-style: bold; }
    """

    def __init__(self) -> None:
        # No selection key: ↑/↓ walk the rows, not this glyph; the keyboard has ``l``.
        super().__init__(id="active-only")
        self.show(on=False)

    def show(self, *, on: bool) -> None:
        self.set_class(on, "-on")
        self.update(Text(" ● " if on else " ○ "))
        self.tooltip = (
            "Active only: on — only the projects with a live agent are listed (l shows all)"
            if on
            else "Active only: off — every project is listed (l lists only those with a live agent)"
        )

    def message(self) -> Message:
        return ToggleActiveOnly()


class Disclosure(Static):
    """▾ / ▸ — collapses or expands the agent rows of its card."""

    DEFAULT_CSS = """
    Disclosure { width: 2; height: 1; }
    """

    def __init__(self, collapsed: bool) -> None:
        super().__init__(Text("▸" if collapsed else "▾"))

    def show(self, collapsed: bool) -> None:
        self.update(Text("▸" if collapsed else "▾"))

    def on_click(self, event: events.Click) -> None:
        event.stop()
        card = self._card()
        if card is not None:
            card.toggle()

    def _card(self) -> ProjectCard | None:
        for node in self.ancestors:
            if isinstance(node, ProjectCard):
                return node
        return None


class DragHandle(Activatable):
    """A row that is also a drag handle (#140): a card's title, a group header.

    The HANDLE holds the mouse from the press to the release, so the whole
    gesture comes back to it, in order: the moves and the release are handed to
    the sidebar's drag, and a press released without motion is still the row's
    click. It must be the handle, not the sidebar: the app turns a MouseUp over
    the pressed widget into a Click in the same call that queues the MouseUp,
    and routes it by the capture standing then. Held by the sidebar, every
    Click went to the sidebar — a plain click on a title opened nothing and one
    on a header folded nothing (review of #171, round 1; ``pilot.click`` pauses
    between its events, so the suite never saw it).
    """

    ALLOW_SELECT: ClassVar[bool] = False
    """A drag handle is not text, as the divider is not (``divider.py`` says why).

    The screen opens a text selection on the press BEFORE it forwards it, so the
    capture ``on_mouse_down`` takes is too late to stop it, and every move of
    the drag extended it: a regroup left a highlight across the sidebar, and a
    card released over an agent's pane copied the pane's rows and left them
    standing, so the pane's next ctrl+c copied instead of interrupting the
    agent (final review of #203, F1).
    """

    _dragged = False
    """Whether the gesture that just ended here was a drag (so its Click is not a click)."""

    def drag_state(self, sidebar: Sidebar) -> DragState | None:  # pragma: no cover - overridden
        """What a press here would drag; ``None`` when nothing here moves (a pinned row)."""
        raise NotImplementedError

    def dragged_row(self) -> Widget:
        """The row a drag from here moves: it dims while it moves."""
        return self

    def on_mouse_down(self, event: events.MouseDown) -> None:
        self._dragged = False
        sidebar = self._sidebar()
        if sidebar is None:
            return
        if event.button == 1 and sidebar.dragging(self):
            # Button 1 pressed while a press of it still holds a drag from here:
            # that release was lost, on a terminal that reports no motion without
            # a button, so no buttonless move ended the drag (``drag_over`` does
            # where one is reported; DUPLICATE_PRESS_WINDOW is SelectionHost's
            # side of the same case). This press reached the handle only because
            # the handle still held the mouse. The old drag ends and snaps back,
            # the handle lets go, and this press starts nothing: its release is a
            # click on the row under the pointer. Re-armed here, the handle kept
            # the mouse, the Click came to it, and a click on api opened docs
            # (review of #171, round 2).
            self.release_mouse()
            sidebar.cancel_drag(self)
            return
        if event.button != 1 or event.shift:
            return  # a shift+click is a mark, decided on the click
        state = self.drag_state(sidebar)
        if state is None:
            return  # nothing to drag: the press stays a click
        state.origin_y = event.screen_y
        sidebar.begin_drag(state, self)

    def on_mouse_move(self, event: events.MouseMove) -> None:
        sidebar = self._sidebar()
        if sidebar is not None:
            sidebar.drag_over(self, event)

    def on_mouse_up(self, event: events.MouseUp) -> None:
        sidebar = self._sidebar()
        if sidebar is None:
            return
        if event.button != 1:
            # Only button 1 drags, so another button's release ends nothing here.
            # Under FleetApp it arrives only as a lone click of that button: while
            # button 1 is down, SelectionHost drops a second button's press and
            # release at the app, before the screen sees either. Should one reach
            # a held drag all the same, the drag goes on, and the Click the app
            # builds from the release is no click.
            self._dragged = sidebar.dragging(self)
            return
        self._dragged = sidebar.end_drag(self)

    def on_click(self, event: events.Click) -> None:
        if self._dragged:
            # The release of a drag is not a click. Textual runs ``on_click`` of
            # every class in the MRO, so returning alone would still let
            # ``Activatable.on_click`` open the row: ``prevent_default`` is the stop.
            self._dragged = False
            event.stop()
            event.prevent_default()

    def on_unmount(self) -> None:
        # Removed mid-drag (its project forgotten, its group deleted from a
        # shell): Textual keeps a capture on a widget that is gone, and every
        # later mouse event would be delivered nowhere. The drag goes with it:
        # its release now lands on another widget, which ends no drag, so the
        # drop mark stayed on the card under the pointer.
        self.release_mouse()
        sidebar = self._sidebar()
        if sidebar is not None:
            sidebar.cancel_drag(self)


class ProjectTitle(DragHandle):
    """The card's name. Click → Project view; double-click → rename it in place.

    Also the card's drag handle (#140): press and hold, move, drop on a group
    header or between cards. A shift+click marks the card for a multi-selection
    instead of opening it, and a right-click opens the card's menu.
    """

    DEFAULT_CSS = """
    ProjectTitle { width: 1fr; }
    """

    IN_A_LINE = True  # the card's header, its fold mark, chips and ⋯ beside it

    def __init__(self, project: ProjectInfo) -> None:
        super().__init__(project_title_text(project))
        self.project_id = project.id
        self.selection_key = f"project:{project.id}"
        self.tooltip = project_title_tooltip(project)
        self._project = project
        self._painted: tuple[ProjectInfo, str, str, bool, int] | None = None

    def show(self, project: ProjectInfo) -> None:
        """Say ``project``'s name now: its icon in the theme's ink (:func:`icon_ink`)."""
        self._project = project
        self.paint(layout=True)

    def paint(self, *, layout: bool = False) -> None:
        """The name, its icon and a pinned one's mark in the muted ink, or the bar's colour while
        highlighted, cut to the title's width with the mark kept (:func:`keep_the_mark`); nothing
        when neither the name, the theme, the highlight nor the width changed."""
        selected = self.has_class("selected")
        width = self.content_size.width
        wanted = (self._project, self.app.theme, icons.drawn(), selected, width)
        if wanted == self._painted:
            return
        self._painted = wanted
        ink = icon_ink(self.app.current_theme, selected=selected)
        head, mark = project_title_parts(self._project, ink)
        self.update(keep_the_mark(head, mark, width=width), layout=layout)

    def render(self) -> RenderResult:
        """Painted here, as an agent's row is: a theme change and the highlight (a class)
        render every widget again, and the icon takes the ink they call for."""
        self.paint()
        return super().render()

    def message(self) -> Message:
        return ProjectSelected(self.project_id)

    def drag_state(self, sidebar: Sidebar) -> DragState | None:
        """The card, or the selection it is in — never a pinned card.

        A pinned card's place is the pin order, which is ``p``'s: ``step`` calls
        it "nothing to move", and no card or empty space is a place for it.
        Dragged, it left its group with its card still with the pinned rows — nothing on
        screen changed, and ``u`` had a step to undo (review of #171, round 1).
        """
        pinned = sidebar.pinned_ids()
        if self.project_id in pinned:
            return None
        ids = sidebar.marked_ids()
        if self.project_id not in ids:
            ids = [self.project_id]
        return DragState("project", self.project_id, [pid for pid in ids if pid not in pinned])

    def dragged_row(self) -> Widget:
        # The whole card moves, not this line of it: only the card's dimming is styled.
        for node in self.ancestors:
            if isinstance(node, ProjectCard):
                return node
        return self

    _opened = False
    """Whether the click before this one was a plain click that opened this title: only
    then is a second one at the same place a double-click (a rename). Textual chains
    any two clicks at one spot, a shift+click's mark and the click after it too."""

    def on_click(self, event: events.Click) -> None:
        sidebar = self._sidebar()
        opened, self._opened = self._opened, False
        if sidebar is None or self._dragged:
            return  # a drag's release: ``DragHandle.on_click`` says it is no click
        # Each a gesture of its own, not an open: ``prevent_default`` keeps the
        # handlers of the base classes (which open the row) from running after this one.
        if event.button == 3:
            event.stop()
            event.prevent_default()
            sidebar.open_menu(self.project_id)
        elif event.shift:
            event.stop()
            event.prevent_default()
            sidebar.toggle_mark(self.project_id)
        elif event.button == 1 and event.chain >= 2 and opened:
            # The first click of the two opened the project; the second renames it.
            event.stop()
            event.prevent_default()
            sidebar.open_rename(self.project_id)
        elif event.button == 1:
            self._opened = True  # and ``Activatable.on_click`` opens it


class NicknameInput(InPlaceField, Input):
    """The card's name as a field: Enter submits, Esc posts ``Cancelled``, and leaving it —
    a press anywhere outside it too (:class:`InPlaceField`) — posts ``Left``: focus-out
    saves, as Enter does."""

    BINDINGS: ClassVar = [Binding("escape", "cancel_rename", "cancel", show=False)]

    class Cancelled(Message):
        """Esc in the field: close it and write nothing."""

    class Left(Message):
        """The field lost the focus while open."""

    def action_cancel_rename(self) -> None:
        self.post_message(self.Cancelled())

    def on_blur(self) -> None:
        self.post_message(self.Left())

    def _on_paste(self, event: events.Paste) -> None:
        """A paste longer than the room left keeps what fits: ``Input``'s own refuses one
        that would pass ``max_length`` whole, without a word, and a long name pasted in
        left the field as it was."""
        line = event.text.splitlines()[0] if event.text else ""
        limit = self.max_length or 0
        room = limit - len(self.value) + len(self.selected_text)
        if not limit or len(line) <= room:
            return  # ``Input._on_paste`` takes it as it is
        event.prevent_default()
        event.stop()
        fitted = line[: max(0, room)]
        if self.selection.is_empty:
            self.insert_text_at_cursor(fitted)
        else:
            self.replace(fitted, *self.selection)


class CardChips(Static):
    """What follows the name on the card's header (:func:`project_chips_text`): captured,
    agents alive, the needs-you mark, the ◔ count.

    A widget of its own so the name is what a narrow card cuts, never the chips. A
    click on it is a click on the name. The mark is in its theme's ink, painted again when the
    theme changes, as an agent's row is; its tooltip says it in words (:data:`NEEDS_YOU_TIP`).
    In silence mode (OA2) neither is drawn; in its critical-only choice (SM1), both for a
    critical need alone (``needs.heard_kinds``).
    """

    DEFAULT_CSS = """
    CardChips { width: auto; height: 1; }
    """

    def __init__(self, project: ProjectInfo, statuses: list[FleetAgentStatus]) -> None:
        super().__init__(project_chips_text(project, statuses))
        self._shown = (project, statuses)
        self._painted: tuple[object, ...] | None = None

    def show(self, project: ProjectInfo, statuses: list[FleetAgentStatus]) -> None:
        """The chips for a frame: painted now, so the card's layout measures what they say."""
        self._shown = (project, statuses)
        self.paint()

    def paint(self, *, layout: bool = True) -> None:
        """Draw the chips in the theme now, in the line's own colour while the card's header is
        the highlight (SB1); nothing when neither they, the theme nor the highlight changed."""
        level = silence_level(self)
        line = self.parent
        on_bar = isinstance(line, Widget) and line.has_class(HOLDS_HIGHLIGHT)
        wanted = (*self._shown, self.app.theme, icons.drawn(), level, on_bar)
        if wanted == self._painted:
            return
        self._painted = wanted
        project, statuses = self._shown
        heard = needs_model.heard_kinds(level)
        styles = state_styles(self.app.current_theme, self.app.ansi_theme)
        chips = project_chips_text(project, statuses, styles, heard=heard, on_bar=on_bar)
        self.update(chips, layout=layout)
        needs = bells_of(statuses, heard) > 0
        self.tooltip = NEEDS_YOU_TIP if needs else None

    def render(self) -> RenderResult:
        """A theme change renders every widget again: the mark takes the new theme's ink. Only
        the colour changes there, so the layout is the one measured already."""
        self.paint(layout=False)
        return super().render()

    def on_click(self, event: events.Click) -> None:
        event.stop()
        card = next((node for node in self.ancestors if isinstance(node, ProjectCard)), None)
        if card is not None:
            card.query_one(ProjectTitle).activate()


class CardMenuButton(Static):
    """⋯ — the card's menu: Rename, Pin / Unpin, Open settings, Start fresh…, Remove from fleet"""

    DEFAULT_CSS = """
    CardMenuButton { width: 2; height: 1; content-align: right middle; color: $text-muted; }
    CardMenuButton:hover { color: $accent; text-style: bold; }
    """

    def __init__(self) -> None:
        super().__init__(Text("⋯"), classes="card-menu")
        self.tooltip = "rename, pin, settings, remove (. or right-click)"

    def on_click(self, event: events.Click) -> None:
        event.stop()
        card = next((node for node in self.ancestors if isinstance(node, ProjectCard)), None)
        sidebar = next((node for node in self.ancestors if isinstance(node, Sidebar)), None)
        if card is not None and sidebar is not None:
            sidebar.open_menu(card.project.id)


class AgentLabelInput(InPlaceField, Input):
    """An agent row's name as a field: Enter submits, Esc posts ``Cancelled``, and leaving it —
    a press anywhere outside it too (:class:`InPlaceField`) — posts ``Left``: focus-out saves,
    as Enter does."""

    BINDINGS: ClassVar = [Binding("escape", "cancel_rename", "cancel", show=False)]

    class Cancelled(Message):
        """Esc in the field: close it and write nothing."""

    class Left(Message):
        """The field lost the focus while open."""

    def action_cancel_rename(self) -> None:
        self.post_message(self.Cancelled())

    def on_blur(self) -> None:
        self.post_message(self.Left())


RENAME_TIP = "double-click or F2 to rename"


def rename_refusal_words(agent: FleetAgent) -> str | None:
    """Why asq offers no rename for ``agent``, said with no command (R13): the service's rule
    (``fleet_service.relabel_refusal``) and its words, but for a paused agent's, which name
    the command that resumes it (R17's agent menu put them on screen)."""
    refusal = fleet_service.relabel_refusal(agent)
    if refusal is not None and agent.ended_at is not None and agent.paused_at is not None:
        return f"{names.shown_as(agent)} is paused; once it is resumed it can be renamed"
    return refusal


MENU_TIP = "right-click, ⋯ or . for its menu"
"""How an agent row's menu opens (R17): every row offers one, its ⋯ shown while the row is
hovered or highlighted."""
MENU_GLYPH = " ⋯"
"""The row's menu, in its last two cells, on the hovered row and the highlighted one."""


WRAPPING_UP = "wrap up"
"""What the row of a manager told to wrap up says: the button's words, short enough to leave its
name whole. Its own view says *wrapping up*."""


def rail_text(
    line: str, part: RailPart, theme: Theme | None, *, index: int = 0, lit: bool = False
) -> Text:
    """The two cells of ``line`` (one of ``managers.RAILS``) before a row at ``part`` of it, in
    their ink under ``theme``; with none, in the text's own colour, as on the highlight bar.
    ``index``: the manager's place among its project's, whose own colour ``colour`` is drawn in,
    its manager selected (``lit``) or not."""
    ink = ""
    if theme is not None:
        own = line == "colour"
        ink = rail_ink(theme, index if own else None, lit=lit and not own)
    return Text(RAILS[line][part], style=ink)


class AgentRow(Activatable):
    """One fleet agent under its project. Click → Agent view; a second click → rename it.

    The agent is renamed in place (``fleet relabel``): click its row twice, or press F2 on it,
    and a field opens over the row, prefilled with the label, all selected, with the label
    it will become under it (:func:`relabel_preview`). Enter or leaving the field saves
    (``RenameAgent``), Esc closes it untouched, and a frame repaints the row beneath, never
    the field. The manager's and the captain's rows, and an ended agent's, offer none
    (``fleet_service.relabel_refusal``).
    """

    DEFAULT_CSS = """
    AgentRow { padding: 0 1 0 4; }
    AgentRow.-railed { padding: 0 1 0 2; }
    AgentRow.-renaming { height: 2; }
    AgentRow AgentLabelInput { width: 1fr; height: 1; }
    AgentRow .agent-label-preview {
        width: 1fr; height: 1; text-wrap: nowrap; text-overflow: ellipsis;
    }
    """

    def __init__(self, status: FleetAgentStatus) -> None:
        super().__init__(agent_row_text(status), id=f"agent-row-{status.agent.id}")
        self.status = status
        self.seat: str | None = None
        """The manager whose agent it is, in a project of several (``ui.managers``)."""
        self.part: RailPart | None = None
        """Its place on that manager's rail; ``None`` draws no rail and no room for one."""
        self._stands = (False, True)
        """Whether it has a line, and is shown: as :meth:`place` last set them."""
        self.seat_index = 0
        self.lit = False
        """Its manager is the selected row: the rail says so with it."""
        self.hidden: tuple[FleetAgentStatus, ...] = ()
        """A folded manager's agents, which its row counts."""
        self.word: str | None = None
        """What a manager's row says in its account's place: :data:`WRAPPING_UP`."""
        self.selection_key = f"agent:{status.agent.id}"
        self._painted: tuple[object, ...] | None = None
        self.prefill = ""
        """What the name field said when it opened: leaving it so is no change."""
        self._field: AgentLabelInput | None = None
        self._preview: Static | None = None
        self._tipped: tuple[FleetAgent, bool, bool] | None = None
        """The row the tooltip was last decided for, and whether it needed the person: a frame
        that changed nothing of it asks nothing again."""
        self._tip()

    def show(self, status: FleetAgentStatus) -> None:
        self.status = status
        self._tip()
        self.paint()
        if self._field is not None:
            # The frame may have changed what is taken (a spawn, another rename): the label
            # it will become is said again, the field itself untouched.
            self._paint_preview(self._field.value)

    def place(self, place: Place, seats: Sequence[ManagerSeat]) -> None:
        """Where the row stands among its project's managers; the frame paints it after."""
        self.seat, self.part, self.hidden = place.seat, place.part, place.hidden
        self.seat_index = next((i for i, seat in enumerate(seats) if seat.id == place.seat), 0)
        seat = seat_of(seats, place.status)  # the last one that wraps up has no group
        self.word = WRAPPING_UP if seat is not None and seat.wrapping_up else None
        stands = (self.part is not None, place.shown)
        if stands != self._stands:  # asked of every row in every frame that changed a word
            self._stands = stands
            self.set_class(self.part is not None, "-railed")
            self.display = place.shown

    @property
    def folds(self) -> bool:
        """Whether its manager's group can fold: it has a line, or is folded already."""
        return self.part is not None and self.part != "alone"

    def _on_rail(self, event: events.Click) -> bool:
        """Whether a click landed on the group's line, or on a folded group's ``▸``."""
        at = event.get_content_offset(self)
        return self.folds and at is not None and at.x < RAIL_CELLS

    def _after(self, styles: Mapping[str, str], selected: bool) -> Text | None:
        """`` · 3``, a folded manager's agents counted, with the needs-you dot while one of
        them needs the person: folded away, it must still be seen."""
        if not self.hidden:
            return None
        text = Text(f" · {len(self.hidden)}", style="" if selected else styles.get(WORDS, "dim"))
        shown = needs_model.drawn(self.hidden, silenced=silenced(self))
        if any(status.state == "attention" for status in shown):
            text.append(f" {needs_model.MARK}", style="" if selected else styles["attention"])
        return text

    def show_lane(self, lit: bool) -> None:
        """Its manager is the selected row, or no longer is: the group's soft ground."""
        self.set_class(lit and not self.has_class("selected"), "-in-lane")
        if lit != self.lit:
            self.lit = lit
            self.paint()

    @property
    def is_a_manager(self) -> bool:
        return self.status.agent.role == MANAGER_ROLE

    def _rail(self, selected: bool) -> Text:
        """The rail's two cells before the row's icon."""
        assert self.part is not None
        theme = None if selected and self._keyed() else self.app.current_theme
        return rail_text(self._line(), self.part, theme, index=self.seat_index, lit=self.lit)

    def _line(self) -> str:
        """The line the person picked (``[ui] manager_line``)."""
        sidebar = self._sidebar()
        return sidebar.manager_line if sidebar is not None else DEFAULT_MANAGER_LINE

    def _keyed(self) -> bool:
        sidebar = self._sidebar()
        return sidebar is not None and sidebar.has_class(KEYBOARD_CLASS)

    def _tip(self) -> None:
        """The rename gesture, on a row that offers one: not the manager's, not the captain's,
        not an ended agent's. ``relabel_refusal``, the one rule a second click and F2 ask too,
        so the tooltip never offers what they refuse — asked again only when the row changed.
        A row whose agent needs the person says so first, in the words its mark has none of
        (``services.needs.WORDS``, OA3); in silence mode (OA2) it says neither. A done row
        (AS1) says first what its ``✓ done`` means (:data:`DONE_TIP`), the words a narrow
        row has no room for."""
        agent = self.status.agent
        needs = self.drawn().state == "attention"
        done = self.status.done
        if (agent, needs, done) == self._tipped:
            return
        self._tipped = (agent, needs, done)
        renames = fleet_service.relabel_refusal(agent) is None
        tip = f"{RENAME_TIP} · {MENU_TIP}" if renames else MENU_TIP
        if needs:
            tip = f"{needs_model.MARK} {needs_model.WORDS} · {tip}"
        if done:
            tip = f"{DONE_TIP} · {tip}"
        if self.tooltip != tip:
            self.tooltip = tip

    def drawn(self) -> FleetAgentStatus:
        """The row's status as it is drawn: as it is, or in silence mode (OA2) with no
        needs-you mark (``services.needs.drawn``)."""
        return needs_model.drawn([self.status], silenced=silenced(self))[0]

    def repaint_mark(self) -> None:
        """The row and its tooltip again, for a theme or a silence mode it was not drawn in."""
        self._tip()
        self.paint()

    # --- the label, renamed in place ---------------------------------------------------

    @property
    def renaming(self) -> bool:
        """Whether the label's field is open on this row."""
        return self._field is not None

    @property
    def field(self) -> AgentLabelInput | None:
        return self._field

    def open_rename(self, typed: str | None = None) -> None:
        """Open the field over the label, prefilled with it (or ``typed``), all selected.

        Already open, it only takes the focus back: what was typed is kept."""
        if self._field is None:
            self.prefill = self.status.agent.label
            value = self.prefill if typed is None else typed
            field = AgentLabelInput(
                value=value,
                max_length=LABEL_FIELD_MAX,
                compact=True,
                id=f"agent-label-{self.status.agent.id}",
            )
            field.tooltip = "any text · Enter saves, Esc cancels"
            preview = Static(classes="agent-label-preview")
            self._field, self._preview = field, preview
            self._paint_preview(value)
            self.add_class("-renaming")
            self.mount(field, preview)
        self.call_after_refresh(self._focus_field)

    def _focus_field(self) -> None:
        if self._field is not None and self._field.is_mounted:
            self._field.focus()
            self._field.select_all()

    def close_rename(self, *, refocus: bool) -> None:
        """Close the field and show the row; ``refocus`` hands the keys back to the sidebar
        (Enter, Esc) — not when the field closed because a click took the focus elsewhere."""
        field, preview = self._field, self._preview
        if field is None:
            return
        self._field = self._preview = None
        self.remove_class("-renaming")
        field.remove()
        if preview is not None:
            preview.remove()
        sidebar = self._sidebar()
        if refocus and sidebar is not None:
            sidebar.focus()

    def _taken(self) -> set[str]:
        """The labels of the other live agents its card shows."""
        card = next((node for node in self.ancestors if isinstance(node, ProjectCard)), None)
        statuses = card.statuses if card is not None else []
        return {
            status.agent.label
            for status in statuses
            if status.agent.id != self.status.agent.id and status.agent.ended_at is None
        }

    def _paint_preview(self, typed: str) -> None:
        if self._preview is not None:
            self._preview.update(relabel_preview(typed, self.status.agent, self._taken()))

    def _save_typed(self, typed: str, *, refocus: bool) -> None:
        """Save what the field says — or, when it makes the label it already has, just close it.

        The shell writes it (``RenameAgent``) and says what the agent is called now."""
        self.close_rename(refocus=refocus)
        agent = self.status.agent
        if typed.strip() == self.prefill.strip():
            return
        try:
            if fleet_service.label_from_text(typed, agent.role) == agent.label:
                return
        except fleet_service.FleetError:
            pass  # the shell's rename refuses it, says the rule and reopens the field
        self.post_message(RenameAgent(agent.project_id, agent.id, agent.label, typed))

    @on(Input.Changed, "AgentLabelInput")
    def _typed(self, event: Input.Changed) -> None:
        event.stop()
        self._paint_preview(event.value)

    @on(Input.Submitted, "AgentLabelInput")
    def _submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._save_typed(event.value, refocus=True)

    @on(AgentLabelInput.Left)
    def _left(self, event: AgentLabelInput.Left) -> None:
        """Focus-out saves, as Enter does — while the field is still open, and not when the
        terminal itself lost the focus (Textual blurs the focused widget then)."""
        event.stop()
        if self._field is not None and self.app.app_focus:
            self._save_typed(self._field.value, refocus=False)

    @on(AgentLabelInput.Cancelled)
    def _cancelled(self, event: AgentLabelInput.Cancelled) -> None:
        event.stop()
        self.close_rename(refocus=True)

    _opened = False
    """Whether the click before this one was a plain click that opened this row: only then is
    a second one at the same place a rename (``ProjectTitle._opened``'s rule)."""

    def on_click(self, event: events.Click) -> None:
        opened, self._opened = self._opened, False
        if self.renaming:
            # A click in its field (or on the line under it) is the field's: no open.
            event.stop()
            event.prevent_default()
            return
        sidebar = self._sidebar()
        if sidebar is not None and (event.button == 3 or self._on_menu(event)):
            # Its menu (R17): a right-click anywhere on the row, or a click on its ⋯.
            event.stop()
            event.prevent_default()
            sidebar.open_agent_menu(self.status.agent.id)
            return
        if sidebar is not None and event.button == 1 and self._on_rail(event):
            # The group's line folds it, as a card's ▾ folds the card; it opens nothing.
            event.stop()
            event.prevent_default()
            sidebar.toggle_seat(self)
            return
        if (
            sidebar is not None
            and event.button == 1
            and event.chain >= 2
            and opened
            and fleet_service.relabel_refusal(self.status.agent) is None
        ):
            # The first click of the two opened the agent; the second renames it.
            event.stop()
            event.prevent_default()
            sidebar.open_agent_rename(self.status.agent.id)
        elif event.button == 1:
            self._opened = True  # and ``Activatable.on_click`` opens it

    def paint(self) -> None:
        """Draw the row for its status, its account's session use and its width.

        The use is the sidebar's (:attr:`Sidebar.session_usage`, from the slow headroom
        read), so a row mounted between two reads shows the last figure at once.
        """
        sidebar = self._sidebar()
        # By agent and number (#106): a Codex agent in a Claude Code account's number (a 0.9.2
        # rollback's) shows its own account's use.
        whose = accounts_service.agent_account(self.status.agent)
        usage = sidebar.session_usage if sidebar is not None else {}
        percent = usage.get(whose) if whose is not None else None
        width = self.content_size.width
        marked = sidebar is not None and sidebar.agents_marked
        shown = sidebar is None or sidebar.usage_shown
        menu = self.menu_shown
        # The mark takes the theme's darkness's colour (``AgentMark.colour``), the chip its
        # theme's tone (:func:`state_styles`). A theme change renders every widget again, and
        # :meth:`render` paints: the theme is in the key.
        dark = self.app.current_theme.dark
        selected = self.has_class("selected")
        status = self.drawn()  # silence mode (OA2) draws no needs-you mark
        drawn = (icons.drawn(), names.drawn())
        rail = (
            (
                self.part,
                self.seat_index,
                self.lit,
                self._line(),
                selected and self._keyed(),
                self.hidden,
                self.word,
                silenced(self),
            )
            if self.part is not None
            else None
        )
        wanted = (
            status, percent, width, marked, self.app.theme, drawn, shown, menu, selected, rail
        )  # fmt: skip
        if wanted != self._painted:
            self._painted = wanted
            mark = agent_mark(agent_kind(self.status), dark) if marked else None
            if self.part is not None and width:
                width -= RAIL_CELLS
            room = width - len(MENU_GLYPH) if menu and width else width
            styles = state_styles(self.app.current_theme, self.app.ansi_theme)
            text = agent_row_text(
                status,
                percent,
                width=room or None,
                mark=mark,
                usage=shown,
                styles=styles,
                after=self._after(styles, selected),
                word=self.word,
                selected=selected,
                role_style=rich_ink(role_ink(self.app.current_theme, status.agent.role)),
            )
            if menu and width:
                # The label gave way for it: the chip and ``#N·NN%`` stay whole.
                text.truncate(room, pad=True)
                text.append(MENU_GLYPH, style="bold")
            if self.part is not None:
                railed = Text(no_wrap=True, overflow="ellipsis")
                railed.append_text(self._rail(selected))
                railed.append_text(text)
                text = railed
            self.update(text, layout=False)

    @property
    def menu_shown(self) -> bool:
        """Whether the row draws its ⋯: while hovered, or highlighted (Q-F2). Every other row
        is drawn as before, with no cell given up."""
        return self._hovered or self.has_class("selected")

    _hovered = False

    def on_enter(self, event: events.Enter) -> None:
        if not self._hovered:
            self._hovered = True
            self.paint()

    def on_leave(self, event: events.Leave) -> None:
        if self._hovered:
            self._hovered = False
            self.paint()

    def _on_menu(self, event: events.Click) -> bool:
        """Whether ``event`` is a plain click on the row's ⋯, its last two cells."""
        if event.button != 1 or not self.menu_shown:
            return False
        offset = event.get_content_offset(self)
        return offset is not None and offset.x >= self.content_size.width - len(MENU_GLYPH)

    def on_resize(self) -> None:
        self.paint()

    def render(self) -> RenderResult:
        """The row for the width it is drawn at. Built in ``__init__`` before it had one, the
        first frame was the whole-width text until ``on_resize`` repainted it, and the
        row's own ellipsis cut its end: the badge, or a ``#1·42%`` behind a long label
        (review of #267's delta, m2). Painted here, a frame is never drawn at no width;
        :meth:`paint` changes nothing when nothing it reads has changed."""
        self.paint()
        return super().render()

    def message(self) -> Message:
        return AgentSelected(self.status.agent.project_id, self.status.agent.id)


def group_header_text(
    entry: GroupEntry,
    agents: Mapping[str, list[FleetAgentStatus]],
    live: Mapping[str, int] | None = None,
    styles: Mapping[str, str] | None = None,
    *,
    quiet: bool = False,
    heard: Collection[str] | None = None,
    icon_style: str | None = None,
) -> Text:
    """``▾ ▤ frontend  3 · ●`` — the disclosure, the name, and the roll-up over its members.

    The roll-up sums ``ALIVE_STATES`` over EVERY member, the pinned ones included (they
    are listed with the pinned rows but they are still the group's), so a collapsed group still
    says something is running in it, and shows the needs-you mark, one dot with no count
    (OA3), while any member needs the person. A member folded away is not read on the tick
    (#83): it counts its live rows from ``live`` instead, and rings no bell until it is
    unfolded. ``styles``, :func:`state_styles`: the mark in its theme's ink. ``quiet``:
    silence mode (OA2), no mark. ``heard``: the kinds whose need draws it (:func:`bells_of`): in
    silence's critical-only choice the critical ones alone (SM1). The group's icon
    (``icons.GROUP_ICON``, one cell; none where the set draws none) in ``icon_style``: the muted
    ink (:func:`icon_ink`).
    """
    return keep_the_mark(
        *group_header_parts(
            entry, agents, live, styles, quiet=quiet, heard=heard, icon_style=icon_style
        )
    )


def group_header_parts(
    entry: GroupEntry,
    agents: Mapping[str, list[FleetAgentStatus]],
    live: Mapping[str, int] | None = None,
    styles: Mapping[str, str] | None = None,
    *,
    quiet: bool = False,
    heard: Collection[str] | None = None,
    icon_style: str | None = None,
    on_bar: bool = False,
) -> tuple[Text, Text, Text]:
    """:func:`group_header_text` in three: the disclosure, the icon and the name; a pinned
    group's mark (:func:`pinned_mark`, PN1); the roll-up. A header cut to its width cuts the
    roll-up, then the name, and keeps the mark (:func:`keep_the_mark`). ``on_bar``: the header
    is the highlight, and the roll-up's dot takes the line's own colour, as a card's chips do
    (:func:`project_chips_text`)."""
    head = Text(no_wrap=True, overflow="ellipsis")
    head.append("▸ " if entry.group.collapsed else "▾ ")
    if icons.GROUP_ICON:
        head.append(icons.GROUP_ICON, style=icon_style or "")
        head.append(" ")
    head.append(entry.group.name, style="bold")
    mark = pinned_mark(entry.group.pinned_at is not None, icon_style)
    tail = Text(no_wrap=True, overflow="ellipsis")
    members = [*entry.members, *entry.pinned_members]
    statuses = [s for member in members for s in agents.get(member.id, [])]
    alive = sum(1 for s in statuses if s.state in ALIVE_STATES)
    alive += sum((live or {}).get(member.id, 0) for member in members if member.id not in agents)
    bells = 0 if quiet else bells_of(statuses, heard)
    if alive or bells:
        tail.append("  ")
    if alive:
        tail.append(str(alive), style="bold")
    if bells:
        if alive:
            tail.append(" · ", style="" if on_bar else "dim")
        dot, style = _needs_you_mark(styles)
        tail.append(dot, style="" if on_bar else style)
    return head, mark, tail


def agent_kind(status: FleetAgentStatus) -> str:
    """The coding agent a row runs, by its adapter's id: Claude Code's for a record from
    before adapters (``recorded_adapter``), and the recorded id for one this install does
    not know."""
    adapter = recorded_adapter(status.agent.agent)
    return adapter.id if adapter is not None else status.agent.agent or ""


def has_live_agent(
    project_id: str,
    agents: Mapping[str, list[FleetAgentStatus]],
    live: Mapping[str, int] | None = None,
) -> bool:
    """Whether a project has an agent in ``ALIVE_STATES`` — the card's "alive" chip, not an
    exited or lost row. A project folded away is not read on the tick (#83): its live rows
    are counted from ``live`` instead, as :func:`group_header_text` counts them."""
    if project_id in agents:
        return any(s.state in ALIVE_STATES for s in agents[project_id])
    return (live or {}).get(project_id, 0) > 0


class GroupNameInput(NicknameInput):
    """A group header's name as a field (#39): the card's name field, Enter, Esc, a paste and
    a press away alike. The header handles what it posts (``NicknameInput.Cancelled`` and
    ``Left``): no card is above it to take them."""


GROUP_EMPTY = "Empty. Drag a project here, or ⋯ → Delete"
"""What an expanded group with no project says under its header (#39): quiet, and the two
ways on from it."""

GROUP_TIP = f"click folds · F2 renames · {MENU_TIP} · drag to reorder"
"""A group header's gestures, on hover."""


def group_name_refusal(typed: str, group_id: str, taken: Iterable[ProjectGroup]) -> str | None:
    """Why a group header's field does not save ``typed``, in the sidebar's words: no name, or
    another group's (the store's rule: exactly, or with another case). ``None`` saves it."""
    clean = typed.strip()
    if not clean:
        return "a group needs a name"
    for other in taken:
        if other.id != group_id and (other.name == clean or other.name.lower() == clean.lower()):
            return f"another group is called {other.name}"
    return None


class GroupHeader(DragHandle):
    """A group's line: Enter or a click folds and unfolds it; drag it to reorder groups (#140).

    Its menu (#39) is the card's: ⋯ in its last two cells while it is hovered or highlighted,
    a click there, a right-click anywhere on it, or ``.`` on it. Its name is renamed in place,
    from that menu or F2: a field opens over the line, prefilled and all selected; Enter or
    leaving it saves a name no other group has (:func:`group_name_refusal`, said in a toast,
    the field staying open with what was typed), and Esc always closes it with nothing changed.
    """

    # Two rows while it is the drop target: the accent line takes one, and on a
    # one-row header it took the only row — the name went blank under the pointer.
    DEFAULT_CSS = """
    GroupHeader { padding: 0 1; color: $text; }
    GroupHeader.-dragging { opacity: 60%; }
    GroupHeader.-drop-before { height: 2; border-top: solid $accent; }
    GroupHeader GroupNameInput { width: 1fr; height: 1; }
    """

    def __init__(
        self,
        entry: GroupEntry,
        agents: Mapping[str, list[FleetAgentStatus]],
        live: Mapping[str, int] | None = None,
    ) -> None:
        self._parts = group_header_parts(entry, agents, live)
        """The line in three (:func:`group_header_parts`), for a cut that keeps the pin mark."""
        text = keep_the_mark(*self._parts)
        super().__init__(text, id=f"group-{entry.group.id}")
        self.group: ProjectGroup = entry.group
        self.count = len(entry.members) + len(entry.pinned_members)
        """How many projects are the group's, its pinned ones too."""
        self.selection_key = f"group:{entry.group.id}"
        self._shown = (entry, agents, live)
        self._text = text
        self._styled: tuple[str, str, str, bool] | None = None
        """The theme :attr:`_text` was drawn in, how silent (OA2, SM1), and whether on the
        highlight bar: another draws it again, its mark in its ink, or none, and its icon in the
        muted ink or the bar's own colour."""
        self._painted: tuple[Text, int, bool] | None = None
        self._field: GroupNameInput | None = None
        self.tooltip = GROUP_TIP

    def show(
        self,
        entry: GroupEntry,
        agents: Mapping[str, list[FleetAgentStatus]],
        live: Mapping[str, int] | None = None,
    ) -> None:
        self.group = entry.group
        self.count = len(entry.members) + len(entry.pinned_members)
        self._shown = (entry, agents, live)
        self._styled = None
        self.paint()

    def message(self) -> Message:
        return ToggleCollapse(self.group.id)

    def drag_state(self, sidebar: Sidebar) -> DragState | None:
        # A pinned group keeps its pin order, as a pinned card does (``step_group``
        # has nothing to move either): dropped, it renumbered the unpinned groups.
        if self.group.pinned_at is not None:
            return None
        if self.renaming:
            # A press in its name field bubbles up here: it is the field's (its cursor, its
            # selection), never a drag of the group. A card's field is beside its title; this
            # one is in the handle.
            return None
        return DragState("group", self.group.id)

    # --- its line, and the ⋯ on it --------------------------------------------------------

    def paint(self) -> None:
        """Draw the line for its width: ⋯ in the last two cells while it is hovered or
        highlighted (:attr:`menu_shown`), the name giving way for it, as an agent's row does.
        Its roll-up is drawn again for a frame and for a theme change, the mark in its ink."""
        level = silence_level(self)
        selected = self.has_class("selected")
        if self._styled != (self.app.theme, icons.drawn(), level, selected):
            self._styled = (self.app.theme, icons.drawn(), level, selected)
            entry, agents, live = self._shown
            heard = needs_model.heard_kinds(level)
            styles = state_styles(self.app.current_theme, self.app.ansi_theme)
            ink = icon_ink(self.app.current_theme, selected=selected)
            self._parts = group_header_parts(
                entry, agents, live, styles, heard=heard, icon_style=ink, on_bar=selected
            )
            self._text = keep_the_mark(*self._parts)
            members = [*entry.members, *entry.pinned_members]
            needs = bells_of((s for m in members for s in agents.get(m.id, [])), heard) > 0
            self.tooltip = f"{GROUP_NEEDS_YOU_TIP} · {GROUP_TIP}" if needs else GROUP_TIP
        width = self.content_size.width
        menu = self.menu_shown
        wanted = (self._text, width, menu)
        if wanted == self._painted:
            return
        self._painted = wanted
        if menu and width > len(MENU_GLYPH):
            text = keep_the_mark(*self._parts, width=width - len(MENU_GLYPH))
            text.truncate(width - len(MENU_GLYPH), overflow="ellipsis", pad=True)
            text.append(MENU_GLYPH, style="bold")
        else:
            text = keep_the_mark(*self._parts, width=width)
        self.update(text, layout=False)

    @property
    def menu_shown(self) -> bool:
        return self._hovered or self.has_class("selected")

    _hovered = False

    def on_enter(self, event: events.Enter) -> None:
        if not self._hovered:
            self._hovered = True
            self.paint()

    def on_leave(self, event: events.Leave) -> None:
        if self._hovered:
            self._hovered = False
            self.paint()

    def on_resize(self) -> None:
        self.paint()

    def render(self) -> RenderResult:
        """Painted here too, as an agent's row is: a frame is never drawn at no width, and the
        highlight (a class) repaints the line with its ⋯."""
        self.paint()
        return super().render()

    def _on_menu(self, event: events.Click) -> bool:
        """Whether ``event`` is a plain click on the line's ⋯, its last two cells."""
        if event.button != 1 or not self.menu_shown:
            return False
        offset = event.get_content_offset(self)
        return offset is not None and offset.x >= self.content_size.width - len(MENU_GLYPH)

    def on_click(self, event: events.Click) -> None:
        if self.renaming:
            # A click in its field is the field's: no fold.
            event.stop()
            event.prevent_default()
            return
        sidebar = self._sidebar()
        if sidebar is not None and (event.button == 3 or self._on_menu(event)):
            # Its menu: a right-click anywhere on the line, or a click on its ⋯.
            event.stop()
            event.prevent_default()
            sidebar.open_group_menu(self.group.id)

    # --- the name, renamed in place ---------------------------------------------------

    @property
    def renaming(self) -> bool:
        return self._field is not None

    @property
    def field(self) -> GroupNameInput | None:
        return self._field

    def open_rename(self, typed: str | None = None) -> None:
        """Open the field over the line, prefilled with the name (or ``typed``), all selected.

        Already open, it only takes the focus back: what was typed is kept."""
        if self._field is None:
            field = GroupNameInput(
                value=self.group.name if typed is None else typed,
                compact=True,
                id=f"group-name-{self.group.id}",
            )
            field.tooltip = "Enter saves, Esc cancels"
            self._field = field
            self.add_class("-renaming")
            self.mount(field)
        self.call_after_refresh(self._focus_field)

    def _focus_field(self) -> None:
        if self._field is not None and self._field.is_mounted:
            self._field.focus()
            self._field.select_all()

    def close_rename(self, *, refocus: bool) -> None:
        """Close the field and show the line; ``refocus`` hands the keys back to the sidebar."""
        field = self._field
        if field is None:
            return
        self._field = None
        self.remove_class("-renaming")
        field.remove()
        sidebar = self._sidebar()
        if refocus and sidebar is not None:
            sidebar.focus()

    def _save_typed(self, typed: str, *, refocus: bool) -> None:
        """Save what the field says: unchanged, it just closes; a name the sidebar refuses is
        said, and the field stays open with it; any other the shell writes (``RenameGroup``)."""
        if typed.strip() == self.group.name:
            self.close_rename(refocus=refocus)
            return
        sidebar = self._sidebar()
        refusal = group_name_refusal(typed, self.group.id, sidebar.groups if sidebar else ())
        if refusal is not None:
            self.app.notify(f"not renamed: {refusal}", severity="warning", timeout=6, markup=False)
            if refocus:
                self._focus_field()
            return
        self.close_rename(refocus=refocus)
        self.post_message(RenameGroup(self.group.id, typed.strip()))

    @on(Input.Submitted, "GroupNameInput")
    def _submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._save_typed(event.value, refocus=True)

    @on(NicknameInput.Left)
    def _left(self, event: NicknameInput.Left) -> None:
        """Focus-out saves, as Enter does — while the field is still open, and not when the
        terminal itself lost the focus (Textual blurs the focused widget then)."""
        event.stop()
        if self._field is not None and self.app.app_focus:
            self._save_typed(self._field.value, refocus=False)

    @on(NicknameInput.Cancelled)
    def _cancelled(self, event: NicknameInput.Cancelled) -> None:
        event.stop()
        self.close_rename(refocus=True)


class GroupEmptyLine(Static):
    """Under an expanded group with no project (#39): :data:`GROUP_EMPTY`, dim. Not a row the
    arrows stop on; a card dropped on it goes into its group, as one dropped on the header, and
    a group dropped on it lands before its group (OA1)."""

    # Wrapped, not cut: the narrowest sidebar keeps both ways on (two lines at 30 columns). Its
    # group's guide line (OA8) in its first column, as a member card's, on the list's own ground;
    # its words where they were.
    DEFAULT_CSS = """
    GroupEmptyLine {
        height: auto; padding: 0 1 0 3; color: $text-muted;
        border-left: solid $rlx-guide-background;
    }
    GroupEmptyLine.-drop-before { border-top: solid $accent; }
    """

    def __init__(self, group_id: str) -> None:
        super().__init__(Text(GROUP_EMPTY), id=f"group-empty-{group_id}")
        self.group_id = group_id


class ProjectCard(Vertical):
    """One project: header row, optional path subtitle, agent rows.

    Everything the card shows is held on the instance and (re)painted from
    there, so ``show`` can be called before the card has composed (the data is
    picked up by ``compose``) and after (the children are updated in place).

    The name is renamed in place: double-click it, press F2 on the card, or
    choose Rename in its menu, and it becomes a field prefilled with the name,
    all selected. Enter or leaving the field saves (``RenameProject``; blank is
    the folder's name again), Esc closes it untouched, and a frame never touches
    what is being typed. The card shows the new name at once; the shell writes
    it and says so if the store refused, reopening the field with what was typed.
    """

    # Each line keeps its own indent (a cell each side, the agents' and the dim lines' three more):
    # a highlighted row's band is then its own ground, edge to edge (SB1). A group's member: its
    # guide line (OA8) on each of its lines, in the first of the member's two indent cells, so
    # the indent keeps its width, in its stripe's colour (``theme.guide_colours``); the lines
    # join into one from under the header to the last member shown, and it stops by itself at
    # the next header or loose card. The highlighted line's accent is drawn over it.
    DEFAULT_CSS = (
        """
    ProjectCard { height: auto; }
    ProjectCard.even { background: $surface; }
    ProjectCard.odd { background: $panel; }
    ProjectCard AgentRow.-in-lane { background: $rlx-lane-surface; }
    ProjectCard.odd AgentRow.-in-lane { background: $rlx-lane-panel; }
    ProjectCard.grouped > #card-header, ProjectCard.grouped > .card-subtitle,
    ProjectCard.grouped AgentRow, ProjectCard.grouped .card-notice {
        border-left: solid $rlx-guide-surface;
    }
    ProjectCard.grouped.odd > #card-header, ProjectCard.grouped.odd > .card-subtitle,
    ProjectCard.grouped.odd AgentRow, ProjectCard.grouped.odd .card-notice {
        border-left: solid $rlx-guide-panel;
    }
    """
        + f"ProjectCard.marked #card-header {{ background: $secondary {MARKED_SHARE}%; }}"
        + """
    ProjectCard.-dragging { opacity: 60%; }
    ProjectCard #card-header { height: 1; padding: 0 1; }
    /* The drop mark on the header, two rows while it shows: a member's meets its guide line in
       a corner, as a group header's mark does. */
    ProjectCard.-drop-before > #card-header { height: 2; border-top: solid $accent; }
    ProjectCard NicknameInput { width: 1fr; height: 1; }
    ProjectCard .card-menu { visibility: hidden; }
    ProjectCard:hover .card-menu, ProjectCard.-active .card-menu { visibility: visible; }
    ProjectCard .card-subtitle {
        height: 1; padding: 0 1 0 4; color: $text-muted;
        text-wrap: nowrap; text-overflow: ellipsis;
    }
    ProjectCard .card-notice { height: auto; padding: 0 1 0 4; color: $text-muted; }
    ProjectCard #agents { height: auto; }
    """
    )

    def __init__(
        self,
        project: ProjectInfo,
        statuses: list[FleetAgentStatus],
        *,
        subtitle: str | None = None,
        notice: str | None = None,
        seats: Sequence[ManagerSeat] = (),
        id: str | None = None,
    ) -> None:
        super().__init__(id=id, classes="project-card")
        self.project = project
        self.statuses = statuses
        self.seats = tuple(seats)
        """The project's managers, in order: with two or more the rows go by manager."""
        self.folded_seats: set[str] = set()
        """The managers whose agents are folded away."""
        self.subtitle = subtitle
        self.notice = notice
        self.collapsed = False
        self.scope: str | None = None
        """The group this card is shown under, or ``None`` at the top level or pinned."""
        self.prefill = ""
        """What the name field said when it opened: leaving it so is no change."""
        self._painted: tuple[object, ...] | None = None
        """What the last mounted :meth:`show` painted, which the next skips when it is unchanged."""

    def compose(self) -> ComposeResult:
        with Horizontal(id="card-header"):
            yield Disclosure(self.collapsed)
            yield ProjectTitle(self.project)
            field = NicknameInput(
                max_length=NICKNAME_MAX, compact=True, id=f"nickname-{self.project.id}"
            )
            field.tooltip = "any text · Enter saves, empty is the folder's name, Esc cancels"
            field.display = False
            yield field
            yield CardChips(self.project, self.statuses)
            yield CardMenuButton()
        yield Static(Text(self.subtitle or "", style="dim"), classes="card-subtitle")
        with Vertical(id="agents"):
            for place in self.places():
                row = AgentRow(place.status)
                row.place(place, self.seats)
                yield row
            yield Static(Text(self.notice or "", style="dim"), classes="card-notice")

    def places(self) -> list[Place]:
        """The card's rows in order, by manager in a project of several."""
        return arranged(self.statuses, self.seats, self.folded_seats)

    def on_mount(self) -> None:
        self._paint_decorations()

    def show(
        self,
        project: ProjectInfo,
        statuses: list[FleetAgentStatus],
        *,
        subtitle: str | None,
        notice: str | None,
        seats: Sequence[ManagerSeat] = (),
    ) -> None:
        """Update in place: rows are keyed by agent id and reused.

        A card shown what it already shows costs nothing: with 50 listed projects every tick
        repainted every card, and the sidebar's paint took 15 ms of the UI thread (#83)."""
        self.project = project
        self.statuses = statuses
        self.subtitle = subtitle
        self.notice = notice
        self.seats = tuple(seats)
        if not self.is_mounted:
            return  # compose() will read the fields above
        painting = (project, statuses, subtitle, notice, self.seats, frozenset(self.folded_seats))
        if painting == self._painted:
            return
        try:
            title = self.query_one(ProjectTitle)
            title.show(project)
            title.tooltip = project_title_tooltip(project)
            self.query_one(CardChips).show(project, statuses)
            holder = self.query_one("#agents", Vertical)
        except NoMatches:  # composing right now — compose reads the fields
            return
        rows = {row.status.agent.id: row for row in holder.query(AgentRow)}
        for index, place in enumerate(self.places()):
            row = rows.pop(place.status.agent.id, None)
            if row is None:
                row = AgentRow(place.status)
                row.place(place, self.seats)
                holder.mount(row, before=index)
            else:
                row.place(place, self.seats)
                row.show(place.status)
                if holder.children[index] is not row:
                    holder.move_child(row, before=index)
        for stale in rows.values():
            stale.remove()
        self._paint_decorations()
        self._painted = painting

    def show_marked(self, marked: bool) -> None:
        """Into the multi-selection or out of it (:data:`MARKED`): the header's tint. A
        highlighted title then draws the highlight on its own cells, inside the tint, and its
        line the accent (:data:`HIGHLIGHT_IN_TINT`), not the band (:data:`HOLDS_HIGHLIGHT`)."""
        if self.has_class(MARKED) is marked:
            return
        self.set_class(marked, MARKED)
        for title in self.query(ProjectTitle):
            if title.has_class("selected"):
                title.show_selected(True)

    def show_subtitle(self, subtitle: str | None) -> None:
        """The dim line under the name alone, the rest of the card as it is."""
        self.subtitle = subtitle
        self._paint_decorations()

    def toggle_seat(self, seat: str) -> None:
        """Fold ``seat``'s agents away under its row, or show them again. Nothing is read: the
        rows are the frame's."""
        self.folded_seats ^= {seat}
        places = {place.status.agent.id: place for place in self.places()}
        for row in self.query(AgentRow):
            place = places.get(row.status.agent.id)
            if place is not None:
                row.place(place, self.seats)
                row.paint()

    def toggle(self) -> None:
        """Collapse or expand the agent rows; the header stays."""
        self.collapsed = not self.collapsed
        self._paint_decorations()

    # --- the name, renamed in place ---------------------------------------------------

    @property
    def name_field(self) -> NicknameInput:
        return self.query_one(NicknameInput)

    @property
    def renaming(self) -> bool:
        """Whether the name's field is open on this card."""
        return self.name_field.display

    def open_rename(self, typed: str | None = None) -> None:
        """Open the field over the name, prefilled with it (or ``typed``), all selected.

        Already open, it only takes the focus back: what was typed is kept.
        """
        field = self.name_field
        if not field.display:
            self.prefill = project_name(self.project)
            field.value = self.prefill if typed is None else typed
            self.query_one(ProjectTitle).display = False
            self.query_one(CardChips).display = False
            field.display = True
        field.focus()
        field.select_all()

    def close_rename(self, *, refocus: bool) -> None:
        """Close the field and show the name; ``refocus`` hands the keys back to the sidebar
        (Enter, Esc) — not when the field closed because a click took the focus elsewhere."""
        field = self.name_field
        if not field.display:
            return
        field.display = False
        self.query_one(ProjectTitle).display = True
        self.query_one(CardChips).display = True
        sidebar = next((node for node in self.ancestors if isinstance(node, Sidebar)), None)
        if refocus and sidebar is not None:
            sidebar.focus()

    def _save_typed(self, typed: str, *, refocus: bool) -> None:
        """Save what the field says — or, when it is the name it opened with, just close it.

        The card says the new name at once; the shell writes it (``RenameProject``).
        """
        self.close_rename(refocus=refocus)
        if typed.strip() == self.prefill.strip():
            return
        shown = self.project.model_copy(update={"nickname": typed.strip() or None})
        self.query_one(ProjectTitle).show(shown)
        self.post_message(RenameProject(self.project.id, typed))

    @on(Input.Submitted, "NicknameInput")
    def _submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._save_typed(event.value, refocus=True)

    @on(NicknameInput.Left)
    def _left(self, event: NicknameInput.Left) -> None:
        """Focus-out saves, as Enter does — while the field is still open, and not when the
        terminal itself lost the focus (Textual blurs the focused widget then)."""
        event.stop()
        if self.renaming and self.app.app_focus:
            self._save_typed(self.name_field.value, refocus=False)

    @on(NicknameInput.Cancelled)
    def _cancelled(self, event: NicknameInput.Cancelled) -> None:
        event.stop()
        self.close_rename(refocus=True)

    def _paint_decorations(self) -> None:
        try:
            self.query_one(Disclosure).show(self.collapsed)
            subtitle = self.query_one(".card-subtitle", Static)
            subtitle.update(Text(self.subtitle or "", style="dim"))
            subtitle.display = bool(self.subtitle)
            notice = self.query_one(".card-notice", Static)
            notice.update(Text(self.notice or "", style="dim"))
            notice.display = bool(self.notice)
            self.query_one("#agents", Vertical).display = not self.collapsed
        except NoMatches:
            return


class SettingsRow(Activatable):
    """*⚙ Settings*: the one row below the separator. Click or Enter → the Settings hub."""

    DEFAULT_CSS = """
    SettingsRow { text-style: bold; }
    """

    IN_A_LINE = True  # the Settings bar, silence's toggle at its end

    def __init__(self) -> None:
        super().__init__(Text(icons.SETTINGS_NAME), id="settings-row")
        self.selection_key = SETTINGS_KEY
        self._findings = (0, 0)

    def message(self) -> Message:
        return SettingsSelected()

    def show_findings(self, failing: int, warning: int) -> None:
        """The newest doctor report's ✗/⚠ counts beside the name, muted; none when all clear.

        The doctor runs at start behind a hidden page: without this nothing said what it
        found until someone opened Doctor (review of #261, m9).
        """
        self._findings = (failing, warning)
        self.paint()

    def paint(self) -> None:
        """The name, *Settings* as the set drawn now marks it (IC1), and the findings."""
        text = Text(icons.SETTINGS_NAME)
        badge = doctor_badge(*self._findings)
        if badge:
            text.append(f"  {badge}", style="dim not bold")
        self.update(text)


def doctor_badge(failing: int, warning: int) -> str:
    """A doctor report's counts, the nonzero ones: ``✗ 1  ⚠ 2``; ``""`` when nothing failed
    or warned."""
    return "  ".join(
        f"{glyph} {count}" for glyph, count in (("✗", failing), ("⚠", warning)) if count
    )


class UpdateRow(Activatable):
    """The ⬆ row under *⚙ Settings* (:func:`update_row_text`), shown while a newer aisquare is
    out. Click or Enter → the update dialog; the arrows only highlight it."""

    DEFAULT_CSS = """
    UpdateRow { display: none; }
    UpdateRow.offered { display: block; }
    """

    def __init__(self) -> None:
        super().__init__(Text(""), id="update-row")
        self.selection_key = UPDATE_KEY
        self.version: str | None = None
        """The release offered; ``None`` while none is."""

    def message(self) -> Message:
        return UpdateSelected()

    def offer(
        self,
        version: str | None,
        *,
        runnable: bool = True,
        home: bool = False,
        tray: str | None = None,
    ) -> None:
        """Show the row for ``version`` (``home``: the home's move alone; ``tray``: the tray
        extra's icon alone); ``None`` takes it away."""
        self.version = version
        if version is not None:
            self.update(update_row_text(version, runnable=runnable, home=home, tray=tray))
        self.set_class(version is not None, "offered")


class FreeMemoryRow(Activatable):
    """The ⚠ row under *⚙ Settings* (:func:`free_memory_text`, FS2), shown while macOS's file-event
    service holds a GB or more. Click or Enter asks macOS to restart it (``cli.ui.free_memory``);
    the arrows only highlight it."""

    DEFAULT_CSS = """
    FreeMemoryRow { display: none; color: $warning; }
    FreeMemoryRow.held { display: block; }
    """

    def __init__(self) -> None:
        super().__init__(Text(""), id="free-memory-row")
        self.selection_key = FREE_MEMORY_KEY

    def message(self) -> Message:
        return FreeMemorySelected()

    def show_held(self, held: int | None, *, asking: bool = False) -> None:
        """Show the row for ``held`` bytes, or that macOS is being asked; ``None`` hides it."""
        if held is not None:
            self.update(free_memory_text(held, asking=asking))
            self.tooltip = free_memory_tooltip(held)
        self.set_class(held is not None, "held")


CAPTAIN_READING = "reading the captain's board…"
"""The captain slot's line from the moment Settings switches the captain on until a read
of the fleet that asked for it answers: until then nothing says there is no captain."""

START_CAPTAIN_KEY = "start-captain"
SPAWN_AGENT_KEY = "spawn-agent"
"""The two actions' keys: the arrows highlight them and open nothing (each opens a dialog,
or a view that has its own row); Enter or a click acts, a click leaving the highlight be."""


ACTION_ICON_CELLS = 1
"""The cells an action's icon column takes: one, as *Spawn agent*'s ``icons.SPAWN_ICON`` and the
captain row's role icon are (IC1), so the three labels start in one column. The padding is
measured (``cell_len``), not assumed: ``▶`` (U+25B6) is East-Asian-ambiguous."""


def action_text(icon: str, label: str) -> Text:
    """``▶ Start captain`` / ``✚ Spawn agent`` (``icons.SPAWN_ICON``): the icon padded to
    :data:`ACTION_ICON_CELLS`, a space, the label."""
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append(icon + " " * (ACTION_ICON_CELLS - cell_len(icon)) + " " + label)
    return text


class ActionRow(Activatable):
    """One action at the top of the sidebar: a full-width, one-line button in the accent.

    The two actions share this look, so *Start captain* and *Spawn agent* read as a pair; the
    captain's own row, which takes the first one's place while it is live, is an ordinary
    :class:`AgentRow` on the same band (``ActionsSection``).
    """

    DEFAULT_CSS = """
    ActionRow { color: $accent; text-style: bold; padding: 0 1; }
    """


class StartCaptain(ActionRow):
    """*▶ Start captain*, in the captain slot while there is no live captain: the Spawn dialog
    with the captain chosen. It said "`aisquare captain` starts one", a command to go and
    type, and the owner did not find how to start one (#33)."""

    def __init__(self) -> None:
        super().__init__(id="captain-empty")
        self.tooltip = "No captain running — click to start one"
        self.selection_key = START_CAPTAIN_KEY
        self._name_it()

    def on_mount(self) -> None:
        names.follow(self, self._name_it)

    def _name_it(self) -> None:
        self.update(action_text("▶", f"Start {names.said('captain')}"))

    def message(self) -> Message:
        return CaptainRequested()


class SpawnButton(ActionRow):
    """*Spawn agent*: the Spawn dialog, whose Project field says where the agent goes."""

    def __init__(self) -> None:
        # U+FF0B, the fullwidth plus of the plan's mockup (§4): visibly not the header's +.
        super().__init__(action_text(icons.SPAWN_ICON, "Spawn agent"), id="spawn-agent")
        self.selection_key = SPAWN_AGENT_KEY
        self.tooltip = "Spawn an agent — you choose the project in the dialog"

    def message(self) -> Message:
        sidebar = self._sidebar()
        return SpawnAgent(sidebar.spawn_project_id() if sidebar is not None else None)


class CaptainSection(Vertical):
    """The captain's slot, first in the actions block: its row, or the line that starts one.

    The captain lives on the home board, which is never a project, so it never gets
    a :class:`ProjectCard`; its row is an ordinary :class:`AgentRow` — selecting it
    opens the same agent view, with Stop and Restart. While it is live the row takes the
    place of *▶ Start captain*; an exited or lost one keeps its row with the start under it,
    so it can be restarted from either.
    """

    DEFAULT_CSS = """
    CaptainSection { height: auto; }
    CaptainSection #captain-notice { height: auto; padding: 0 1; color: $text-muted; }
    """

    def __init__(self, *, notice: str | None = None, id: str | None = None) -> None:
        super().__init__(id=id)
        self._notice = notice
        """The line it is built with, as :meth:`show` would say it with no row."""

    def compose(self) -> ComposeResult:
        start = StartCaptain()
        start.display = self._notice is None
        yield start
        notice = Static(Text(self._notice or "", style="dim"), id="captain-notice")
        notice.display = bool(self._notice)
        yield notice

    def show(self, status: FleetAgentStatus | None, *, notice: str | None = None) -> None:
        """Show the captain's row and/or the line that starts one.

        ``notice`` says the read behind this frame failed; ``status`` is then the
        last frame's row, or ``None`` when there was none. It takes the place of
        the start line, which is true only when the fleet ANSWERED no live captain — the
        project cards' rule (``Sidebar.show_projects``), for the captain.
        """
        start = self.query_one("#captain-empty", StartCaptain)
        said = self.query_one("#captain-notice", Static)
        said.update(Text(notice or "", style="dim"))
        said.display = bool(notice)
        rows = list(self.query(AgentRow))
        keep = next(
            (row for row in rows if status and row.status.agent.id == status.agent.id), None
        )
        for row in rows:
            if row is not keep:
                row.remove()
        live = status is not None and status.state in ALIVE_STATES
        start.display = not live and not notice
        if status is None:
            return
        if keep is None:
            # First in the slot, above the start line it stands in for.
            self.mount(AgentRow(status), before=0)
        else:
            keep.show(status)


class ActionsSection(Vertical):
    """The block under the Fleet header: the captain's slot (while the experimental captain is
    on) and *Spawn agent*, stacked, full width, and a rule under them before the projects.

    The spawn action used to be a row under every project card; one row up here says the same
    and the dialog asks the project. The captain's heading and its ★ in the header are gone:
    *Start captain* names itself, and beside *Spawn agent* a "Captain" heading would have read
    as if that belonged to it.
    """

    DEFAULT_CSS = """
    ActionsSection { height: auto; border-bottom: solid $primary; }
    ActionsSection AgentRow { padding: 0 1; }
    """

    def __init__(self, *, captain: bool, id: str | None = None) -> None:
        super().__init__(id=id)
        self._captain = captain

    def compose(self) -> ComposeResult:
        if self._captain:
            yield CaptainSection(id="captain-section")
        yield SpawnButton()


class StatusLine(Static):
    """The dim line under *⚙ Settings* (:func:`status_line_text`). A click opens Accounts.

    Not a row: it is never focused, never reached by the arrows and never the
    highlighted row — the Accounts page it opens is one of Settings' pages, so
    *⚙ Settings* stays the highlighted row (the human: "clicking on that should
    directly take me to accounts page but still that line wont be highlighted").
    """

    DEFAULT_CSS = """
    StatusLine { height: auto; color: $text-muted; text-wrap: nowrap; text-overflow: ellipsis; }
    """

    ALLOW_SELECT = False

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.facts: tuple[HeadroomSummary | None, bool, str | None, tuple[AgentHeadroom, ...]] = (
            None,
            False,
            None,
            (),
        )
        """What the line says: one agent's headroom and the word its binary goes by, whether
        every enabled account of every agent needs a login, and every other agent's headroom."""
        self.marks = True
        """Display ▸ *Agent marks*: off, the line says the one number, never a count an agent."""

    def show_facts(
        self,
        headroom: HeadroomSummary | None,
        every_needs_login: bool,
        *,
        name: str | None = None,
        more: Sequence[AgentHeadroom] = (),
    ) -> None:
        self.facts = (headroom, every_needs_login, name, tuple(more))
        self.fit_line()

    def show_marks(self, marks: bool) -> None:
        """Display ▸ *Agent marks* as it is now: the line again when that changed."""
        if marks != self.marks:
            self.marks = marks
            self.fit_line()

    def on_resize(self) -> None:
        self.fit_line()

    def fit_line(self) -> None:
        """The line for :attr:`facts`, fitted to the cells it has now (:func:`status_line_text`'s
        ``width``); before the first layout, whole."""
        headroom, every_needs_login, name, more = self.facts
        theme = self.app.current_theme
        # The one line came with native Kimi Code: off, the sidebar is 0.10.5's (KM1).
        one_line = experimental.kimi_enabled()
        self.update(
            status_line_text(
                headroom,
                every_needs_login=every_needs_login,
                name=name,
                more=more,
                width=self.content_size.width or None,
                palette=status_palette(theme),
                marks=self.marks,
                dark=theme.dark,
                one_line=one_line,
            )
        )
        # A Text: a hover's words are never markup (an agent's label is the adapter's own).
        self.tooltip = Text(status_line_tooltip(headroom, name, more)) if one_line else None
        self._painted_in = self.app.theme

    _painted_in: str | None = None
    """The theme the line was last drawn in (:meth:`notify_style_update`)."""

    def notify_style_update(self) -> None:
        """A theme change restyles every widget: the line again, in the new theme's colours,
        once per theme (its colours are not CSS, so nothing else redraws them)."""
        super().notify_style_update()
        if self.is_mounted and self.app.theme != self._painted_in:
            self.fit_line()

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(AccountsSelected().set_sender(self))


SILENCE_OFF_TIP = "Silence: off. Click to silence rlx: no bell, and no needs-you dots."
SILENCE_ON_TIP = "Silence: on. No bell, and no needs-you dots in rlx. Click to bring them back."
"""The toggle's words, said as its tooltip: the icon alone names nothing (OA2). "Dots", the one
thing silence hides: the board's lane keeps its ❗, ⊘, ◌ and ✗ rows, and Display's "Agent
marks" are another switch's."""
SILENCE_OFF_CRITICAL_TIP = (
    "Silence: off. Click to silence rlx: the bell and the dots only for what rlx failed at."
)
SILENCE_CRITICAL_TIP = (
    "Silence: on, critical only. The bell and the dots only for what rlx failed at. "
    "Click to bring them all back."
)
"""The toggle's words with Display's *Critical needs still show while silenced* ticked (SM1):
the same icons, the words saying which silence a click turns on, or is on."""
SILENCE_ON_SAID = "Silence on: no bell, and no needs-you dots"
SILENCE_CRITICAL_SAID = "Silence on: the bell and the dots only for what rlx failed at"
SILENCE_OFF_SAID = "Silence off: the bell and the needs-you dots are back"
"""What a click on the toggle says, for a moment (OA2; SM1's critical-only choice)."""


class QuickToggle(Static):
    """A quick toggle (QT1): one glyph at the end of the *Settings* row that turns one thing on or
    off with a click, as silence's did first (OA2). Its state is drawn by ink (the ``-on`` class:
    each toggle's own rule says how), its words are its tooltip, and a click posts the toggle's
    :meth:`clicked` message to the app, which saves the change and shows it here again
    (:meth:`show_toggle`). Not a row: the arrows never reach it, and it is never the highlighted
    row. What the next quick toggle needs is a subclass: its glyph and words in
    :meth:`show_toggle`, its message in :meth:`clicked`, and its ``-on`` ink."""

    DEFAULT_CSS = """
    QuickToggle { width: auto; height: 1; padding-left: 1; }
    """

    ALLOW_SELECT = False

    def __init__(self, glyph: str, tip: str, *, id: str | None = None) -> None:
        super().__init__(glyph, id=id)
        self.on = False
        """Whether what it toggles is on, as the toggle shows it."""
        self.tooltip = tip

    def show_toggle(self, on: bool, glyph: str, tip: str) -> None:
        """Show it ``on`` or off: ``glyph``, its ``-on`` ink, and ``tip`` its words."""
        self.on = on
        self.set_class(on, "-on")
        self.update(glyph)
        self.tooltip = tip

    def clicked(self) -> Message:
        """What a click asks the app for."""
        raise NotImplementedError

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.clicked())


class SilenceToggle(QuickToggle):
    """Silence mode's one-click toggle, at the end of the *Settings* row, beside the doctor's
    ✗/⚠ (OA2): ``icons.SOUND_ON_ICON`` in the text colour while silence is off,
    ``icons.SOUND_OFF_ICON`` struck through in the muted ink while it is on (the ``-on`` class:
    the stroke says it without colour, on a monochrome terminal or one of ANSI colours, where
    the muted ink may barely differ; WCAG 1.4.1). There it costs
    no cell of the status line under it, whose figures a narrow sidebar sheds first. A click
    posts :class:`SilenceToggled`; the app saves ``[ui] bell``, the switch App settings ▸
    Display turns too, and repaints the marks. A :class:`QuickToggle`, the last of the row."""

    DEFAULT_CSS = """
    SilenceToggle.-on { color: $text-muted; text-style: strike; }
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(icons.SOUND_ON_ICON, SILENCE_OFF_TIP, id=id)
        self.critical = False
        """Whether silence lets critical needs through (SM1), as its words say."""

    def show(self, on: bool, critical: bool = False) -> None:
        """Show silence ``on`` or off: the icon and the words, which say whether it lets
        critical needs through (``critical``, SM1); the icon is the same either way."""
        self.critical = critical
        if on:
            tip = SILENCE_CRITICAL_TIP if critical else SILENCE_ON_TIP
        else:
            tip = SILENCE_OFF_CRITICAL_TIP if critical else SILENCE_OFF_TIP
        self.show_toggle(on, icons.SOUND_OFF_ICON if on else icons.SOUND_ON_ICON, tip)

    def clicked(self) -> Message:
        return SilenceToggled()


def power_saver_limits(settings: PowerSaverSettings) -> str:
    """Power saver's limits in words: ``25% CPU, 35% memory``."""
    return f"{settings.cpu_percent}% CPU, {settings.memory_percent}% memory"


def _linux_kept_low() -> str:
    """`` · `` and Linux's line on nice 19 lasting past off (``power_saver.before_on_said``),
    said before a click lowers anything, as App settings' switch says it; elsewhere nothing."""
    from aisquare.services import power_saver  # lazy: the sidebar's import stays light

    said = power_saver.before_on_said()
    return "" if said is None else f" · {said}"


def power_saver_toggle_tip(settings: PowerSaverSettings) -> str:
    """The power saver toggle's words (QT1), its tooltip: whether it is on, the limits App
    settings holds, and what a click does. On Linux, that what it lowers keeps nice 19 until it
    ends (said before a click lowers anything, as App settings' switch says it)."""
    limits = power_saver_limits(settings)
    if settings.enabled:
        tip = f"Power saver: on · {limits} · click to turn off"
    else:
        tip = f"Power saver: off · click to keep agents under {limits}"
    return tip + _linux_kept_low()


def power_saver_said(settings: PowerSaverSettings) -> str:
    """What a click on the power saver toggle says, for a moment, once the switch is saved: the
    limits it keeps to, or that the agents go back. Whichever rlx holds power saver's tick (this
    asq, another, or the rlx service) does it at its next tick, a few seconds away."""
    if settings.enabled:
        said = f"Power saver on: agents kept under {power_saver_limits(settings)}, as best rlx can"
    else:
        said = "Power saver off: agents go back to normal at rlx's next tick"
    return said + _linux_kept_low()


def power_saver_toggle_shown(ui_shown: bool) -> bool:
    """Whether the power saver toggle shows (QT1): App settings ▸ Display's *Show the power saver
    toggle* (``[ui] show_power_saver_toggle``) is on, and this is not native Windows, where rlx
    runs no agents and power saver does nothing (``sys.platform``, read as it is asked)."""
    return ui_shown and sys.platform != "win32"


class PowerSaverToggle(QuickToggle):
    """Power saver's one-click toggle (QT1), the first :class:`QuickToggle` after silence's,
    just before it on the *Settings* row: ``icons.POWER_SAVER_ICON`` muted while power saver
    is off, as the row's other idle marks, and lit in the theme's accent while it is on (the
    sidebar's rule for ``-on``, ``$rlx-action``: the accent made to read on the sidebar), bold
    too, so it is said without colour alone. Its tooltip says the state and the limits
    (:func:`power_saver_toggle_tip`). It shows what the app last read or saved
    (:meth:`show_power_saver`): App settings' switch, the tray and ``rlx power-saver on|off``
    reach it with the next frame. A click posts :class:`PowerSaverToggled`. Hidden by Display's
    *Show the power saver toggle*, and on native Windows (:func:`power_saver_toggle_shown`).
    The sidebar's ``power saver`` mark under the status line is its own, as before."""

    DEFAULT_CSS = """
    PowerSaverToggle { color: $text-muted; }
    PowerSaverToggle.-on { text-style: bold; }
    """

    def __init__(self, *, id: str | None = None) -> None:
        settings = PowerSaverSettings()
        super().__init__(icons.POWER_SAVER_ICON, power_saver_toggle_tip(settings), id=id)
        self.settings = settings
        """Power saver as the toggle shows it: the switch and the limits."""
        self.display = power_saver_toggle_shown(True)  # never on native Windows

    def show_power_saver(self, settings: PowerSaverSettings) -> None:
        """Show power saver as ``settings`` say: on or off, and its limits in the words."""
        self.settings = settings
        self.show_toggle(settings.enabled, icons.POWER_SAVER_ICON, power_saver_toggle_tip(settings))

    def clicked(self) -> Message:
        return PowerSaverToggled(not self.on)


class OthersSection(Vertical):
    """Everything that is not a project, under the separator: *⚙ Settings* with the quick
    toggles at its end, power saver's (QT1) and silence mode's last (OA2), the ⚠ row while macOS
    holds memory to give back (FS2), the ⬆ row while a release is offered, the status line, and
    the chip while more than one asq runs (#20)."""

    DEFAULT_CSS = """
    OthersSection { height: auto; border-top: solid $primary; }
    OthersSection > * { padding: 0 1; }
    OthersSection #settings-bar { height: auto; }
    OthersSection #settings-bar SettingsRow { width: 1fr; }
    """

    def compose(self) -> ComposeResult:
        with Horizontal(id="settings-bar"):
            yield SettingsRow()
            yield PowerSaverToggle(id="power-saver-toggle")
            yield SilenceToggle(id="silence-toggle")
        yield FreeMemoryRow()
        yield UpdateRow()
        yield StatusLine(id="status-line")
        yield PowerSaverMark(id="power-saver-mark")  # PS1: hidden while power saver is off
        yield InstancesChip(id="instances-chip")


# --- the pane ---------------------------------------------------------------------


def fleet_title(live_total: int, *, dim: str | None = None) -> Content:
    """The header: the product's logo, ``r\\x`` (:data:`PRODUCT_LOGO`: ``Fleet`` before #133,
    ``rlx`` before R23), then ``· N live`` while any agent is live across the fleet — every
    project's, the captain excluded: ``aisquare fleet capacity``'s ``live_total``.

    The logo is plain text: no markup reads its backslash. Its three cells are the name's,
    so the header is cut where it was. It is the product mark, drawn in the theme's mark
    colour (``MARK_STYLE``, #2F74F0 under ``rlx``) on either side: a ``Content`` span, whose
    variable is read as it is drawn, so ``t`` repaints it. The count keeps the header's text
    colour, or ``dim``, that colour as the fade draws it, while the sidebar is faded
    (``theme.MarkStatic``)."""
    if live_total <= 0:
        return Content.styled(PRODUCT_LOGO, MARK_STYLE)
    count = "not bold" if dim is None else f"not bold {dim}"
    return Content.assemble((PRODUCT_LOGO, MARK_STYLE), (f" · {live_total} live", count))


def fleet_title_tooltip(live_total: int) -> str | None:
    if live_total <= 0:
        return None
    return (
        f"{live_total} agent{'' if live_total == 1 else 's'} live across every project, "
        "the captain excluded"
    )


MOVE_KEYS = Binding.Group("move", compact=True)
"""The sidebar's ↓ and ↑, as the footer shows them: one entry."""


class Sidebar(Vertical):
    """Header and the scrolling project list; under the separator, *⚙ Settings* and its status.

    Focusable, because §4.3 puts focus either here or in a terminal pane:
    ↑/↓ move the one highlight over the rows and open the view of the row they
    land on, Enter activates the highlighted row, and the escape hatch from a
    pane lands here.
    """

    # The highlight (SB1) is a band across the sidebar's whole width: a row's padding and a
    # group member's guide line are the row's own (``ProjectCard``, the two sections), so its
    # ground is the band edge to edge, under a one-cell accent at its left edge (``outline``:
    # drawn over the row's first cell, the layout unchanged; ``theme.BAND_ACCENT_VARIABLE``). A
    # row that is one widget of a line (a card's title, *Settings*) leaves both to the line,
    # which spans the width (:data:`HOLDS_HIGHLIGHT`, :attr:`Activatable.IN_A_LINE`). The
    # header's ``+`` is a button on the product mark's line, not a row: the band on its own
    # cells, no accent. While the sidebar holds the keyboard the line is the coloured bar its
    # row is (R16: ``app.Panes``), with no accent: the bar is the signal. What a line holds
    # beside its row takes the bar's text colour too: a muted ⋯ or ♪ read 2.26:1 there. Power
    # saver's lit ↯ (QT1) takes the band's text colour on the band, its bold still saying on:
    # the accent read 2.12:1 on atom-one-dark's band. A
    # marked card's header keeps its tint, its title draws the highlight on its own cells, and
    # the line the accent, in a colour that reads on the tint (:data:`HIGHLIGHT_IN_TINT`).
    DEFAULT_CSS = (
        f"""
    Sidebar Activatable.selected, Sidebar .{HOLDS_HIGHLIGHT} {{ background: ${BAND_VARIABLE}; }}
    Sidebar AgentRow.selected, Sidebar GroupHeader.selected, Sidebar ActionRow.selected,
    Sidebar UpdateRow.selected, Sidebar FreeMemoryRow.selected, Sidebar .{HOLDS_HIGHLIGHT} {{
        outline-left: wide ${BAND_ACCENT_VARIABLE};
    }}
    Sidebar .{HIGHLIGHT_IN_TINT} {{ outline-left: wide ${BAND_ACCENT_MARKED_VARIABLE}; }}
    Sidebar.{KEYBOARD_CLASS} AgentRow.selected, Sidebar.{KEYBOARD_CLASS} GroupHeader.selected,
    Sidebar.{KEYBOARD_CLASS} ActionRow.selected, Sidebar.{KEYBOARD_CLASS} UpdateRow.selected,
    Sidebar.{KEYBOARD_CLASS} FreeMemoryRow.selected,
    Sidebar.{KEYBOARD_CLASS} .{HOLDS_HIGHLIGHT}, Sidebar.{KEYBOARD_CLASS} .{HIGHLIGHT_IN_TINT} {{
        outline-left: none;
    }}
    Sidebar #card-header.{HOLDS_HIGHLIGHT} > Activatable.selected,
    Sidebar #settings-bar.{HOLDS_HIGHLIGHT} > Activatable.selected {{
        background: transparent;
    }}
    Sidebar.{KEYBOARD_CLASS} .{HOLDS_HIGHLIGHT} {{
        background: ${HIGHLIGHT_VARIABLE};
        color: ${HIGHLIGHT_TEXT_VARIABLE};
    }}
    Sidebar PowerSaverToggle.-on {{ color: ${ACTION_VARIABLE}; }}
    Sidebar .{HOLDS_HIGHLIGHT} PowerSaverToggle.-on {{ color: ${SELECTED_TEXT_VARIABLE}; }}
    Sidebar.{KEYBOARD_CLASS} .{HOLDS_HIGHLIGHT} CardMenuButton,
    Sidebar.{KEYBOARD_CLASS} .{HOLDS_HIGHLIGHT} SilenceToggle.-on,
    Sidebar.{KEYBOARD_CLASS} .{HOLDS_HIGHLIGHT} PowerSaverToggle {{
        color: ${HIGHLIGHT_TEXT_VARIABLE};
    }}
    """
        + """
    Sidebar { width: 30; min-width: 24; }
    Sidebar #fleet-header { height: 1; padding: 0 1; }
    Sidebar #fleet-title { width: 1fr; text-style: bold; }
    Sidebar #projects { height: 1fr; }
    Sidebar #projects-notice { height: auto; padding: 0 1; color: $warning; }
    Sidebar #projects-empty { height: auto; padding: 0 1; color: $text-muted; }
    """
    )

    BINDINGS: ClassVar = [
        # One footer entry, "↓↑ move": two took the room "R remote" needs at 80 columns (#33).
        Binding("down", "cursor_down", "next", group=MOVE_KEYS),
        Binding("up", "cursor_up", "previous", group=MOVE_KEYS),
        ("enter", "activate", "open"),
        # Only on the row of one of several managers, and in *w welcome*'s place in the footer
        # there (``app.ShellFooter``), which is full at 80 columns.
        Binding("b", "manager_board", "board"),
        # Out of the footer, which is full at 80 columns; the help screen (?) lists it.
        Binding("x", "stop_agent", "stop", show=False),
        # The partition, for terminals without mouse reporting (#137): live only
        # while the sidebar has focus, so a pane still receives < > = as text.
        # Out of the footer (it is full); the help screen (?) lists them.
        Binding(
            "greater_than_sign", f"resize({RESIZE_STEP})", "wider", show=False, key_display=">"
        ),
        Binding(
            "less_than_sign", f"resize(-{RESIZE_STEP})", "narrower", show=False, key_display="<"
        ),
        Binding("equals_sign", "resize(None)", "reset width", show=False, key_display="="),
        # Groups, pins and order (#140) — every gesture here has a CLI twin.
        Binding("shift+up", "move_up", "move up", show=False),
        Binding("shift+down", "move_down", "move down", show=False),
        Binding("p", "toggle_pin", "pin", show=False),
        Binding("g", "group_picker", "group", show=False),
        # Shift+G arrives as `G` from a legacy terminal, and from the kitty
        # protocol at the flags Textual enables (the shift is dropped when the
        # key carries text); only a kitty report with no text is `shift+g`.
        # Bound to `shift+g` alone, the gesture the help screen names did
        # nothing in practically every terminal (final review of #203, F4).
        Binding("G,shift+g", "group_marked", "group selection", show=False),
        Binding("m", "toggle_mark", "mark", show=False),
        Binding("space", "toggle_collapse", "fold", show=False),
        # ctrl+z too (#39), the settings pages' undo key: bound here, it is the sidebar's
        # alone, and a settings page's binds its own.
        Binding("u,ctrl+z", "undo_layout", "undo", show=False),
        Binding("escape", "escape", "clear marks · home", show=False),
        # The highlighted card's or group header's name in place, and its menu (⋯).
        Binding("f2", "rename", "rename", show=False),
        Binding("full_stop", "project_menu", "menu", show=False, key_display="."),
        # The header's ○/●: only the projects with a live agent, or all of them again.
        Binding("l", "toggle_active_only", "active only", show=False),
    ]

    can_focus = True

    def __init__(self, *, id: str | None = None, captain: bool = True) -> None:
        super().__init__(id=id)
        self.captain = captain
        """Whether the experimental captain is on: off, the actions block has no captain slot."""
        self.selected_key: str | None = None
        """The one highlighted row: ``project:<id>``, ``agent:<id>``, or ``settings`` while the
        hub or a page it opens (App settings, Accounts, Doctor) shows — or, put there by the
        arrows, a row that acts (``add``, ``group:<id>``, *Spawn agent*, *Start captain*, ⬆).
        A click, the arrows and the shell all move this one key; there is no second,
        keyboard-only highlight."""
        self.headroom: HeadroomSummary | None = None
        """The first agent's accounts' headroom (Claude Code's, where it has accounts), which
        the status line counts with :attr:`more_headroom`; ``None`` until the first."""
        self.every_needs_login = False
        """Whether every enabled account, of every agent, needs a login: the one case the
        dot is red for it."""
        self.headroom_name = default_binary()
        """The word :attr:`headroom`'s agent's binary goes by (``status_line_text``'s ``name``)."""
        self.more_headroom: tuple[AgentHeadroom, ...] = ()
        """Every other agent's accounts, which the status line counts with :attr:`headroom`."""
        self.session_usage: Mapping[accounts_service.AccountKey, float] = {}
        """Agent and number → its window that limits, percent USED, from the last headroom
        read: the ``#N·NN%`` on the agent rows (``claude_accounts.limit_by_account``)."""
        self._offers_board = False
        """The highlighted row is one of several managers', whose board ``b`` opens."""
        self.agents_marked = False
        """Whether the agent rows carry their agent's mark (:func:`agent_row_text`'s ``mark``):
        exactly while the frame's projects list agents of more than one agent
        (:func:`agent_kind`), and Display ▸ *Agent marks* is on. A fleet of Claude Code's alone
        is drawn as before."""
        self._mixed = False
        """Whether the last frame listed agents of more than one agent."""
        self.marks_shown = True
        """Display ▸ *Agent marks (✻ >_) in a mixed fleet* (``[ui] show_agent_marks``)."""
        self.usage_shown = True
        """Display ▸ *Account usage next to agents* (``[ui] show_usage``): the rows' ``#N·NN%``."""
        self.live_count_shown = True
        """Display ▸ *Live count in the sidebar's title* (``[ui] show_live_count``)."""
        self.manager_line = DEFAULT_MANAGER_LINE
        """Display ▸ *Managers' line* (``[ui] manager_line``): one of ``managers.RAILS``."""
        self.silence_shown = False
        """Silence mode as the bottom bar's toggle shows it (OA2, ``[ui] bell`` off)."""
        self.critical_shown = False
        """Whether silence lets critical needs through, as the toggle's words say (SM1,
        ``[ui] critical_while_silenced``)."""
        self._bell = needs_model.Bell()
        """What the bell has seen of each agent (``needs.Bell``)."""
        self._anchor_key: str | None = None
        """The last row highlighted: where the arrows go on from while none is. Clearing the
        highlight (the Welcome page, onboarding) leaves the place it was."""
        self.last_frame: tuple[list[ProjectInfo], dict[str, list[FleetAgentStatus]]] | None = None
        self.managers: Mapping[str, Sequence[ManagerSeat]] = {}
        """Each project's managers, from the last frame (``ui.managers``)."""
        self.live_total = 0
        """The header's "r\\x · N live", from the last frame read (:func:`fleet_title`)."""
        self.arrangement: Arrangement | None = None
        """The order the last frame was painted in (groups, pins, loose) — #140."""
        self._marked: list[str] = []
        """Project ids marked into a multi-selection (shift+click or ``m``), in marking order."""
        self._drag: DragState | None = None
        self._drag_source: DragHandle | None = None
        self._drop_target: Widget | None = None
        self.active_only = False
        """Whether only the projects with a live agent are listed (the header's ○/●, ``l``).
        The app holds the remembered choice and sets it (:meth:`set_active_only`)."""
        self.hidden_projects: frozenset[str] = frozenset()
        """The listed projects the active-only filter hides in the frame on screen."""
        self.hidden_groups: frozenset[str] = frozenset()
        """The groups whose header it hides: none of their members passes it."""
        self._frame_rest: tuple[
            Mapping[str, str], list[ProjectGroup] | None, Mapping[str, int] | None
        ] = ({}, None, None)
        """The last frame's ``notices``, ``groups`` and ``live``: with :attr:`last_frame`, what
        a flip of the filter repaints from."""
        self._always_show_paths = False
        self._empty_said = NO_PROJECTS
        """What the projects' empty line says (:meth:`_show_empty`)."""

    def compose(self) -> ComposeResult:
        with Horizontal(id="fleet-header"):
            yield MarkStatic(
                lambda dim: fleet_title(self._title_count(), dim=dim), id="fleet-title"
            )
            yield AddButton()
            yield ActiveOnlyButton()
        yield ActionsSection(captain=self.captain, id="actions")
        yield Static("", id="projects-notice")
        # can_focus=False: the rows are Statics, so a mouse-down on one focuses
        # the nearest focusable ancestor. Left focusable, this scroll would take
        # that focus and — once the list overflows — its own up/down bindings
        # would eat the arrows, so ↑/↓ scrolled the list instead of moving the
        # highlight and the sidebar never read as focused. Focus belongs to the
        # Sidebar (§4.3); the arrows scroll the list through ``scroll_visible``.
        with VerticalScroll(id="projects", can_focus=False):
            yield Static(Text(NO_PROJECTS, style="dim"), id="projects-empty")
        yield OthersSection(id="others")

    def _repaint_rows(self) -> None:
        for row in self.query(AgentRow):
            row.paint()

    def on_mount(self) -> None:
        # The needs-you mark is in its theme's ink (OA3). A theme change restyles a widget only
        # where its CSS changed, and two themes may differ in their error colour alone: the
        # card's chips, the group headers and the rows are drawn again on every change, as the
        # board's surfaces are.
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._repaint_marks())

    def _repaint_marks(self, *, layout: bool = False) -> None:
        """The card chips, the group headers and the rows in the theme and the silence mode
        (OA2) now; each paints only when either is not the one it was drawn in. ``layout``: the
        chips are measured again, as a silence change adds or takes away the mark's cells (a
        theme's changes only its colour)."""
        for chips in self.query(CardChips):
            chips.paint(layout=layout)
        for header in self.query(GroupHeader):
            header.paint()
        for row in self.query(AgentRow):
            row.repaint_mark()
        # The app's own marks (IC1): a switch of the set repaints by this same signal.
        for title in self.query(ProjectTitle):
            title.paint()
        for settings in self.query(SettingsRow):
            settings.paint()

    # --- data in -----------------------------------------------------------------

    def show_captain(self, status: FleetAgentStatus | None, *, notice: str | None = None) -> None:
        """The home's captain row, first in the actions block (``None``: there is none).

        ``notice``: why the read failed — the row is then the last frame's, kept.
        With the captain off there is no slot, and nothing to show.
        """
        if not self.captain:
            return
        self.query_one(CaptainSection).show(status, notice=notice)

    async def set_captain(self, on: bool) -> None:
        """The captain switched on or off while asq runs (Settings, #33): its slot mounted in the
        actions block, saying the captain is being read until a frame answers, or removed. As at
        a start with the switch so (:meth:`compose`), never a restart."""
        if on == self.captain:
            return
        self.captain = on
        if not on:
            for widget in list(self.query(CaptainSection)):
                await widget.remove()
            return
        # Built saying so: shown after the mount, the slot said *Start captain* for as
        # long as the mount took, to a frame and to a read in that window (review of #274, m7).
        section = CaptainSection(notice=CAPTAIN_READING, id="captain-section")
        await self.query_one(ActionsSection).mount(section, before=0)

    def show_projects(
        self,
        projects: list[ProjectInfo],
        agents: dict[str, list[FleetAgentStatus]],
        *,
        notices: Mapping[str, str] | None = None,
        groups: list[ProjectGroup] | None = None,
        live: Mapping[str, int] | None = None,
        always_show_paths: bool = False,
        managers: Mapping[str, Sequence[ManagerSeat]] | None = None,
    ) -> None:
        """Paint one frame. Cards and rows are updated in place, keyed by id.

        ``notices`` says, per project, why its agent rows are missing (the
        cost of a fleet call that failed open); it is shown as a dim line
        where the rows would be, so an empty card is never mistaken for an
        idle fleet. ``always_show_paths`` is ``[ui] always_show_project_path``, which
        the app holds (:func:`project_subtitle`).

        The ORDER is the arrangement's (#140): the pinned groups and projects, each marked
        (:func:`pinned_mark`, PN1), then each
        group's header with its members indented under it (hidden while the
        group is collapsed), then the loose projects — pins and manual order
        from the store, nothing sorted behind the user's back. Children are
        reconciled into that order by id, so a frame costs moves, not rebuilds.

        While :attr:`active_only` is on, a project with no live agent
        (:func:`has_live_agent`) keeps its card, hidden, and so does a group header
        none of whose members passes: the cursor walks only what is on screen, and the
        arrangement, the Spawn dialog's projects and the open view are the whole fleet's still. A
        project whose agents could not be read (``notices``) is not known to be idle,
        and stays. The Captain section is not a project, and is never filtered.
        """
        notices = notices or {}
        self._frame_rest = (notices, groups, live)
        self._always_show_paths = always_show_paths
        self.managers = managers = managers if managers is not None else self.managers
        kinds = {agent_kind(status) for statuses in agents.values() for status in statuses}
        self._mixed = len(kinds) > 1
        remark = (self._mixed and self.marks_shown) != self.agents_marked
        self.agents_marked = self._mixed and self.marks_shown
        listed = {project.id for project in projects}
        passing = (
            {
                project.id
                for project in projects
                if project.id in notices or has_live_agent(project.id, agents, live)
            }
            if self.active_only
            else listed
        )
        self.hidden_projects = frozenset(listed - passing)
        # A mark is on a card the user can see. One whose project left the list
        # (forgotten from a shell, a captured directory hidden again with `a`, an
        # idle one the active-only filter hides) lost its highlight with its card,
        # and the next drag, `g` or shift+g still carried it: a forgotten id refused
        # the whole drop, and a hidden directory was moved into the group without a
        # word (final review of #203, F5). A card folded away in its group is still
        # listed, and keeps it.
        self._marked = [pid for pid in self._marked if pid in passing]
        arrangement = arrange(projects, groups or [])
        self.arrangement = arrangement
        holder = self.query_one("#projects", VerticalScroll)
        self._show_empty(projects=bool(projects), passing=bool(passing))
        # Its own children, not a query: a query walks every row of every card beneath them.
        shown = holder.children
        existing_cards = {c.project.id: c for c in shown if isinstance(c, ProjectCard)}
        existing_headers = {h.group.id: h for h in shown if isinstance(h, GroupHeader)}
        existing_empty = {line.group_id: line for line in shown if isinstance(line, GroupEmptyLine)}
        names = Counter(project_name(p) for p in projects)
        ordered: list[Widget] = []
        stripe = 0

        def card_for(project: ProjectInfo, *, scope: str | None, hidden: bool) -> None:
            nonlocal stripe
            statuses = ordered_agents(agents.get(project.id, []))
            subtitle = project_subtitle(project, names, always=always_show_paths)
            notice = notices.get(project.id)
            seats = managers.get(project.id, ())
            card = existing_cards.pop(project.id, None)
            if card is None:
                card = ProjectCard(
                    project,
                    statuses,
                    subtitle=subtitle,
                    notice=notice,
                    seats=seats,
                    id=f"card-{project.id}",
                )
            else:
                card.show(project, statuses, subtitle=subtitle, notice=notice, seats=seats)
            card.scope = scope
            card.set_class(scope is not None, "grouped")
            card.show_marked(project.id in self._marked)
            card.set_class(stripe % 2 == 0, "even")
            card.set_class(stripe % 2 == 1, "odd")
            card.display = not hidden and project.id in passing
            # A card the filter hides takes no stripe: the two around it still alternate.
            if project.id in passing:
                stripe += 1
            ordered.append(card)

        hidden_groups: set[str] = set()

        def header_for(entry: GroupEntry) -> bool:
            """The header and its members; whether the header is on screen."""
            header = existing_headers.pop(entry.group.id, None)
            if header is None:
                header = GroupHeader(entry, agents, live)
            else:
                header.show(entry, agents, live)
            # Off, every header shows, an empty group's as ever.
            header.display = not self.active_only or any(
                member.id in passing for member in entry.members
            )
            if not header.display:
                hidden_groups.add(entry.group.id)
            ordered.append(header)
            if not entry.members and not entry.pinned_members:
                # Quiet, not broken (#39): an expanded group with no project says so.
                line = existing_empty.pop(entry.group.id, None) or GroupEmptyLine(entry.group.id)
                line.display = header.display and not entry.group.collapsed
                ordered.append(line)
            for member in entry.members:
                card_for(member, scope=entry.group.id, hidden=entry.group.collapsed)
            return header.display

        # First, in their pin order, each with its mark (PN1): no heading line above them.
        for entry in arrangement.pinned:
            if isinstance(entry, GroupEntry):
                header_for(entry)
            else:
                card_for(entry, scope=None, hidden=False)
        for entry in arrangement.groups:
            header_for(entry)
        for project in arrangement.loose:
            card_for(project, scope=None, hidden=False)
        self.hidden_groups = frozenset(hidden_groups)

        stale: list[Widget] = [
            *existing_cards.values(),
            *existing_headers.values(),
            *existing_empty.values(),
        ]
        for widget in stale:
            widget.remove()
        # Slot 0 is the (hidden) empty-state line; everything else follows the order.
        for index, widget in enumerate(ordered):
            slot = index + 1
            if not widget.is_mounted:
                if slot < len(holder.children):
                    holder.mount(widget, before=slot)
                else:
                    holder.mount(widget)
            elif slot < len(holder.children) and holder.children[slot] is not widget:
                holder.move_child(widget, before=slot)
        self.last_frame = (projects, agents)
        if remark:  # every row, a card's unchanged ones and the captain's too
            self._repaint_rows()
        self._ring_on_attention(status for statuses in agents.values() for status in statuses)
        self._apply_selection()

    def _show_empty(self, *, projects: bool, passing: bool) -> None:
        """The projects' one dim line: none onboarded — filter or no filter, the ``+`` is the
        way on — or projects the active-only filter all hides."""
        line = self.query_one("#projects-empty", Static)
        said = ACTIVE_ONLY_EMPTY if projects else NO_PROJECTS
        if said != self._empty_said:
            line.update(Text(said, style="dim"))
            self._empty_said = said
        line.display = not passing

    def set_active_only(self, on: bool) -> None:
        """List only the projects with a live agent, or every project again: the header's
        glyph follows, and the frame on screen is repainted at once, not at the next tick."""
        self.active_only = on
        self.query_one(ActiveOnlyButton).show(on=on)
        if self.last_frame is None:
            return  # no frame yet: the first one is painted so
        projects, agents = self.last_frame
        notices, groups, live = self._frame_rest
        self.show_projects(
            projects,
            agents,
            notices=notices,
            groups=groups,
            live=live,
            always_show_paths=self._always_show_paths,
        )

    def action_toggle_active_only(self) -> None:
        """``l``: the header's ○/●, from the keyboard."""
        self.query_one(ActiveOnlyButton).activate()

    def show_live_total(self, live_total: int) -> None:
        """The header's count, from the frame just read: shown at once after a spawn or a stop,
        and gone with the last live agent. A frame that could not be read keeps the last."""
        if live_total == self.live_total:
            return
        self.live_total = live_total
        title = self.query_one("#fleet-title", MarkStatic)
        title.rebuild()  # from `self.live_total`, on the side's fade as it stands
        title.tooltip = fleet_title_tooltip(self._title_count())

    def show_paths(self, always: bool) -> None:
        """``[ui] always_show_project_path`` changed (App settings saved, reloaded or reset):
        every card's directory line follows now, from the frame on screen, rather than at the
        next frame's read."""
        self._always_show_paths = always
        if self.last_frame is None:
            return
        names = Counter(project_name(project) for project in self.last_frame[0])
        for card in self.query_one("#projects", VerticalScroll).query(ProjectCard):
            card.show_subtitle(project_subtitle(card.project, names, always=always))

    # --- groups, pins and order (#140) ----------------------------------------------

    def marked_ids(self) -> list[str]:
        return list(self._marked)

    def pinned_ids(self) -> set[str]:
        """The pinned projects in the frame on screen: listed first, each with its mark."""
        pinned = self.arrangement.pinned if self.arrangement is not None else []
        return {entry.id for entry in pinned if isinstance(entry, ProjectInfo)}

    def toggle_mark(self, project_id: str) -> None:
        """shift+click or ``m``: add the card to (or drop it from) the multi-selection."""
        if project_id in self._marked:
            self._marked.remove(project_id)
        else:
            self._marked.append(project_id)
        for card in self.query(ProjectCard):
            card.show_marked(card.project.id in self._marked)

    def action_toggle_mark(self) -> None:
        """``m``: shift+click's twin, on the highlighted card (or the highlighted row's card).

        Most terminals keep Shift+click for their own text selection while an
        app reports the mouse (kitty, the VTE terminals, Konsole, Alacritty,
        WezTerm, xterm, Windows Terminal), so there the click never reached the
        card and nothing could be marked: shift+g and a drag of several cards
        had nothing to carry (final review of #203, F7).
        """
        target = self._cursor_target()
        if target is not None and target[0] == "project":
            self.toggle_mark(target[1])

    def action_escape(self) -> None:
        """Esc in the sidebar: clear the cards' marks, or with none to clear, go home (L1: the
        last-used project's Manager tab, as the logo and the Home key go; the shell decides).
        Esc's own: the shell clears the marks after a drop or a group pick (``clear_marks``),
        and going home there replaced whatever view was open (review of #580, #981).

        A group's name field left open, unsaved, by a refused name (#39) closes first: Esc
        always leaves it with nothing changed."""
        open_fields = [header for header in self.query(GroupHeader) if header.renaming]
        if open_fields:
            for header in open_fields:
                header.close_rename(refocus=True)
        elif self._marked:
            self.action_clear_marks()
        else:
            self.post_message(HomeRequested())

    def action_clear_marks(self) -> None:
        self._marked.clear()
        for card in self.query(ProjectCard):
            card.show_marked(False)

    def _cursor_target(self) -> tuple[str, str] | None:
        """``("project", id)`` or ``("group", id)`` for the highlighted row."""
        key = self.selected_key
        if not key:
            return None
        kind, _, ident = key.partition(":")
        if kind == "project":
            return ("project", ident)
        if kind == "group":
            return ("group", ident)
        if kind == "agent":
            for card in self.query(ProjectCard):
                if any(s.agent.id == ident for s in card.statuses):
                    return ("project", card.project.id)
        return None

    def action_move_up(self) -> None:
        self._step(-1)

    def action_move_down(self) -> None:
        self._step(1)

    def _step(self, delta: int) -> None:
        target = self._cursor_target()
        if target is not None:
            self.post_message(MoveRow(target[0], target[1], delta))  # type: ignore[arg-type]

    def action_toggle_pin(self) -> None:
        target = self._cursor_target()
        if target is not None:
            self.post_message(TogglePin(target[0], target[1]))  # type: ignore[arg-type]

    def selected_seat(self) -> str | None:
        """The manager whose group holds the highlighted row; ``None`` in a project of one."""
        for row in self.query(AgentRow):
            if row.selection_key == self.selected_key:
                return row.seat
        return None

    def toggle_seat(self, row: AgentRow) -> None:
        """Fold the group of ``row``'s manager, or open it again."""
        for card in row.ancestors:
            if isinstance(card, ProjectCard) and row.seat is not None:
                card.toggle_seat(row.seat)

    def action_toggle_collapse(self) -> None:
        for row in self.query(AgentRow):
            # In a project of several managers a row's nearest fold is its manager's group.
            if row.selection_key == self.selected_key and row.folds:
                self.toggle_seat(row)
                return
        target = self._cursor_target()
        if target is None:
            return
        if target[0] == "group":
            self.post_message(ToggleCollapse(target[1]))
            return
        # Space on a project folds its card, as the disclosure glyph does.
        for card in self.query(ProjectCard):
            if card.project.id == target[1]:
                card.toggle()

    def action_group_picker(self) -> None:
        target = self._cursor_target()
        if self._marked:
            self.post_message(GroupProjects(list(self._marked)))
        elif target is not None and target[0] == "project":
            self.post_message(GroupProjects([target[1]]))

    def action_group_marked(self) -> None:
        if self._marked:
            self.post_message(GroupProjects(list(self._marked)))

    def action_undo_layout(self) -> None:
        """``u`` or ctrl+z: take the last arrangement back — never from a name field open in the
        sidebar (a card's, an agent's, a group's). An ``Input`` lets ctrl+z through to here,
        and a group just deleted came back mid-typing (reviewer of #39, #2993); ``u`` it takes
        as text."""
        if isinstance(self.screen.focused, Input):
            return
        self.post_message(UndoLayout())

    # a card's name and its menu

    def _card(self, project_id: str) -> ProjectCard | None:
        return next(
            (card for card in self.query(ProjectCard) if card.project.id == project_id), None
        )

    def open_rename(self, project_id: str, typed: str | None = None) -> None:
        """Open ``project_id``'s name field (``typed`` in it); another card's closes unsaved."""
        for other in self.query(ProjectCard):
            if other.project.id != project_id and other.renaming:
                other.close_rename(refocus=False)
        self._close_agent_fields()
        self._close_group_fields()
        card = self._card(project_id)
        if card is not None and card.display:
            card.open_rename(typed)

    def _agent_row(self, agent_id: str) -> AgentRow | None:
        return next((row for row in self.query(AgentRow) if row.status.agent.id == agent_id), None)

    def _close_agent_fields(self, but: AgentRow | None = None) -> None:
        """Close every agent row's open name field, unsaved, but ``but``'s: one at a time."""
        for row in self.query(AgentRow):
            if row is not but and row.renaming:
                row.close_rename(refocus=False)

    def open_agent_rename(self, agent_id: str, typed: str | None = None) -> str | None:
        """Open ``agent_id``'s name field on its row (``typed`` in it), every other field
        closing unsaved; or, for a row that offers no rename, why not
        (``fleet_service.relabel_refusal``), and nothing opens. ``None`` once it is open, or
        when the row is not on screen."""
        row = self._agent_row(agent_id)
        if row is None or not self._on_screen(row):
            return None
        refusal = rename_refusal_words(row.status.agent)
        if refusal is not None:
            return refusal
        for card in self.query(ProjectCard):
            if card.renaming:
                card.close_rename(refocus=False)
        self._close_agent_fields(but=row)
        self._close_group_fields()
        row.open_rename(typed)
        return None

    def open_menu(self, project_id: str) -> None:
        """Ask the shell for ``project_id``'s menu, under its card."""
        card = self._card(project_id)
        if card is not None:
            self.post_message(OpenProjectMenu(project_id, card.region))

    def action_rename(self) -> None:
        """F2: rename the highlighted row — an agent row's agent (``fleet relabel``), a card
        title's project (or the card of another highlighted row). On an agent's row that offers
        no rename (the manager's, the captain's, an ended agent's), say why."""
        kind, _, ident = (self.selected_key or "").partition(":")
        row = self._agent_row(ident) if kind == "agent" else None
        if row is not None and self._on_screen(row):
            refusal = self.open_agent_rename(ident)
            if refusal is not None:
                self.notify(f"not renamed: {refusal}", severity="warning", timeout=6, markup=False)
            return
        target = self._cursor_target()
        if target is not None and target[0] == "project":
            self.open_rename(target[1])
        elif target is not None and target[0] == "group":
            self.open_group_rename(target[1])

    def action_project_menu(self) -> None:
        """``.``: the menu of what is highlighted — an agent's row, its agent's (Q-F1); a card,
        or any other row of it, the card's, as its ⋯ opens it."""
        kind, _, ident = (self.selected_key or "").partition(":")
        row = self._agent_row(ident) if kind == "agent" else None
        if row is not None and self._on_screen(row):
            self.open_agent_menu(ident)
            return
        target = self._cursor_target()
        if target is not None and target[0] == "project":
            self.open_menu(target[1])
        elif target is not None and target[0] == "group":
            self.open_group_menu(target[1])

    def open_agent_menu(self, agent_id: str) -> None:
        """Ask the shell for ``agent_id``'s menu, under its row."""
        row = self._agent_row(agent_id)
        if row is not None:
            agent = row.status.agent
            self.post_message(OpenAgentMenu(agent.project_id, agent.id, row.region))

    # a group header's name and its menu (#39)

    @property
    def groups(self) -> list[ProjectGroup]:
        """Every group the last frame listed, pinned or not."""
        if self.arrangement is None:
            return []
        pinned = [e.group for e in self.arrangement.pinned if isinstance(e, GroupEntry)]
        return [*pinned, *(e.group for e in self.arrangement.groups)]

    def _group_header(self, group_id: str) -> GroupHeader | None:
        return next((h for h in self.query(GroupHeader) if h.group.id == group_id), None)

    def open_group_menu(self, group_id: str) -> None:
        """Ask the shell for ``group_id``'s menu, under its header: how many projects are the
        group's, and whether a step up or down would move it (``project_groups.step_group``'s
        rule: past the next header on screen, never a pinned group)."""
        header = self._group_header(group_id)
        if header is None or not self._on_screen(header):
            return
        steps = [
            e.group.id
            for e in (self.arrangement.groups if self.arrangement is not None else [])
            if e.group.id not in self.hidden_groups
        ]
        movable = header.group.pinned_at is None and group_id in steps
        index = steps.index(group_id) if movable else -1
        self.post_message(
            OpenGroupMenu(
                header.group,
                header.region,
                count=header.count,
                up=movable and index > 0,
                down=movable and index < len(steps) - 1,
            )
        )

    def open_group_rename(self, group_id: str, typed: str | None = None) -> None:
        """Open ``group_id``'s name field on its header (``typed`` in it); every other name
        field closes unsaved: one at a time."""
        header = self._group_header(group_id)
        if header is None or not self._on_screen(header):
            return
        for card in self.query(ProjectCard):
            if card.renaming:
                card.close_rename(refocus=False)
        self._close_agent_fields()
        self._close_group_fields(but=header)
        header.open_rename(typed)

    def _close_group_fields(self, but: GroupHeader | None = None) -> None:
        """Close every group header's open name field, unsaved, but ``but``'s."""
        for header in self.query(GroupHeader):
            if header is not but and header.renaming:
                header.close_rename(refocus=False)

    # drag and drop: press on a title or a group header, move past its row, release on a target

    def begin_drag(self, state: DragState, source: DragHandle) -> None:
        """A press on a drag handle: nothing moves until the pointer leaves the row.

        The handle takes the mouse, not the sidebar (:class:`DragHandle` says why),
        and hands every move and the release back here.
        """
        self._drag, self._drag_source = state, source
        source.capture_mouse()

    def dragging(self, source: DragHandle) -> bool:
        """Is a press on ``source`` still held — its drag begun and not yet released?"""
        return self._drag is not None and source is self._drag_source

    def cancel_drag(self, source: DragHandle) -> None:
        """``source`` went away mid-drag, or its release was lost: close its drag and clear
        its marks; nothing moves."""
        if not self.dragging(source):
            return
        self._drag, self._drag_source = None, None
        source.dragged_row().remove_class("-dragging")
        self._mark_drop(None)

    def drag_over(self, source: DragHandle, event: events.MouseMove) -> None:
        drag = self._drag
        if drag is None or source is not self._drag_source:
            return
        if event.button == 0:
            # A move with NO button held: the release was lost — let go outside the
            # terminal, or dropped by the driver — and this is the first report that
            # says so (SelectionHost ends a pane's gesture by the same rule). The drag
            # ends here and snaps back: where the button came up is nowhere this list
            # saw, so nowhere is a place. Left held, the card stayed dimmed, the
            # drop mark stayed on, and the handle kept the mouse — the next press
            # anywhere was this handle's, and a click on another title opened this
            # one's project (review of #171, round 1).
            source.release_mouse()
            self.cancel_drag(source)
            return
        if not drag.started:
            if abs(event.screen_y - drag.origin_y) < 1:
                return
            drag.started = True
            source.dragged_row().add_class("-dragging")
        self._mark_drop(self._target_at(event.screen_x, event.screen_y))

    def end_drag(self, source: DragHandle) -> bool:
        """The release: drop onto what is under the pointer; ``True`` when it was a drag."""
        drag = self._drag
        source.release_mouse()
        if drag is None or source is not self._drag_source:
            return False
        self._drag, self._drag_source = None, None
        source.dragged_row().remove_class("-dragging")
        target = self._drop_target
        self._mark_drop(None)
        if not drag.started:
            return False
        if target is None:
            return True  # released where nothing is a place: snap back
        if drag.kind == "group":
            before = target.group.id if isinstance(target, GroupHeader) else None
            if before != drag.ident:  # dropped on itself: snap back
                try:
                    stored = self._stored_before(drag.ident, before)
                except ValueError:
                    return True  # a group gone or hidden since the mark: snap back
                self.post_message(DropGroup(drag.ident, before=stored))
            return True
        if isinstance(target, GroupHeader | GroupEmptyLine):
            scope = target.group.id if isinstance(target, GroupHeader) else target.group_id
            self.post_message(DropProject(drag.project_ids, scope=scope, before=None))
        elif isinstance(target, ProjectCard):
            if target.project.id not in drag.project_ids:  # dropped on itself: snap back
                self.post_message(
                    DropProject(drag.project_ids, scope=target.scope, before=target.project.id)
                )
        else:
            # The list's own empty space below the last row: the top level's end (ungroup).
            self.post_message(DropProject(drag.project_ids, scope=None, before=None))
        return True

    def _target_at(self, x: int, y: int) -> Widget | None:
        """What a release here would drop onto, or ``None`` where it would snap back.

        A project drops onto a card (before it, in its scope) or a group header
        (into that group, last); the list's own empty space below the last row is
        the top level's end. A group lands anywhere in the list (OA1,
        :meth:`_place_for_a_group`). Nothing else is a place — the main pane, the
        header, Settings and its status, a pinned card (pin
        order is ``p``'s), the rows being dragged — and a release there changes
        nothing. Read as "below the list", a drag abandoned over the main pane
        ungrouped its project and moved it last, and one onto a pinned card took a
        pinned member out of its group (review of #171).
        """
        drag = self._drag
        try:
            widget, _ = self.screen.get_widget_at(x, y)
        except Exception:
            return None
        if drag is None:
            return None
        holder = self.query_one("#projects", VerticalScroll)
        if drag.kind == "group":
            return self._place_for_a_group(widget, holder, drag.ident)
        if widget is holder:
            return holder
        for node in (widget, *widget.ancestors):
            if isinstance(node, GroupEmptyLine):
                return node  # into its group, as onto the header
            if isinstance(node, GroupHeader):
                return node
            if isinstance(node, ProjectCard):
                if node.project.pinned_at is not None or node.project.id in drag.project_ids:
                    return None
                return node
        return None

    def _place_for_a_group(
        self, widget: Widget, holder: VerticalScroll, ident: str
    ) -> Widget | None:
        """Where group ``ident``, dragged over ``widget``, would land (OA1): the row its drop mark
        goes on, the same mark as a project's, or ``None`` where it snaps back.

        Every row of the list is a place, as it is for a project: a group's header, its
        members' cards and its empty line put it before that group; a loose card, or the
        list's own empty space below the last row, after the last group, where the loose
        projects start (groups are listed before them, ``project_groups.arrange``). The mark
        is on the row it lands before: the group's header, or the first loose card shown (none
        while no loose card shows). It snaps back where it would land where it is (onto its
        own rows, or before the group after it), and anywhere among the pinned rows: a pinned
        group's place, and a pinned card's, is the pin order, which is ``p``'s, and a pinned
        group is not dragged (:meth:`GroupHeader.drag_state`).

        "Where it is" is among the groups shown (:meth:`_shown_groups`), as
        ``project_groups.step_group`` steps: with the active-only filter on, the header after
        it on screen may follow a group the filter hides, and a drop there showed nothing move
        while the store's order changed and ``u`` took a step (MINOR 1 of #793's review).
        """
        before: str | None = None  # after the last group
        if widget is not holder:
            for node in (widget, *widget.ancestors):
                if isinstance(node, GroupHeader):
                    before = node.group.id
                    break
                if isinstance(node, GroupEmptyLine):
                    before = node.group_id
                    break
                if isinstance(node, ProjectCard):
                    if node.project.pinned_at is not None:
                        return None
                    before = node.scope  # its group's; a loose card's is None
                    break
            else:
                return None  # not a row of the list
        shown = self._shown_groups()
        if ident not in shown or (before is not None and before not in shown):
            return None  # a pinned group's rows, or a group gone or hidden since the frame
        rest = [group_id for group_id in shown if group_id != ident]
        if before == ident or shown.index(ident) == (
            rest.index(before) if before is not None else len(rest)
        ):
            return None  # it would land where it is, on screen
        if before is not None:
            return self._group_header(before)
        return next(
            (
                card
                for card in holder.children
                if isinstance(card, ProjectCard)
                and card.display
                and card.scope is None
                and card.project.pinned_at is None
            ),
            holder,
        )

    def _unpinned_groups(self) -> list[str]:
        """The unpinned groups in the arrangement's order, those the filter hides too."""
        return [e.group.id for e in self.arrangement.groups] if self.arrangement else []

    def _shown_groups(self) -> list[str]:
        """The unpinned groups the list shows, in order: the arrangement's, less those the
        active-only filter hides (``project_groups.step_group``'s ``shown``)."""
        return [g for g in self._unpinned_groups() if g not in self.hidden_groups]

    def _stored_before(self, ident: str, before: str | None) -> str | None:
        """The group ``ident`` goes before in the store's order (``None``: the end), dropped
        before the shown group ``before`` (``None``: after the last group shown), as
        ``project_groups.step_group`` puts it: up, before ``before``; down, right after the
        shown group it then follows. A drop that lands where steps would land leaves the
        store's order as they leave it, the groups the filter hides included. ``ident`` and
        ``before`` are shown groups (:meth:`_place_for_a_group`); ``ValueError`` where one is
        gone or hidden since."""
        shown = self._shown_groups()
        rest = [group_id for group_id in shown if group_id != ident]
        landing = rest.index(before) if before is not None else len(rest)
        if landing <= shown.index(ident):
            return before  # up
        order = [group_id for group_id in self._unpinned_groups() if group_id != ident]
        after = order.index(rest[landing - 1]) + 1  # down: right after the one it follows
        return order[after] if after < len(order) else None

    def _mark_drop(self, target: Widget | None) -> None:
        if self._drop_target is target:
            return
        if self._drop_target is not None:
            self._drop_target.remove_class("-drop-before")
        self._drop_target = target
        if isinstance(target, ProjectCard | GroupHeader | GroupEmptyLine):
            target.add_class("-drop-before")

    def show_notice(self, text: str | None) -> None:
        """A one-line warning above the list (a stale frame, say); ``None`` clears it."""
        notice = self.query_one("#projects-notice", Static)
        notice.update(Text(text or "", style="bold yellow"))
        notice.display = bool(text)

    def show_power_saver(self, settings: PowerSaverSettings) -> None:
        """Power saver's mark under the status line (PS1), shown while it is on, and its quick
        toggle at the end of the *Settings* row (QT1), on or off."""
        self.query_one(PowerSaverMark).show_power_saver(settings)
        self.query_one(PowerSaverToggle).show_power_saver(settings)

    def show_instances(self, live: Sequence[Instance], this_id: str | None) -> None:
        """The asqs live on this home (#20): the chip under the status line, while there are
        two or more; ``this_id`` is this asq's record."""
        self.query_one(InstancesChip).show_instances(live, this_id)

    def show_headroom(
        self,
        headroom: HeadroomSummary,
        *,
        every_needs_login: bool = False,
        name: str | None = None,
        more: Sequence[AgentHeadroom] = (),
        usage: Mapping[accounts_service.AccountKey, float] | None = None,
    ) -> None:
        """The status line's one count of every agent's accounts: ``headroom``, one agent's
        (``name`` the word its binary goes by), and each other agent's (``more``), from the
        usage cache (``FleetApp.refresh_headroom``); ``every_needs_login`` is whether every
        enabled account of every agent needs a login. And the agent rows' session use from the
        same read, every agent's accounts (``usage``, by agent and number:
        ``claude_accounts.limit_by_account``) — never from the two-second tick. With no
        ``usage``, ``headroom``'s accounts are Claude Code's and the rows show only theirs."""
        self.headroom = headroom
        self.every_needs_login = every_needs_login
        self.headroom_name = name or default_binary()
        self.more_headroom = tuple(more)
        self._paint_status()
        if usage is None:
            usage = accounts_service.limit_by_account([(None, headroom)])
        if usage != self.session_usage:
            self.session_usage = usage
            for row in self.query(AgentRow):
                row.paint()

    def _title_count(self) -> int:
        """The live count the title shows: none while Display ▸ *Live count* is off."""
        return self.live_total if self.live_count_shown else 0

    def show_display(
        self,
        *,
        usage: bool,
        marks: bool,
        live_count: bool,
        silence: bool = False,
        critical: bool = False,
        power_toggle: bool = True,
        manager_line: str = DEFAULT_MANAGER_LINE,
    ) -> None:
        """Display's switches for the sidebar (``[ui]``, R17), applied now: the rows'
        ``#N·NN%``, their agent marks, the title's live count, and silence mode (OA2,
        ``[ui] bell`` off) with its critical-only choice (SM1, ``critical``): the bottom bar's
        toggle shows it, and every needs-you mark here is drawn again, or taken away. The
        mark's gate is the app's (``theme.silenced``, ``theme.silence_level``), which says so
        before this is called. ``power_toggle``: *Show the power saver toggle* (QT1, ``[ui]
        show_power_saver_toggle``), never shown on native Windows
        (:func:`power_saver_toggle_shown`). ``manager_line``: the line beside each manager's
        group (``[ui] manager_line``), which a project with one manager has none of."""
        with contextlib.suppress(NoMatches):  # not composed yet
            self.query_one(PowerSaverToggle).display = power_saver_toggle_shown(power_toggle)
        shown = (self.usage_shown, self.marks_shown, self.manager_line)
        changed = (usage, marks, manager_line) != shown
        self.usage_shown, self.marks_shown, self.manager_line = usage, marks, manager_line
        self.agents_marked = self._mixed and marks
        with contextlib.suppress(NoMatches):  # not composed yet
            self.query_one(StatusLine).show_marks(marks)
        if changed:
            for row in self.query(AgentRow):
                row.paint()
        if (silence, critical) != (self.silence_shown, self.critical_shown):
            self.silence_shown, self.critical_shown = silence, critical
            with contextlib.suppress(NoMatches):  # not composed yet
                self.query_one(SilenceToggle).show(silence, critical)
            self._repaint_marks(layout=True)
        if live_count != self.live_count_shown:
            self.live_count_shown = live_count
            try:
                title = self.query_one("#fleet-title", MarkStatic)
            except NoMatches:
                return
            title.rebuild()
            title.tooltip = fleet_title_tooltip(self._title_count())

    def show_update(
        self,
        version: str | None,
        *,
        runnable: bool = True,
        home: bool = False,
        tray: str | None = None,
    ) -> None:
        """The ⬆ row for a newer release (``services.updates.check_for_release``), or for the
        move of a home from before 0.10.2 alone (``home``), or for the tray extra's icon alone
        (``tray``); ``None`` hides it."""
        self.query_one(UpdateRow).offer(version, runnable=runnable, home=home, tray=tray)

    def show_free_memory(self, held: int | None, *, asking: bool = False) -> None:
        """The ⚠ row for the ``held`` bytes macOS's file-event service would give back (FS2,
        ``cli.ui.free_memory``); ``None`` hides it."""
        self.query_one(FreeMemoryRow).show_held(held, asking=asking)

    def _paint_status(self) -> None:
        self.query_one(StatusLine).show_facts(
            self.headroom,
            self.every_needs_login,
            name=self.headroom_name,
            more=self.more_headroom,
        )

    # --- what the Spawn dialog asks of the sidebar ------------------------------------

    def ordered_projects(self) -> list[ProjectInfo]:
        """Every listed project once, in the order the sidebar shows them (pinned, groups,
        loose): the Spawn dialog's Project field offers them so. Empty before the first frame."""
        return self.arrangement.ordered_projects() if self.arrangement is not None else []

    def spawn_project_id(self) -> str | None:
        """The project *Spawn agent* opens on: the selected card's, or the selected agent's
        project; else ``None``, and the shell opens it on the open view's project (else the
        first listed). The captain's row, whose board is no listed project, and a group,
        Settings, *Spawn agent* itself (reached by the arrows) or nothing selected name none."""
        kind, _, ident = (self.selected_key or "").partition(":")
        listed = {project.id for project in self.ordered_projects()}
        if kind == "project":
            return ident if ident in listed else None
        if kind == "agent" and self.last_frame is not None:
            _projects, agents = self.last_frame
            for statuses in agents.values():
                for status in statuses:
                    if status.agent.id == ident and status.agent.project_id in listed:
                        return status.agent.project_id
        return None

    # --- selection ------------------------------------------------------------------

    def select(self, key: str | None) -> None:
        """Put the one highlight on the row for ``key``; ``None`` highlights no row.

        A key already highlighted costs nothing: an arrow selects its row, the row selects
        itself as it posts its message, and the shell's answer selects it again — three
        passes over every row (and a title lookup per card) for each key pressed.
        """
        if key == self.selected_key:
            return
        self.selected_key = key
        if key is not None:
            self._anchor_key = key
        self._apply_selection()

    def highlight_opens_a_view(self) -> bool:
        """Whether the highlighted row stands for a view, so that its own message — posted as it
        took the highlight — is on its way to open it (:attr:`Activatable.opens_view`)."""
        key = self.selected_key
        return key is not None and any(
            row.selection_key == key and row.opens_view for row in self.query(Activatable)
        )

    def _apply_selection(self) -> None:
        # Over EVERY row, the ones hidden in a folded card or group too: a row that kept
        # the class while hidden was a second highlight the moment it came back.
        lane: str | None = None
        seated: list[AgentRow] = []
        self._offer_board()
        for row in self.query(Activatable):
            row.show_selected(row.selection_key == self.selected_key)
            if isinstance(row, AgentRow):
                if row.seat is not None or row.lit:
                    seated.append(row)
                    if row.has_class("selected") and row.is_a_manager:
                        lane = row.seat
                row.paint()  # its ⋯ follows the highlight (R17)
        for row in seated:
            row.show_lane(row.seat is not None and row.seat == lane)
        self._show_active_menus()

    def _show_active_menus(self) -> None:
        """A card's ⋯ shows on hover, and while its name is the highlighted row."""
        for card in self.query(ProjectCard):
            try:
                title = card.query_one(ProjectTitle)
            except NoMatches:  # not composed yet: the next frame paints it
                continue
            card.set_class(title.has_class("selected"), "-active")

    # --- bell -----------------------------------------------------------------------

    def _ring_on_attention(self, statuses: Iterable[FleetAgentStatus]) -> None:
        """Terminal bell when an agent newly needs the person, by the needs model's rule
        (``needs.Bell``): one bell per frame, for a flip of an agent an earlier frame saw (a row
        a failed hand-over took out of the listing comes back as one seen) or for an agent
        spawned since asq opened and first seen already held (a spawn at its folder trust,
        RA9b) — never on the first frame (nothing changed; the user just opened the UI), never
        while its need stays, and never for a row that held its need before asq saw it (a
        project's first read failed; a folded group opened again). The board rings from the
        same rule only in ``board -w``, where no sidebar is: in asq this bell is the one for
        every project (RA14). Silence hears no need, and its critical-only choice the critical
        ones alone (``needs.heard_kinds``, SM1): rung, such a need rings through it."""
        rows = list(statuses)
        seen = needs_model.frame(rows)
        heard = needs_model.heard_kinds(silence_level(self))
        if self._bell.ring(seen, datetime.now(UTC), born=needs_model.born(rows), heard=heard):
            need_bell = getattr(self.app, "need_bell", None)
            (need_bell if callable(need_bell) else self.app.bell)()

    # --- keyboard -------------------------------------------------------------------

    def _rows(self) -> list[Activatable]:
        """The rows the arrows may land on: activatable and actually on screen."""
        return [
            row for row in self.query(Activatable) if row.selection_key and self._on_screen(row)
        ]

    def _on_screen(self, row: Activatable) -> bool:
        """Is ``row`` visible — including every container between it and here?

        A collapsed card hides its rows by hiding their ``#agents`` holder
        (``_paint_decorations``); the rows' own ``display`` stays True. Filtering
        on that alone walked the arrows onto invisible rows, so ↑/↓ lost the
        highlight and Enter opened an agent the user could not see.
        """
        if not row.display:
            return False
        for node in row.ancestors:
            if node is self:
                return True
            if isinstance(node, Widget) and not node.display:
                return False
        return True

    def _move_cursor(self, step: int) -> None:
        """↑/↓: the highlight goes one row on from the highlighted one, and that row opens.

        It goes on from THE highlight — the row a click put it on, or the shell — since
        there is no other: a keyboard cursor of its own stayed behind on the row the
        arrows last left, and the next ↓ jumped back to it from the row just clicked.
        A row that acts rather than shows (``+``, a group header, *Spawn agent*, *Start
        captain*, ⬆) is only highlighted (:meth:`Activatable.arrive`); Enter acts.
        """
        every = [row for row in self.query(Activatable) if row.selection_key]
        on_screen = [index for index, row in enumerate(every) if self._on_screen(row)]
        if not on_screen:
            return
        keys = [every[index].selection_key for index in on_screen]
        anchor = self.selected_key or self._anchor_key
        if anchor in keys:
            slot = max(0, min(len(on_screen) - 1, keys.index(anchor) + step))
        else:
            slot = self._nearest_on_screen(every, on_screen, anchor, step)
        row = every[on_screen[slot]]
        row.scroll_visible()
        if row.selection_key == self.selected_key:
            return  # at an end of the list: still there, and already open
        self.select(row.selection_key)
        row.arrive()

    @staticmethod
    def _nearest_on_screen(
        every: list[Activatable], on_screen: list[int], anchor: str | None, step: int
    ) -> int:
        """Which visible row takes the highlight when the anchor row is not one.

        A collapsed card takes its rows off screen with the highlight still on one
        of them: continuing from the top of the pane (index 0) is a jump the user
        did not ask for, so the highlight resumes at the nearest row that IS on
        screen, ahead of the old one when moving down and behind it when moving
        up. Nothing highlighted yet is the other case, and there the first row is
        right — there is no "above" to move to.
        """
        home = next((index for index, row in enumerate(every) if row.selection_key == anchor), None)
        if home is None:
            return 0
        ahead = [slot for slot, index in enumerate(on_screen) if index >= home]
        behind = [slot for slot, index in enumerate(on_screen) if index <= home]
        if step >= 0:
            return ahead[0] if ahead else behind[-1]
        return behind[-1] if behind else ahead[0]

    def put_cursor(self, key: str) -> bool:
        """Put the highlight on the row for ``key`` and scroll to it; whether it is on screen.

        For a caller that hands the keyboard to a row on the user's behalf (the ui
        receiver's ``focus_project``): ↑/↓ and Enter then go on from that row, as
        they would had the arrows brought the highlight there. Its view is the
        caller's to open. A row that is not on screen — a card inside a folded group —
        is not one to land on (the arrows ask ``_on_screen`` too): nothing moves here.
        """
        target = next(
            (
                row
                for row in self.query(Activatable)
                if row.selection_key == key and self._on_screen(row)
            ),
            None,
        )
        if target is None:
            return False
        self.select(key)
        target.scroll_visible()
        return True

    def action_resize(self, delta: int | None) -> None:
        """Ask for the partition to move ``delta`` columns (``None``: reset); ``Panes`` answers."""
        self.post_message(ResizeSidebar(delta))

    def action_cursor_down(self) -> None:
        self._move_cursor(1)

    def action_cursor_up(self) -> None:
        self._move_cursor(-1)

    def action_activate(self) -> None:
        """Enter: what a click on the highlighted row does — an agent's pane takes the keyboard,
        ``+`` onboards, *Spawn agent* opens its dialog, a group header folds."""
        for row in self._rows():
            if row.selection_key == self.selected_key:
                row.activate()
                return

    def _seated_manager(self) -> AgentRow | None:
        """The highlighted row, if it is one of several managers'."""
        if not self.managers:
            return None
        return next(
            (
                row
                for row in self.query(AgentRow)
                if row.selection_key == self.selected_key and row.seat and row.is_a_manager
            ),
            None,
        )

    def _offer_board(self) -> None:
        """``b`` in the footer or out of it, as the highlight or the managers change."""
        offered = self._seated_manager() is not None
        if offered != self._offers_board:
            self._offers_board = offered
            self.refresh_bindings()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return action != "manager_board" or self._offers_board

    def action_manager_board(self) -> None:
        """``b``: the highlighted manager's own board, the keyboard in it."""
        row = self._seated_manager()
        if row is not None:
            agent = row.status.agent
            self.post_message(AgentSelected(agent.project_id, agent.id, board=True))

    def action_stop_agent(self) -> None:
        """``x``: the Stop dialog for the SELECTED agent; any other selection does nothing.

        The binding is the sidebar's, not the row's — the rows are Statics with
        ``can_focus=False`` on purpose (see ``#projects`` above), so there is no
        focused row to bind to. It acts on the highlighted row: an agent's row the
        arrows or a click put it on, whose view is the one open. With the highlight
        on a row that opens no view (``+``, a group header, *Spawn agent*) while an
        agent's view still shows, it does nothing — the key stops what is lit.

        The agent names its own project, so a row selected under one card cannot
        be stopped against another's ``ProjectInfo``.

        It asks ``STOP_STATES`` too — the rule the agent view's button asks, the
        same constant, not a copy of it. A lost row is an ordinary selectable
        row, so without this the key offered exactly the Stop the button
        refuses; and ``stop`` does not decline such a row, it ends it outright
        with no exit command (``fleet_service.exit_command_for``) and no grace, which
        is ``fleet reap``'s outcome and outside this task (found by coder3a-1 before the
        PR opened). An exited row IS offered: its dead window is what Stop removes there
        (#138).
        """
        key = self.selected_key
        if key is None or not key.startswith("agent:") or self.last_frame is None:
            return
        agent_id = key.removeprefix("agent:")
        _projects, agents = self.last_frame
        for statuses in agents.values():
            for status in statuses:
                if status.agent.id == agent_id:
                    if status.state in STOP_STATES:
                        self.post_message(StopAgent(status.agent.project_id, agent_id))
                    return
