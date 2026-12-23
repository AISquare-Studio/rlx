"""Settings' one component kit (SU1): every settings page is built of these, and styled here.

A settings page is an invisible two-column table: a label column, one width for the whole page,
and a control column, where every control starts at the same x, on its label's line.

- :class:`Section`: a bold title; the same top margin everywhere. What it holds (its ``about``)
  is said in the page's :class:`HelpPanel` (SU2), not under it.
- :class:`SettingRow`: the base of every setting. Its label wraps in the label column, its control
  sits in the control column, on the label's first line; one blank line follows each row but the
  last of its container (what follows the container brings its own). Every control is one line
  tall. Its ``help`` is not drawn: it is what the page's :class:`HelpPanel` says while the mouse
  is on the row, or the keyboard (SU2), and what *Search settings* matches. Only what is so
  now, a ``status`` (*Detected: iTerm2*, a service that is not running), and a refusal
  (``save_model``) are drawn under the row, the row's width.
  Select and Input share one width (and Power saver's ``Slider``, ``cli.ui.widgets.slider``,
  takes it too); a ``wide`` row is the only way to a wider control (an account, a path). A
  Switch keeps its natural size; a Button is compact. A Checkbox carries its own words, so its
  row has no label column (``label=None``): the box starts where labels start. An action's row
  is the same: its buttons where labels start (as the Settings hub's links).
- :class:`RowGroup`: rows that go together, packed, one blank line after the group: a role's
  fields under its name, a list of boxes.
- :class:`Note`: a dim paragraph under a row or a section, the width of the page: what is so,
  or a page's own word.
- :class:`ButtonRow`: compact buttons side by side, one cell apart.
- :class:`HelpPanel` and :class:`ExplainsSettings`: the one fixed place at the bottom of a page
  that says what a setting does (SU2): the one the mouse is on, else the one the keyboard is on,
  as a game's description panel does. A keyboard never hovers: a tooltip would leave it out.
- :class:`SettingsSearch`: *Search settings*, over every :class:`SettingRow` of a page: its
  index is the rows themselves, read as it is typed in, so a new setting is found with no work.
- :class:`DurationInput`: a length of time, typed as a person says it (``5``, ``90 min``,
  ``1h30m``), shown as it is kept (``1 h 30 min``), refused off its range (QT1).
- :func:`whole_number`: a whole number typed in a text field, read only inside its setting's
  range (SF1): a pasted number of hundreds of digits is refused in the field's own words, and
  never reaches ``config.toml``, whose integers are 64-bit.
"""

from __future__ import annotations

import math
import re
import weakref
from collections.abc import Iterable
from typing import Any, ClassVar, NamedTuple

from rich.cells import cell_len
from rich.text import Text
from textual import events, on
from textual.actions import SkipAction
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.dom import DOMNode
from textual.widget import Widget
from textual.widgets import (
    Button,
    Checkbox,
    Collapsible,
    Input,
    Label,
    OptionList,
    Static,
    TabbedContent,
    TabPane,
)
from textual.widgets.option_list import Option

from aisquare.cli.ui.save_model import CommitInput

CONTROL_WIDTH = 26
"""Every Select's and Input's width, in cells, but a ``wide`` row's."""

SEARCH_ID = "settings-search"
SEARCH_RESULTS_ID = "settings-search-results"
SEARCH_PLACEHOLDER = "Search settings"
SEARCH_LIMIT = 8
"""The most results the list shows: a short list, the closest first."""
NO_MATCH = "no setting matches"
CRUMB = " \u203a "
"""Between the tab, the section and the setting in a result (a single right-pointing angle
quotation mark), as ``Tab / Section / Setting`` is written here."""


class Section(Static):
    """A section's heading: its title in bold. What it holds (``about``) is not drawn: the
    page's :class:`HelpPanel` says it for a row of the section with no help of its own, and
    while the mouse is on the title (SU2)."""

    DEFAULT_CSS = """
    Section { height: auto; margin-top: 1; }
    """

    def __init__(
        self, title: str, about: str | None = None, *, id: str | None = None, classes: str = ""
    ) -> None:
        self.title = title
        self.about = about
        super().__init__(Text(title, style="bold"), id=id, classes=classes)


