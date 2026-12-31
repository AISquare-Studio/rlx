"""The Accounts page's menus (#106, the owner's pick of 2026-12-04).

- **+ Add … account ▾** (:class:`AddAccountMenu`): the ▾ beside the page's add button lists every
  kind of account rlx makes — Claude Code, each other agent with account slots (Codex; Kimi
  Code, *Kimi Code (native, experimental)*, where it is offered), Kimi (Claude Code on a Kimi
  Code Console key, :data:`KIMI_KEY`) and Amazon Ergo (Claude Code on an Amazon Bedrock API
  key) — and answers the one chosen. The kind the button
  itself adds carries a ✓ and has the cursor. An agent that is not installed stays listed, dim,
  with its install page (never a command: asq names none, R13): the page says so when it is
  chosen, and makes nothing (the owner asked where Codex was while its button hid until it was
  installed).
- **How does it sign in?** (:class:`SignInMenu`): what follows for an agent with several ways to
  (``AgentAccounts.sign_ins``: opencode's account, or a provider's key).
- **⋯** (:class:`AccountRowMenu`): a narrow table's row folds its action and its arranging
  buttons into one menu, so the names keep their whole column.

They open under what was pressed, as the sidebar's ``+`` menu does (``ui.add_menu``), and answer
``None`` at Esc or a click off the menu.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import ClassVar, NamedTuple

from rich.cells import cell_len
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.geometry import Region
from textual.screen import ModalScreen
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from aisquare.core import experimental, kimi_accounts
from aisquare.core.agent_adapters import claude_provider
from aisquare.models import AccountsOverview, SignIn

KIMI_KEY = "kimi-key"
"""The add menu's entry for a Claude Code account on a Kimi Code key: not an agent of its own,
so an id no agent has (Kimi Code the agent, whose slots it lists beside this one, is
``kimi``)."""

ERGO = "ergo"
"""The add menu's entry for a Claude Code account on Amazon Ergo, from an Amazon Bedrock API
key: not an agent of its own either."""

KEY_KINDS: frozenset[str] = frozenset({KIMI_KEY, ERGO})
"""The entries that add a Claude Code account on another provider's key (a box, no sign-in
window): Kimi's and Ergo's (``claude_provider.PROVIDERS``)."""

NATIVE_KIMI = kimi_accounts.AGENT
"""Native Kimi Code's entry: its agent's id."""

_KEPT_AS = {KIMI_KEY: claude_provider.KIMI, NATIVE_KIMI: "kimi-native"}
"""How a chosen kind is kept for the next start (``views.accounts.ADD_KIND_KEY``) where that is
not its id. rc/0.10.5 kept its Kimi-key entry as its provider's name (``claude_provider.KIMI``,
``kimi``) before native Kimi Code took that word as its id, so a choice kept then still lands on
the key; native Kimi Code is kept as a word nothing kept before (NIT-1 of the test of #993)."""


def kept_as(kind: str) -> str:
    """The word ``kind`` is kept as (:data:`_KEPT_AS`)."""
    return _KEPT_AS.get(kind, kind)


def kept_kind(word: str) -> str:
    """The kind a kept ``word`` names: :func:`kept_as` undone. A word kept as a kind's own id
    (``kimi-key``, by a build between the two) names that kind still."""
    return next((kind for kind, kept in _KEPT_AS.items() if kept == word), word)


class AccountKind(NamedTuple):
    """One entry of the add menu: what it adds (an agent's id, or one of :data:`KEY_KINDS`), its
    mark and
    name, what it says beside them, whether what it needs is installed, whether it is the
    default: the kind the page's add button names and adds, and its release stage's mark
    (``types.stage_mark``: ``" (beta)"``, ``" (experimental)"``, ``""`` for a stable kind),
    which follows the name here and nowhere in the button's own words."""

    kind: str
    mark: Text
    name: str
    detail: str
    installed: bool
    default: bool = False
    stage: str = ""

    @property
    def parts(self) -> tuple[str, str, str]:
        """The name as the menu says it, in three parts: the name's words, the stage's (dim),
        and what closes them. ``("Amazon Ergo", " (beta)", "")``; a name that ends in its own
        parenthesis takes the stage into it, so no name reads two in a row:
        ``("Kimi (Claude Code on a Kimi key", ", beta", ")")`` (the test of #993)."""
        word = self.stage.strip()
        if self.name.endswith(")") and word.startswith("(") and word.endswith(")"):
            return self.name[:-1], f", {word[1:-1]}", ")"
        return self.name, self.stage, ""

    @property
    def shown(self) -> str:
        """``Amazon Ergo (beta)``: the name as the menu says it, with its stage's mark
        (:attr:`parts`: ``Kimi (Claude Code on a Kimi key, beta)``)."""
        return "".join(self.parts)


MENU_FRAME = 4
"""The cells a menu's box takes around its widest option: its border and the option's padding.
A line that fits ``screen width - MENU_FRAME`` is drawn on one line (``_AnchoredMenu.on_mount``).
"""

_LEAD = 5
"""A :func:`kind_line`'s cells before its name: the default's ✓ and a space (or two spaces),
the mark's two and a space."""

_GAP = 2
"""A :func:`kind_line`'s cells between its name column and its detail."""


def name_column(kinds: Sequence[AccountKind], room: int | None = None) -> int:
    """How wide the add menu's name column is: its widest name as shown (``AccountKind.shown``,
    with a beta or experimental kind's mark), so that every detail starts in one column, while
    the widest line then fits in ``room`` (the cells a line has on screen; ``None``: not known
    yet). Where it would not, the column narrows to what lets the longest
    detail fit, and a name wider than that runs on into its own row's detail, so no entry
    wraps: the Kimi-key entry's 32-cell name (decision 134) wrapped Codex's install page at
    100 columns (N2 of #861)."""
    widest = max((cell_len(entry.shown) for entry in kinds), default=0)
    if room is None:
        return widest
    longest = max((cell_len(entry.detail) for entry in kinds), default=0)
    if _LEAD + widest + _GAP + longest <= room:
        return widest
    return max(0, room - _LEAD - _GAP - longest)


def kind_line(entry: AccountKind, *, name_width: int) -> Text:
    """``✓ ✻  Claude Code  2.1.335 · /usr/bin/claude · the default``: one entry's words (its mark
    two cells wide, ``agent_marks``), the ✓ on the default alone and first, where a narrow
    terminal never cuts it; dim as a whole where what it needs is not installed. A beta or
    experimental kind's mark follows its name, dim (``✻  Amazon Ergo (beta)``), inside the
    name's own parenthesis where it ends in one (:attr:`AccountKind.parts`)."""
    line = Text(no_wrap=True, overflow="ellipsis")
    line.append("✓ " if entry.default else "  ", style="" if entry.installed else "dim")
    # Not installed: its mark too, in no agent's colour (AC5 of #6762: a fact, not an alarm).
    line.append_text(entry.mark if entry.installed else Text(entry.mark.plain, style="dim"))
    line.append(" ")
    name, stage, close = entry.parts
    line.append(name, style="" if entry.installed else "dim")
    line.append(stage, style="dim")
    line.append(close, style="" if entry.installed else "dim")
    line.append(" " * (name_width - cell_len(entry.shown)))
    line.append("  ")
    line.append(entry.detail, style="dim")
    return line


class _AnchoredMenu(ModalScreen[str | None]):
    """A box of options under ``anchor`` (where its button is on screen), as wide as its widest
    option: answers the chosen option's id, or ``None`` at Esc or a click off the box."""

    CSS = """
    _AnchoredMenu { align: left top; background: $background 20%; }
    _AnchoredMenu .account-menu { height: auto; border: round $accent; background: $surface; }
    _AnchoredMenu OptionList { height: auto; border: none; padding: 0; }
    """
    SCOPED_CSS: ClassVar[bool] = False
    """Each rule above starts with ``_AnchoredMenu``, the base of every menu: scoped, Textual
    would prefix them with each subclass's own name and none would match."""
    BINDINGS: ClassVar = [("escape", "close_menu", "close")]

    TITLE: ClassVar[str] = ""
    BOX_ID: ClassVar[str] = ""
    OPTIONS_ID: ClassVar[str] = ""
    RIGHT: ClassVar[bool] = False
    """Whether the box ends under its button's right edge (a row's ⋯, at the line's end) or
    starts under its left (the add button's ▾)."""

    def __init__(
        self, anchor: Region, options: Sequence[tuple[str, Text | str]], *, first: int = 0
    ) -> None:
        super().__init__()
        self.near = anchor
        self.options = list(options)
        self.first = first
        """The option the cursor is on as the box opens."""

    def compose(self) -> ComposeResult:
        box = Vertical(classes="account-menu", id=self.BOX_ID)
        box.border_title = self.TITLE
        with box:
            yield OptionList(
                *(Option(words, id=entry) for entry, words in self.options), id=self.OPTIONS_ID
            )

    def on_mount(self) -> None:
        self._place()
        options = self.query_one(OptionList)
        options.highlighted = self.first
        options.focus()

    def _place(self) -> None:
        """The box as wide as its widest option, where all of it is on the screen."""
        box = self.query_one(f"#{self.BOX_ID}", Vertical)
        screen_width, rows = self.app.size
        widest = max(
            (Text(words).cell_len if isinstance(words, str) else words.cell_len)
            for _, words in self.options
        )
        width = min(screen_width, max(widest, len(self.TITLE) + 2) + MENU_FRAME)
        height = self._lines(width - 2) + 2  # inside its round border, and the border
        x = self.near.right - width if self.RIGHT else self.near.x
        box.styles.width = width
        box.styles.offset = (
            max(0, min(x, screen_width - width)),
            max(0, min(self.near.y + 1, rows - height)),
        )

    def _lines(self, width: int) -> int:
        """How many lines the options take ``width`` cells wide: one each, and more for one
        that wraps (an install link at 80 columns), so the box is placed to fit whole and
        never runs off the bottom of the screen (EG2 review, finding 9)."""
        console = self.app.console
        return sum(
            # The OptionList wraps a prompt whatever its own no_wrap says: count it so too.
            len(
                (Text(words) if isinstance(words, str) else words).wrap(
                    console, max(1, width), no_wrap=False, overflow="fold"
                )
            )
            for _, words in self.options
        )

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(event.option.id)

    def on_click(self, event: events.Click) -> None:
        # A click that reaches the screen itself fell outside the menu: close, as Esc does.
        if event.widget is self:
            self.dismiss(None)

    def action_close_menu(self) -> None:
        self.dismiss(None)


class AddAccountMenu(_AnchoredMenu):
    """The ▾ beside the page's add button: one entry per :class:`AccountKind`, Claude Code first,
    the cursor on the default. Answers the chosen entry's ``kind``. ``kinds_in``
    gives the entries of a newer frame (:meth:`show_frame`)."""

    TITLE = "Add an account"
    BOX_ID = "accounts-add-menu"
    OPTIONS_ID = "accounts-add-options"

    def __init__(
        self,
        anchor: Region,
        kinds: Sequence[AccountKind],
        *,
        kinds_in: Callable[[AccountsOverview], Sequence[AccountKind]] | None = None,
    ) -> None:
        self.kinds = list(kinds)
        self.kinds_in = kinds_in
        super().__init__(
            anchor,
            self._entries(room=None),
            first=next((index for index, entry in enumerate(kinds) if entry.default), 0),
        )

    def _entries(self, *, room: int | None) -> list[tuple[str, Text | str]]:
        width = name_column(self.kinds, room)
        return [(entry.kind, kind_line(entry, name_width=width)) for entry in self.kinds]

    def compose(self) -> ComposeResult:
        # The screen's width is known now: the name column fits it (`name_column`), where
        # native Kimi Code is on. Off, the menu is 0.10.5's at every width, its column the
        # widest name (n1 of the review of #993): no entry there is wide enough to wrap one.
        self._fit()
        yield from super().compose()

    def _fit(self) -> None:
        wide = experimental.kimi_enabled()
        self.options = self._entries(room=self.app.size.width - MENU_FRAME if wide else None)

    def show_frame(self, overview: AccountsOverview) -> None:
        """The entries as ``overview`` has them: an agent installed while the menu is open can be
        added from it. The cursor stays on its entry."""
        if self.kinds_in is None or not self.is_mounted:
            return
        kinds = list(self.kinds_in(overview))
        if kinds == self.kinds:
            return
        self.kinds = kinds
        self._fit()
        options = self.query_one(OptionList)
        at = options.highlighted_option.id if options.highlighted_option is not None else None
        options.clear_options()
        options.add_options(Option(words, id=entry) for entry, words in self.options)
        ids = [entry for entry, _words in self.options]
        options.highlighted = ids.index(at) if at in ids else 0
        self._place()


class SignInMenu(_AnchoredMenu):
    """How a new account of an agent with several ways to sign in does
    (``AgentAccounts.sign_ins``). Answers the chosen one's name."""

    TITLE = "How does it sign in?"
    BOX_ID = "account-sign-in-menu"
    OPTIONS_ID = "account-sign-in-options"

    def __init__(self, anchor: Region, ways: Sequence[SignIn]) -> None:
        super().__init__(anchor, [(way.name, way.label) for way in ways])


class AccountRowMenu(_AnchoredMenu):
    """A narrow table's ⋯: the row's action and its arranging buttons
    (``AccountRow.menu_entries``). Answers ``login``, ``toggle`` or ``remove``."""

    TITLE = "Account"
    BOX_ID = "account-row-menu"
    OPTIONS_ID = "account-row-options"
    RIGHT = True
