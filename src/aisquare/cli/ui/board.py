"""The Board: the widgets of ``aisquare board -w``, as one panel any view can host.

``BoardPanel`` is the sessions block, the task table, the live feed and the
detail pane of the board TUI, with the behaviours they had as ``BoardApp``:
click or Enter on a task opens its reader, on a feed line shows it in full below; ``d``
flips the table to the done archive; ``o`` opens the author session's
transcript at the selected moment; ``v`` freezes the feed into selectable text;
``a`` toggles autoscroll; ``b`` hides the board column; ``r`` refreshes now.
Every line between two parts is a ``Divider``: drag it to resize, double-click
it to put the stylesheet's size back; each size is remembered in ``state.json``
under one key for every project's board.

Lifted out of ``cli.watch`` (docs/plans/fleet-tui.md §4.2, §9 Phase 6) so the
fleet UI's Project view can show a project's board as one tab while
``aisquare board -w`` keeps composing the same widget under its own footer and
theme picker. The pure renderers — ``feed_line``, ``_session_lines``, the
detail texts, the transcript helpers — stay in ``cli.watch``: the Rich fallback
there needs them without Textual, and other modules import them from there.

**What needs you** (#286) is the lane over the board: what ``services.needs`` says needs the
person on this project, the one rule the sidebar's needs-you mark reads too (0.10.3's bell
core). An agent's need is read off its fleet row as the fleet derived it, which the host hands in
(:meth:`BoardPanel.show_agents`): asq the frame it already read for the sidebar, ``board -w``'s
app its own read; a question off what the tick already read — no second definition of "needs
the owner", no tmux call, no extra store read, and nothing written to ``captain/queue.json``.
Each row goes to what it names. With no open tasks the table says where they come from.

All data comes from ``services.team``; nothing here writes. The panel resolves
its project ONCE (or takes it from the caller) and passes it to every board
read, so a tick never costs a ``git rev-parse`` and never touches ``os.environ``.

Two bounds, both because the fleet UI keeps every view it builds (one
``ProjectView`` per project ever selected, cli/ui/app.py): a tick behind a
hidden tab is SKIPPED and made up in ``on_show``, the way ``TerminalPane``
skips frames for a pane that is not on screen; and the feed keeps its last
:attr:`BoardPanel.FEED_LIMIT` lines, evicting the oldest from the OptionList
and the event cache together. Without them, N visited projects cost N store
reads every ``interval`` seconds forever, and each panel's feed grows for as
long as the session lives.
"""

from __future__ import annotations

import contextlib
import functools
import math
import textwrap
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, overload

from rich.cells import cell_len
from rich.style import Style as RichStyle
from rich.terminal_theme import TerminalTheme
from rich.text import Text
from textual import events, on
from textual.actions import SkipAction
from textual.app import ComposeResult
from textual.binding import Binding
from textual.color import Color
from textual.constants import DIM_FACTOR
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.coordinate import Coordinate
from textual.css.query import NoMatches
from textual.geometry import Size
from textual.message import Message
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.style import Style
from textual.theme import Theme
from textual.visual import Padding, Visual
from textual.widget import Widget
from textual.widgets import Button, DataTable, Input, OptionList, Static, TabbedContent
from textual.widgets.option_list import Option, OptionDoesNotExist
from textual.worker import Worker, WorkerState

from aisquare.cli import board_names, watch
from aisquare.cli.ui import icons, names
from aisquare.cli.ui.autosave import Autosave
from aisquare.cli.ui.board_parts import (
    LABEL_MIN,
    STREAM,
    WORK,
    BoardSwitch,
    NeedRow,
    NeedsYouLane,
    fit_label,
)
from aisquare.cli.ui.clipboard import copy_and_tell
from aisquare.cli.ui.divider import Divider, floor_of
from aisquare.cli.ui.manager_dialogs import ManagerBoardWanted, StartAgain, StopGone
from aisquare.cli.ui.managers import (
    MANAGER_ROLE,
    PROJECT_BOARD,
    ManagerSeat,
    agents_of,
    grouped,
    running_of,
)
from aisquare.cli.ui.theme import (
    CHIP_INK_PREFIX,
    CHIP_VARIABLE,
    FADED_TEXT_CONTRAST,
    GROUNDS,
    NEEDS_YOU_FALLBACK,
    NEEDS_YOU_VARIABLE,
    ROLE_INK_PREFIX,
    TEXT_CONTRAST,
    contrast_ratio,
    drawn_ink,
    faded,
    needs_you_style,
    readable,
    rich_ink,
    role_ink,
    role_key,
    silence_level,
    silenced,
    text_on,
    theme_tones,
)
from aisquare.cli.ui.ticks import while_running, whole
from aisquare.cli.ui.wrapped import ConversationScreen, WrappedLine
from aisquare.core.state_file import read_state
from aisquare.core.store import unmet_needs
from aisquare.core.terminal import mac_keyboard
from aisquare.models import (
    CLOSED_STATUSES,
    FleetAgentStatus,
    ProjectInfo,
    TeamEvent,
    TeamSession,
    TeamTask,
)
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import managers as managers_service
from aisquare.services import needs as needs_model
from aisquare.services import settings as settings_service
from aisquare.services import team as team_service
from aisquare.services import wrap_up as wrap_up_service
from aisquare.services.wrap_up import Ended

OPEN_STATUSES = ("todo", "doing", "review", "blocked")
MANAGERS_SHOWN = 5
"""How many managers the shared board makes room for on a short screen; more scroll."""

SHARED_TASKS = 6
"""The rows the shared board's tasks keep there: the border, the titles, and three to read."""
WORK_SHOWN = 10
"""The fewest cells worth giving to what a manager works on, in the shared board's block."""


def _now() -> datetime:
    """The board's clock: what a card's age and a question's day are read against (one place,
    so a test pins it rather than race the wall clock: #823)."""
    return datetime.now(UTC)


LABELS_TTL = 30.0
"""How long the sessions block keeps the slot labels before asking the registry again."""
LABELS_WORKER = "board-account-labels"
HISTORY_WORKER = "board-task-history"
"""The reader's history read, off the UI thread: one store query per task opened."""
TASKS_HIDDEN = "tasks hidden — b shows them"
"""What the feed's title adds while ``b`` has the Work column out of sight (wide)."""
WIDE_FROM = 120
"""Panel width (columns) from which Work and the Stream sit side by side (B2). Below it they
share one column, and :class:`~aisquare.cli.ui.board_parts.BoardSwitch` says which shows.
Measured against the PANEL, not the terminal: asq's sidebar takes about 31 beside it."""
TRANSCRIPT_HINT = "\npress o to open the transcript at this moment"
COLUMN_WIDTH_KEY = "board_column_width"
"""The ``state.json`` key of the board column's width (the line beside the live feed)."""
TEAM_HEIGHT_KEY = "board_team_height"
"""The ``state.json`` key of the team block's height (the line above the tasks)."""
DETAIL_HEIGHT_KEY = "board_detail_height"
"""The ``state.json`` key of the detail pane's height (the line above it)."""
DIVIDER_KEYS: dict[str, tuple[str, str]] = {
    "side-divider": ("left_square_bracket", "right_square_bracket"),
    "team-divider": ("left_parenthesis", "right_parenthesis"),
    "detail-divider": ("left_curly_bracket", "right_curly_bracket"),
}
"""Each line's keys, (shrink, grow) its target by :data:`DIVIDER_STEP`: the keys a drag has
(B2: every click has a key). ``=`` puts every line back, as a double-click puts one back."""
DIVIDER_STEP = 4
OF_THE_ENDED = frozenset({"stop_gone", "start_stopped", "open_stopped"})
"""The actions on the lines of managers that are not running, on the board they share."""
VIEW_KEY = "board_view:"
"""The ``state.json`` key of a project's board view, before the project's id (B2): its folds,
its Stream filter and, below :data:`WIDE_FROM`, the half it shows. One key per project, so two
boards never write over each other's."""

WAITING = "waiting"
"""Not a status: a ``todo`` whose ``needs`` are not all done yet, which gets its own icon."""
STATUS_ICONS: dict[str, tuple[str, str, str]] = {
    "todo": ("○", "bold", "to do — nobody has it yet"),
    WAITING: ("⧗", "yellow", "to do, waiting on a task it needs"),
    "doing": ("▶", "green", "doing — claimed and being worked on"),
    "review": ("👀", "cyan", "in review — waiting to be checked"),
    "blocked": ("⛔", "red", "blocked — the detail says on what"),
    "done": ("✓", "dim green", "done"),
    "dropped": ("✗", "dim", "dropped — no longer worth doing"),
}
"""status → (glyph, style, what it means): the tasks table's one icon per state, and the
legend the help screens print from it. Each glyph is one or two cells wide. Done is doing's
green, dimmer (BF11): finished work steps back from the work going on; under a theme of the
board's own colours Work draws both from the theme (:func:`work_icon_styles`)."""
ICON_CELLS = 2
"""The status column's width: the widest glyph, so every row's title starts at one column."""
TASK_COLUMNS = ("#", "st", "title", "owner", "age")
"""The Work table (B2): the number on the board, the status icon, the title, who has it, and how
long it has been in its status."""
WORK_GROUPS: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("doing", "Doing", frozenset({"doing"})),
    ("blocked", "Blocked", frozenset({"blocked"})),
    ("review", "Review", frozenset({"review"})),
    ("todo", "To do", frozenset({"todo"})),
    ("done", "Done", frozenset(CLOSED_STATUSES)),
)
"""Work's groups in order: (key, heading, the statuses it holds). Done holds the dropped too."""
GROUP_ROW = "group:"
"""The row key of a group's heading: ``group:done``. No task's id starts so."""
DEFAULT_FOLDS: frozenset[str] = frozenset({"done"})
"""The groups folded on a board that never had a fold changed: Done (B2)."""
OWNER_CELLS = 14
"""The widest the owner column grows; a longer name ends in ``…``."""
BOARD_KEYS: tuple[tuple[str, str], ...] = (
    ("click", "a task: its reader · a stream line: in full below"),
    ("d", "unfold the done archive · fold it again"),
    ("f", "fold or unfold the group at the cursor"),
    ("o", "the author's transcript at that moment"),
    ("/", "filter the stream · Esc clears the filter"),
    ("Enter", "a task: its reader, full height, with history"),
    ("Esc", "back from the reader"),
    ("v  c", "freeze the feed to select text · copy it"),
    ("a", "feed autoscroll on or off"),
    ("b", "Work or Stream (narrow) · hide Work (wide)"),
    ("r", "refresh now"),
    ("lines", "drag a line to resize; double-click resets it"),
    ("[ ] ( ) { }", "the same by key: Work, the team, the detail"),
    ("=", "every line back to its first size"),
)
"""The board's own keys, as the help screens list them."""
MAC_COPY_KEY = ("v  c", "freeze the feed to select text · c copies (not ⌘C)")
"""The copy row for a Mac's keyboard, where a copy key left unnamed reads as ⌘C: Terminal.app and
iTerm2 keep ⌘C as their own Copy, so it never reaches the board."""


def board_keys() -> tuple[tuple[str, str], ...]:
    """:data:`BOARD_KEYS` as the user's help reads them: with :data:`MAC_COPY_KEY` when they
    type on a Mac (``core.terminal.mac_keyboard``), whatever the host runs."""
    if not mac_keyboard():
        return BOARD_KEYS
    return tuple(
        MAC_COPY_KEY if key == MAC_COPY_KEY[0] else (key, what) for key, what in BOARD_KEYS
    )


def status_icon(
    status: str, *, waiting: bool = False, styles: Mapping[str, str] | None = None
) -> Text:
    """The status as its icon, coloured, padded to :data:`ICON_CELLS`: in its style under the
    active theme where ``styles`` (:func:`work_icon_styles`) has one, else in its own."""
    state = WAITING if waiting else status
    glyph, style, _meaning = STATUS_ICONS.get(state, ("?", "dim", ""))
    style = (styles or {}).get(state, style)
    return Text(glyph + " " * max(0, ICON_CELLS - cell_len(glyph)), style=style)


_WORK_ICONS: dict[tuple[str, int], dict[str, str]] = {}


def work_icon_styles(theme: Theme, terminal: TerminalTheme) -> dict[str, str]:
    """Doing's and done's icon styles under ``theme`` and the app's ANSI theme (BF11, small
    call e): done dimmer than doing, theme-derived, in every theme. Worked out once per theme.

    - Doing is its green where that reads (4.5:1 on the theme's ``background`` and
      ``surface``, 3:1 on the faded side), as the sidebar's marks keep their style (M8,
      ``theme.state_inks``); else the theme's ``success``, made readable and never under what
      green read.
    - Done is doing's ink as it is drawn, blended toward the theme's ``background`` as
      Textual dims (``DIM_FACTOR``), and brought back to 3:1 where that fell under it: a mark
      still read, only quieter.
    - A theme of the terminal's own ANSI colours, whose ratios nobody knows, has none here:
      :data:`STATUS_ICONS`' ``green`` and ``dim green``, which the terminal draws, done faint.

    The rest of Work's icons keep their own styles."""
    key = (theme.name, id(terminal))
    if key in _WORK_ICONS:
        return _WORK_ICONS[key]
    tones = theme_tones(theme)
    if not tones:
        _WORK_ICONS[key] = {}
        return _WORK_ICONS[key]
    colours = theme.to_color_system().generate()
    grounds = [Color.parse(colours[ground]) for ground in GROUNDS]
    foreground = Color.parse(colours["foreground"])
    green = STATUS_ICONS["doing"][1]
    drawn = [drawn_ink(green, terminal, foreground, ground) for ground in grounds]
    ratios = [contrast_ratio(ink, ground) for ink, ground in zip(drawn, grounds, strict=True)]
    stands = all(
        ratio >= TEXT_CONTRAST and contrast_ratio(faded(ink, ground), ground) >= FADED_TEXT_CONTRAST
        for ink, ground, ratio in zip(drawn, grounds, ratios, strict=True)
    )
    doing = (
        drawn[0] if stands else readable(Color.parse(tones["success"]), *grounds, at_least=ratios)
    )
    done = readable(grounds[0].blend(doing, DIM_FACTOR), *grounds, floor=FADED_TEXT_CONTRAST)
    _WORK_ICONS[key] = {"doing": green if stands else doing.hex, "done": done.hex}
    return _WORK_ICONS[key]


EMPTY_TASKS = "No open tasks. The manager writes them when you give it a goal on the Manager tab."
"""The task table's body with no open task: where tasks come from (NN/g's empty state)."""


def empty_tasks() -> str:
    """:data:`EMPTY_TASKS`, by the names the person picked (NT1)."""
    tab = names.called("manager")
    return f"No open tasks. The manager writes them when you give it a goal on the {tab} tab."


EMPTY_TASKS_ALONE = (
    "No open tasks. The manager writes them when you give it a goal: in rlx, on this "
    "project's Manager tab."
)
""":data:`EMPTY_TASKS` in ``board -w``, which has no Manager tab of its own (B1 #8)."""

EMPTY_TASKS_SHARED = "No open tasks here. Each manager's own are on its board."
""":data:`EMPTY_TASKS` on the board several managers share."""


EMPTY_TASKS_STOPPED = "No open tasks."
""":data:`EMPTY_TASKS` on the board of a manager that is not running."""
EMPTY_ROW = "__no-open-tasks__"
"""The row key of :data:`EMPTY_TASKS`: no task's id, so a pick on it shows nothing."""


class NeedKinds(Sequence[tuple[str, str, str, str]]):
    """:data:`NEEDS_YOU`'s rows, each glyph that is one of the app's own marks read from
    ``icons`` (the person's set) as the row is read: never a copy taken at import (IC1)."""

    _KINDS: ClassVar[tuple[tuple[str, str, str, str], ...]] = (
        (needs_model.FLEET_DOWN, "✗", "tmux silent", "tmux silent"),
        (needs_model.MANAGER_DOWN, "✗", "manager down", "manager down"),
        (needs_model.WAITING, needs_model.MARK, "waiting", "waiting"),
        (needs_model.ANSWER, needs_model.MARK, "waiting for your answer", "waiting for answers"),
        (needs_model.FAILED, "❗", "turn failed", "turns failed"),
        (needs_model.LOST, "✗", "lost", "lost"),
        (needs_model.CRASHED, "EXITED_ICON", "crashed", "crashed"),
        (needs_model.HANDOVER, "NOT_MOVED_ICON", "could not be moved", "could not be moved"),
        (needs_model.NOT_RESTARTED, "EXITED_ICON", "didn't restart", "didn't restart"),
        (needs_model.KILLED_AGAIN, "EXITED_ICON", "killed again", "killed again"),
    )

    def _drawn(self) -> tuple[tuple[str, str, str, str], ...]:
        return tuple(
            (kind, getattr(icons, glyph) if glyph.endswith("_ICON") else glyph, one, many)
            for kind, glyph, one, many in self._KINDS
        )

    @overload
    def __getitem__(self, index: int) -> tuple[str, str, str, str]: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[tuple[str, str, str, str]]: ...

    def __getitem__(
        self, index: int | slice
    ) -> tuple[str, str, str, str] | Sequence[tuple[str, str, str, str]]:
        return self._drawn()[index]

    def __len__(self) -> int:
        return len(self._KINDS)