class Note(Static):
    """A dim paragraph, the width of the page, under the row or section it is about."""

    DEFAULT_CSS = """
    Note { height: auto; color: $text-muted; }
    """

    def __init__(self, text: str | Text = "", *, id: str | None = None, classes: str = "") -> None:
        super().__init__(Text(text) if isinstance(text, str) else text, id=id, classes=classes)


class ButtonRow(Horizontal):
    """Compact buttons side by side, one cell apart, on one line."""

    DEFAULT_CSS = """
    ButtonRow { height: auto; width: 1fr; }
    ButtonRow > Button { width: auto; min-width: 0; margin-right: 1; }
    """

    def __init__(self, *buttons: Button, id: str | None = None, classes: str = "") -> None:
        for button in buttons:
            button.compact = True
        super().__init__(*buttons, id=id, classes=classes)


class SettingRow(Vertical):
    """One setting: a line of its label (wrapping in the page's label column) and its control
    (in the control column, on the label's first line). One blank line follows it, but in a
    :class:`RowGroup`.

    ``label`` is the words, or a :class:`Label` made elsewhere (one with an id or a tooltip);
    ``None`` for a control that carries its own (a Checkbox), or an action's buttons.
    ``help`` is what the setting does, in words: never drawn on the row (SU2), it is what the
    page's :class:`HelpPanel` says while the mouse or the keyboard is on the row, and what
    *Search settings* matches. ``status`` is what is so now (*Detected: iTerm2*, a service that
    is not running, a variable that decides): a :class:`Static`, often with an id its page
    updates, drawn under the line, the width of the row (under a box's words).
    ``wide`` gives the control the rest of the row (an account, a path); ``nested`` indents the
    label under the row above it (a role's fields under its name). Every control is made one
    line tall here (``compact``)."""

    DEFAULT_CSS = """
    SettingRow { height: auto; width: 1fr; margin-bottom: 1; }
    SettingRow:last-child { margin-bottom: 0; }
    SettingRow > .setting-line { height: auto; width: 1fr; }
    SettingRow > .setting-line > .setting-label {
        width: 40%; min-width: 14; max-width: 32; height: auto; padding-right: 1;
    }
    SettingRow.-nested > .setting-line > .setting-label { padding-left: 2; }
    SettingRow > .setting-status { width: 1fr; height: auto; color: $text-muted; }
    SettingRow.-nested > .setting-status { padding-left: 2; }
    SettingRow.-box > .setting-status { padding-left: 4; }
    SettingRow > .setting-line > Select, SettingRow > .setting-line > Input { width: 26; }
    SettingRow > .setting-line > Select SelectCurrent Static#label {
        text-wrap: nowrap; text-overflow: ellipsis;
    }
    SettingRow.-wide > .setting-line > Select, SettingRow.-wide > .setting-line > Input {
        width: 1fr; max-width: 60; margin-right: 1;
    }
    /* A compact field or pick has no border: a tint of its own says it can be typed in or picked
       from, on any ground (a fold's is within a step of the field's). The rules are types and
       one pseudo-class, so a rule with a class of its own ranks over them: Input's
       ``.-textual-compact.-invalid`` tints a refused value as ever. */
    SettingRow Input, SettingRow Select SelectCurrent { background-tint: $foreground 7%; }
    SettingRow Input:focus, SettingRow Select:focus SelectCurrent {
        background-tint: $foreground 15%;
    }
    SettingRow > .setting-line > Switch {
        border: none; height: 1; padding: 0 1; background: $panel;
    }
    /* Kept under Switch's own ``.-on .switch--slider`` (two classes, one type): on is green. */
    SettingRow Switch > .switch--slider { color: $foreground 35%; }
    SettingRow > .setting-line > Switch:focus { border: none; background-tint: $foreground 25%; }
    SettingRow > .setting-line > Button { width: auto; min-width: 0; }
    SettingRow > .setting-line > Slider { width: 26; height: 1; }
    SettingRow > .setting-line > ButtonRow { width: auto; }
    SettingRow > Checkbox { width: auto; }
    """

    def __init__(
        self,
        label: str | Label | None,
        control: Widget,
        *,
        help: str | Text | None = None,
        status: Static | None = None,
        wide: bool = False,
        nested: bool = False,
        id: str | None = None,
        classes: str = "",
    ) -> None:
        self.control = control
        if hasattr(control, "compact"):
            control.compact = True  # one line tall: Select, Input, Button, Checkbox
        self.help = help.plain if isinstance(help, Text) else (help or "")
        """What the setting does: the panel's words and the search's, never drawn here."""
        self.status = status
        if status is not None:
            status.add_class("setting-status")
        self.label: Label | None = None
        line: Widget = control
        if label is not None:
            # The line is the control's parent, a Horizontal: a refusal goes under it, above
            # the status (``save_model._under_its_row``).
            self.label = label if isinstance(label, Label) else Label(label, markup=False)
            line = Horizontal(self.label.add_class("setting-label"), control)
            line.add_class("setting-line")
        children = [line, *([status] if status is not None else [])]
        names = " ".join(
            name
            for name, on in (
                ("-inline", label is None),
                ("-box", label is None and isinstance(control, Checkbox)),
                ("-wide", wide),
                ("-nested", nested),
            )
            if on
        )
        super().__init__(*children, id=id, classes=f"row {names} {classes}".strip())

    @property
    def label_text(self) -> str:
        """The setting's words: its label's, or its Checkbox's."""
        if self.label is not None:
            return str(self.label.render())
        label = getattr(self.control, "label", None)
        return getattr(label, "plain", str(label or ""))

    @property
    def help_text(self) -> str:
        return self.help

    @property
    def explained(self) -> str:
        """What the panel says of the row: its help, else what its label's or control's tooltip
        says (a word more on a few rows, which a keyboard never sees as a tooltip); ``""`` for
        neither, when its section's ``about`` is said."""
        if self.help:
            return self.help
        for part in (self.label, self.control):
            tip = part.tooltip if part is not None else None
            if tip:
                return tip if isinstance(tip, str) else getattr(tip, "plain", "")
        return ""

    @property
    def is_setting(self) -> bool:
        """Whether the row holds a setting, as a search lists them: not an action (a button,
        beside a line that says what it does or what is so)."""
        return not isinstance(self.control, (Button, ButtonRow))


