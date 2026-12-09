"""Settings' one component kit (SU1): every settings page is built of these, and styled here.

A settings page is an invisible two-column table: a label column, one width for the whole page,
and a control column, where every control starts at the same x, on its label's line.

- :class:`Section`: a bold title, and an optional dim line under it; the same top margin
  everywhere.
- :class:`SettingRow`: the base of every setting. Its label wraps in the label column, its control
  sits in the control column, on the label's first line, and its help (dim) goes under the two,
  the width of the row; one blank line follows each row but the last of its container (what
  follows the container brings its own). Every control is one line tall.
  Select and Input share one width (and Power saver's ``Slider``, ``cli.ui.widgets.slider``,
  takes it too); a ``wide`` row is the only way to a wider control (an account, a path). A
  Switch keeps its natural size; a Button is compact. A Checkbox carries its own words, so its
  row has no label column (``label=None``): the box starts where labels start, its help under
  its words. An action's row is the same: its buttons, and what they do under them, the row's
  width (as the Settings hub's links).
- :class:`RowGroup`: rows that go together, packed, one blank line after the group: a role's
  fields under its name, a list of boxes.
- :class:`Note`: a dim paragraph under a row or a section, the width of the page.
- :class:`ButtonRow`: compact buttons side by side, one cell apart.
- :class:`SettingsSearch`: *Search settings*, over every :class:`SettingRow` of a page: its
  index is the rows themselves, read as it is typed in, so a new setting is found with no work.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import ClassVar, NamedTuple

from rich.text import Text
from textual import events, on
from textual.actions import SkipAction
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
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
    """A section's heading: its title in bold and, under it, what it holds, dim."""

    DEFAULT_CSS = """
    Section { height: auto; margin-top: 1; }
    """

    def __init__(
        self, title: str, about: str | None = None, *, id: str | None = None, classes: str = ""
    ) -> None:
        self.title = title
        self.about = about
        text = Text.assemble((title, "bold"))
        if about:
            text.append("\n" + about, style="dim")
        super().__init__(text, id=id, classes=classes)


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
    (in the control column, on the label's first line), and its help under the line, the width
    of the row. One blank line follows it, but in a :class:`RowGroup`.

    ``label`` is the words, or a :class:`Label` made elsewhere (one with an id or a tooltip);
    ``None`` for a control that carries its own (a Checkbox), or an action's buttons: the
    control, then its help under it (under a box's words). ``help`` is a dim line: words, or a
    :class:`Static` with an id of its own.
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
    SettingRow > .setting-help { width: 1fr; height: auto; color: $text-muted; }
    SettingRow.-nested > .setting-help { padding-left: 2; }
    SettingRow.-box > .setting-help { padding-left: 4; }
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
        help: str | Text | Static | None = None,
        wide: bool = False,
        nested: bool = False,
        id: str | None = None,
        classes: str = "",
    ) -> None:
        self.control = control
        if hasattr(control, "compact"):
            control.compact = True  # one line tall: Select, Input, Button, Checkbox
        helper: Static | None
        if help is None or isinstance(help, Static):
            helper = help
        else:
            helper = Static(Text(help) if isinstance(help, str) else help)
        if helper is not None:
            helper.add_class("setting-help")
        self.label: Label | None = None
        line: Widget = control
        if label is not None:
            # The line is the control's parent, a Horizontal: a refusal goes under it, above
            # the help (``save_model._under_its_row``).
            self.label = label if isinstance(label, Label) else Label(label, markup=False)
            line = Horizontal(self.label.add_class("setting-label"), control)
            line.add_class("setting-line")
        children = [line, *([helper] if helper is not None else [])]
        self.help = helper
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
        return str(self.help.render()) if self.help is not None else ""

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