NEEDS_YOU: Sequence[tuple[str, str, str, str]] = NeedKinds()
"""How each kind of need (``services.needs.KINDS``, in its order) is drawn: (kind, glyph, one,
many). ``waiting``, and ``answer``, a manager that wraps up and waits for its person's (MM2):
the needs-you mark, one calm dot in its theme's ink (OA3).
``handover``: a limited agent whose hand-over failed with no reset (#104), marked as its own
row in the sidebar is (``icons.NOT_MOVED_ICON``, RA11). ``failed``: a turn that ended on an
API error (RA3). ``not_restarted``: an agent a hand-over stopped and could not start again
(RA6), marked as its row is (``icons.EXITED_ICON``, ended), and so is ``killed_again``: an
agent killed so soon after rlx brought it back that it is left for the person (PK1). ``lost``,
``crashed`` and the
project's ``manager_down`` and ``fleet_down`` (RA4, RA5) take the marks the sidebar's rows show
(``sidebar.STATE_CHIP``: ✗ lost, ◌ exited). A card in
review or blocked is no need (RA1): it waits on another agent, and Work lists it. Nor is a
question to the owner (RA7): its ❓ line on the Stream says it, and the Stream's filter finds
it."""

SELECTS: frozenset[str] = frozenset(
    {
        needs_model.WAITING,
        needs_model.ANSWER,
        needs_model.FAILED,
        needs_model.LOST,
        needs_model.CRASHED,
        needs_model.MANAGER_DOWN,
        needs_model.HANDOVER,
        needs_model.NOT_RESTARTED,
        needs_model.KILLED_AGAIN,
    }
)
"""The kinds whose lane row selects its agent in asq's left pane: every kind but ``fleet_down``,
which names none (no agent of the project could be seen); its row shows why instead."""
FLEET_DOWN_WHAT_TO_DO = (
    "What to do: if tmux was closed, each agent's Restart, on its row in rlx, starts it again; "
    "if tmux can't run here, Doctor says what is missing."
)
"""The ``fleet_down`` pick's one action line (#7523, NIT 5)."""
NOTHING_NEEDS_YOU = "nothing needs you — the manager is working; talk to it on the Manager tab"


def nothing_needs_you() -> str:
    """:data:`NOTHING_NEEDS_YOU`, by the names the person picked (NT1)."""
    tab = names.called("manager")
    return f"nothing needs you — the manager is working; talk to it on the {tab} tab"


NOTHING_NEEDS_YOU_ALONE = (
    "nothing needs you — the manager is working; talk to it in rlx, on this project's Manager tab"
)
""":data:`NOTHING_NEEDS_YOU` in ``board -w`` (B1 #8)."""


def silenced_lane_words() -> str:
    """What the lane says in silence mode (OA2) when it lists nothing: never "nothing needs
    you", which it cannot tell, since an agent waiting in its pane is the one need silence
    hides. Said whether or not one waits, so the line itself is no mark. ♪ is the toggle, as the
    sidebar's bottom bar shows it in silence: struck through, here too (:func:`silenced_lane`).
    Whole in asq at 80 columns, where the lane has 47 cells (tester #7687 found the longer line
    cut there). Its mark is the set's drawn now (IC1)."""
    return f"silence hides agents waiting — {icons.SOUND_OFF_ICON} shows them"


def silenced_lane_alone() -> str:
    """:func:`silenced_lane_words` in ``board -w``, which has no toggle of its own: where to
    turn silence off, *Settings* named as the sidebar draws it now (IC1)."""
    return f"silence hides agents waiting — turn it off in rlx, beside {icons.SETTINGS_NAME}"


def silenced_lane() -> Text:
    """:func:`silenced_lane_words` as asq's lane draws it: muted, the toggle's mark struck
    through as the toggle draws it in silence (``sidebar.SilenceToggle``'s ``-on``), so the
    words name the mark the person sees."""
    words = silenced_lane_words()
    line = Text(words, style="dim")
    at = words.index(icons.SOUND_OFF_ICON)
    line.stylize("strike", at, at + len(icons.SOUND_OFF_ICON))
    return line


WHAT_TO_DO_HERE: tuple[tuple[str, str], ...] = (
    (needs_model.MARK, "needs you: click the agent and answer in its pane"),
    ("❓", "asks you: its line on the Stream (/❓ finds them); click the asker to answer"),
    ("👀", "waits for a reviewer agent, or for you on the PR"),
    ("typing", "nothing here is typed into — you talk to the manager"),
)
"""What a human does on the board (#286), as the help screens list it. A question to the owner
is read on the Stream, not the lane (RA7)."""


WHAT_TO_DO_ALONE: tuple[tuple[str, str], ...] = (
    (needs_model.MARK, "needs you: click one for what it shows; answer in rlx"),
    ("❓", "asks you: its line on the Stream (/❓ finds them); answer in rlx"),
    WHAT_TO_DO_HERE[2],
    WHAT_TO_DO_HERE[3],
)
""":data:`WHAT_TO_DO_HERE` in ``board -w``: no left pane to select the agent in (B1 #8, #10)."""
WAITING_PICK_ALONE = "This board can't open {0}'s pane: in rlx, click {0} to answer it there."
"""What a waiting agent's pick says in ``board -w`` under its words, the agent's name in its
place: no left pane here opens its pane, as asq's does (RA9b; the tester of #774, NIT 6)."""
NEED_PICK_ALONE = "This board can't open {0}: in rlx, click {0} to open it there."
"""What the pick of an agent's every other need says in ``board -w`` (a failed turn or
hand-over, one not restarted, lost or crashed, the manager down), the agent's name in its
place: no left pane here, as for a waiting one (:data:`WAITING_PICK_ALONE`; RA9b, the tester
of #805, NIT 3)."""


@dataclass(frozen=True)
class NeedsYou:
    """What the lane shows: per kind of need, the agents it names (``services.needs``)."""

    agents: dict[str, list[str]] = field(default_factory=dict)
    """Each kind's agents, by the name asq's left pane gives them, in the model's order."""
    said: dict[tuple[str, str], str] = field(default_factory=dict)
    """What each agent's row says, by (kind, name): the model's words (``Need.said``)."""

    def count(self, kind: str) -> int:
        return len(self.agents.get(kind, ()))

    def line(self) -> str:
        """The strip as one line of text: what a test, and a screen reader, reads."""
        parts = [
            f"{glyph} {self.count(kind)} {one if self.count(kind) == 1 else many}"
            for kind, glyph, one, many in NEEDS_YOU
            if self.count(kind)
        ]
        if not parts:
            return NOTHING_NEEDS_YOU
        return "needs you: " + " · ".join(parts) + " — click one to go to it"


def needs_you(
    agents: Sequence[FleetAgentStatus] | None, *, now: datetime | None = None, quiet: bool = False
) -> NeedsYou:
    """What needs the owner on one board (#286): ``services.needs.project_needs`` over the
    project's fleet rows (``agents``, as the fleet derived them: ``None`` before a frame came),
    by kind. The board's own lines raise none: a question to the owner is its ❓ line on the
    Stream (RA7). ``quiet``: silence mode (OA2), which hides one that only waits."""
    found = NeedsYou()
    for need in needs_model.project_needs(agents, now=now or _now()):
        if quiet and need.kind in needs_model.ONLY_WAITING:
            continue
        named = found.agents.setdefault(need.kind, [])
        if need.subject not in named:
            named.append(need.subject)
            if need.said:
                found.said[(need.kind, need.subject)] = need.said
    return found


NOTHING_SHORT = "nothing needs you"
""":data:`NOTHING_NEEDS_YOU` where the whole sentence does not fit."""
STRIP_TAIL = "— click one to go to it"
BUTTON_CELLS = 3
"""What a compact button adds to its label in cells: its padding and the margin after it."""
BUTTON_PAD = 2
"""A compact button's padding, one cell each side of its label."""


class NeedsYouStrip(Horizontal):
    """The line over the board: what needs you, each count a button to it (#286).

    It fits the width it has rather than run off it: the whole line, else without its
    tail, else each count as its glyph and number alone (``● 1``). Inside `asq` at 80
    columns the board is about 50 wide, which the whole line overran. The needs-you mark is in
    its theme's ink, drawn again when the theme changes (OA3)."""

    DEFAULT_CSS = """
    NeedsYouStrip { height: 1; }
    NeedsYouStrip Static { width: auto; height: 1; }
    NeedsYouStrip Button { margin: 0 1 0 0; min-width: 0; }
    """

    class Picked(Message):
        """A count was pressed: go to the first thing it counts."""

        def __init__(self, kind: str) -> None:
            self.kind = kind
            super().__init__()

    def __init__(self, *, id: str | None = None, nothing: str = NOTHING_NEEDS_YOU) -> None:
        super().__init__(id=id)
        self.needs = NeedsYou()
        self.nothing = nothing
        """What the strip says when nothing needs you: where its host sends the person."""

    def on_mount(self) -> None:
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._fit(self.size.width))

    def compose(self) -> ComposeResult:
        yield Static("", id="needs-you-lead")
        for kind, *_rest in NEEDS_YOU:
            # Focusable only while a count shows it (``_fit``). Textual's first focus takes a
            # hidden widget too (``focusable`` reads visibility, not display): ``board -w``
            # opened on a count no count showed, and the arrows reached nothing until a Tab or
            # a click (tester's note on #554).
            button = Button("", id=f"needs-you-{kind}", compact=True)
            button.can_focus = False
            yield button
        yield Static("", id="needs-you-tail")

    def show(self, needs: NeedsYou) -> None:
        self.needs = needs
        self._fit(self.size.width)

    def on_resize(self, event: events.Resize) -> None:
        self._fit(event.size.width)

    def _fit(self, width: int) -> None:
        """The longest form of the line that fits ``width`` (all of them before a size)."""
        lead = self.query_one("#needs-you-lead", Static)
        tail = self.query_one("#needs-you-tail", Static)
        counts = [
            (kind, glyph, one, many, self.needs.count(kind)) for kind, glyph, one, many in NEEDS_YOU
        ]
        shown = [entry for entry in counts if entry[4]]
        for kind, *_rest, count in counts:
            button = self.query_one(f"#needs-you-{kind}", Button)
            button.display = button.can_focus = bool(count)
        if not shown:
            fits = width <= 0 or cell_len(self.nothing) <= width
            lead.update(Text(self.nothing if fits else NOTHING_SHORT, style="dim"))
            tail.update("")
            return
        lead_text = "needs you: "
        for compact, with_tail in ((False, True), (False, False), (True, False)):
            labels = {
                kind: f"{glyph} {count}"
                if compact
                else f"{glyph} {count} {one if count == 1 else many}"
                for kind, glyph, one, many, count in shown
            }
            used = cell_len(lead_text) + sum(
                cell_len(label) + BUTTON_CELLS for label in labels.values()
            )
            if with_tail:
                used += cell_len(STRIP_TAIL)
            if width <= 0 or used <= width or compact:
                break
        mark_style = needs_you_style(self.app)
        for kind, label in labels.items():
            button = self.query_one(f"#needs-you-{kind}", Button)
            drawn = Text(label)
            if label.startswith(needs_model.MARK):
                drawn.stylize(mark_style, 0, len(needs_model.MARK))
            button.label = drawn
            # Sized from the label, not left to ``width: auto``: a Button keeps the width
            # it measured for its LAST label, so a terminal shrunk from 160 columns to 80
            # kept "● 1 waiting"'s 13 cells for "● 1", and the last counts ran off the
            # strip (review of #324, round 2, from the tmux walk).
            button.styles.width = cell_len(label) + BUTTON_PAD
        lead.update(Text(lead_text, style="bold"))
        tail.update(Text(STRIP_TAIL, style="dim") if with_tail else "")

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        kind = (event.button.id or "").removeprefix("needs-you-")
        self.post_message(self.Picked(kind))


NAMED_TONES: dict[str, str] = {
    "green": "success",
    "yellow": "warning",
    "red": "error",
    "cyan": "primary",
    "magenta": "accent",
    "dim": "muted",
}
"""The theme's tone (``theme.CHIP_INKS``) for each colour the board names a role or a status
by (``cli.watch._ROLE_STYLE``, :data:`STATUS_ICONS`): a Stream chip draws the active theme's own
colour of that meaning (#99), where it drew the terminal palette's in reverse video. A style
with none of these (``bold``, or none: a role with no colour of its own) is the text colour."""


def chip_style(style: str) -> str:
    """A Stream chip's style for a board style (``green``, ``bold``, ``dim``), in the theme's
    chip variables (``theme.chip_colours``), which the app resolves as it draws, so a theme
    change repaints every chip (#99): the neutral chip, its text in the tone. Bold stays bold.
    Never a solid fill: the owner found reverse video too loud ("it is pricking my eyes")."""
    words = style.split()
    tone = next((NAMED_TONES[word] for word in words if word in NAMED_TONES), "foreground")
    chip = f"${CHIP_INK_PREFIX}{tone} on ${CHIP_VARIABLE}"
    return f"bold {chip}" if "bold" in words else chip


def author_chip_style(event: TeamEvent, roles: Mapping[str, str]) -> str:
    """A Stream line's author chip (BF13): its role's own ink, ``$rlx-role-…``
    (``theme.role_inks``), the colour the team block draws that role's names in, on the neutral
    chip. The person's, who has no role, is the muted ink, as before."""
    if event.session_id is None:
        return chip_style("dim")
    return f"${ROLE_INK_PREFIX}{role_key(roles.get(event.session_id))} on ${CHIP_VARIABLE}"


@dataclass(frozen=True)
class StreamFold:
    """What a Stream line leaves out as it is DRAWN (BF1's seam): the folds that quiet the
    Stream (B2's runs, then the B3 audit's items) are drawn through it, one per line, as the
    panel works it out (:meth:`BoardPanel._fold_of`). The filter never reads a folded line
    (:func:`stream_filter_text`), so nothing a fold leaves out hides a line from ``/``."""

    author: bool = False
    """A line that continues its author's run (B2): the agent's chip blank, its width kept."""
    date: bool = False
    """A past day's date left out, its time kept (``14:05``) and the date's width left blank,
    so the lines of one day line up under its first (BF2, the B3 audit's item 1)."""
    status: bool = False
    """The task's status chip left out: on every line about a task but its latest (BF3, the B3
    audit's item 2)."""
    title: tuple[int, str] | None = None
    """A task's number and title, on a run's later task moves (BF4, the B3 audit's item 3): the
    title the line's text begins with left out and a ``#n`` chip in its place, the rest of the
    text (``— <note>``) kept. A line whose text does not begin with it is drawn whole."""
    to_role: bool = False
    """Who the line is for left out: an added task's suggested role (``→ coder``), which is not
    an addressee (BF5, the B3 audit's item 4). A note or a question keeps its ``→``."""


UNFOLDED = StreamFold()
"""A line drawn whole: every part of it shown."""


def same_task_run(before: TeamEvent | None, event: TeamEvent) -> bool:
    """Whether ``event``, shown right after ``before``, continues a run of one task's moves on
    one day (BF4): its title said on the run's first line, a ``#n`` chip in its place on the
    later ones. Another line between them, about the task or not, or a new day (whose first
    line is dated, BF2) begins a run again, which says the title again."""
    return (
        before is not None
        and event.task_id is not None
        and before.task_id == event.task_id
        and before.kind in team_service.TASK_MOVES
        and event.kind in team_service.TASK_MOVES
        and _same_day(before, event)
    )


UNTITLED_VERBS = {"task_blocked": "hit a wall"}
"""A task move's verb whose object was the title, said without it in the reader's history
(BF4): "🧱 hit a wall — no API key", where "hit a wall on" would dangle. The Stream keeps the
verb whole, its ``#n`` the object (``hit a wall on #2``)."""


def untitled(text: str, title: str) -> str | None:
    """A task move's ``text`` without the task's ``title`` it begins with: its note
    (``" — fixed"``), its why (``" (session pruned)"``) or nothing (``""``); ``None`` when it does
    not begin with the title (one written under an earlier title), which is then said whole."""
    if not title or not text.startswith(title):
        return None
    rest = text[len(title) :]
    return rest if not rest or rest.startswith((" — ", " (")) else None