class RowGroup(Vertical):
    """Rows that go together, packed: a role's fields under its name, a list of boxes. One blank
    line follows the group, as it follows a row."""

    DEFAULT_CSS = """
    RowGroup { height: auto; width: 1fr; margin-bottom: 1; }
    RowGroup > SettingRow { margin-bottom: 0; }
    """


# --- What a setting does: one panel per page (SU2) -----------------------------------------

PANEL_LINES = 2
"""The panel's height, whatever it says: it never moves the page."""
HINT = "Point at a setting, or move to one, to see what it does."
"""What the panel says with neither the mouse nor the keyboard on a setting."""
ELLIPSIS = "\u2026"


def fit(words: str, width: int, lines: int = PANEL_LINES) -> tuple[Text, bool]:
    """``words`` wrapped at ``width`` cells, at most ``lines`` lines, the last cut with an
    ellipsis when there is more; and whether it was cut. Unmeasured (a width under one), the
    words as they are."""
    if width < 1:
        return Text(words), False
    wrapped = wrap(words, width)
    if len(wrapped) <= lines:
        return Text("\n".join(wrapped)), False
    shown = wrapped[:lines]
    last = shown[-1].rstrip()
    while last and cell_len(last) + cell_len(ELLIPSIS) > width:
        last = last[:-1]
    shown[-1] = last.rstrip() + ELLIPSIS
    return Text("\n".join(shown)), True


def wrap(words: str, width: int) -> list[str]:
    """``words`` in lines of at most ``width`` cells, broken between words; a word wider than
    that is broken where it reaches the edge."""
    lines: list[str] = []
    for paragraph in words.split("\n"):
        line = ""
        for word in paragraph.split():
            while cell_len(word) > width:
                if line:
                    lines.append(line)
                    line = ""
                head = _cells(word, width)
                lines.append(head)
                word = word[len(head) :]
            joined = f"{line} {word}" if line else word
            if cell_len(joined) <= width:
                line = joined
            else:
                lines.append(line)
                line = word
        lines.append(line)
    return lines


