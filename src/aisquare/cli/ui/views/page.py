"""The Page tab: one page a person shapes with keys, out of feeds.

The page is boxes (``services.pages``), each a filter over feeds with its rows
(``services.page_read``). It is the person's, not the project's: every project's tab shows the
same one.

**Two ways of holding the keys.** Looking, ``↑`` and ``↓`` go over the rows and ``Enter`` opens
one. ``e`` starts shaping: the arrows go over the boxes, ``Enter`` changes the box, Shift and an
arrow moves it, ``d`` removes it and ``r`` renames the page. ``a`` (add), ``u`` (undo) and
``U`` (redo) work in both. The line at the bottom always says the keys that work now. A key the
page has no use for at that moment goes on to the app.

**Nothing is saved by hand.** Every change is written to the page's file as it is made, off the
UI thread, in the order it was asked for (:meth:`PageView._change`), and a change made in the
file is on the page with the next look. While a box is being added, the page shows it with its
real rows, and only the last ``Enter`` puts it in the file.

**It reads only while it shows.** Each box reads in a thread of its own (``PageReader``); a tick
paints what has come back. Everything drawn is a ``Text``, so brackets in an agent's words stay
brackets.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, ClassVar, Literal

from rich.cells import cell_len, chop_cells
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Region
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Input, Static, TabbedContent

from aisquare.cli.ui.ticks import live, while_running
from aisquare.core.browser import open_url
from aisquare.services import page_read, pages
from aisquare.services.page_read import BoxState, PageReader
from aisquare.services.page_source import (
    OWNERS,
    STATES,
    Feed,
    Item,
    PageSource,
    one_line,
    page_source,
)
from aisquare.services.pages import Box, Page, PageChangeRefused, PageFile

REFRESH_SECONDS = 2.0
"""How often a page that shows reads its boxes and looks at its file."""

STACKED_BELOW = 32
"""The fewest cells a column may have: with less, the columns are drawn one under another."""

DRAFT = "+"
"""The id of the box being added, which no box in a file can have."""

Mode = Literal["look", "shape", "add", "change", "rename"]

SAMPLE_SAID = "sample rows, not your feeds yet"


def wrapped(text: str, width: int) -> list[str]:
    """``text`` in lines of at most ``width`` cells, cut between words where it can be."""
    width = max(width, 1)
    lines = [""]
    for word in text.split(" "):
        joined = f"{lines[-1]} {word}" if lines[-1] else word
        if cell_len(joined) <= width:
            lines[-1] = joined
            continue
        if lines[-1]:
            lines.append("")
        *whole, rest = chop_cells(word, width) or [""]
        lines[-1:] = [*whole, rest]
    return lines


def row_text(item: Item, width: int, now: datetime, *, dim: bool, here: bool) -> Text:
    """One row: what it asks, whole, then its kind, who it is from and its age. On one line when
    both fit."""
    marks = [item.kind, item.sender, page_read.age(item.at, now)]
    marks += ["replied"] if item.state == "replied" else []
    marks += ["by an agent"] if item.by == "agent" else []
    marks += ["maybe"] if item.maybe else []
    aside = " · ".join(one_line(mark, 40) for mark in marks if mark)
    title = one_line(item.title)
    mark = "▸ " if here else "  "
    style = "dim" if dim else "bold" if here else ""
    gap = width - 2 - cell_len(title) - cell_len(aside)
    text = Text(no_wrap=True)
    if gap >= 2:
        text.append(mark + title, style=style)
        text.append(" " * gap + aside, style="dim")
        return text
    for n, line in enumerate(wrapped(title, width - 2)):
        text.append(("\n  " if n else mark) + line, style=style)
    for line in wrapped(aside, width - 2):
        text.append(f"\n  {line}", style="dim")
    return text


class BoxView(Static):
    """One box as it is drawn. It holds nothing: :class:`PageView` hands it all it shows."""

    DEFAULT_CSS = """
    BoxView { height: auto; border: round $panel; padding: 0 1; }
    BoxView.picked { border: round $accent; }
    """

    ALLOW_SELECT: ClassVar[bool] = False

    def __init__(self, key: str) -> None:
        super().__init__()
        self.key = key
        self.row_at: dict[str, Region] = {}
        """Where each row is drawn, by its item, inside the box."""
        self._drawn: Text | None = None

    def draw(
        self, box: Box, state: BoxState, now: datetime, *, row: str | None, picked: bool, width: int
    ) -> None:
        self.set_class(picked, "picked")
        self.border_title = Text(one_line(box.title))
        text, self.row_at, line = Text(), {}, 0
        for item in state.rows:
            part = row_text(item, width, now, dim=state.dimmed(item), here=item.id == row)
            part.append("\n")
            text.append_text(part)
            tall = part.plain.count("\n")
            self.row_at[item.id] = Region(0, line, width, tall)
            line += tall
        said = page_read.said_of(state, now) if box.feeds else ("Tick a feed to see its rows",)
        for words in said:
            for part_of in wrapped(words, width):
                text.append(part_of + "\n", style="dim" if state.stopped_at is None else "bold")
        text.rstrip()
        if text != self._drawn:  # a page that did not change is not drawn again
            self._drawn = text
            self.update(text)


class Pickers(Widget, can_focus=True):
    """The pickers of a box: its feeds, for whom, in which state and in what order."""

    DEFAULT_CSS = "Pickers { height: auto; }"

    ALLOW_SELECT: ClassVar[bool] = False

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("up", "go(-1)", show=False),
        Binding("down", "go(1)", show=False),
        Binding("space", "pick(1)", show=False),
        Binding("right", "pick(1)", show=False),
        Binding("left", "pick(-1)", show=False),
        Binding("enter", "leave", show=False),
    ]

    CHOICES: ClassVar[tuple[tuple[str, str, tuple[str, ...]], ...]] = (
        ("owner", "For", OWNERS),
        ("state", "State", STATES),
        ("order", "Order", pages.ORDERS),
    )

    class Picked(Message):
        """A picker was changed; ``box`` is the box with it."""

        def __init__(self, box: Box) -> None:
            self.box = box
            super().__init__()

    class Left(Message):
        """The person is done with the pickers and goes on to the title."""

    def __init__(self) -> None:
        super().__init__(id="page-pickers")
        self.box = Box(id=DRAFT, title="", feeds=())
        self.feeds: tuple[Feed, ...] = ()
        self.at = 0

    def show(self, box: Box, feeds: Sequence[Feed]) -> None:
        self.box, self.feeds, self.at = box, tuple(feeds), 0
        self.refresh(layout=True)

    def render(self) -> Text:
        text = Text(no_wrap=True, overflow="ellipsis")
        for n, feed in enumerate(self.feeds):
            tick = "[x]" if feed.id in self.box.feeds else "[ ]"
            why = f" · {feed.why or 'not connected'}" if feed.off else ""
            self._line(text, n, "Feeds" if n == 0 else "", f"{tick} {feed.name}{why}")
        for n, (name, label, _) in enumerate(self.CHOICES, start=len(self.feeds)):
            self._line(text, n, label, f"< {getattr(self.box, name)} >")
        text.rstrip()
        return text

    def _line(self, text: Text, n: int, label: str, value: str) -> None:
        here = self.has_focus and n == self.at
        text.append(f"{'▸' if here else ' '} {label:<6} ", style="dim" if not here else "bold")
        text.append(value + "\n", style="reverse" if here else "")

    def on_focus(self) -> None:
        self.refresh()

    def on_blur(self) -> None:
        self.refresh()

    def action_go(self, by: int) -> None:
        last = len(self.feeds) + len(self.CHOICES) - 1
        if self.at + by > last:
            self.post_message(self.Left())
            return
        self.at = max(0, self.at + by)
        self.refresh()

    def action_leave(self) -> None:
        self.post_message(self.Left())

    def action_pick(self, by: int) -> None:
        if self.at < len(self.feeds):
            feed = self.feeds[self.at].id
            ticked = {*self.box.feeds} ^ {feed}
            kept = tuple(f.id for f in self.feeds if f.id in ticked)
            self.box = replace(self.box, feeds=kept)
        else:
            name, _, values = self.CHOICES[self.at - len(self.feeds)]
            now = values.index(getattr(self.box, name))
            changed: dict[str, Any] = {name: values[(now + by) % len(values)]}
            self.box = replace(self.box, **changed)
        self.refresh(layout=True)
        self.post_message(self.Picked(self.box))


class NameField(Input):
    """The name of a box or of the page. ``↑`` goes back to the pickers."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("up", "back", show=False)]

    class Back(Message):
        """The person goes back to the pickers."""

    def action_back(self) -> None:
        self.post_message(self.Back())