def stream_line(
    event: TeamEvent,
    roles: dict[str, str],
    names: Mapping[str, str] | None = None,
    statuses: Mapping[str, str] | None = None,
    *,
    fold: StreamFold = UNFOLDED,
    quiet: bool = False,
) -> Content:
    """One Stream line (B2), on one row: its time, then a chip for the agent, one for the kind,
    and — for a line about a task — one for that task's status now, then the text. The chips
    are :func:`chip_style`'s, in the active theme's colours; the status chip in the muted tone,
    never bold (BF3: it says the task's status now, not when the line was written). ``fold`` is
    what it leaves out as drawn (:class:`StreamFold`): a line that continues its author's run
    leaves the agent's chip blank, its width kept (feedback 2 B2); a past day's later lines,
    the date (BF2); a task's earlier lines, the chip (BF3); an added task, its role (BF5); a
    run's later task moves, the title, a ``#n`` chip in its place (BF4). Unfolded, it is the
    whole line, which the filter reads (:func:`stream_filter_text`). ``quiet``: silence mode
    (OA2), the kind's chip with its words and no needs-you mark."""
    emoji, name, _terminal_style = watch._who(event, roles, names)
    verb_emoji, verb = watch._KIND_VERB.get(event.kind, ("•", event.kind))
    when = event.created_at
    stamp = watch.clock(when)
    if fold.date:
        # The time is the stamp's last word (event_time.stamp), today's its only one: one clock.
        hours = stamp.rpartition(" ")[2]
        stamp = " " * (cell_len(stamp) - cell_len(hours)) + hours
    parts: list[str | tuple[str, str]] = [(f"{stamp} ", "dim")]
    author = f" {emoji} {name} "
    parts.append(
        " " * cell_len(author) if fold.author else (author, author_chip_style(event, roles))
    )
    parts.append(" ")
    if verb_emoji == needs_model.MARK and quiet:
        parts.append((f" {verb} ", chip_style("bold")))  # silence mode (OA2): no mark
    elif verb_emoji == needs_model.MARK:
        # The needs-you dot in its own ink on the chip (OA3), the words in the chip's.
        parts.append((" ", chip_style("bold")))
        parts.append((verb_emoji, f"${NEEDS_YOU_VARIABLE} on ${CHIP_VARIABLE}"))
        parts.append((f" {verb} ", chip_style("bold")))
    else:
        parts.append((f" {verb_emoji} {verb} ", chip_style("bold")))
    status = None if fold.status else (statuses or {}).get(event.task_id or "")
    if status is not None:
        glyph, _style, _meaning = STATUS_ICONS.get(status, ("?", "dim", ""))
        parts.append(" ")
        parts.append((f" {glyph} {status} ", chip_style("dim")))
    text = watch.one_row(watch.shown_text(event))
    head = fold.title
    rest = None if head is None else untitled(text, watch.one_row(head[1]))
    parts.append(" ")
    if head is None or rest is None:
        parts.append(text)
    else:
        # The task's number in the title's place, in the neutral chip, never beside the title
        # (the B3 audit's relax principle, item 3): the run's first line said the title.
        parts.append((f" #{head[0]} ", chip_style("")))
        parts.append(rest)
    if event.to_role and not fold.to_role:
        # The theme's warning, readable: the terminal palette's yellow was 1.96:1 to 2.69:1 on
        # the light themes (#99's review). A terminal theme's is its own ANSI yellow, as before.
        parts.append((f" → {event.to_role}", f"italic ${CHIP_INK_PREFIX}warning"))
    return Content.assemble(*parts)


def _same_day(before: TeamEvent, event: TeamEvent) -> bool:
    """Whether two Stream lines were written on one local day, as their times are dated."""
    return before.created_at.astimezone().date() == event.created_at.astimezone().date()


def _a_past_day(event: TeamEvent) -> bool:
    """Whether a Stream line's time is dated: one not written today, whose stamp is its date
    and then its time (``watch.clock``, ``event_time.stamp``); today's is the time alone."""
    return " " in watch.clock(event.created_at)


def stream_filter_text(
    event: TeamEvent,
    roles: dict[str, str],
    names: Mapping[str, str] | None = None,
    statuses: Mapping[str, str] | None = None,
    *,
    quiet: bool = False,
) -> str:
    """What the Stream's ``/`` filter reads of a line (BF1): the WHOLE line, built unfolded, its
    time (a past day's date with it), its author, its kind, its task's status, its text and
    who it is for, whatever the line as drawn leaves out. The Stream draws a folded line
    (:func:`stream_line`'s ``fold``: B2's runs, and the B3 folds after it), and never filters
    on it: a part a fold hides would hide the line from ``/`` (the B3 audit's shared risk).
    Plain text, case-folded by the caller; built only while a filter is set. ``quiet``: in
    silence mode (OA2), as the line is drawn then, with no needs-you mark to find."""
    return stream_line(event, roles, names, statuses, quiet=quiet).plain


def board_help(*, standalone: bool = False, mark_style: str = NEEDS_YOU_FALLBACK) -> Text:
    """The board's keys, what a human does here, and the icon legend, for a help screen;
    ``standalone`` for ``board -w``'s, which has no left pane beside it. ``mark_style``: the
    needs-you mark's, as the board draws it (``theme.needs_you_style``)."""
    text = Text()
    for key, what in board_keys():
        text.append(f"  {key:<11}", style="bold cyan")
        text.append(f" {what}\n")
    text.append("\n  what to do here\n", style="bold")
    for key, what in WHAT_TO_DO_ALONE if standalone else WHAT_TO_DO_HERE:
        if key.startswith(needs_model.MARK):  # the dot in its own ink, never bold
            text.append("  ")
            text.append(needs_model.MARK, style=mark_style)
            text.append(f"{key.removeprefix(needs_model.MARK):<10}", style="bold cyan")
        else:
            text.append(f"  {key:<11}", style="bold cyan")
        text.append(f" {what}\n")
    text.append("\n  task icons\n", style="bold")
    for state, (glyph, style, meaning) in STATUS_ICONS.items():
        text.append("  ")
        text.append(glyph + " " * max(0, ICON_CELLS - cell_len(glyph)), style=style)
        text.append(f"  {meaning}", style="dim" if state == "dropped" else "")
        text.append("\n")
    return text


def click_key(widget: Widget) -> str | None:
    """The key that does what a click on ``widget`` does (B2: every click has a key): its
    ``board_key``, a line's grow key (:data:`DIVIDER_KEYS`), or ``None`` for one with none."""
    key = getattr(widget, "board_key", None)
    if isinstance(key, str):
        return key
    if isinstance(widget, Divider) and widget.id in DIVIDER_KEYS:
        return DIVIDER_KEYS[widget.id][1]
    return None


class StreamList(OptionList):
    """The Stream's lines: a click shows a line's detail, as Enter does.

    A line's chips name the theme's variables (:func:`chip_style`), which Textual resolves as
    it draws the line; OptionList (textual 8.2.8) keeps each line it drew, keyed by the line,
    its own style and its padding, so a theme switch must let them go (#99)."""

    board_key: ClassVar[str] = "enter"

    def notify_style_update(self) -> None:
        """A theme switch: every line drawn again, in the new theme's chips. The keyboard's row
        has one style in two themes of one primary (solarized-dark and -light), and there it
        kept the old theme's chips (#99's tester)."""
        self._option_render_cache.clear()
        super().notify_style_update()

    def _get_option_render(self, option: Option, style: Style) -> list[Strip]:
        """The keyboard's row as one bar, as the sidebar's is: a chip's ground broke the bar
        into pieces (#99's tester), so the row is drawn as plain text, in black or white,
        whichever reads on the bar (Textual's own ink was 2.36:1 on gruvbox's). A terminal
        theme keeps Textual's pair: its colours are the terminal's. Every other line as
        OptionList draws it."""
        index = self._option_to_index.get(option)
        if index is None or index != self.highlighted or not isinstance(option.prompt, Content):
            return super()._get_option_render(option, style)
        ground = style.background
        if ground is not None and ground.ansi is None:
            style += Style(foreground=text_on(ground))
        padding = self.get_component_styles("option-list--option").padding
        width = self.scrollable_content_region.width - self._get_left_gutter_width()
        bar: Visual = Content(option.prompt.plain)
        if padding:
            bar = Padding(bar, padding)
        strips = bar.to_strips(self, bar, width, None, style)
        return [
            strip.extend_cell_length(width, style.rich_style).apply_meta({"option": index})
            for strip in strips
        ]


class SearchField(Input, can_focus=False):
    """The Stream's filter: ``/`` opens it, as a click on it does. Focusable only while open:
    hidden, Textual's first focus would take it (``focusable`` reads visibility, not display)."""

    board_key: ClassVar[str] = "slash"


class PickableTable(DataTable[Text]):
    """A DataTable that reports real mouse picks on data rows.

    ``DataTable._on_click`` stops the event inside the widget for data cells
    (textual 8.2.8, ``_data_table.py`` ``_on_click``), so a handler on an
    ancestor never sees a row click — while the header/blank clicks that DO
    bubble aren't row picks at all. The only place that sees exactly the right
    events is the widget's own click path: post ``RowPicked`` keyed off the
    click's own ``style.meta`` (``row >= 0`` — headers are ``row == -1`` and
    blank space carries no meta; ``out_of_bounds`` clicks past the last column
    stay accepted for a row cursor, exactly as the widget itself accepts them).

    Deliberately NO ``super()._on_click`` call: textual dispatches ``_on_click``
    once per class in the MRO (``message_pump._get_dispatch_methods`` walks
    ``__mro__``), so ``DataTable._on_click`` runs after this handler anyway.
    Calling it explicitly would run it twice per click — a double cursor move
    plus a spurious ``RowSelected`` from the second pass, which finds the cursor
    already on the clicked cell. Reading the row from the event meta (not the
    cursor) keeps this correct in either dispatch order.

    Rebuilds never pass through here, so a rebuild can never touch the detail
    pane; ``RowSelected`` stays for Enter.
    """

    board_key: ClassVar[str] = "enter"
    """A click on a row does what Enter does: a heading folds, a task opens in the reader."""

    class RowPicked(Message):
        def __init__(self, row_key: Any) -> None:
            self.row_key = row_key
            super().__init__()

    class Resized(Message):
        """The table's width changed (a terminal, a dragged line): titles refit to it."""

    def on_resize(self, event: events.Resize) -> None:
        self.post_message(self.Resized())

    async def _on_click(self, event: events.Click) -> None:
        meta = event.style.meta
        row = meta.get("row", -1)
        if row < 0:  # header click, or blank space with no row meta
            return
        if self.cursor_type != "row" and meta.get("out_of_bounds", False):
            return  # mirror DataTable's own out-of-bounds guard
        if self.show_cursor and Coordinate(row, meta.get("column", 0)) == self.cursor_coordinate:
            # DataTable selects a click on the cell under the cursor itself (RowSelected): a
            # pick here as well folded a heading twice, and so not at all (review of #573).
            return
        try:
            key = self.coordinate_to_cell_key(Coordinate(row, 0)).row_key
        except Exception:  # click raced a rebuild; the row is gone
            return
        self.post_message(self.RowPicked(key))


class TeamBlock(Static):
    """The team block: as tall as its lines, up to :attr:`AUTO_ROWS` — until a drag says otherwise.

    The cap was the stylesheet's ``max-height: 10``; the column now writes the
    block's ``max-height`` as the room the tasks leave it (:class:`BoardColumn`),
    so a dragged height may go past ten rows. Capping the AUTO height here keeps
    the undragged block what it was — Textual asks for the content height only
    when the height is ``auto`` — and a height the divider set is the user's.
    """

    AUTO_ROWS: ClassVar[int] = 8
    """Content rows an undragged block shows: ten rows less its border."""
    STOPS: ClassVar[str] = "stops"
    """What *Stop now* in a line carries in its style: whose it is."""
    STARTS: ClassVar[str] = "starts"
    """The same, of *Start again* (its key is ``s``)."""
    BOARDS: ClassVar[str] = "boards"
    """The same, of *Board* (its key is ``m``)."""
    board_key: ClassVar[str] = "x"

    class StopNow(Message):
        """*Stop now* was clicked on ``manager``'s line."""

        def __init__(self, manager: str) -> None:
            super().__init__()
            self.manager = manager

    class StartIt(Message):
        """*Start again* was clicked on ``manager``'s line."""

        def __init__(self, manager: str) -> None:
            super().__init__()
            self.manager = manager

    class OpenBoard(Message):
        """*Board* was clicked on ``manager``'s line."""

        def __init__(self, manager: str) -> None:
            super().__init__()
            self.manager = manager

    def on_click(self, event: events.Click) -> None:
        meta = event.style.meta
        asks = {self.STOPS: self.StopNow, self.STARTS: self.StartIt, self.BOARDS: self.OpenBoard}
        for key, asked in asks.items():
            if isinstance(manager := meta.get(key), str):
                self.post_message(asked(manager))

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return min(super().get_content_height(container, viewport, width), self.AUTO_ROWS)


def gone_words(running: int, room: int) -> str:
    """``◌ gone, 2 agents run on``, of a manager that has ended, in as many words as fit."""
    agent, run = ("agent", "runs") if running == 1 else ("agents", "run")
    left = f"{running} {run} on"  # that they do outlasts the word: it is what there is to stop
    said = (f"gone, {running} {agent} {run} on", f"gone, {left}", left)
    whole = (f"{icons.EXITED_ICON} {words}" for words in said)
    return next((words for words in whole if cell_len(words) <= room), f"{icons.EXITED_ICON} gone")


LOST_MARK = "✗"
"""The sidebar's mark of a lost agent (``sidebar.STATE_CHIP``)."""


def lost_words(running: int, room: int) -> str:
    """``✗ lost, 2 agents run on``, of a manager whose window is gone, in as many words as fit."""
    whole = f"{LOST_MARK} lost"
    if not running:
        return whole
    agent, run = ("agent", "runs") if running == 1 else ("agents", "run")
    forms = (f"{whole}, {running} {agent} {run} on", f"{whole}, {running} {run} on")
    return next((words for words in forms if cell_len(words) <= room), whole)


def ended_words(
    seat: ManagerSeat, running: int, room: int
) -> tuple[str, tuple[tuple[str, str], ...]]:
    """What the line of a manager that is not running says and offers, in as many words as fit:
    its state, and what can be done, each by what its words carry (:class:`TeamBlock`). *Start
    again* and its board, and between them *Stop now* where its agents run on, or *Remove* where
    none does and its row is still in the sidebar (``ManagerSeat.stops``). None of these
    gives way: how it is says less instead, down to its mark."""
    acts = [(TeamBlock.STARTS, "Start again"), (TeamBlock.BOARDS, "Board")]
    if seat.stops is not None:
        acts.insert(1, (TeamBlock.STOPS, seat.stops))
    short = [(asks, words.split()[0]) for asks, words in acts]
    mark = LOST_MARK if seat.lost else icons.EXITED_ICON

    def said_beside(form: list[tuple[str, str]]) -> str | None:
        """How it is, in what ``form`` leaves of the line; ``None`` where not even its mark fits."""
        fits = room - sum(len("  x ") + len(words) for _, words in form)
        if seat.gone:
            said = [gone_words(running, fits)]
        else:
            ended = [f"{mark} not running", f"{mark} ended"]
            said = [lost_words(running, fits)] if seat.lost else ended
        return next((words for words in (*said, mark) if cell_len(words) <= fits), None)

    whole = said_beside(acts)
    # How it is, and that agents of it run on, are worth more than the second words of what can
    # be done.
    if whole is not None and whole not in (mark, f"{mark} gone", f"{mark} ended"):
        return whole, tuple(acts)
    return said_beside(short) or mark, tuple(short)


def _number_cell(task: TeamTask) -> Text:
    """The task's number on its board; its id's tail, dimmed, for a task that has none."""
    if task.number is not None:
        return Text(str(task.number))
    return Text(task.id[-8:], style="dim")


class BoardHelp(ModalScreen[None]):
    """``aisquare board -w``'s keys and the task icons; Esc, q or ? closes.

    The fleet UI's own help screen prints the same :func:`board_help` under its
    "Board" section; ``extra`` is the hosting app's keys (a theme picker, quit).
    """

    CSS = """
    BoardHelp { align: center middle; }
    #boardhelpbox { width: 72; height: auto; max-height: 90%; border: heavy $accent;
                    background: $surface; padding: 1 2; }
    #boardhelpbox Static { height: auto; }
    """
    BINDINGS: ClassVar = [
        ("escape", "close_help", "close"),
        ("q", "close_help", "close"),
        ("question_mark", "close_help", "close"),
    ]

    def __init__(
        self, extra: tuple[tuple[str, str], ...] = (), *, standalone: bool = False
    ) -> None:
        super().__init__()
        self._extra = extra
        self._standalone = standalone

    def compose(self) -> ComposeResult:
        text = Text("Board — keys\n\n", style="bold")  # no command to type (R13)
        text.append_text(
            board_help(standalone=self._standalone, mark_style=needs_you_style(self.app))
        )
        if self._extra:
            text.append("\n")
            for key, what in self._extra:
                text.append(f"  {key:<11}", style="bold cyan")
                text.append(f" {what}\n")
        text.append("\nEsc closes this", style="dim")
        with VerticalScroll(id="boardhelpbox"):
            yield Static(text)

    def action_close_help(self) -> None:
        self.dismiss(None)


class BoardColumn(Vertical):
    """The board column: the team block over the tasks, and the line between them.

    The column keeps the team block's ceiling — its height less the line and
    the rows the tasks must keep — as the block's ``max-height`` whenever its
    own height changes: the panel resizing, or the detail pane's line moving.
    Textual then clamps the block on every layout pass, as ``app.Panes`` does
    for the navigator.
    """

    def on_resize(self, event: events.Resize) -> None:
        if event.size.height <= 0:
            return  # behind a hidden tab: nothing to fit, and the next show resizes
        for panel in self.ancestors:
            if isinstance(panel, BoardPanel):
                panel._keep_alone()  # a width its line set: noted, or cleared while alone
                break
        sessions = self.query_children("#sessions").first()
        tasks = self.query_children("#tasks").first()
        floor = floor_of(sessions, "height")
        sessions.styles.max_height = max(floor, event.size.height - 1 - floor_of(tasks, "height"))