def _cells(word: str, width: int) -> str:
    """The longest start of ``word`` at most ``width`` cells wide (one character at least)."""
    end = 1
    while end < len(word) and cell_len(word[: end + 1]) <= width:
        end += 1
    return word[:end]


class HelpPanel(Static):
    """The page's one place that says what a setting does (SU2): two lines, fixed, dim, at the
    bottom of the page. Its page (an :class:`ExplainsSettings`) tells it what to say; longer
    words are cut at the second line with an ellipsis, and the whole of them is its tooltip."""

    # Its own ground, a step off the page's: under a page's last row, its words would read as
    # that row's line.
    DEFAULT_CSS = """
    HelpPanel { height: 2; width: 1fr; padding: 0 1; color: $text-muted; background: $boost; }
    """

    def __init__(self, *, id: str | None = None, classes: str = "") -> None:
        super().__init__(Text(HINT), id=id, classes=classes)
        self.said = HINT
        """The words it says now, whole, however many lines they take."""
        self._fitted: tuple[str, int] | None = None

    def explain(self, words: str) -> None:
        """Say ``words`` (:data:`HINT` for none)."""
        self.said = words or HINT
        self._fit()

    def on_resize(self) -> None:
        self._fit()

    def _fit(self) -> None:
        width = self.content_size.width
        if self._fitted == (self.said, width):
            return
        self._fitted = (self.said, width)
        shown, cut = fit(self.said, width)
        self.update(shown)
        self.tooltip = self.said if cut else None


def explanation(page: Widget, node: Widget | None) -> str | None:
    """What ``page``'s panel says of ``node`` (the widget under the mouse, or the one with the
    keyboard): the help of the :class:`SettingRow` it is in, else that row's section's
    ``about``; a :class:`Section`'s own ``about``. ``None`` when it is on neither, or not on
    ``page``."""
    if node is None:
        return None
    for at in (node, *node.ancestors):
        if at is page:
            return None
        if isinstance(at, SettingRow):
            if at.explained:
                return at.explained
            section = section_of(at, page)
            return (section.about or "") if section is not None else ""
        if isinstance(at, Section):
            return at.about or ""
    return None


def section_of(row: Widget, page: Widget) -> Section | None:
    """The :class:`Section` ``row`` is under: the nearest one above it in its tab (or its page,
    with no tabs), as *Search settings* names it."""
    top = next((at for at in row.ancestors if isinstance(at, TabPane)), page)
    found: Section | None = None
    for node in top.walk_children(method="depth"):
        if node is row:
            return found
        if isinstance(node, Section):
            found = node
    return None


_SHOWN: weakref.WeakKeyDictionary[App[Any], weakref.WeakSet[Widget]] = weakref.WeakKeyDictionary()
"""Each app's settings pages that have shown, for :func:`mouse_moved`."""


def mouse_moved(app: App[Any], node: DOMNode | None) -> None:
    """The mouse crossed ``node``'s edge, anywhere in ``app``: each settings page shown on its
    screen says again what is under the mouse. The app sends it every ``Enter`` and ``Leave``
    (they bubble to it). A page hears the crossings inside it itself, so those are left to it;
    this is for the ones outside, as onto a greyed control (Pause with no agent) straight from
    the sidebar: Textual sends a disabled widget no ``Enter`` nor ``Leave``, so the page hears
    of it only from the ``Leave`` of what the mouse left, outside it."""
    pages = _SHOWN.get(app)
    if not pages:
        return
    try:
        screen = app.screen
    except Exception:  # no screen yet, or none any more: nothing shown to say anything
        return
    for page in tuple(pages):
        if not isinstance(page, ExplainsSettings) or not page.is_attached:
            continue
        if page.screen is not screen or not page.region.area:
            continue
        if node is not None and (node is page or page in node.ancestors):
            continue
        page.explain_now()