class PageView(Vertical, can_focus=True):
    """The Page tab."""

    DEFAULT_CSS = """
    PageView { padding: 0 1; }
    PageView #page-name { height: 1; text-style: bold; }
    PageView #page-wrong { height: auto; color: $text-error; display: none; }
    PageView #page-body { height: 1fr; }
    PageView #page-first { height: auto; padding: 1 0; }
    PageView #page-columns { height: auto; }
    PageView .page-column { width: 1fr; height: auto; }
    PageView #page-columns.stacked { layout: vertical; }
    PageView #page-form { height: auto; border: round $accent; padding: 0 1; display: none; }
    PageView #page-form NameField { height: 1; border: none; padding: 0; background: $boost; }
    PageView #page-field-row { height: 1; }
    PageView #page-field-row Static { width: 9; color: $text-muted; }
    PageView #page-last { height: auto; }
    PageView #page-keys { height: auto; color: $text-muted; }
    PageView:focus-within #page-keys { color: $text; }
    """

    ALLOW_SELECT: ClassVar[bool] = False

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("a", "add", "add a box", show=False),
        Binding("w", "ready", "What waits for me", show=False),
        Binding("e", "shape", "edit the page", show=False),
        Binding("u", "undo", "undo", show=False),
        Binding("U,ctrl+y", "redo", "redo", show=False),
        Binding("enter", "enter", show=False),
        Binding("up", "go('up')", show=False),
        Binding("down", "go('down')", show=False),
        Binding("left", "go('left')", show=False),
        Binding("right", "go('right')", show=False),
        Binding("shift+up", "move('up')", show=False),
        Binding("shift+down", "move('down')", show=False),
        Binding("shift+left", "move('left')", show=False),
        Binding("shift+right", "move('right')", show=False),
        Binding("d,delete", "remove", "remove the box", show=False),
        Binding("r", "rename", "rename the page", show=False),
        Binding("escape", "done", show=False),
    ]

    class Asked(Message):
        """A change to the page, to be made in its turn."""

        def __init__(self, make: Callable[[], str | None]) -> None:
            self.make = make
            super().__init__()

    class HasRead(Message):
        """A box's read came back."""

    def __init__(
        self,
        *,
        source: PageSource | None = None,
        file: PageFile | None = None,
        refresh_seconds: float = REFRESH_SECONDS,
        limit_s: float = page_read.LIMIT_S,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self.source = source or page_source()
        self.file = file or pages.open_page()
        self.reader = PageReader(self.source, changed=self._read_came, limit_s=limit_s)
        self.refresh_seconds = refresh_seconds
        self.mode: Mode = "look"
        self.box: str | None = None
        """The box the person is on."""
        self.row: str | None = None
        """The row the person is on, by its item."""
        self.draft: Box | None = None
        """The box being added, on the page but not in the file yet."""
        self._laid_out: tuple[tuple[str, ...], ...] | None = None
        self._looked = False
        self._unreadable = ""
        self._back_to: Mode = "look"

    def compose(self) -> ComposeResult:
        yield Static(id="page-name")
        yield Static(id="page-wrong")
        body = VerticalScroll(id="page-body")
        body.can_focus = False  # the page holds the keys itself, whatever is drawn
        with body:
            yield Static(id="page-first")
            yield Horizontal(id="page-columns")
        with Vertical(id="page-form"):
            yield Pickers()
            with Horizontal(id="page-field-row"):
                yield Static(Text("  Name"))
                yield NameField(id="page-field")
        yield Static(id="page-last")
        yield Static(id="page-keys")

    # --- when it reads -------------------------------------------------------------------------

    def on_mount(self) -> None:
        self.set_interval(self.refresh_seconds, self._tick)

    @while_running
    def _tick(self) -> None:
        if self.is_on_screen:
            self.read()

    def on_show(self) -> None:
        self.read()
        self._take_the_keys()

    def on_resize(self) -> None:
        self.call_after_refresh(self.paint)

    def read(self) -> None:
        """Look at the file and read every box, each off the UI thread."""
        self.reader.overdue()
        self._start()
        self._look()

    def _start(self, *, again: bool = True) -> None:
        """Read the page's boxes; ``again=False``: only those that have read nothing yet."""
        if self.reader.start(self.shown, again=again):
            self.set_timer(self.reader.limit_s + 0.05, self._late)

    @while_running
    def _late(self) -> None:
        if self.reader.overdue():
            self.post_message(self.HasRead())

    def _read_came(self) -> None:
        """On a reading thread: hand over to the UI's."""
        with contextlib.suppress(RuntimeError):  # the app has just ended
            if live(self):
                self.post_message(self.HasRead())

    @on(HasRead)
    def _has_read(self) -> None:
        if not self._looked:
            self._look()
        self.paint()

    def _look(self) -> None:
        """Take over what the file says. Not before the feeds are known, or have failed to say:
        a file is right or wrong by them."""
        everything = self.reader.everything
        if everything.read or everything.stopped_at is not None:
            self._looked = True
            feeds = [feed.id for feed in everything.feeds] if everything.read else None
            self.post_message(self.Asked(lambda: self._looked_at(feeds)))

    def _looked_at(self, feeds: Sequence[str] | None) -> None:
        self.file.look(feeds)

    # --- changing the page -----------------------------------------------------------------------

    def _change(self, label: str, change: Callable[[Page], Page]) -> None:
        """Ask for one change. The changes run one after another, each on what the last left."""

        def make() -> str | None:
            before = self.file.page.boxes
            self.file.edit(label, change)
            self.box = next((b for b in self.file.page.boxes if b not in before), self.box)
            if self.file.dropped_comments:
                return "Saved. The file's comments are gone from it; u brings them back."
            return None

        self.post_message(self.Asked(make))

    @on(Asked)
    async def _asked(self, event: Asked) -> None:
        """Make a change, off the UI thread. This view takes its messages one at a time, so the
        next change waits for this one while the rest of the app goes on."""
        event.stop()
        try:
            said = await asyncio.to_thread(event.make)
            self._unreadable = ""
        except PageChangeRefused as exc:
            said = str(exc)
        except OSError as exc:
            said = f"The page's file cannot be read or written: {exc}"
            self._unreadable, said = said, None if self._unreadable else said
        if not live(self):
            return
        if said:
            self.notify(said, markup=False, timeout=6)
        await self._lay_out()
        self._start(again=False)
        self.paint()

    @property
    def shown(self) -> Page:
        """The page as it is drawn: the file's, with the box being added."""
        page = self.file.page
        if self.draft is None:
            return page
        columns = [list(column) for column in page.columns] or [[]]
        column, row = 0, len(columns[0]) - 1
        if self.box in page.boxes:
            column, row = page.place(self.box)
        columns[column].insert(row + 1, DRAFT)
        return replace(
            page,
            columns=tuple(tuple(column) for column in columns),
            boxes={**page.boxes, DRAFT: replace(self.draft, title=self._name_for(self.draft))},
        )

    # --- laying out and painting ------------------------------------------------------------------

    async def _lay_out(self) -> None:
        """One widget for each box, in its column. Nothing is mounted again while the page has
        the same boxes in the same places."""
        page = self.shown
        if self.box not in page.boxes:
            self.box = page.order[0] if page.order else None
        if page.columns == self._laid_out:
            return
        self._laid_out = page.columns
        columns = self.query_one("#page-columns", Horizontal)
        async with self.batch():
            await columns.remove_children()
            await columns.mount(
                *(Vertical(*map(BoxView, column), classes="page-column") for column in page.columns)
            )

    def paint(self) -> None:
        """Draw what the page has now. Reads nothing."""
        if not self.is_mounted:
            return
        now, page = datetime.now(tz=UTC), self.shown
        if self._laid_out is None:  # neither the feeds nor the file have answered yet
            self._say("#page-last", Text(page_read.last_line(BoxState(), (), now).said))
            return
        name = Text(page.name)
        if self.source.sample:
            name.append(f"   {SAMPLE_SAID}", style="not bold dim")
        self._say("#page-name", name)
        self._paint_what_is_wrong()
        self._paint_boxes(page, now)
        first = self.query_one("#page-first", Static)
        first.display = not page.boxes
        if first.display:
            self._say("#page-first", self._first_screen(now))
        boxes = [(box, self.reader.state(box)) for box in page.boxes.values()]
        self._say("#page-last", Text(page_read.last_line(self.reader.everything, boxes, now).said))
        self._say("#page-keys", Text(self.keys_said(page)))

    def _say(self, where: str, text: Text) -> None:
        widget = self.query_one(where, Static)
        if widget.content != text:
            widget.update(text)

    def _paint_what_is_wrong(self) -> None:
        wrong = self.query_one("#page-wrong", Static)
        said = self._unreadable
        if self.file.error is not None:
            said = f"{self.file.path.name}, {self.file.error}"
            said += (
                " The page below is the last one that was right." if self.file.page.boxes else ""
            )
        wrong.display = bool(said)
        self._say("#page-wrong", Text(said))

    def _paint_boxes(self, page: Page, now: datetime) -> None:
        columns = self.query_one("#page-columns", Horizontal)
        width = self.content_size.width
        stacked = width // max(len(page.columns), 1) < STACKED_BELOW
        columns.set_class(stacked, "stacked")
        each = width if stacked else width // max(len(page.columns), 1)
        if self.row is not None and self.row not in self._rows():
            self.row = None
        for view in columns.query(BoxView):
            box = page.boxes.get(view.key)
            if box is None:
                continue
            on = view.key == (DRAFT if self.draft is not None else self.box)
            view.draw(
                box,
                self.reader.state(box),
                now,
                row=self.row if self.mode == "look" and on else None,
                picked=on and self.mode != "look",
                width=max(each - 5, 8),  # its border and padding, and the body's scroll bar
            )

    def _first_screen(self, now: datetime) -> Text:
        """An empty page: the feeds there are, how each is read, and its first row now."""
        text = Text("This page is empty. These are the feeds it can draw from:\n")
        everything = self.reader.everything
        width = max(self.content_size.width - 4, 8)
        for feed in everything.feeds:
            when = page_read.feed_said(feed, now).removeprefix(f"{feed.name}: ")
            if feed.read and feed.as_of is not None:
                when = f"read at {page_read.clock(feed.as_of, now)}"
            text.append(f"\n{one_line(feed.name)}", style="bold")
            text.append(f" · {when}\n" if when else "\n")
            for line in wrapped(one_line(feed.said), width):
                text.append(f"  {line}\n", style="dim")
            item = page_read.oldest(everything.rows, feed.id)
            if item is not None:
                text.append_text(row_text(item, width, now, dim=False, here=False))
                text.append("\n")
        text.append(f"\nw  {pages.WAITS_TITLE}: put this list on the page, ready-made\n")
        text.append("a  Build a list yourself")
        return text

    def keys_said(self, page: Page) -> str:
        """The keys that work now."""
        undo = ["u undo"] if self.file.can_undo else []
        undo += ["U redo"] if self.file.can_redo else []
        if self.mode in ("add", "change"):
            leave = "Esc cancel" if self.mode == "add" else "Esc done"
            if self.query_one(NameField).has_focus:
                enter = "Enter add it" if self.mode == "add" else "Enter rename it"
                return " · ".join(["type a name", enter, "↑ back", leave])
            return " · ".join(["↑↓ go", "Space tick", "←→ change", "Enter to the name", leave])
        if self.mode == "rename":
            return "Enter rename · Esc cancel"
        if not page.boxes:
            return " · ".join(["w ready-made list", "a build a list", *undo])
        if self.mode == "shape":
            shape = ["arrows pick a box", "Enter change it", "Shift+arrows move it", "d remove it"]
            return " · ".join([*shape, "a add", "r rename the page", *undo, "Esc done"])
        return " · ".join(["↑↓ rows", "Enter open", "a add a list", "e edit the page", *undo])

    # --- keys ------------------------------------------------------------------------------------

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Which of the page's keys mean something now; the others go on to the app."""
        looks, shapes = self.mode == "look", self.mode == "shape"
        boxes = bool(self.file.page.boxes)
        allowed = {
            "add": looks or shapes,
            "ready": looks and not boxes,
            "shape": looks and boxes,
            "undo": looks or shapes,
            "redo": looks or shapes,
            "enter": (looks and self.row is not None) or (shapes and boxes),
            "go": looks or shapes,
            "move": shapes and boxes,
            "remove": shapes and boxes,
            "rename": shapes,
            "done": not looks,
        }
        return allowed.get(action, True)

    def _take_the_keys(self) -> None:
        """Focus the page when the person came here by its tab, so that its keys answer at once;
        a page shown because the sidebar moved leaves the focus there."""
        focused = self.app.focused
        if focused is not None:
            if self in focused.ancestors_with_self:
                return
            tabs = next((node for node in self.ancestors if isinstance(node, TabbedContent)), None)
            if tabs is None or tabs not in focused.ancestors:
                return
        self.focus()

    def on_descendant_focus(self) -> None:
        self._say("#page-keys", Text(self.keys_said(self.shown)))  # what Enter does has changed

    def on_click(self) -> None:
        if self.mode in ("look", "shape"):
            self.focus()

    def action_go(self, way: pages.Way) -> None:
        if self.mode == "shape":
            self._pick_a_box(way)
        elif way in ("up", "down"):
            rows = self._rows()
            if rows:
                at = rows.index(self.row) if self.row in rows else None
                step = 1 if way == "down" else -1
                to = (0 if step > 0 else len(rows) - 1) if at is None else at + step
                self.row = rows[max(0, min(to, len(rows) - 1))]
                self.box = next(
                    key
                    for key in self.shown.order
                    if self.row in {i.id for i in self._state(key).rows}
                )
        self.paint()
        self._scroll_there()

    def _pick_a_box(self, way: pages.Way) -> None:
        page = self.file.page
        if self.box not in page.boxes:
            self.box = page.order[0] if page.order else None
            return
        column, row = page.place(self.box)
        if way in ("up", "down"):
            row += 1 if way == "down" else -1
        else:
            column += 1 if way == "right" else -1
        if 0 <= column < len(page.columns):
            boxes = page.columns[column]
            self.box = boxes[max(0, min(row, len(boxes) - 1))]

    def _state(self, key: str) -> BoxState:
        return self.reader.state(self.shown.boxes[key])

    def _rows(self) -> list[str]:
        """Every row on the page, once, in the order it is read."""
        found = (item.id for key in self.shown.order for item in self._state(key).rows)
        return list(dict.fromkeys(found))

    def _scroll_there(self) -> None:
        """Bring the row, or the box, that the person is on into sight."""
        body = self.query_one("#page-body", VerticalScroll)
        for view in self.query(BoxView):
            if view.key == self.box:
                row = view.row_at.get(self.row or "") if self.mode == "look" else None
                here = view.region if row is None else row.translate(view.content_region.offset)
                body.scroll_to_region(
                    here.translate(body.scroll_offset - body.content_region.offset), animate=False
                )

    def action_enter(self) -> None:
        if self.mode == "shape":
            self._open_form("change")
            return
        rows = (item for key in self.shown.order for item in self._state(key).rows)
        item = next((item for item in rows if item.id == self.row), None)
        if item is None:
            return
        if item.link.startswith(("https://", "http://")):
            self.run_worker(lambda: open_url(item.link), thread=True, exit_on_error=False)
        else:
            self.notify("This row has nothing to open yet.", markup=False)

    def action_shape(self) -> None:
        self.mode = "shape"
        self.paint()
        self._scroll_there()

    def action_done(self) -> None:
        """``Esc``: out of the form, or back to looking."""
        if self.mode == "shape":
            self.mode = "look"
            self.paint()
        else:
            self._close_form()

    def action_undo(self) -> None:
        self.post_message(self.Asked(lambda: self._went(self.file.undo(), "Undone", "undo")))

    def action_redo(self) -> None:
        self.post_message(self.Asked(lambda: self._went(self.file.redo(), "Done again", "redo")))

    @staticmethod
    def _went(label: str | None, said: str, what: str) -> str:
        return f"{said}: {label}" if label else f"There is nothing to {what}."

    def action_ready(self) -> None:
        ready = pages.waits_for_me([feed.id for feed in self.reader.everything.feeds])
        self._change(f"add {ready.title}", lambda page: pages.add_box(page, ready))

    def action_move(self, way: pages.Way) -> None:
        box = self.box
        if box is not None:
            self._change(f"move {self._title(box)}", lambda page: pages.move_box(page, box, way))

    def action_remove(self) -> None:
        box = self.box
        if box is not None:
            self._change(f"remove {self._title(box)}", lambda page: pages.remove_box(page, box))

    def _title(self, key: str) -> str:
        box = self.file.page.boxes.get(key)
        return box.title if box is not None else key

    # --- the form --------------------------------------------------------------------------------

    def action_add(self) -> None:
        self._open_form("add")

    def action_rename(self) -> None:
        self._open_form("rename")

    def _open_form(self, mode: Mode) -> None:
        feeds = self.reader.everything.feeds
        if mode != "rename" and not feeds:
            self.notify("The feeds have not been read yet. Try again in a moment.", markup=False)
            return
        page, pickers = self.file.page, self.query_one(Pickers)
        box = page.boxes.get(self.box or "")
        if mode == "change" and box is None:
            return
        form, field = self.query_one("#page-form", Vertical), self.query_one(NameField)
        self._back_to = "shape" if self.mode == "shape" else "look"
        self.mode = mode
        if mode == "add" or box is None:
            box = Box(id=DRAFT, title="", feeds=())
        self.draft = box if mode == "add" else None
        field.value = page.name if mode == "rename" else box.title
        said = {"add": "New box: a list", "rename": "Name of the page"}
        form.border_title = Text(said.get(mode, f"Change: {box.title}"))
        pickers.show(box, feeds)
        pickers.display = mode != "rename"
        form.display = True
        (field if mode == "rename" else pickers).focus()
        self._ask_nothing()

    def _close_form(self) -> None:
        self.mode, self.draft = self._back_to, None
        self.focus()
        self.query_one("#page-form", Vertical).display = False
        self._ask_nothing()

    def _ask_nothing(self) -> None:
        """Lay the page out and draw it again, after the changes already asked for."""
        self.post_message(self.Asked(lambda: None))

    @on(Pickers.Picked)
    def _picked(self, event: Pickers.Picked) -> None:
        event.stop()
        box, key = event.box, self.box
        if self.mode == "add":
            self.draft = box
            self._ask_nothing()
        elif key is not None:
            changes = {n: getattr(box, n) for n in ("feeds", "owner", "state", "order")}
            self._change(
                f"change {self._title(key)}", lambda page: pages.change_box(page, key, **changes)
            )

    @on(Pickers.Left)
    def _to_the_name(self, event: Pickers.Left) -> None:
        event.stop()
        field = self.query_one(NameField)
        if self.mode == "add" and not field.value:
            field.value = self._name_for(self.query_one(Pickers).box)
        field.focus()

    def _name_for(self, box: Box) -> str:
        """A name for a new box to start from, which typing replaces."""
        if not box.feeds:
            return "New box"
        if box.owner == "me" and box.state == "open":
            return pages.WAITS_TITLE
        names = {feed.id: feed.name for feed in self.reader.everything.feeds}
        return ", ".join(names.get(feed, feed) for feed in box.feeds)

    @on(NameField.Back)
    def _to_the_pickers(self, event: NameField.Back) -> None:
        event.stop()
        if self.mode != "rename":
            self.query_one(Pickers).focus()

    @on(Input.Submitted, "#page-field")
    def _named(self, event: Input.Submitted) -> None:
        """``Enter`` on the name: the box is added, or renamed, or the page is."""
        event.stop()
        name, key = event.value, self.box
        if self.mode == "rename":
            self._change("rename the page", lambda page: pages.rename_page(page, name))
        elif self.mode == "add" and self.draft is not None:
            new = replace(self.draft, title=name)
            if not new.feeds:
                self.notify("Tick at least one feed first.", markup=False)
                self.query_one(Pickers).focus()
                return
            self._change(f"add {name}", lambda page: pages.add_box(page, new, below=key))
        elif key is not None and name != self._title(key):
            self._change(
                f"rename {self._title(key)}", lambda page: pages.change_box(page, key, title=name)
            )
        self._close_form()