class BoardPanel(Vertical):
    """Sessions, tasks, the live feed and a detail pane for one project's board.

    ``project`` may be ``None``: the board then resolves from the process cwd
    on every read, which is what ``board -w`` does when its own resolution
    failed at start. ``interval`` is the refresh period in seconds.

    Three lines resize it, each a :class:`Divider` that finds its target among
    its own siblings — the fleet UI mounts a board per project at once, and the
    ids repeat: the column beside the feed, the detail pane below everything,
    and the team block over the tasks (:class:`BoardColumn`). The panel keeps
    the first two ceilings current from its own size, so the feed and the
    board above the detail pane keep their stylesheet minimums whatever the
    drag or the terminal does.
    """

    DEFAULT_CSS = """
    BoardPanel { height: 1fr; }
    BoardPanel #board-main { height: 1fr; min-height: 8; }
    BoardPanel #board-side { width: 58; min-width: 32; }
    BoardPanel #board-side.alone { width: 1fr; }
    BoardPanel #board-side.collapsed { display: none; }
    BoardPanel #side-divider.collapsed { display: none; }
    /* One border colour for the board's resting panes (#99): the Stream's was $secondary
       (rlx's lime) and the detail's $warning. Select mode and the reader keep their own.
       A title takes its border's colour unless told: each is its tone as text, which reads
       (the detail's $primary title was 2.61:1 in rlx, 1.91:1 in flexoki: #99's tester). */
    BoardPanel #sessions, BoardPanel #tasks, BoardPanel #feed, BoardPanel #detailwrap {
        border-title-color: $text-primary; border-subtitle-color: $text-primary; }
    BoardPanel #feedtext { border-title-color: $text-success; }
    BoardPanel #reader { border-title-color: $text-accent; }
    BoardPanel #sessions { height: auto; min-height: 3; border: round $primary;
                           padding: 0 1; text-wrap: nowrap; text-overflow: ellipsis; }
    BoardPanel #tasks { height: 1fr; min-height: 4; border: round $primary; }
    BoardPanel #feedpane { width: 1fr; min-width: 32; }
    BoardPanel #feedpane.collapsed { display: none; }
    BoardPanel #feed { height: 1fr; border: round $primary;
                       text-wrap: nowrap; text-overflow: ellipsis; }
    BoardPanel #feed.hidden { display: none; }
    BoardPanel #stream-search { display: none; height: 1; border: none; padding: 0 1; }
    BoardPanel #feedpane.searching #stream-search { display: block; }
    BoardPanel #feedtext { height: 1fr; border: round $success; display: none;
                           padding: 0 1; }
    BoardPanel #feedtext.active { display: block; }
    BoardPanel #feedstatic { min-height: 100%; }
    BoardPanel #detailwrap { height: 8; min-height: 3; border: heavy $primary;
                             padding: 0 1; }
    BoardPanel #reader { display: none; height: 1fr; border: heavy $accent; padding: 0 1; }
    BoardPanel.reading #reader { display: block; }
    BoardPanel.reading #board-main, BoardPanel.reading #detail-divider,
    BoardPanel.reading #detailwrap { display: none; }
    """
    # The footer shows five (b d a o /), in words short enough that asq's footer and
    # ``board -w``'s fit 90 columns (B1 #9); ``f``, ``v``, ``r``, ``c`` and Esc are on the ?
    # screen (``BOARD_KEYS``), and ``c`` is named by the feed's title in select mode, the one
    # time it copies anything.
    BINDINGS: ClassVar = [
        Binding("b", "toggle_board", "tasks"),
        Binding("d", "toggle_done", "done"),
        Binding("f", "fold_group", "fold", show=False),
        Binding("a", "toggle_autoscroll", "autoscroll"),
        Binding("v", "toggle_select", "select", show=False),
        Binding("o", "open_transcript", "transcript"),
        Binding("slash", "search", "search", key_display="/"),
        *(
            Binding(str(n), f"lane_item({n - 1})", f"needs you {n}", show=False)
            for n in range(1, 10)
        ),
        Binding("escape", "back", "back", show=False),
        *(
            Binding(key, f"resize('{line}', {sign})", "resize", show=False)
            for line, keys in DIVIDER_KEYS.items()
            for key, sign in zip(keys, (-1, 1), strict=True)
        ),
        Binding("equals_sign", "reset_sizes", "sizes back", show=False),
        Binding("r", "refresh_now", "refresh", show=False),
        Binding("c", "copy_selection", "copy", show=False),
        Binding("e", "wrapped(True)", "read what wrapped up", show=False),
        Binding("h", "wrapped(False)", "hide what wrapped up", show=False),
        Binding("x", "stop_gone", "stop what a gone manager left", show=False),
        Binding("s", "start_stopped", "start a stopped manager again", show=False),
        Binding("m", "open_stopped", "a stopped manager's board", show=False),
    ]

    FEED_LIMIT: ClassVar[int] = 2000
    """Feed lines kept before the oldest are dropped.

    The panel outlives every tab switch, so the feed is the one structure here
    that only grows: ``_events_by_id``, ``_feed_order`` and the OptionList all
    gain a row per event for the life of the app. 2000 lines is ~5x the first
    fetch (``board_read(events=400)``) — deep enough that scrolling back has
    somewhere to go, bounded enough that a week-long session cannot swell.
    """

    class Refreshed(Message):
        """A refresh landed; ``project`` is the board it read."""

        def __init__(self, project: ProjectInfo) -> None:
            self.project = project
            super().__init__()

    class AgentWanted(Message):
        """A lane row or a count was pressed: the agent it names, by its label on ``project_id``'s
        board. The fleet UI selects that agent's row, where its pane is answered."""

        def __init__(self, project_id: str, label: str) -> None:
            self.project_id = project_id
            self.label = label
            super().__init__()

    def __init__(
        self,
        project: ProjectInfo | None,
        *,
        interval: float = 2.0,
        id: str | None = None,
        standalone: bool = False,
        manager: ManagerSeat | None = None,
    ) -> None:
        super().__init__(id=id)
        self.project = project
        self.interval = interval
        self.manager = manager
        """Whose board it is, in a project of several managers: that one's tasks, agents and
        news alone."""
        self.session_beside = True
        """Whether that manager's session is on a Manager tab beside this board, to be talked to
        (:meth:`show_manager`)."""
        self.managers: tuple[ManagerSeat, ...] = ()
        """The project's managers while this is the board they share (:meth:`share`)."""
        self._wrapped: Sequence[Ended] = ()
        """The project's managers that have wrapped up, the newest first (:meth:`_read_wrapped`)."""
        self._put_away: set[int] = set()
        """Those whose line a person hid, by the number of its board line."""
        self._wrapped_due = True
        """Whether the next refresh reads :attr:`_wrapped`, whatever its events say."""
        self.standalone = standalone
        self._says_whose = False
        """Hosted by ``board -w``, not asq: no Manager tab to point at and no left pane to select
        an agent in, so a lane row or a count shows what it counts here (B1 #8, #10)."""
        self._events_by_id: dict[str, TeamEvent] = {}
        self._feed_order: list[str] = []
        self._icons_drawn = icons.drawn()
        """The set of marks (IC1) the Stream's lines were built in: a switch builds them again."""
        self._follows: set[str] = set()
        """The Stream lines drawn without their author: each continues the run of the line shown
        above it (``watch.same_author_run``, feedback 2 B2)."""
        self._day_starts: set[str] = set()
        """The Stream lines that began their day among the lines shown as they came in: a past
        day's date is drawn on these alone (BF2), and on the line at the top of the view
        (:attr:`_top`). The line the cap leaves first is the top line wherever it can be seen,
        so the top-line rule dates it when the day's first line goes."""
        self._top: str | None = None
        """The Stream line at the top of the view: dated when it is a past day's, so a view
        scrolled to the middle of a day still says which (BF2)."""
        self._latest: dict[str, str] = {}
        """Each task's latest line among the lines shown: the one line that draws its status
        chip (BF3)."""
        self._task_follows: set[str] = set()
        """The Stream lines that continue a run of one task's moves (:func:`same_task_run`):
        drawn with the task's ``#n`` in its title's place (BF4)."""
        self._heads: dict[str, tuple[int | None, str]] = {}
        """Each task's number and title the board read, those of tasks it did not read among
        them (``BoardRead.heads``): what a run's later lines say in a title's place (BF4)."""
        self._tasks_by_id: dict[str, TeamTask] = {}
        self._roles: dict[str, str] = {}
        self._names: dict[str, str] = {}
        """Each session's name as asq's left pane gives its agent (``cli.board_names``, #140): *Kid
        1* for ``coder-1`` where the person calls coders that (NT1)."""
        self._fleet_labels: dict[str, str] = {}
        """Each session's fleet row's label, live or ended (``team.fleet_labels``), the last
        refresh's."""
        self._statuses: dict[str, str] = {}
        self._last_seq = 0
        self._terminal_by_task: dict[str, TeamEvent] = {}
        self._terminal_fetched = False
        self.agents: list[FleetAgentStatus] | None = None
        """The project's fleet rows as the fleet derived them, the last frame's
        (:meth:`show_agents`); ``None`` before one came. What the lane's agents are read off."""
        self._bell = needs_model.Bell()
        """What ``board -w``'s bell has seen of each agent (``needs.Bell``)."""
        self._select_mode = False
        self.pane = WORK
        """Which half shows while the panel is narrower than :data:`WIDE_FROM`."""
        self.folds: set[str] = set(DEFAULT_FOLDS)
        """Work's folded groups, by key (:data:`WORK_GROUPS`)."""
        self._work_hidden = False
        """``b`` hid the Work column while the panel is wide (B1's ``b``)."""
        self._side_width: Any = None
        """Work's width beside the Stream as its line set it (a drag's, a key's, or the one the
        line remembered and restored), ``None`` for the stylesheet's: kept while Work has the
        column to itself, and put back when the Stream returns (review of #573)."""
        self._sessions: dict[str, TeamSession] = {}
        self._switches: dict[str, str] = {}
        """The ``fleet switch`` of each limited session the last refresh read, by its id."""
        self._standing: frozenset[str] = frozenset()
        """The sessions on standby, as the last read found them in the store
        (``team.BoardRead.standing``): the team block takes off those its fleet rows read gone."""
        self._labels: Mapping[int, str] = {}
        self._labels_asked_at: float | None = None
        self._all_tasks: list[TeamTask] = []
        self._archive_counts: dict[str, int] = {}
        """How many tasks are done, and dropped, as the last refresh counted them (#44)."""
        self._closed_read = True
        """Whether the last refresh read the done archive's tasks: only while Done is unfolded
        (#44). While it holds none, the Done heading counts :attr:`_archive_counts`."""
        self._reader_authors: set[str] = set()
        """The sessions the open reader's history names: read with the board's while it is
        open, so it names each as the board does (#44)."""
        self._not_on_board: set[str] = set()
        """Sessions asked for on demand that the board does not have (another board's, one
        deleted): asked once, not at every pick (review of #44, n1)."""
        self._read_project: ProjectInfo | None = project
        """The board the last refresh read: ``project``, or the one it resolved to."""
        self.needs = NeedsYou()
        """What the strip shows, from the last refresh (:func:`needs_you`)."""
        # Display ▸ *Follow the board's live feed* (``[ui] board_autoscroll``, R17) says how it
        # opens, in asq and in ``board -w``; ``a`` toggles it from there.
        self.autoscroll = settings_service.ui_settings().board_autoscroll
        self._following = True
        """The feed shows its last line: scrolled up, new lines wait below it (B1 #11)."""
        self.unseen = 0
        """Feed lines that came in below the view while it was not following: the ``↓ N new``
        marker under the feed."""
        self._catch_up = False
        """The Stream followed its last line while out of sight: it scrolls there on showing."""
        self._unseen_since: datetime | None = None
        """When the first of :attr:`unseen` was written: the marker's "since"."""
        self.stream_filter = ""
        """What ``/`` filters the Stream by (case-insensitive, over the whole line, whatever the
        line as drawn leaves out: :func:`stream_filter_text`)."""
        self._view_saver: Autosave | None = None
        """The debounced save of this project's view (:data:`VIEW_KEY`); ``None`` with no
        project to keep it for."""
        self.lane: list[tuple[str, str]] = []
        """The needs-you lane's items in order, each (kind, task id or agent label)."""
        self.detail_text = ""
        """The plain text of the detail pane (what a test reads)."""
        self.reader_text = ""
        """The plain text of the reader, while a task is open in it (what a test reads)."""
        self._reading: str | None = None
        """The task the reader shows, by id; ``None`` while it is closed."""
        self._reader_history: Sequence[TeamEvent] | None = None
        """The history the reader shows (``None``: still reading it), kept to draw it again in a
        new theme's inks (:meth:`_recolour`)."""
        self._detail_event: TeamEvent | None = None
        """The Stream line the detail pane shows, if it shows one, kept as the reader's is."""
        self.detail_moment: tuple[str | None, datetime] | None = None
        """(author session id, timestamp) of the selected item, for the transcript jump."""

    def compose(self) -> ComposeResult:
        yield NeedsYouLane(id="needs-you-lane")
        yield WrappedLine(id="wrapped-line")
        yield BoardSwitch(id="board-switch")
        with Horizontal(id="board-main"):
            with BoardColumn(id="board-side"):
                yield TeamBlock(id="sessions")
                yield Divider(
                    "#sessions",
                    orientation="horizontal",
                    state_key=TEAM_HEIGHT_KEY,
                    what="the board's team height",
                    id="team-divider",
                )
                yield PickableTable(id="tasks", cursor_type="row")
            yield Divider(
                "#board-side",
                state_key=COLUMN_WIDTH_KEY,
                what="the board column's width",
                id="side-divider",
            )
            with Vertical(id="feedpane"):
                yield SearchField(
                    placeholder="filter the stream — Enter keeps it, Esc clears it",
                    id="stream-search",
                )
                yield StreamList(id="feed")
                with VerticalScroll(id="feedtext"):
                    yield Static(id="feedstatic")
        yield Divider(
            "#detailwrap",
            orientation="horizontal",
            side="after",
            state_key=DETAIL_HEIGHT_KEY,
            what="the board's detail height",
            id="detail-divider",
        )
        with VerticalScroll(id="detailwrap"):
            yield Static(id="detail")
        with VerticalScroll(id="reader"):
            yield Static(id="reader-text")

    def on_mount(self) -> None:
        table = self.query_one("#tasks", DataTable)
        table.add_columns(*TASK_COLUMNS)
        table.border_title = "tasks"
        self._title_team()
        feed = self.query_one("#feed", OptionList)
        feed.border_title = self._feed_title()
        self.watch(feed, "scroll_y", self._feed_scrolled, init=False)
        self.query_one("#detailwrap", VerticalScroll).border_title = "detail — click a stream line"
        self._restore_view()
        self.refresh_data()
        self.set_interval(self.interval, self._tick)
        # Before the blocks below draw again: they say these names.
        names.follow(self, self._name_sessions_again)
        # Doing's and done's icons are worked out from the theme (BF11): drawn again as it
        # changes, as a person browses themes, not at the next tick.
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._rework())
        # The needs-you mark is in its theme's ink: a theme change draws the team block and
        # the lane again (OA3).
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._recolour())

    def _title_team(self) -> None:
        title = "managers" if self.managers else "team"
        self.query_one("#sessions", Static).border_title = title

    def _rework(self) -> None:
        """Work again, from the tasks it last showed: its icons in the active theme's styles."""
        if self.is_mounted:
            self._refresh_tasks(self._all_tasks)

    def _recolour(self) -> None:
        """The team block, the lane and select mode's frozen feed in the theme now, from what
        the panel holds (the frozen feed's lines as they were frozen); and the reader and a
        Stream line's detail, whose authors are in their roles' inks (BF13), where they stand."""
        self._title_team()
        self._paint_team()
        self._show_lane()
        if self._select_mode:
            self._paint_select_text()
        else:
            self._restream_if_switched()
        task = self._tasks_by_id.get(self._reading or "")
        if task is not None:
            self._render_reader(task, self._reader_history)
        if self._detail_event is not None:
            self.query_one("#detail", Static).update(self._event_detail(self._detail_event))

    def _restream_if_switched(self) -> None:
        """Every Stream line again in the set of marks drawn now (IC1), if it is not the one they
        were built in: its author's icon. A theme alone needs none of this: a line's inks are
        the theme's variables. Select mode's frozen copy is painted afresh as it is."""
        if self._icons_drawn == icons.drawn():
            return
        self._icons_drawn = icons.drawn()
        feed = self.query_one("#feed", OptionList)
        for event_id in self._feed_order:
            with contextlib.suppress(OptionDoesNotExist):  # filtered out of the Stream
                feed.replace_option_prompt(
                    event_id, self._stream_prompt(self._events_by_id[event_id])
                )

    def _view(self) -> dict[str, object]:
        view: dict[str, object] = {
            "folds": sorted(self.folds),
            "filter": self.stream_filter,
            "pane": self.pane,
        }
        return view | ({"put_away": sorted(self._put_away)} if self._put_away else {})

    def _restore_view(self) -> None:
        """This project's folds, filter and narrow half, as it last left them (B2). A value
        that is not one of them is ignored, never an error: the file is the user's too."""
        if self.project is None:
            return
        key = VIEW_KEY + self.project.id
        saved = read_state().get(key)
        if isinstance(saved, dict):
            folds = saved.get("folds")
            if isinstance(folds, list):
                known = {group for group, _heading, _statuses in WORK_GROUPS}
                self.folds = {str(group) for group in folds if group in known}
            if isinstance(saved.get("filter"), str):
                self.stream_filter = saved["filter"]
            if saved.get("pane") in (WORK, STREAM):
                self.pane = saved["pane"]
            if isinstance(saved.get("put_away"), list):
                self._put_away = {seq for seq in saved["put_away"] if isinstance(seq, int)}
        self._view_saver = Autosave(
            self, key, what="the board's folds and filter", initial=self._view()
        )

    def _remember_view(self) -> None:
        """Save the view when it changed: a resize lays the board out again and writes nothing."""
        view = self._view()
        if self._view_saver is not None and view != self._view_saver.latest:
            self._view_saver.remember(view)

    @while_running
    def _tick(self) -> None:
        """The polled read — skipped while the panel is off screen.

        The fleet UI keeps a ``ProjectView`` per project ever selected, so an
        ungated timer means N store reads every ``interval`` seconds for the
        life of the app, N-1 of them behind ``display: none``. What skipping
        costs: a hidden panel's data is stale, so :meth:`on_show` re-reads the
        moment the tab comes back (as ``TerminalPane`` does for its frames).
        """
        if self.is_on_screen:
            self.refresh_data()

    def on_show(self) -> None:
        """A hidden tab came back: catch up on what the skipped ticks missed, and take the keys
        when the person came here by its tab."""
        self.refresh_data()
        self._take_the_keys()

    def _take_the_keys(self) -> None:
        """Focus the board, so its keys answer at once (B1 #1).

        Opened from its tab, the focus stayed on the tab row, outside the panel, and ``d``,
        ``b`` or ``a`` did nothing until a click inside it. Taken only from the tabs this panel
        sits in (their row, or the pane just hidden) or from nothing: a board shown because
        the sidebar moved to its project leaves the focus in the sidebar.
        """
        focused = self.app.focused
        if focused is not None:
            if self in focused.ancestors_with_self and focused in self.screen.focus_chain:
                return  # on something of the board's that shows: the keys are here
            tabs = next((node for node in self.ancestors if isinstance(node, TabbedContent)), None)
            if tabs is None or tabs not in focused.ancestors:
                return
        self.takes_keys().focus()

    def takes_keys(self) -> Widget:
        """What takes the focus in the panel: the tasks, else the feed as it shows."""
        if not self.query_one("#board-side").has_class("collapsed"):
            return self.query_one("#tasks")
        return self._feed_shown()

    def _feed_shown(self) -> Widget:
        """The feed as it shows: the live list, or its frozen text in select mode."""
        feed = self.query_one("#feed")
        return self.query_one("#feedtext") if feed.has_class("hidden") else feed

    # --- data ---------------------------------------------------------------------

    def refresh_data(self) -> None:
        """Re-read the board; keep the last frame when the store is briefly busy.

        The captain's audit is left out of the feed, first read and every tick, as
        ``aisquare board`` leaves it out (``team.CAPTAIN_AUDIT_KINDS``; review of #240,
        finding 11): ``aisquare captain log`` reads it.
        """
        # Paged (#44): the open tasks, the done archive only while it is unfolded, and the
        # sessions something here shows, not every task and session the board ever had. The
        # Stream's lines name the rest: their authors and their tasks' statuses are asked for.
        closed = "done" not in self.folds
        try:
            read = team_service.board_read(
                events=400 if self._last_seq == 0 else 200,
                since_seq=self._last_seq or None,
                project=self.project,
                exclude_kinds=team_service.CAPTAIN_AUDIT_KINDS,
                closed=closed,
                sessions=self._shown_sessions(),
                task_ids={e.task_id for e in self._events_by_id.values() if e.task_id},
                known_heads=self._heads.keys(),
                **self._whose(),
            )
            project, sessions, tasks, events, switches = read[:5]
        except team_service.TeamDisabledError:
            self.query_one("#sessions", Static).update(
                Text("orchestrator disabled (AISQUARE_TEAM=0)", style="bold red")
            )
            return
        except Exception:  # store briefly unavailable — keep the last frame
            return
        self._roles = {s.id: s.role for s in sessions}
        self._fleet_labels = dict(read.fleet_labels)
        self._name_sessions(sessions)
        self._sessions = {s.id: s for s in sessions}
        statuses = {t.id: str(t.status) for t in tasks}
        statuses.update(read.statuses)  # and those of the tasks it names but did not read
        moved = {
            tid for tid, status in statuses.items() if self._statuses.get(tid, status) != status
        }
        self._statuses = statuses
        self._restatus(moved)
        self._all_tasks = tasks
        # Before the lines are drawn: a run's later lines say their task's number (BF4).
        self._heads.update(read.heads)
        self._heads.update((task.id, (task.number, task.title)) for task in tasks)
        self._says_whose = self._several(project, tasks)
        self._archive_counts = dict(read.closed)
        self._closed_read = closed
        self._refresh_labels(sessions)
        self._switches = switches
        self._standing = read.standing
        self._paint_team()
        if self._wrapped_due or any(event.kind == wrap_up_service.KIND for event in events):
            self._read_wrapped()
        # Events first: a task_done/dropped this tick flushes the attribution
        # cache BEFORE the archive rebuilds, so the closer is never one frame stale.
        self._append_events(events)
        self._refresh_tasks(tasks)
        self._read_project = project
        self._update_needs()
        self.post_message(self.Refreshed(project))

    def _several(self, project: ProjectInfo, tasks: Sequence[TeamTask]) -> bool:
        """Whether ``board -w`` says whose each task is: with several managers, all of whose
        tasks it lists. In the app each manager has a board of its own. Nothing is asked where
        no task names a manager."""
        if not self.standalone or not any(task.manager for task in tasks):
            return False
        try:
            return managers_service.several_on(project.id)
        except Exception:  # briefly unavailable: as the last frame said it
            return self._says_whose

    def _whose(self) -> dict[str, Any]:
        """Which board a read asks for: nothing said is the one board of a one-manager project."""
        if self.manager is not None:
            return {"manager": self.manager.id}
        return {"manager": PROJECT_BOARD} if self.managers else {}

    def share(self, seats: Sequence[ManagerSeat]) -> None:
        """This is the board ``seats`` share (two or more), or a one-manager project's again."""
        seats = tuple(seats) if grouped(seats) else ()
        if seats == self.managers:
            return
        self.managers = seats
        if self.is_mounted:
            self._title_team()
            if self.size.width > 0 and self.size.height > 0:
                self._fit(self.size.width, self.size.height)
            self.start_over()

    def show_manager(self, manager: ManagerSeat, *, session_beside: bool) -> None:
        """The manager whose board this is, as the shell's frame has it now: it may have ended
        since the board was built, or run again."""
        talked = not self._no_one_to_talk_to()
        self.manager, self.session_beside = manager, session_beside
        if self._no_one_to_talk_to() is not talked or not whole(self):
            return  # the words stand, or are drawn as it is built
        self._refresh_tasks(self._all_tasks)
        self._show_lane()

    def _read_wrapped(self) -> None:
        """The managers that have wrapped up, for the line that stays: read when the board is
        first read, or read again for other managers, and when one more has. A manager's own
        board, and ``board -w``, have no such line."""
        if self.project is None or self.manager is not None or self.standalone:
            return
        with contextlib.suppress(Exception):  # briefly unavailable: the line stays as it was
            self._wrapped = wrap_up_service.ended(self.project)
            self._wrapped_due = False
        self._show_wrapped()

    def _show_wrapped(self) -> None:
        if self.query_one(WrappedLine).show(self._wrapped, self._put_away) and self.size.height:
            self._fit(self.size.width, self.size.height)

    def action_wrapped(self, reads: bool) -> None:
        """``e`` and ``h``, as they stand on the line; nothing while there is none."""
        self.query_one(WrappedLine).act(reads=reads)

    def action_stop_gone(self) -> None:
        """``x``, as it stands on the first line that has *Stop now* or *Remove*; nothing where
        none has."""
        name = next((seat.name for seat in self.managers if seat.stops is not None), None)
        if name is not None:
            self._stop_gone(name)

    @on(TeamBlock.StopNow)
    def _stop_now_clicked(self, event: TeamBlock.StopNow) -> None:
        event.stop()
        self._stop_gone(event.manager)

    def action_start_stopped(self) -> None:
        """``s``, as it stands on the first line that has *Start again*; nothing where none has."""
        name = next((seat.name for seat in self.managers if seat.ended), None)
        if name is not None:
            self._start_again(name)

    def action_open_stopped(self) -> None:
        """``m``, as it stands on the first line that has *Board*; nothing where none has."""
        name = next((seat.name for seat in self.managers if seat.ended), None)
        if name is not None:
            self._open_stopped(name)

    @on(TeamBlock.OpenBoard)
    def _board_clicked(self, event: TeamBlock.OpenBoard) -> None:
        event.stop()
        self._open_stopped(event.manager)

    def _open_stopped(self, name: str) -> None:
        if self.project is not None:
            self.post_message(ManagerBoardWanted(self.project.id, name))

    @on(TeamBlock.StartIt)
    def _start_clicked(self, event: TeamBlock.StartIt) -> None:
        event.stop()
        self._start_again(event.manager)

    def _start_again(self, name: str) -> None:
        if self.project is not None:
            self.post_message(StartAgain(self.project.id, name))

    def _stop_gone(self, name: str) -> None:
        if self.project is not None:
            self.post_message(StopGone(self.project.id, name))

    @on(WrappedLine.Hidden)
    def _wrapped_hidden(self, event: WrappedLine.Hidden) -> None:
        event.stop()
        # Only those still listed are worth remembering.
        listed = {one.seq for one in self._wrapped}
        self._put_away = (self._put_away & listed) | {event.ended.seq}
        self._remember_view()
        self._show_wrapped()

    @on(WrappedLine.Read)
    def _wrapped_read(self, event: WrappedLine.Read) -> None:
        event.stop()
        if self.project is not None and event.ended.session_id is not None:
            self.app.push_screen(
                ConversationScreen(self.project, event.ended.name, event.ended.session_id)
            )

    def _unread(self, ids: set[str]) -> set[str]:
        """Of ``ids``, those the board has not read and has not found missing before."""
        return ids - self._sessions.keys() - self._not_on_board

    def _read_on_demand(self, ids: set[str]) -> None:
        """Read now, with the board's, sessions something about to show names (#44); one the
        board does not have is remembered, so the next pick asks nothing (review of #44, n1)."""
        self.refresh_data()
        self._not_on_board |= ids - self._sessions.keys()

    def _shown_sessions(self) -> set[str]:
        """The sessions the board shows beyond the live ones and those its read names (#44):
        the authors of the Stream's lines, the one the detail's moment is (``o`` opens its
        transcript), and those the open reader's history names."""
        shown = {e.session_id for e in self._events_by_id.values() if e.session_id}
        if self.detail_moment is not None and self.detail_moment[0]:
            shown.add(self.detail_moment[0])
        return shown | self._reader_authors

    def _refresh_labels(self, sessions: list[TeamSession]) -> None:
        """Ask the registry for the slot labels OFF the UI thread, at most every LABELS_TTL s.

        ``cli.watch._session_lines`` used to read them itself — a ``context.db``
        open with a busy timeout of seconds, a scan of the account directories
        and, on a registry not yet reconciled, its writes — on the event loop,
        at every tick of every open board (review of #205, fourth round). The
        block paints the last good map (the built-in names before the first
        answer) and repaints when the worker answers, as the agent header does
        (``views.agent``). Asked only once several accounts are in play, the
        only time the block shows one.
        """
        if len({s.account for s in sessions if s.ended_at is None and s.account}) < 2:
            return
        now = time.monotonic()
        if self._labels_asked_at is not None and now - self._labels_asked_at < LABELS_TTL:
            return
        self._labels_asked_at = now
        self.run_worker(
            # By email, as the Accounts page and the agent header name them (Q1; finding 7 of
            # #4295: this block still said "account 2"). A person's board only: the text board
            # hooks inject into agents keeps ``slot_labels``, no person's address in a prompt.
            accounts_service.display_labels,
            name=LABELS_WORKER,
            group=LABELS_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    @on(Worker.StateChanged)
    def _labels_answered(self, event: Worker.StateChanged) -> None:
        if event.worker.group != LABELS_WORKER:
            return
        if event.state is WorkerState.SUCCESS and isinstance(event.worker.result, dict):
            self._labels = event.worker.result
            if self.is_mounted:
                self._paint_team()

    def _refit_team(self) -> None:
        """The team block again once the screen is drawn, unless the panel has gone by then."""
        if whole(self):
            self._paint_team()

    def _role_styles(self) -> dict[str, str]:
        """Each role's ink where a Rich text names an agent (the team block, select mode, the
        reader, a line's detail): the Stream's ``$rlx-role-…`` colour of it under the theme now
        (``theme.role_ink``), resolved, as a Rich text takes no variable (BF13). For every role
        the panel knows: its sessions', its Stream's authors' and a session it does not know's
        (``cli.watch._who``'s ``unassigned``)."""
        theme = self.app.current_theme
        roles = {s.role for s in self._sessions.values()} | {*self._roles.values(), "unassigned"}
        return {role: rich_ink(role_ink(theme, role)) for role in roles}

    def _paint_team(self) -> None:
        """The team block, from what the panel holds. Its needs-you mark is the needs model's, as
        the lane's and the sidebar's are (``needs.session_state``): a stored ``attention`` the
        fleet derived past (a granted permission: Claude Code fires no hook until the turn's Stop)
        shows what the fleet derived, and one with no fleet row (a session started by hand, no
        fleet read yet, or one that failed) shows no mark. The mark is in the theme's ink, as the
        sidebar's (OA3)."""
        if self.managers:
            self.query_one("#sessions", Static).update(self._manager_lines())
            return
        self.query_one("#sessions", Static).update(
            watch._session_lines(
                list(self._sessions.values()),
                self._labels,
                role_styles=self._role_styles(),
                switches=self._switches,
                names=self._names,
                fleet=self._drawn_agents() or (),
                standing=self._standing,
                styles={"attention": needs_you_style(self.app)},
            )
        )

    def _manager_lines(self) -> Text:
        """The shared board's managers: each one's state, how many agents it has, and what it
        works on. One that wraps up says so, as its own view does, and what it waits for in as
        many words as fit; how many agents it has comes after that. One that is not running says
        so, with *Start again* and its *Board*, and *Stop now* for the agents of it that run on."""
        ink = rich_ink(role_ink(self.app.current_theme, "manager"))
        rows = self._drawn_agents() or []
        marks = {"attention": needs_you_style(self.app)}
        width = self.query_one("#sessions", Static).content_size.width
        # Each one's row, its state's chip and style, and how many agents it has.
        plain: dict[str, tuple[FleetAgentStatus | None, str, str, str]] = {}
        for seat in self.managers:
            own = agents_of(rows, seat, own_row=True)
            row = next((each for each in own if each.agent.role == MANAGER_ROLE), None)
            count = len(own) - (row is not None)
            agents = f"  {count} agent{'' if count == 1 else 's'}"
            chip, style = watch.state_chip(row.state if row else "exited", marks)
            plain[seat.id] = (row, chip, style, agents)
        # A long name gives way before what every line says of its manager does.
        shown = {seat.id: names.labelled(seat.name, MANAGER_ROLE) for seat in self.managers}
        wide = max(map(cell_len, shown.values()), default=0)
        if width > 0:
            running = [plain[seat.id] for seat in self.managers if not seat.ended]
            says = max((cell_len(chip + agents) for _, chip, _, agents in running), default=0)
            for state, offers_it in (
                ended_words(seat, 0, 0) for seat in self.managers if seat.ended
            ):
                least = cell_len(state) + sum(len("  x ") + len(words) for _, words in offers_it)
                says = max(says, least)
            wide = min(wide, max(LABEL_MIN, width - len("*   ") - says))
        lines: list[tuple[str, str, str, str]] = []  # the chip, its style, the count, the work
        offers: dict[str, tuple[tuple[str, str], ...]] = {}  # what one that has ended has instead
        for seat in self.managers:
            row, chip, style, agents = plain[seat.id]
            work = f"  {seat.work}" if seat.work else ""
            if seat.ended:
                left = width - wide - len("*   ")
                chip, offers[seat.id] = ended_words(seat, running_of(rows, seat.id), left)
                agents = work = ""
                style = style if seat.lost else "dim"
            elif seat.wraps and row is not None and row.state in ("working", "waiting"):
                glyph = chip.split()[0]
                chip = f"{glyph} {seat.wraps}"
                if seat.waits:
                    forms = [
                        (f"{glyph} {said}", n)
                        for said in (seat.wraps, seat.waits)
                        for n in (agents, "")
                    ]
                    left = width - wide - len("*   ")
                    chip, agents = next(
                        (form for form in forms if cell_len("".join(form)) <= left), forms[-1]
                    )
                    work = ""
            lines.append((chip, style, agents, work))
        # The counts and the work stand in line, but for one whose wait took their place.
        lined = [
            cell_len(line[0])
            for seat, line in zip(self.managers, lines, strict=True)
            if not seat.ended and (line[3] or not seat.waits)
        ]
        column = max(lined, default=0)
        # What is left for the work: the icon, the name, the chip and the count come first.
        room = width - wide - column - len("*   99 agents  ")
        text = Text(no_wrap=True, overflow="ellipsis")
        # Each key is on the first line that has what it does.
        keys = {TeamBlock.STOPS: "x ", TeamBlock.STARTS: "s ", TeamBlock.BOARDS: "m "}
        for seat, (chip, style, agents, work) in zip(self.managers, lines, strict=True):
            text.append("\n" if text else "")
            text.append(f"{icons.role_icon(MANAGER_ROLE)} ", style=ink)
            name = fit_label(shown[seat.id], wide)
            text.append(name + " " * (wide - cell_len(name)), style=ink)
            pad = 0 if seat.ended else column - cell_len(chip)
            text.append(f"  {chip}{' ' * pad}", style=style)
            if seat.ended:
                for asks, said in offers[seat.id]:
                    acts = RichStyle(meta={asks: seat.name})
                    text.append("  ")
                    text.append(keys.pop(asks, ""), style=RichStyle.parse("bold cyan") + acts)
                    text.append(said, style=RichStyle(bold=True) + acts)
                continue
            text.append(agents, style="dim")
            text.append(work if room >= WORK_SHOWN else "")
        return text

    # --- what needs you -----------------------------------------------------------

    def show_agents(self, agents: Sequence[FleetAgentStatus]) -> None:
        """The project's fleet rows as the fleet derived them, handed in by the host: in asq the
        frame the shell read for the sidebar (``ProjectView.refresh_status``), in ``board -w`` its
        app's own read (``cli.watch``). The lane's agents are read off them, never off the stored
        session rows (RA2): a permission the person granted clears with the pane's next output,
        not at the turn's end, as the sidebar's needs-you mark does.

        Only ``board -w`` rings the bell here: in asq the sidebar rings for every project it
        reads, this one's among them, from these same rows (one bell per flip, RA14). Drawn
        only while the panel is on screen, as its tick reads (:meth:`_tick`): asq hands every
        open project's board each frame, and :meth:`on_show` draws a hidden one's on return."""
        self.agents = list(agents)
        # From the rows as they are, silence mode or not (OA2): silence hears no need, its
        # critical-only choice the critical ones alone (SM1, ``needs.heard_kinds``), and the
        # bell remembers each frame, so turning it off rings for nothing it saw meanwhile.
        seen, born = needs_model.frame(self.agents), needs_model.born(self.agents)
        heard = needs_model.heard_kinds(silence_level(self))
        if self.standalone and self._bell.ring(seen, _now(), born=born, heard=heard):
            need_bell = getattr(self.app, "need_bell", None)
            (need_bell if callable(need_bell) else self.app.bell)()
        self._draw_agents()

    def _drawn_agents(self) -> list[FleetAgentStatus] | None:
        """The fleet rows as the team block and the lane draw them: in silence mode (OA2) with
        no needs-you mark (``services.needs.drawn``), so the lane lists no agent waiting in its
        pane; its failed turns (❗), failed hand-overs (⊘), agents not restarted or crashed
        (◌), and agents lost, a manager down and tmux silent (✗, RA4, RA5) stay, being no
        mark."""
        if self.agents is None:
            return None
        return needs_model.drawn(self.agents, silenced=silenced(self))

    def show_silence(self) -> None:
        """Silence mode (OA2) turned on or off: every needs-you mark the panel draws again,
        from what it holds (the team block, the lane, the Stream, select mode's frozen
        feed). No read, and no bell."""
        if not whole(self):
            return
        self._paint_team()
        self._update_needs()
        if self._select_mode:
            self._paint_select_text()
            return
        feed = self.query_one("#feed", OptionList)
        for event_id in self._feed_order:
            event = self._events_by_id[event_id]
            if event.kind in watch.MARKED_KINDS:
                with contextlib.suppress(OptionDoesNotExist):  # filtered out of the Stream
                    feed.replace_option_prompt(event_id, self._stream_prompt(event))

    def fleet_unread(self) -> None:
        """``board -w``'s read of the fleet failed: the rows the panel held are no longer known,
        so the lane drops its agents and the team block its needs-you mark (no fleet row, no
        need), rather than hold the last read's as if they were current. The bell keeps what
        it has seen of each agent (``needs.Bell``): no bell for the failure, and a need that
        started while the fleet could not be read rings once on the read that sees it. The
        board's own rows, questions among them, stay as its tick read them. Saying so is the
        host's (``cli.watch``), once."""
        self.agents = []
        self._draw_agents()

    def _draw_agents(self) -> None:
        if whole(self) and self.is_on_screen:
            if self._sessions:  # before the first read there is no team to draw yet
                self._paint_team()
            self._update_needs()

    def _update_needs(self) -> None:
        """The lane, worked out again from what the panel holds (:func:`needs_you`): the last
        fleet rows, once the board has been read. No read of its own."""
        if self._read_project is None:
            return
        self.needs = needs_you(self._drawn_agents(), quiet=silenced(self))
        self._show_lane()

    def _done_event_for(self, task_id: str) -> TeamEvent | None:
        """The latest done/dropped event for a task (who closed it, when).

        Resolved from the store, not the bounded feed cache — a task closed
        thousands of events ago still knows who closed it. The cache is
        flushed in ``_append_events`` whenever a new terminal event arrives, so
        a reopen-and-reclose re-attributes correctly. Fetched once per flush,
        not per row: the populated dict is the cache, so a task with NO
        terminal event returns ``None`` from ``.get()`` without re-running the
        store query every tick (negative caching).
        """
        if not self._terminal_fetched:
            try:
                self._terminal_by_task = team_service.terminal_attribution(project=self.project)
            except Exception:
                return None
            self._terminal_fetched = True
        return self._terminal_by_task.get(task_id)

    def _refresh_tasks(self, tasks: list[TeamTask]) -> None:
        """Rebuild Work (B2): Doing, Blocked, Review, To do, then Done, each under a heading row
        that folds it (Done folded at first); a task's row is its number, its status as an icon,
        its title, who has it and how long it has been so.

        The title is cut, with an ellipsis, to the room the table has, so it takes the rest of
        the width and the table never scrolls sideways; a resize rebuilds
        (``PickableTable.Resized``). The scroll and the cursor stay where they were (B1 #7).
        """
        table = self.query_one("#tasks", DataTable)
        selected = self._cursor_task_id(table)
        scrolled = table.scroll_y
        # The columns too: a column keeps the widest cell it ever held, so a title cut
        # to a narrower table still scrolled sideways to the width of the uncut one.
        table.clear(columns=True)
        table.add_columns(*TASK_COLUMNS)
        self._tasks_by_id = {}
        now = _now()
        icon_styles = work_icon_styles(self.app.current_theme, self.app.ansi_theme)
        open_count = sum(1 for t in tasks if t.status in OPEN_STATUSES)
        table.border_title = f"work — {open_count} open · f folds, d done"
        rows: list[tuple[str, list[Text]]] = []
        for key, heading, statuses in WORK_GROUPS:
            members = [t for t in tasks if t.status in statuses]
            count = len(members)
            if key == "done" and not members:
                count = sum(self._archive_counts.values())  # the archive, unread while folded (#44)
            if not count:
                continue
            if key == "done":
                members.sort(key=lambda t: t.updated_at, reverse=True)
            folded = key in self.folds
            mark = Text("▸" if folded else "▾", style="bold")
            label = Text(f"{heading} ({count})", style="bold")
            rows.append((GROUP_ROW + key, [Text(""), mark, label, Text(""), Text("")]))
            if folded:
                continue
            for task in members:
                self._tasks_by_id[task.id] = task
                waiting = task.status == "todo" and bool(unmet_needs(task, self._statuses))
                holder = task.claimed_by
                owner = (self._names.get(holder) or team_service.short_id(holder)) if holder else ""
                whose = managers_service.whose(task.manager) if self._says_whose else ""
                title = Text(f"{whose} · " if whose else "", "dim", no_wrap=True)
                cells = [
                    _number_cell(task),
                    status_icon(task.status, waiting=waiting, styles=icon_styles),
                    title.append(task.title, "not dim"),
                    Text(names.cut(owner, OWNER_CELLS), "dim", no_wrap=True, overflow="ellipsis"),
                    Text(team_service.age_text(task.updated_at, now), style="dim"),
                ]
                rows.append((task.id, cells))
        if not open_count:
            # The empty state: where tasks come from, wrapped to the room the table has.
            empty = EMPTY_TASKS_ALONE if self.standalone else empty_tasks()
            if self.managers:
                empty = EMPTY_TASKS_SHARED
            elif self._no_one_to_talk_to():
                empty = EMPTY_TASKS_STOPPED
            width = self._title_room(table, rows) or len(empty)
            lines = textwrap.wrap(empty, max(width, 16))
            body = Text("\n".join(lines), style="dim")
            blank = [Text(""), Text(""), body, Text(""), Text("")]
            rows.insert(0, (EMPTY_ROW, blank))
        room = self._title_room(table, rows)
        for key, cells in rows:
            if room is not None and key != EMPTY_ROW:
                cells[2].truncate(room, overflow="ellipsis")
            height = len(cells[2].plain.splitlines()) if key == EMPTY_ROW else 1
            table.add_row(*cells, key=key, height=height)
        if selected is not None and selected in {key for key, _ in rows}:
            table.move_cursor(row=table.get_row_index(selected), scroll=False)
        # Where the person had scrolled to, once the rows are measured: a rebuild every tick
        # put the table back at its top (B1 #7).
        if scrolled:
            self.call_after_refresh(table.scroll_to, y=scrolled, animate=False)

    @staticmethod
    def _title_room(table: DataTable[Any], rows: list[tuple[str, list[Text]]]) -> int | None:
        """The cells the title column may take: what the table has less the other columns and
        every column's padding — ``None`` before the table has a size."""
        width = table.scrollable_content_region.width
        if width <= 0:
            return None
        pad = 2 * table.cell_padding
        others = 0
        for column in (0, 1, 3, 4):  # every column but the title's, its heading included
            cells = [cells[column].cell_len for key, cells in rows if key != EMPTY_ROW]
            floor = ICON_CELLS if column == 1 else 1
            others += max([floor, cell_len(TASK_COLUMNS[column]), *cells]) + pad
        return max(8, width - others - pad)

    def _fold(self, group: str) -> None:
        """Fold ``group`` (a :data:`WORK_GROUPS` key), or unfold it. Done unfolded is read as
        it opens (#44): a tick reads its tasks only while it is."""
        self.folds.symmetric_difference_update({group})
        if group == "done" and group not in self.folds and not self._closed_read:
            self.refresh_data()  # rebuilds the table, the archive in it
            if not self._closed_read:
                # The store did not answer: Done stays folded, as the board keeps its last
                # frame, rather than open on no rows until a tick (review of #44, n2).
                self.folds.add(group)
                return
            self._remember_view()
            return
        self._refresh_tasks(self._all_tasks)
        self._remember_view()

    def action_fold_group(self) -> None:
        """``f``: fold the group at the cursor — its heading's, or the task's — or unfold it."""
        table = self.query_one("#tasks", DataTable)
        key = self._cursor_task_id(table)
        if key is None or key == EMPTY_ROW:
            return
        if key.startswith(GROUP_ROW):
            self._fold(key.removeprefix(GROUP_ROW))
            return
        task = self._tasks_by_id.get(key)
        group = next(
            (g for g, _h, statuses in WORK_GROUPS if task and task.status in statuses), None
        )
        if group is not None:
            self._fold(group)
            with contextlib.suppress(Exception):  # the heading is where the cursor goes
                table.move_cursor(row=table.get_row_index(GROUP_ROW + group))

    def on_pickable_table_resized(self, event: PickableTable.Resized) -> None:
        self._refresh_tasks(self._all_tasks)

    def _no_one_to_talk_to(self) -> bool:
        """Whether no manager is on a Manager tab beside this board: several share it, or its
        own is not running, or not there."""
        if self.managers or not self.session_beside:
            return True
        return self.manager is not None and self.manager.ended

    def _show_lane(self) -> None:
        """The needs-you lane (B2): one row per thing that needs the person, from what this
        tick read (:func:`needs_you` and the panel's caches; no read of its own), each with its
        text; the heading says once what a row's key or a click does (BF8)."""
        try:
            lane = self.query_one(NeedsYouLane)
        except NoMatches:  # not composed yet: the first refresh draws it
            return
        self.lane = []
        rows: list[Text | NeedRow] = []
        for kind, glyph, _one, _many in NEEDS_YOU:
            for target in self.needs.agents.get(kind, ()):
                self.lane.append((kind, target))
                rows.append(self._lane_text(kind, glyph, target))
        if rows:
            lead = Text("needs you", style="bold")
            lead.append(" — a number or a click acts on its row", style="dim")
        elif silenced(self):
            lead = Text(silenced_lane_alone(), style="dim") if self.standalone else silenced_lane()
        else:
            nothing = NOTHING_NEEDS_YOU_ALONE if self.standalone else nothing_needs_you()
            if self._no_one_to_talk_to():
                nothing = NOTHING_SHORT
            lead = Text(nothing, style="dim")
        lane.show(lead, rows)

    def _lane_text(self, kind: str, glyph: str, target: str) -> Text | NeedRow:
        """One lane row's words. An agent's or a project's need is drawn to the row's width
        (``NeedRow``): the name its words start with (``needs.named``: the agent's, the
        manager, tmux) is cut in its middle when the row is too narrow, never what to do
        (#7491, review of #769), and a lane too narrow for the whole sentence says its short
        form (``needs.short_said``, #7544). What its key does is the heading's to say, once for
        every row (BF8): a row's own "selects it" (asq), "shows it" (``board -w``) or "shows
        why" (a row whose key selects nobody, ``fleet_down``) said it again on each. The
        needs-you dot is in its theme's ink (OA3); ✗, ❗, ⊘ and ◌ are in the row's own."""
        ink = needs_you_style(self.app) if glyph == needs_model.MARK else ""
        name, said = self._need_words(kind, target)
        if said.startswith(name):
            short = needs_model.short_said(said).removeprefix(name)
            return NeedRow(glyph, name, said.removeprefix(name), short, ink=ink)
        return Text.assemble((glyph, ink), " ", (said, "bold"))

    def _agent_said(self, kind: str, label: str) -> str:
        """What an agent's or a project's lane row says: the needs model's words for it
        (``Need.said``)."""
        said = self.needs.said.get((kind, label))
        if said:
            return said
        if kind == needs_model.HANDOVER:
            return team_service.handover_failed_said(label)
        return f"{label} waits for you in its pane"

    def _need_words(self, kind: str, label: str) -> tuple[str, str]:
        """The name a lane row starts with, and all it says: the agent's row to go to has that name
        (NT1), so *the manager* is *Big Sis* here too, and ``coder-1`` *Kid 1*."""
        said = self._agent_said(kind, label)
        name = needs_model.named(kind, label, said)
        status = self._agent_named(label)
        shown = names.shown_as(status.agent) if status is not None else label
        if shown == label or not said.startswith(name):
            return name, said
        return shown, f"{shown}{said.removeprefix(name)}"

    def _failure_cause(self, kind: str, label: str) -> str:
        """A fleet failure's cause (RA4, RA5), for a pick's detail, from the last fleet rows the
        panel holds: its full label, and its exit status or why its pane is out of sight."""
        status = self._agent_named(label)
        if status is not None and status.state == "exited":
            code = status.agent.exit_status
            cause = f"{label} exited with status {code}" if code is not None else f"{label} exited"
            cause += ", and nobody asked it to stop."
        else:
            why = status.detail if status is not None and status.detail else "its pane is gone"
            cause = f"{label}: {why}."
        if kind == needs_model.MANAGER_DOWN:
            cause += " No manager has replaced it."
        return cause

    def _agent_named(self, label: str) -> FleetAgentStatus | None:
        """The newest of the panel's last fleet rows labelled ``label``."""
        rows = [status for status in self.agents or () if status.agent.label == label]
        return max(rows, key=lambda status: status.agent.created_at, default=None)

    def on_needs_you_lane_picked(self, event: NeedsYouLane.Picked) -> None:
        self.action_lane_item(event.index)

    def action_lane_item(self, index: int) -> None:
        """``1`` to ``9``, or a click on the lane's row: act on that item. Its agent is selected
        in asq's left pane (:class:`AgentWanted`), or in ``board -w`` what it asks is shown."""
        lane = self.query_one(NeedsYouLane)
        if index == lane.more_row and not lane.expanded:
            lane.expanded = True  # "+ N more": the lane opens to its nine rows
            self._show_lane()
            return
        if not 0 <= index < min(lane.drawn, len(self.lane)):
            return  # a row not drawn acts on nothing (review of #573)
        kind, target = self.lane[index]
        if self.standalone or kind not in SELECTS:
            self._show_agent_need(kind, target)
            return
        project = self._read_project
        if project is not None:
            self.post_message(self.AgentWanted(project.id, target))

    def _show_agent_need(self, kind: str, label: str) -> None:
        """In ``board -w``, a lane row shows what it counts: the agent waiting in its pane, or
        what failed (B1 #10). asq selects the agent instead (:class:`AgentWanted`); here there is
        no left pane to select it in, and ``fleet_down`` names no agent in either."""
        detail = Text()
        if kind == needs_model.FLEET_DOWN:
            detail.append(f"✗ {self._agent_said(kind, label)}", style="bold")
            detail.append(
                "\nEvery agent's tmux server failed to answer on the last read. rlx asks again"
                " at each refresh, and this row goes once tmux answers.",
                style="dim",
            )
            detail.append(f"\n{FLEET_DOWN_WHAT_TO_DO}", style="dim")
            self.detail_moment = None
            self._show_detail(detail)
            return
        elif kind in (needs_model.LOST, needs_model.CRASHED, needs_model.MANAGER_DOWN):
            glyph = icons.EXITED_ICON if kind == needs_model.CRASHED else "✗"
            detail.append(f"{glyph} {self._agent_said(kind, label)}", style="bold")
            detail.append(f"\n{self._failure_cause(kind, label)}", style="dim")
            detail.append(f"\n{NEED_PICK_ALONE.format(label)}", style="dim")
            self.detail_moment = None
            self._show_detail(detail)
            return
        elif kind != needs_model.WAITING:
            glyph = next((g for k, g, _one, _many in NEEDS_YOU if k == kind), "")
            detail.append(f"{glyph} {self._agent_said(kind, label)}", style="bold")
            detail.append(f"\n{NEED_PICK_ALONE.format(label)}", style="dim")
            self.detail_moment = None
            self._show_detail(detail)
            return
        else:
            detail.append(needs_model.MARK, style=needs_you_style(self.app))
            detail.append(f" {self._agent_said(kind, label)}", style="bold")
        detail.append(f"\n{WAITING_PICK_ALONE.format(label)}", style="dim")
        self.detail_moment = None
        self._show_detail(detail)

    def _cursor_task_id(self, table: DataTable[Any]) -> str | None:
        try:
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
            return str(key) if key is not None else None
        except Exception:
            return None

    def _name_sessions(self, sessions: Sequence[TeamSession]) -> None:
        """What each of ``sessions`` is called now: by its label, in the names the person picked."""
        self._rename(
            board_names.board_names(
                sessions,
                self._fleet_labels,
                cells=board_names.BOARD_NAME_CELLS,
                called=names.labelled,
                cut=names.cut,
            )
        )

    def _name_sessions_again(self) -> None:
        self._name_sessions(list(self._sessions.values()))

    def _rename(self, names: dict[str, str]) -> None:
        """Take this refresh's names (#140), and redraw each feed line whose author's name moved:
        a restart that gave an earlier session's name to a new one tells the earlier's lines
        apart too, which were drawn when its name was its own."""
        moved = {sid for sid, name in names.items() if self._names.get(sid, name) != name}
        self._names = names
        if not moved or self._select_mode:
            return
        feed = self.query_one("#feed", OptionList)
        for event_id in self._feed_order:
            event = self._events_by_id[event_id]
            if event.session_id in moved:
                with contextlib.suppress(OptionDoesNotExist):  # filtered out of the Stream
                    feed.replace_option_prompt(event_id, self._stream_prompt(event))

    def _fold_of(self, event: TeamEvent) -> StreamFold:
        """What ``event``'s Stream line leaves out as drawn (BF1): its author on a run's later
        line (B2); a past day's date but on the day's first line shown and the line at the top
        of the view (BF2); its task's status chip but on the task's latest line shown (BF3);
        an added task's role (BF5); a task's title on a run's later moves, its number in its
        place, where the board knows it (BF4). Worked out here, never reaching the filter."""
        head = self._heads.get(event.task_id or "") if event.id in self._task_follows else None
        number, title = head if head is not None else (None, "")
        return StreamFold(
            author=event.id in self._follows,
            date=event.id not in self._day_starts and event.id != self._top,
            status=event.task_id is not None and self._latest.get(event.task_id) != event.id,
            title=None if number is None else (number, title),
            to_role=event.kind == "task_added",
        )

    def _place(self, before: TeamEvent | None, event: TeamEvent) -> str | None:
        """Note what ``event``'s line, shown right after ``before``'s, continues or begins: its
        author's run (B2), its day (BF2), its task's latest line (BF3), its task's run (BF4).
        The id of the line about its task that was the latest shown, which then draws no chip,
        or ``None``."""
        if watch.same_author_run(before, event):
            self._follows.add(event.id)
        if same_task_run(before, event):
            self._task_follows.add(event.id)
        if before is None or not _same_day(before, event):
            self._day_starts.add(event.id)
        if event.task_id is None:
            return None
        earlier = self._latest.get(event.task_id)
        self._latest[event.task_id] = event.id
        return earlier

    def _redraw(self, event_id: str | None) -> None:
        """Draw ``event_id``'s Stream line again, as it is folded now; one no longer shown or
        held is left alone."""
        event = self._events_by_id.get(event_id or "")
        if event is None:
            return
        with contextlib.suppress(OptionDoesNotExist):
            self.query_one("#feed", OptionList).replace_option_prompt(
                event.id, self._stream_prompt(event)
            )

    def _stream_prompt(self, event: TeamEvent) -> Content:
        """``event``'s Stream line as DRAWN: folded (:meth:`_fold_of`). Never what the filter
        reads (:meth:`_shows`)."""
        return stream_line(
            event,
            self._roles,
            self._names,
            self._statuses,
            fold=self._fold_of(event),
            quiet=silenced(self),
        )

    def _restatus(self, tasks: set[str]) -> None:
        """Redraw the Stream lines about ``tasks``, whose status moved: a status chip says the
        task's status now, not when the line was written."""
        if not tasks or self._select_mode or not self.is_mounted:
            return
        feed = self.query_one("#feed", OptionList)
        for event_id in self._feed_order:
            event = self._events_by_id[event_id]
            if event.task_id in tasks:
                with contextlib.suppress(OptionDoesNotExist):
                    feed.replace_option_prompt(event_id, self._stream_prompt(event))

    def _shows(self, event: TeamEvent) -> bool:
        """Whether the Stream's filter lets ``event`` through: read over the whole line
        (:func:`stream_filter_text`), never the line as drawn, whose folds leave out its
        author on a run's later lines (B2) and what the B3 folds leave out (BF1); its author's
        label too, where the line says another name for it (NT1). No filter, no line is built."""
        wanted = self.stream_filter.casefold()
        if not wanted:
            return True
        text = stream_filter_text(
            event, self._roles, self._names, self._statuses, quiet=silenced(self)
        )
        author = self._sessions.get(event.session_id or "")
        label = team_service.board_name(author, self._fleet_labels) if author is not None else ""
        return wanted in text.casefold() or wanted in label.casefold()

    def _last_shown(self, feed: OptionList) -> TeamEvent | None:
        """The event of the Stream's last line, which a new line's run continues or not."""
        if not feed.option_count:
            return None
        return self._events_by_id.get(feed.get_option_at_index(feed.option_count - 1).id or "")

    def _refilter(self) -> None:
        """Rebuild the Stream for the filter: the lines it lets through, in order, each run's
        author named on its first line (B2)."""
        feed = self.query_one("#feed", OptionList)
        feed.clear_options()
        self._follows.clear()
        self._task_follows.clear()
        self._day_starts.clear()
        self._latest.clear()
        self._top = None
        shown: list[TeamEvent] = []
        before: TeamEvent | None = None
        for event in (self._events_by_id[event_id] for event_id in self._feed_order):
            if not self._shows(event):
                continue
            self._place(before, event)
            shown.append(event)
            before = event
        # Drawn once every line is placed: a task's chip on its latest line alone (BF3).
        feed.add_options([Option(self._stream_prompt(event), id=event.id) for event in shown])
        self._retitle_feed()
        feed.scroll_end(animate=False)
        self.call_after_refresh(self._date_the_top)

    def _append_events(self, events: list[TeamEvent]) -> None:
        if self._select_mode:
            return  # frozen while selecting; the backlog lands on exit
        feed = self.query_one("#feed", OptionList)
        fresh = [e for e in events if e.seq > self._last_seq]
        if not fresh:
            return
        following = self.autoscroll and self._following
        hidden = self._stream_out_of_sight()
        before = self._last_shown(feed)
        shown: list[TeamEvent] = []
        for event in fresh:
            self._events_by_id[event.id] = event
            self._feed_order.append(event.id)
            if self._shows(event):
                earlier = self._place(before, event)
                feed.add_option(Option(self._stream_prompt(event), id=event.id))
                self._redraw(earlier)  # its chip moves to this line (BF3)
                before = event
                shown.append(event)
            self._last_seq = max(self._last_seq, event.seq)
            if event.kind in ("task_done", "task_dropped"):
                # A close happened — attribution (positive AND negative entries)
                # is stale; a reopen-and-reclose must re-attribute.
                self._terminal_by_task = {}
                self._terminal_fetched = False
        self._evict_oldest(feed, len(self._feed_order) - self.FEED_LIMIT)
        self.call_after_refresh(self._date_the_top)
        if self.stream_filter:
            # "filter: N of M" as it is now: each line that came in, each one the cap let go
            # (#6644, #6646: it kept the count of the frame the filter was set in; BF12).
            self._retitle_feed()
        if following and hidden:
            # Out of sight (Work has the column, or the reader is open), the Stream does not
            # scroll: it catches up when it shows again (B2's tester, #695).
            self._catch_up = True
        elif following:
            feed.scroll_end(animate=False)
        else:
            # Scrolled up (or autoscroll off): the view stays where the person put it, and the
            # marker under the feed counts what came in below it (B1 #11) — while it is below
            # it: once laid out, lines a feed that does not overflow shows are not unseen.
            if shown and not self.unseen:
                self._unseen_since = shown[0].created_at
            self.unseen += len(shown)  # a line the filter hides is not unseen (review of #573)
            if self._stream_out_of_sight():
                self._show_unseen()  # counted again when it shows (_recount_unseen)
            else:
                # Painted once laid out, by the recount: painted now, the overcount it caps
                # showed for a frame first (review of #678).
                self.call_after_refresh(self._recount_unseen)

    def _feed_scrolled(self, _old: float, new: float) -> None:
        """The feed moved: following again once it is back at its last line, which clears the
        ``↓ N new`` marker."""
        feed = self.query_one("#feed", OptionList)
        self._following = new >= feed.max_scroll_y
        if self._following and self.unseen:
            self.unseen = 0
            self._show_unseen()
        self._date_the_top()

    def _date_the_top(self) -> None:
        """The line now at the top of the view dated, if a past day's, and the one that was
        there folded again (BF2): a view scrolled to the middle of a day says which day. One
        row a line (B1 #4), so the top line is the one at the scroll offset. Asked on every
        scroll, and once laid out after the lines change under a view that did not move (a
        filter, the cap letting the oldest go)."""
        if not whole(self):
            return
        feed = self.query_one("#feed", OptionList)
        index = int(feed.scroll_y)
        top = feed.get_option_at_index(index).id if 0 <= index < feed.option_count else None
        if top == self._top:
            return
        was, self._top = self._top, top
        for event_id in (was, top):
            event = self._events_by_id.get(event_id or "")
            if event is not None and _a_past_day(event):
                self._redraw(event.id)

    def _recount_unseen(self) -> None:
        """``↓ N new`` counts only the lines that came in below the view, once laid out.

        No marker while the feed's last line is in view: a feed that does not overflow, or one
        the view still ends at. Only a scroll used to clear it, which a short feed with
        autoscroll off never has (review of #554). Nor more than the rows below the view: a
        refresh that pushed a feed that fit into overflow counted every line it brought,
        those the view still shows among them (the validator's F10). The newest lines are the
        unseen ones, so the count's "since" is the first of those it keeps. What comes in
        while the Stream shows is painted here alone, so no frame shows it uncapped.

        Out of sight (Work has the column, or the reader is open) the feed's sizes are the
        last ones laid out, not what it will show: the count waits until the Stream shows
        again (:meth:`_apply_layout`, :meth:`on_resize`)."""
        if not self.unseen or not whole(self) or self._stream_out_of_sight():
            return
        feed = self.query_one("#feed", OptionList)
        below = max(0, math.ceil(feed.max_scroll_y - feed.scroll_y))
        if self.unseen > below:
            self.unseen = below
            self._unseen_since = self._first_unseen_at(feed) if below else None
        self._show_unseen()

    def _stream_out_of_sight(self) -> bool:
        """Work has the Stream's column, or the reader covers it."""
        return self.query_one("#feedpane").has_class("collapsed") or self._reading is not None

    def _first_unseen_at(self, feed: OptionList) -> datetime | None:
        """When the first of the :attr:`unseen` lines (the feed's last ones) came in."""
        index = feed.option_count - self.unseen
        if index < 0 or self.unseen <= 0:
            return self._unseen_since
        event = self._events_by_id.get(feed.get_option_at_index(index).id or "")
        return event.created_at if event is not None else self._unseen_since

    def _show_unseen(self) -> None:
        feed = self.query_one("#feed", OptionList)
        since = (
            f" since {watch.clock(self._unseen_since)}" if self._unseen_since is not None else ""
        )
        feed.border_subtitle = f"↓ {self.unseen} new{since} — End shows them" if self.unseen else ""

    def start_over(self) -> None:
        """The board was cleared under the panel (Start fresh): forget what the panel read
        of it — the feed's lines and the events behind them, the cursor, the close
        attributions, the detail shown — and read it again from its start.

        :meth:`refresh_data` reads only past the cursor and the feed only grows, so after a
        reset the cleared notes, signals and the stop's own ``agent_exited`` stayed listed,
        and selectable through ``_events_by_id``, until asq restarted: on a panel open
        through the reset, on a hidden one shown later and after ``r`` alike
        (tester-fresh-ui at 8b66e535). A frozen select-mode copy is left first, so it shows
        nothing that went."""
        if self._select_mode:
            self._select_mode = False
            self.query_one("#feed", OptionList).remove_class("hidden")
            self.query_one("#feedtext", VerticalScroll).remove_class("active")
        self._wrapped_due = True
        self.query_one("#feed", OptionList).clear_options()
        self._events_by_id.clear()
        self._feed_order.clear()
        self._follows.clear()
        self._task_follows.clear()
        self._heads.clear()
        self._day_starts.clear()
        self._latest.clear()
        self._top = None
        self._retitle_feed()  # a filter kept counts the lines read again from here (BF12)
        self._last_seq = 0
        self._terminal_by_task = {}
        self._terminal_fetched = False
        self._not_on_board = set()
        self._following = True
        self.unseen = 0
        self._show_unseen()
        self.detail_moment = None
        self._show_detail(Text(""))
        self.refresh_data()

    def _evict_oldest(self, feed: OptionList, count: int) -> None:
        """Drop the oldest ``count`` feed lines from the list AND the caches.

        All three together: ``_feed_order`` is what select mode replays through
        ``_events_by_id``, so an id may never outlive its event, and the option
        holds the row on screen. A close attribution does NOT come from here
        (``_done_event_for`` asks the store), so an evicted line costs only
        history the user can no longer scroll to. The line left first names its author, whose
        run's first line may have gone (B2), and says its task's title (BF4), for the same.
        """
        if count <= 0:
            return
        gone = set(self._feed_order[:count])
        for event_id in self._feed_order[:count]:
            self._events_by_id.pop(event_id, None)
            self._follows.discard(event_id)
            self._task_follows.discard(event_id)
            self._day_starts.discard(event_id)
            with contextlib.suppress(OptionDoesNotExist):  # already gone
                feed.remove_option(event_id)
        del self._feed_order[:count]
        # A task's latest line goes only with every line about it: the oldest go first.
        self._latest = {task: line for task, line in self._latest.items() if line not in gone}
        first = feed.get_option_at_index(0).id if feed.option_count else None
        if first is not None and (first in self._follows or first in self._task_follows):
            # It begins what is shown: its author named (B2), its task's title said (BF4). Its
            # day is dated where it can be seen, at the top of the view, by the top-line rule
            # (_date_the_top, BF2).
            self._follows.discard(first)
            self._task_follows.discard(first)
            feed.replace_option_prompt(first, self._stream_prompt(self._events_by_id[first]))

    # --- the detail pane -----------------------------------------------------------

    def _show_detail(self, content: Text) -> None:
        self._detail_event = None
        self.detail_text = content.plain
        self.query_one("#detail", Static).update(content)
        self.query_one("#detailwrap", VerticalScroll).scroll_home(animate=False)

    def _moment_transcript(self) -> tuple[Path, datetime] | None:
        """(transcript path, timestamp) for the selected item, if known."""
        if self.detail_moment is None:
            return None
        session_id, when = self.detail_moment
        session = self._sessions.get(session_id or "")
        if session is None or not session.transcript_path:
            return None
        transcript = Path(session.transcript_path)
        if not transcript.exists():
            return None
        return transcript, when

    def _show_task_detail(self, key: str | None) -> None:
        if key is None:
            return
        task = self._tasks_by_id.get(key)
        if task is None:
            return
        # Read on the pick, never on a tick: one indexed query, and it fails open (B1 #3).
        why = team_service.stopped_because(task) if task.status in watch.STOPPED_BECAUSE else None
        done_event = self._done_event_for(task.id) if task.status in CLOSED_STATUSES else None
        closer = done_event.session_id if done_event is not None else None
        if done_event is not None and closer and self._unread({closer}):
            # Who closed it may be a session nothing else here shows: read with the board's
            # (#44), so it is named as the board names it and ``o`` finds its transcript. One
            # the person closed names none.
            self.detail_moment = (closer, done_event.created_at)
            self._read_on_demand({closer})
        detail = watch._task_detail(task, self._statuses, self._names, why=why, now=_now())
        if done_event is not None:
            who = (
                watch._named(done_event.session_id, self._names)
                if done_event.session_id
                else team_service.PERSON
            )
            verb = "done" if done_event.kind == "task_done" else "dropped"
            detail.append(
                f"\n{verb} by {who} at {watch.clock(done_event.created_at, seconds=True)}",
                style="green" if verb == "done" else "yellow",
            )
            self.detail_moment = (done_event.session_id, done_event.created_at)
        else:
            self.detail_moment = (task.claimed_by, task.updated_at)
        if self._moment_transcript() is not None:
            detail.append(TRANSCRIPT_HINT, style="dim")
        self._show_detail(detail)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        # Enter (and click-when-cursor-already-there) post RowSelected. A
        # rebuild's clear/add_row/move_cursor posts RowHighlighted but never
        # RowSelected, so no artifact can touch the detail pane. Enter on a task opens
        # the reader (B2); a heading folds, as a click on it does.
        key = event.row_key.value if event.row_key else None
        self._picked_row(str(key) if key is not None else None)

    def on_pickable_table_row_picked(self, event: PickableTable.RowPicked) -> None:
        # A real mouse click on a data row (posted from inside the widget's click
        # path, where DataTable stops the event before it can bubble).
        # Header/blank clicks never post this, so they can't clobber a selected
        # feed event — and rebuilds can't reach it at all.
        key = event.row_key.value if event.row_key else None
        self._picked_row(str(key) if key is not None else None)

    def _picked_row(self, key: str | None) -> None:
        """A Work row picked, by Enter or a click: a heading folds its group (``f``'s), a task
        opens in the reader (B2: a click and its key do one thing)."""
        if key is not None and key.startswith(GROUP_ROW):
            self._fold(key.removeprefix(GROUP_ROW))
            return
        self._show_task_detail(key)
        if key is not None and key in self._tasks_by_id:
            self.open_reader(key)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        # OptionSelected (click / Enter) only, mirroring the task table: an
        # append/scroll never posts it, so a feed selection is stable.
        if event.option is None or event.option.id is None:
            return
        stored = self._events_by_id.get(event.option.id)
        if stored is None:
            return
        self._show_event_detail(stored)

    def _show_event_detail(self, stored: TeamEvent) -> None:
        self.detail_moment = (stored.session_id, stored.created_at)
        self._show_detail(self._event_detail(stored))
        self._detail_event = stored

    def _event_detail(self, stored: TeamEvent) -> Text:
        """A Stream line in full, its author in their role's ink (BF13)."""
        detail = watch._event_detail(
            stored, self._roles, self._names, role_styles=self._role_styles()
        )
        if self._moment_transcript() is not None:
            detail.append(TRANSCRIPT_HINT, style="dim")
        return detail

    # --- the reader (B2) ----------------------------------------------------------------

    READER_HIDES: ClassVar[frozenset[str]] = frozenset(
        {
            "toggle_board",
            "toggle_done",
            "fold_group",
            "toggle_autoscroll",
            "toggle_select",
            "search",
            "lane_item",
            "resize",
            "reset_sizes",
        }
    )
    """The keys that act on what the reader covers: off, and out of the footer, while it is
    open. ``o`` (the transcript at that moment) and Esc stay."""

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in OF_THE_ENDED and not any(seat.ended for seat in self.managers):
            return False  # the keys are the screen's then: a stopped manager's board has them
        return self._reading is None or action not in self.READER_HIDES

    def open_reader(self, task_id: str) -> None:
        """Show ``task_id`` full height: the task in full, then its history — every event that
        names it, oldest first, read off the UI thread (``team.task_history``). Esc closes."""
        task = self._tasks_by_id.get(task_id)
        if task is None:
            return
        self._reading = task_id
        self._reader_authors = set()
        self.add_class("reading")
        self.refresh_bindings()
        self._apply_layout()
        self._render_reader(task, None)
        reader = self.query_one("#reader", VerticalScroll)
        reader.border_title = f"#{task.number} — Esc goes back" if task.number else "Esc goes back"
        reader.scroll_home(animate=False)
        reader.focus()
        self.run_worker(
            functools.partial(team_service.task_history, task),
            name=HISTORY_WORKER,
            group=HISTORY_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    def _render_reader(self, task: TeamTask, history: Sequence[TeamEvent] | None) -> None:
        why = team_service.stopped_because(task) if task.status in watch.STOPPED_BECAUSE else None
        text = watch._task_detail(task, self._statuses, self._names, why=why, now=_now())
        text.append("\n\nhistory", style="bold")
        if history is None:
            text.append("\nreading…", style="dim")
        elif not history:
            text.append("\nnothing on the board names it yet", style="dim")
        self._reader_history = history
        role_styles = self._role_styles()
        for event in history or ():
            emoji, name, style = watch._who(
                event, self._roles, self._names, role_styles=role_styles
            )
            verb_emoji, verb = watch._KIND_VERB.get(event.kind, ("•", event.kind))
            text.append(f"\n{watch.clock(event.created_at)}  ", style="dim")
            text.append(f"{emoji} {name} ", style=style)
            first, *rest = watch.shown_text(event).split("\n")
            # A task move without the title the heading says (BF4, the B3 audit's item 3):
            # "🤝 claimed", "📤 sent to review — <note>". Any other line says its text.
            moved = untitled(first, task.title) if event.kind in team_service.TASK_MOVES else None
            if moved is None:
                text.append(f"{verb_emoji} {verb}: ", style="bold")
                text.append(first)
            else:
                text.append(f"{verb_emoji} {UNTITLED_VERBS.get(event.kind, verb)}", style="bold")
                text.append(moved)
            for line in rest:
                text.append(f"\n    {line}")
        self.reader_text = text.plain
        self.query_one("#reader-text", Static).update(text)

    @on(Worker.StateChanged)
    def _history_answered(self, event: Worker.StateChanged) -> None:
        if event.worker.group != HISTORY_WORKER or event.state is not WorkerState.SUCCESS:
            return
        task = self._tasks_by_id.get(self._reading or "")
        if task is not None and isinstance(event.worker.result, list):
            history: list[TeamEvent] = event.worker.result
            authors = {e.session_id for e in history if e.session_id}
            if self._unread(authors):
                # Its history names sessions the board does not show: read with the board's
                # (#44), so each is named as the board names it.
                self._reader_authors = authors
                self._read_on_demand(authors)
            self._render_reader(task, history)

    def action_back(self) -> None:
        """Esc: out of the reader, else off the Stream's filter (B2)."""
        if self._reading is not None:
            self.action_close_reader()
        elif self.stream_filter or self.query_one("#feedpane").has_class("searching"):
            self._end_search(keep=False)
        elif isinstance(self.screen, ModalScreen):
            raise SkipAction  # nothing to go back from: the dialog it is in closes

    def action_search(self) -> None:
        """``/``: filter the Stream — the Stream shown first if Work had the column."""
        if self._reading is not None:
            return
        if not self._wide():
            self.pane = STREAM
            self._apply_layout()
        self.query_one("#feedpane").add_class("searching")
        search = self.query_one("#stream-search", Input)
        search.value = self.stream_filter
        search.can_focus = True
        search.focus()

    @on(Input.Changed, "#stream-search")
    def _search_typed(self, event: Input.Changed) -> None:
        event.stop()
        self.stream_filter = event.value.strip()
        self._refilter()
        self._remember_view()

    @on(Input.Submitted, "#stream-search")
    def _search_kept(self, event: Input.Submitted) -> None:
        event.stop()
        self._end_search(keep=True)

    def _end_search(self, *, keep: bool) -> None:
        """Close the filter's field; ``keep`` the filter it holds, or clear it."""
        self.query_one("#feedpane").remove_class("searching")
        self.query_one("#stream-search", Input).can_focus = False
        if not keep and self.stream_filter:
            self.stream_filter = ""
            self._refilter()
            self._remember_view()
        self._retitle_feed()
        self.query_one("#feed").focus()

    def action_close_reader(self) -> None:
        """Back from the reader to the board, the task still under the cursor."""
        if self._reading is None:
            return
        self._reading = None
        self._reader_authors = set()
        self.reader_text = ""
        self.remove_class("reading")
        self.refresh_bindings()
        self._apply_layout()
        self.query_one("#tasks").focus()

    # --- actions -------------------------------------------------------------------

    def action_toggle_done(self) -> None:
        """``d``: unfold Done, or fold it again — Work shown first if it was out of sight, or
        the key changed a table nobody could see."""
        self._show_work()
        self._fold("done")

    def action_open_transcript(self) -> None:
        """Jump into the author session's transcript around the selected moment."""
        target = self._moment_transcript()
        if target is None:
            self.notify(
                "no transcript for this item (session predates transcript capture, "
                "or it was a CLI/remote action)",
                timeout=5,
                markup=False,
            )
            return
        transcript, when = target
        line = watch.transcript_line_near(transcript, when)
        error = watch.action_open_transcript(self.app, watch._transcript_command(transcript, line))
        if error is not None:
            self.notify(
                f"could not open transcript: {error}", severity="error", timeout=6, markup=False
            )

    def _feed_title(self) -> str:
        title = "stream"  # the switch's word for it (B2)
        if self._select_mode:
            return f"{title} — SELECT MODE (drag to select, c copies, v resumes)"
        said = []
        if not self.autoscroll:
            said.append("autoscroll off")
        if self.is_mounted and self._wide() and self._work_hidden:
            said.append(TASKS_HIDDEN)
        if self.stream_filter:
            shown = self.query_one("#feed", OptionList).option_count if self.is_mounted else 0
            said.append(
                f"filter “{self.stream_filter}”: {shown} of {len(self._feed_order)} · Esc clears"
            )
        return " — ".join([title, *said])

    def _retitle_feed(self) -> None:
        """The feed's title as it reads now, on whichever of the two shows the feed."""
        feed = self.query_one("#feed", OptionList)
        shown = self.query_one("#feedtext") if feed.has_class("hidden") else feed
        shown.border_title = self._feed_title()

    def action_toggle_autoscroll(self) -> None:
        self.autoscroll = not self.autoscroll
        feed = self.query_one("#feed", OptionList)
        feed.border_title = self._feed_title()
        if self.autoscroll:
            feed.scroll_end(animate=False)
            self.call_after_refresh(self._recount_unseen)  # at its end, nothing is unseen

    def action_toggle_select(self) -> None:
        """Swap the live feed for a frozen, mouse-selectable text view."""
        self._select_mode = not self._select_mode
        feed = self.query_one("#feed", OptionList)
        wrap = self.query_one("#feedtext", VerticalScroll)
        if self._select_mode:
            self._paint_select_text()
            feed.add_class("hidden")
            wrap.add_class("active")
            wrap.border_title = self._feed_title()
            # Anchored, not scrolled once: the layout that shows the copy puts it at its end.
            # One scroll_end after the next refresh read the box as it was before the copy was
            # laid out whenever the screen ran it first, and left the copy at its oldest line.
            # The copy fills the box at least (#feedstatic), so a short one stays at the top.
            # A scroll of the person's lets go of the anchor; the next freeze takes it again.
            wrap.anchor()
        else:
            feed.remove_class("hidden")
            wrap.remove_class("active")
            feed.border_title = self._feed_title()
            self._restream_if_switched()  # a set of marks chosen while it was frozen (IC1)
            self.refresh_data()  # apply the backlog accumulated while frozen
            if self.autoscroll:
                feed.scroll_end(animate=False)

    def _paint_select_text(self) -> None:
        """Select mode's frozen copy of the feed, its needs-you mark in the theme's ink (OA3),
        or none in silence mode (OA2), its authors in their roles' (BF13)."""
        mark_style = needs_you_style(self.app)
        quiet = silenced(self)
        role_styles = self._role_styles()
        snapshot = Text()
        for event_id in self._feed_order:
            snapshot.append(
                watch.feed_line(
                    self._events_by_id[event_id],
                    self._roles,
                    self._names,
                    mark_style=mark_style,
                    quiet=quiet,
                    role_styles=role_styles,
                )
            )
            snapshot.append("\n")
        self.query_one("#feedstatic", Static).update(snapshot)

    def action_copy_selection(self) -> None:
        """Copy the mouse-selected text (select mode) to the clipboard."""
        getter = getattr(self.screen, "get_selected_text", None)
        selected = getter() if callable(getter) else None
        if not selected:
            self.notify(
                "nothing selected — v enters select mode, then drag", timeout=4, markup=False
            )
            return
        copy_and_tell(self.app, selected, f"copied {len(selected)} chars", timeout=3)

    def action_toggle_board(self) -> None:
        """``b``: below :data:`WIDE_FROM`, Work or the Stream (B2); wide, the Work column off
        or on (B1). The focus goes with what comes into sight."""
        if self._wide():
            self._work_hidden = not self._work_hidden
        else:
            self.pane = STREAM if self.pane == WORK else WORK
        self._apply_layout()
        if not self.query_one("#board-side").has_class("collapsed"):
            self.query_one("#tasks").focus()
        else:
            self._feed_shown().focus()

    def on_board_switch_picked(self, event: BoardSwitch.Picked) -> None:
        if event.pane != self.pane:
            self.action_toggle_board()

    def action_refresh_now(self) -> None:
        self.refresh_data()

    def action_resize(self, line: str, sign: int) -> None:
        """``[ ]`` Work's width, ``( )`` the team block's height, ``{ }`` the detail pane's: a
        line's drag, by key, remembered as the drag is."""
        divider = self.query_one(f"#{line}", Divider)
        if divider.display:
            divider.step(sign * DIVIDER_STEP)

    def action_reset_sizes(self) -> None:
        """``=``: every line back to the stylesheet's size, as a double-click puts one back."""
        for line in DIVIDER_KEYS:
            self.query_one(f"#{line}", Divider).reset()

    def _wide(self) -> bool:
        return self.size.width >= WIDE_FROM

    def _show_work(self) -> None:
        """Work into sight, whatever hid it: a card it is asked to go to is in it."""
        self._work_hidden = False
        self.pane = WORK
        self._apply_layout()

    def _apply_layout(self) -> None:
        """Lay the halves out for the panel's width: side by side from :data:`WIDE_FROM`, one at
        a time below it, under the switch that says which.

        Focus inside a half going out of sight moves to the half that shows. Left on a hidden
        table it went to nothing, and with nothing focused no key reaches this panel: the next
        ``b`` could not bring it back.
        """
        wide = self._wide()
        work = not self._work_hidden if wide else self.pane == WORK
        stream = wide or self.pane == STREAM
        side = self.query_one("#board-side")
        side.set_class(not work, "collapsed")
        self.query_one("#feedpane").set_class(not stream, "collapsed")
        self.query_one("#side-divider").set_class(not (wide and work), "collapsed")
        switch = self.query_one(BoardSwitch)
        switch.display = not wide and self._reading is None
        switch.show(self.pane)
        alone = work and not stream
        if alone != side.has_class("alone"):
            if alone:
                self._side_width = side.styles.inline.width  # the line's, kept for the way back
            side.set_class(alone, "alone")
            side.styles.width = None if alone else self._side_width
        self._keep_alone()
        if self.size.width > 0 and self.size.height > 0:
            # The ceilings for the layout just set, not the last resize's: a cap from the
            # side-by-side layout left Work at 67 of 100 alone (B2's tester, #695).
            self._fit(self.size.width, self.size.height)
        if stream and self._reading is None and self._catch_up:
            self._catch_up = False
            feed = self.query_one("#feed", OptionList)
            self.call_after_refresh(feed.scroll_end, animate=False)
        elif stream and self._reading is None and self.unseen:
            self.call_after_refresh(self._recount_unseen)  # shown again: laid out, it counts
        self._retitle_feed()
        self._remember_view()  # the half shown, when b or a pick moved it
        focused = self.app.focused
        if focused is None or self not in focused.ancestors:
            return
        if not work and side in focused.ancestors_with_self:
            self._feed_shown().focus()
        elif not stream and self.query_one("#feedpane") in focused.ancestors_with_self:
            self.query_one("#tasks").focus()

    def _keep_alone(self) -> None:
        """Work's width, kept: beside the Stream, what its line set is noted; with the column to
        itself, a width its line writes (the remembered one, restored a refresh after mount) is
        noted and cleared, so Work fills the column (the ``alone`` rule) and gets it back when
        the Stream returns. Called on every resize of the column."""
        side = self.query_one("#board-side")
        width = side.styles.inline.width
        if not side.has_class("alone"):
            self._side_width = width
        elif width is not None:
            self._side_width = width
            side.styles.width = None

    def on_resize(self, event: events.Resize) -> None:
        self._apply_layout()
        if event.size.width > 0 and event.size.height > 0:
            self._fit(event.size.width, event.size.height)
            self.call_after_refresh(self._recount_unseen)  # a taller feed may show them now
            if self.managers:
                self.call_after_refresh(self._refit_team)  # fitted to the block's own width

    def _fit(self, width: int, height: int) -> None:
        """Write the column's and the detail pane's ceilings from the panel's size.

        Each is the panel less its line and what the other side must keep —
        the feed's ``min-width``, the board's ``min-height`` above the detail
        pane — so Textual clamps the dragged part on every layout pass and a
        shrinking terminal re-clamps it with no handler. Too small for both
        minimums, the dragged part's floor wins.
        """
        side = self.query_one("#board-side")
        side.styles.max_width = (
            None
            if side.has_class("alone")
            else max(floor_of(side), width - 1 - floor_of(self.query_one("#feedpane")))
        )
        detail = self.query_one("#detailwrap")
        strip = self.query_one(NeedsYouLane)
        ceiling = (
            height
            - 1
            - (1 if self.query_one(WrappedLine).display else 0)
            - floor_of(strip, "height")
            - (0 if self._wide() else 1)  # the switch's line
            - floor_of(self.query_one("#board-main"), "height")
        )
        if self.managers:
            # The shared board lists every manager, and as many tasks as a board always did,
            # before the detail pane takes its share: on 80x24 it showed two managers of three,
            # or one row of tasks. Tall enough for all, nothing is taken.
            block = min(len(self.managers), MANAGERS_SHOWN) + 2
            line = 1 if self.query_one(WrappedLine).display else 0
            above = strip.outer_size.height + line + (0 if self._wide() else 1) + block
            ceiling = min(ceiling, height - above - 2 - SHARED_TASKS)
        detail.styles.max_height = max(floor_of(detail, "height"), ceiling)