class ExplainsSettings:
    """What a settings page (a widget) mixes in to keep its :class:`HelpPanel` saying what the
    setting under the mouse does, else the one the keyboard is on (SU2): a mouse over a row
    wins. It reads both as they are each time either moves (``App.mouse_over``,
    ``Screen.focused``), never the order their events arrive in. The mouse coming onto the
    panel itself leaves it as it is, to be read (and its tooltip shown); the keyboard moving
    while the mouse rests there is said, as with the mouse on no row.

    A greyed control (Pause with no agent to pause) is sent no mouse event by Textual, neither
    ``Enter`` nor ``Leave``: the page hears the mouse reach it, or leave it, from the crossing
    of the widget on its other side, ``App.mouse_over`` naming where the mouse is then. One in
    the page bubbles here; one outside it (the sidebar) the app passes on (:func:`mouse_moved`),
    to the pages that have shown."""

    async def on_show(self) -> None:
        assert isinstance(self, Widget)
        _SHOWN.setdefault(self.app, weakref.WeakSet()).add(self)
        self.explain_now(keyboard=True)  # a page kept while another showed: maybe stale

    def on_enter(self, event: events.Enter) -> None:
        self.explain_now()

    def on_leave(self, event: events.Leave) -> None:
        self.explain_now()

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        self.explain_now(keyboard=True)

    def on_descendant_blur(self, event: events.DescendantBlur) -> None:
        self.explain_now(keyboard=True)

    def explain_now(self, *, keyboard: bool = False) -> None:
        """Say what the setting under the mouse does, else the keyboard's. ``keyboard``: the
        focus moved (or the page showed), so the mouse resting on the panel holds nothing."""
        assert isinstance(self, Widget), "ExplainsSettings is mixed into a widget"
        panel = self._help_panel()
        if panel is None:
            return
        under = self.app.mouse_over
        if under is not None and (under is panel or panel in under.ancestors):
            if not keyboard:
                return
            under = None
        said = explanation(self, under)
        if said is None:
            said = explanation(self, self.screen.focused)
        panel.explain(said or "")

    def _help_panel(self) -> HelpPanel | None:
        """The page's panel, looked up once: each crossing of the mouse asks for it."""
        assert isinstance(self, Widget)
        panel = self.__dict__.get("_settings_help_panel")
        if isinstance(panel, HelpPanel) and panel.is_attached:
            return panel
        found = self.query(HelpPanel)
        panel = found.first() if found else None
        self.__dict__["_settings_help_panel"] = panel
        return panel


# --- Search settings -----------------------------------------------------------------------


class Found(NamedTuple):
    """One setting in a search's index: where it is and what it says."""

    tab: str
    section: str
    row: SettingRow
    above: str = ""
    """A nested row's: the label of the row it is under (a role's name, over its fields)."""

    @property
    def said(self) -> str:
        """``Tab / Section / Setting``, the result's one line; a nested row's setting is said
        with the row it is under, ``coder / permission``. A section named as its tab is said
        once."""
        section = "" if self.section.lower() == self.tab.lower() else self.section
        parts = (self.tab, section, self.above, self.row.label_text)
        return CRUMB.join(part for part in parts if part)

    @property
    def words(self) -> str:
        """What a search matches, in lower case: the setting's label (with the row it is under)
        and its help."""
        return f"{self.above} {self.row.label_text} {self.row.help_text}".lower()


def index(root: Widget) -> list[Found]:
    """Every setting's :class:`SettingRow` under ``root`` (not an action's), in page order, with
    its tab and section: the nearest :class:`Section` above it in its tab."""
    found: list[Found] = []
    tabs = [root] if isinstance(root, TabbedContent) else list(root.query(TabbedContent))
    for tabbed in tabs:
        for pane in tabbed.query(TabPane):
            if pane.id is None:
                continue
            title = _tab_title(tabbed, pane)
            section = above = ""
            for node in pane.walk_children(method="depth"):
                if isinstance(node, Section):
                    section, above = node.title, ""
                elif isinstance(node, SettingRow) and node.display and node.is_setting:
                    if node.has_class("-nested"):
                        found.append(Found(title, section, node, above))
                    else:
                        above = node.label_text
                        found.append(Found(title, section, node))
    return found


def _tab_title(tabbed: TabbedContent, pane: TabPane) -> str:
    try:
        label = tabbed.get_tab(pane).label
    except Exception:  # a pane being removed: its rows go with it
        return ""
    return getattr(label, "plain", str(label))


def search(entries: Iterable[Found], query: str) -> list[Found]:
    """The entries whose label or help holds every word of ``query``, any case: those whose label
    holds them all first, each group in page order."""
    words = query.lower().split()
    if not words:
        return []
    by_label: list[Found] = []
    by_help: list[Found] = []
    for entry in entries:
        label = f"{entry.above} {entry.row.label_text}".lower()
        if all(word in label for word in words):
            by_label.append(entry)
        elif all(word in entry.words for word in words):
            by_help.append(entry)
    return [*by_label, *by_help][:SEARCH_LIMIT]


def go_to(row: SettingRow) -> None:
    """Show ``row``: its tab to the front, every fold above it open, the row scrolled into view
    and the keyboard on its control, once the tab and the folds are laid out."""
    for node in row.ancestors:
        if isinstance(node, Collapsible) and node.collapsed:
            node.collapsed = False
        elif isinstance(node, TabPane) and node.id is not None:
            tabbed = next((a for a in node.ancestors if isinstance(a, TabbedContent)), None)
            if tabbed is not None:
                tabbed.active = node.id

    def land() -> None:
        row.scroll_visible(animate=False)
        row.control.focus()

    row.call_after_refresh(land)


class SettingsSearch(Vertical):
    """*Search settings*: a field, and under it a short list of the settings it matches, one line
    each, ``Tab / Section / Setting``. Enter or a click goes to the highlighted one
    (:func:`go_to`); ↑/↓ move the highlight; Esc clears. ``scope`` is the selector of what it
    searches (a ``TabbedContent``), looked for from its nearest ancestor that holds one;
    ``title``, the page's title, on the field's line."""

    DEFAULT_CSS = """
    SettingsSearch { height: auto; width: 1fr; }
    SettingsSearch > Horizontal { height: auto; }
    SettingsSearch > Horizontal > Static { width: auto; margin-right: 2; }
    SettingsSearch > Horizontal > Input { width: 1fr; }
    SettingsSearch > Horizontal > Input:focus { background-tint: $foreground 15%; }
    SettingsSearch > OptionList {
        height: auto; max-height: 8; border: none; padding: 0;
        text-wrap: nowrap; text-overflow: ellipsis;
    }
    """

    BINDINGS: ClassVar = [
        Binding("escape", "clear", "clear", show=False),
        Binding("down", "step(1)", "next", show=False),
        Binding("up", "step(-1)", "previous", show=False),
    ]

    def __init__(self, scope: str, *, title: Static | None = None, id: str | None = None) -> None:
        super().__init__(id=id)
        self.scope = scope
        self._title = title
        self._results: list[Found] = []

    def compose(self) -> ComposeResult:
        # The page's title and the field on one line, the list under both, the page's width:
        # each result whole on its one line at 80x24.
        with Horizontal():
            if self._title is not None:
                yield self._title
            yield Input(placeholder=SEARCH_PLACEHOLDER, id=SEARCH_ID, compact=True)
        results = OptionList(id=SEARCH_RESULTS_ID)
        results.can_focus = False  # the field keeps the keyboard; ↑/↓ move the highlight
        results.display = False
        yield results

    @property
    def results(self) -> list[Found]:
        """What the list shows now, in its order."""
        return list(self._results)

    def _root(self) -> Widget | None:
        for node in self.ancestors_with_self:
            if isinstance(node, Widget):
                found = node.query(self.scope)
                if found:
                    return found.first()
        return None

    @on(Input.Changed, f"#{SEARCH_ID}")
    def _typed(self, event: Input.Changed) -> None:
        event.stop()
        self._show(event.value)

    def _show(self, query: str) -> None:
        root = self._root()
        self._results = search(index(root), query) if root is not None else []
        listed = self.query_one(f"#{SEARCH_RESULTS_ID}", OptionList)
        listed.clear_options()
        if not query.strip():
            listed.display = False
            return
        if self._results:
            listed.add_options([Option(Text(entry.said)) for entry in self._results])
            listed.highlighted = 0
        else:
            listed.add_option(Option(Text(NO_MATCH, style="dim"), disabled=True))
        listed.display = True

    @on(Input.Submitted, f"#{SEARCH_ID}")
    def _entered(self, event: Input.Submitted) -> None:
        event.stop()
        listed = self.query_one(f"#{SEARCH_RESULTS_ID}", OptionList)
        at = listed.highlighted
        if self._results and at is not None and 0 <= at < len(self._results):
            self._go(at)

    @on(OptionList.OptionSelected, f"#{SEARCH_RESULTS_ID}")
    def _clicked(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if 0 <= event.option_index < len(self._results):
            self._go(event.option_index)

    def _go(self, at: int) -> None:
        row = self._results[at].row
        self.query_one(f"#{SEARCH_RESULTS_ID}", OptionList).display = False
        go_to(row)

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        """Back in the field, the list shows again what it matches."""
        field = self.query_one(f"#{SEARCH_ID}", Input)
        if event.widget is field and field.value.strip():
            self._show(field.value)

    def action_clear(self) -> None:
        """Esc: the field emptied and the list closed; with nothing typed, Esc is the page's."""
        field = self.query_one(f"#{SEARCH_ID}", Input)
        if not field.value:
            raise SkipAction()
        field.value = ""
        self._show("")

    def action_step(self, delta: int) -> None:
        """↑/↓ move the highlight; with no list showing they are the page's."""
        listed = self.query_one(f"#{SEARCH_RESULTS_ID}", OptionList)
        if not listed.display or not self._results:
            raise SkipAction()
        at = listed.highlighted if listed.highlighted is not None else -1
        listed.highlighted = max(0, min(len(self._results) - 1, at + delta))


# --- A whole number in a range (SF1) -------------------------------------------------------

WHOLE_DIGITS = 18
"""The most digits a whole number's field reads, past its leading zeros: more than any
setting's range holds, and fewer than a 64-bit integer's 19, the most a TOML file holds. A
longer one is off the range whatever it says, so it is refused in the range's words, never
read: Python's ``int`` reads 4,300 digits before it refuses with words of its own."""


def whole_number(words: str, low: int, high: int, refusal: str) -> int:
    """``words`` (around any spaces) as a whole number from ``low`` to ``high``; else
    ``ValueError(refusal)``: the field's own calm words, said in the line under it
    (``save_model.SavesAsYouGo.refuse``). Never what was typed: a paste of 400 digits would
    fill the line.

    A sign, then ASCII digits only: ``int`` also reads ``1_000`` and other scripts' digits
    (``١٢``), which no field shows back as typed. Read in one pass, the sign and the leading
    zeros taken off first: a pattern that matched them took seconds on the UI thread over a
    long run of zeros and a letter (reviewer of SF1)."""
    said = words.strip()
    sign, digits = (said[0], said[1:]) if said[:1] in ("+", "-") else ("", said)
    digits = digits.lstrip("0") or digits[-1:]  # "000" is 0; "" stays nothing
    if not (digits.isascii() and digits.isdigit()) or len(digits) > WHOLE_DIGITS:
        raise ValueError(refusal)
    number = int(sign + digits)
    if not low <= number <= high:
        raise ValueError(refusal)
    return number


# --- A length of time (QT1) ----------------------------------------------------------------

MINUTES_AN_HOUR = 60
DURATION_UNITS: dict[str, int] = {
    **dict.fromkeys(("h", "hr", "hrs", "hour", "hours"), MINUTES_AN_HOUR),
    **dict.fromkeys(("m", "min", "mins", "minute", "minutes"), 1),
}
"""The units a :class:`DurationInput` takes, in minutes each; a bare number is minutes."""
_NUMBER = r"(?:\d+(?:\.\d*)?|\.\d+)"
_BARE = re.compile(rf"{_NUMBER}")
_PART = re.compile(rf"\s*({_NUMBER})\s*([a-z]*)\s*")
DURATION_EXAMPLES = "5, 90 min, 2h or 1h30m"
"""How a refusal of words it cannot read says what it takes."""
SAID_BACK_CELLS = 20
"""The longest words a refusal quotes back (``"5 parsecs" is not …``). Longer ones, a paste,
are "what was typed": a paste of 400 digits and a letter filled the line under the field
(SF1)."""


def _to_the_second(minutes: float) -> float:
    """``minutes`` to the second (1.1 h is 66 min, not 66.00000000000001); ``math.inf`` for a
    time no float of seconds holds (a pasted number of 308 digits, ``inf`` in a file): longer
    than any range, so a field refuses it in its range's words. ``round`` of an infinity raises
    ``OverflowError``, which no page's ``ValueError`` catches: asq exited with a traceback."""
    seconds = minutes * 60
    if not math.isfinite(seconds):
        return math.inf
    return round(seconds) / 60


def duration_text(minutes: float) -> str:
    """``minutes`` as a :class:`DurationInput` shows it: ``5 min``, ``2 h``, ``1 h 30 min``
    (``2.5 min`` for a part of a minute a file holds; ``inf min`` for a time past any float, as
    such a file holds it, which the field then refuses)."""
    whole = _to_the_second(minutes)
    if not math.isfinite(whole):
        return f"{minutes:g} min"
    hours, rest = divmod(whole, MINUTES_AN_HOUR)
    parts = [f"{int(hours)} h"] if hours else []
    if rest or not hours:
        parts.append(f"{rest:g} min")
    return " ".join(parts)


def parse_duration(words: str) -> float:
    """``words`` in minutes: ``5`` (a bare number is minutes), ``5m``, ``90 min``, ``2h``,
    ``1h30m``, ``1 h 30`` (minutes after the hours), any case. ``ValueError`` saying what it
    takes, for words it cannot read; each unit once. A number too long for a float is
    ``math.inf`` (:func:`_to_the_second`), never an ``OverflowError``: off every range."""
    said = words.strip().lower()
    if _BARE.fullmatch(said):
        return _to_the_second(float(said))
    total, at, units = 0.0, 0, set[int]()
    for part in _PART.finditer(said):
        if part.start() != at or not part.group(0).strip():
            break
        unit = DURATION_UNITS.get(part.group(2)) if part.group(2) else None
        if unit is None and not (part.group(2) == "" and units == {MINUTES_AN_HOUR}):
            break  # no unit is minutes only after the hours, as 1h30
        unit = unit or 1
        if unit in units:
            break
        units.add(unit)
        total += float(part.group(1)) * unit
        at = part.end()
    if not said or not units or at != len(said):
        typed = f'"{words.strip()}" is not' if said else "nothing typed is"
        if cell_len(words.strip()) > SAID_BACK_CELLS:
            typed = "what was typed is not"
        raise ValueError(f"{typed} a length of time; try {DURATION_EXAMPLES}")
    return _to_the_second(total)


def duration_minutes(words: str, low: float, high: float, what: str = "the time") -> float:
    """``words`` in minutes (:func:`parse_duration`), from ``low`` to ``high`` minutes; else
    ``ValueError`` saying why, naming the setting as ``what``."""
    minutes = parse_duration(words)
    if not low <= minutes <= high:
        raise ValueError(f"{what} is {duration_text(low)} to {duration_text(high)}")
    return minutes


class DurationInput(CommitInput):
    """A length of time (QT1): typed as a person says it, ``5`` (minutes), ``5m``, ``90 min``,
    ``2h``, ``1h30m``, ``24h``, and shown as it is kept, ``5 min``, ``1 h 30 min``. Kept as any
    of the kit's text fields is (``save_model.CommitInput``: on Enter or on leaving it, with
    Undo); its page reads :attr:`minutes`, whose ``ValueError`` (words it cannot read, or a
    time off ``low`` to ``high`` minutes) is the refusal the page says under it. ``what``
    names the setting in a refusal."""

    def __init__(
        self,
        minutes: float,
        *,
        low: float = 1,
        high: float = 24 * MINUTES_AN_HOUR,
        what: str = "the time",
        id: str | None = None,
    ) -> None:
        self.low, self.high, self.what = low, high, what
        super().__init__(duration_text(minutes), placeholder=f"e.g. {DURATION_EXAMPLES}", id=id)

    @property
    def minutes(self) -> float:
        """What it holds, in minutes; ``ValueError`` saying why it is refused."""
        return duration_minutes(self.value, self.low, self.high, self.what)

    def holds(self, words: object) -> bool:
        """Whether what it holds now is the same length of time as ``words`` (what it showed,
        say): ``90`` and ``1 h 30 min`` are one."""
        try:
            return parse_duration(self.value) == parse_duration(str(words))
        except ValueError:
            return False
