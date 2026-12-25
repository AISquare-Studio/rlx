"""A page a person shapes: what it is, the small file that holds it, and every change to it.

A page is boxes in columns, and a box is a filter over feeds plus a view. It lives in one TOML
file, ``pages/<name>.toml`` in rlx's home, that a person can read, edit and share::

    name = "My page"
    columns = [["waits"]]

    [box.waits]
    title = "What waits for me"
    feeds = ["asks", "dialogs", "github-reviews"]
    owner = "me"
    state = "open"
    order = "oldest first"
    view = "list"

**The file is the page.** rlx's own keys and a person's editor change the same thing: each
change made in rlx is one function from a page to a page (:func:`add_box`, :func:`move_box`),
applied to what the file says at that moment (:meth:`PageFile.edit`), and a change made in the
file is taken over by the next look at it (:meth:`PageFile.look`).

**A file that is wrong changes nothing.** :func:`parse` refuses what it does not know, by its
line and in one sentence (:class:`PageError`), and the last page that was right stays. rlx does
not write over such a file: the person may still be typing in it. Undo is the way back.

**Undo keeps texts, not pages** (:class:`PageFile`), so it also brings back the comments of a
file that rlx has rewritten. It lasts as long as the process.
"""

from __future__ import annotations

import os
import re
import threading
import tomllib
from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from aisquare.core import locking, paths
from aisquare.core.atomic import write_replacing
from aisquare.services.page_source import OWNERS, STATES, Filter, one_line

ORDERS = ("oldest first", "newest first")
VIEWS = ("list",)

DEFAULT_PAGE = "my-page"
"""The page the app shows, by its file's name."""
DEFAULT_NAME = "My page"

WAITS_TITLE = "What waits for me"
WAITS_FEEDS = ("asks", "dialogs", "github-reviews")

MAX_COLUMNS = 3
HISTORY = 200
"""How many changes undo keeps."""
LOCK_WAIT_S = 2.0

Way = Literal["up", "down", "left", "right"]


# --- the page --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Box:
    """One box: which rows it wants, and how it shows them."""

    id: str
    title: str
    feeds: tuple[str, ...]
    owner: str = "me"
    state: str = "open"
    order: str = "oldest first"
    view: str = "list"
    note: str = ""
    """The person's own words about the box. Kept by every change, where a comment is not."""

    @property
    def wanted(self) -> Filter:
        return Filter(feeds=self.feeds, owner=self.owner, state=self.state)


@dataclass(frozen=True)
class Page:
    """Boxes in columns. Every box is in exactly one column."""

    name: str = DEFAULT_NAME
    columns: tuple[tuple[str, ...], ...] = ()
    boxes: Mapping[str, Box] = field(default_factory=dict)
    note: str = ""

    @property
    def order(self) -> tuple[str, ...]:
        """The boxes' ids as they are read: down each column, left to right."""
        return tuple(box for column in self.columns for box in column)

    def place(self, box_id: str | None) -> tuple[int, int]:
        """The column a box is in, and its row there."""
        for at, column in enumerate(self.columns):
            if box_id is not None and box_id in column:
                return at, column.index(box_id)
        raise PageChangeRefused(f"There is no box {box_id!r} on this page any more.")


class PageError(ValueError):
    """Why a page's file is refused: the line, and one plain sentence."""

    def __init__(self, line: int, said: str) -> None:
        super().__init__(f"line {line}: {said}")
        self.line = line
        self.said = said


class PageChangeRefused(ValueError):
    """Why a change was not made, in one sentence for the person who asked for it."""


# --- changes: a page in, a page out ------------------------------------------------------------

_SMALL_WORDS = frozenset(
    re.findall(
        r"\w+",
        "a an and any are at by do for from i in is it me my no of on or our the this to we "
        "what when where which who with you your",
    )
)


def new_id(title: str, taken: Collection[str]) -> str:
    """A box's id out of its title: its first word that says something (*What waits for me*:
    ``waits``), with a number when that one is taken."""
    words = re.findall(r"[a-z0-9]+", title.lower())
    word = next((w for w in words if w not in _SMALL_WORDS), words[0] if words else "box")[:24]
    names = [word, *(f"{word}-{n}" for n in range(2, len(taken) + 3))]
    return next(name for name in names if name not in taken)


def add_box(page: Page, box: Box, *, below: str | None = None) -> Page:
    """``page`` with ``box`` under a name of its own, ``below`` another, else at the end of the
    first column."""
    if not box.feeds:
        raise PageChangeRefused("Tick at least one feed first.")
    title = one_line(box.title) or WAITS_TITLE
    named = replace(box, id=new_id(title, page.boxes), title=title)
    columns = [list(column) for column in page.columns] or [[]]
    column, row = 0, len(columns[0]) - 1
    if below in page.boxes:
        column, row = page.place(below)
    columns[column].insert(row + 1, named.id)
    return replace(page, columns=_frozen(columns), boxes={**page.boxes, named.id: named})


def change_box(page: Page, box_id: str, **changes: Any) -> Page:
    """``page`` with some of a box's fields changed. Its id stays, whatever its title says."""
    page.place(box_id)
    box = replace(page.boxes[box_id], **changes)
    if not box.feeds:
        raise PageChangeRefused("A box needs at least one feed. Press d to remove the box.")
    box = replace(box, title=one_line(box.title) or page.boxes[box_id].title)
    return replace(page, boxes={**page.boxes, box_id: box})


def remove_box(page: Page, box_id: str) -> Page:
    page.place(box_id)
    left = {key: box for key, box in page.boxes.items() if key != box_id}
    columns = [[key for key in column if key != box_id] for column in page.columns]
    return replace(page, columns=_frozen(columns), boxes=left)


def move_box(page: Page, box_id: str, way: Way) -> Page:
    """``page`` with a box one place further. At an edge the same page comes back, except to the
    right of the last column, where a box that leaves others behind starts a new one."""
    column, row = page.place(box_id)
    columns = [list(boxes) for boxes in page.columns]
    here = columns[column]
    if way in ("up", "down"):
        to = row + (1 if way == "down" else -1)
        if not 0 <= to < len(here):
            return page
        here[row], here[to] = here[to], here[row]
        return replace(page, columns=_frozen(columns))
    to = column + (1 if way == "right" else -1)
    if to < 0:
        return page
    if to == len(columns):
        if len(here) < 2 or len(columns) >= MAX_COLUMNS:
            return page
        columns.append([])
    here.remove(box_id)
    columns[to].insert(min(row, len(columns[to])), box_id)
    return replace(page, columns=_frozen(columns))


def rename_page(page: Page, name: str) -> Page:
    return replace(page, name=one_line(name, 60) or page.name)


def waits_for_me(feeds: Collection[str] = WAITS_FEEDS) -> Box:
    """The box of the ready page: what a person gets by building it by hand, from those of its
    feeds that are among ``feeds``, the ones there are."""
    return Box(id="", title=WAITS_TITLE, feeds=tuple(f for f in WAITS_FEEDS if f in feeds))


def _frozen(columns: Iterable[Iterable[str]]) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(column) for column in columns if column)


# --- the file --------------------------------------------------------------------------------

_BOX_TEXTS = ("title", "owner", "state", "order", "view", "note")
_BOX_KEYS = ("title", "feeds", "owner", "state", "order", "view", "note")
_BOX_CHOICES: Mapping[str, tuple[str, ...]] = {
    "owner": OWNERS,
    "state": STATES,
    "order": ORDERS,
    "view": VIEWS,
}
_PAGE_KEYS = ("name", "columns", "note", "box")
_ID = re.compile(r"[A-Za-z0-9_-]+")


def dump(page: Page) -> str:
    """The page's file: always the same text for the same page."""
    columns = ", ".join("[" + ", ".join(map(_quoted, column)) + "]" for column in page.columns)
    lines = [f"name = {_quoted(page.name)}"]
    if page.note:
        lines.append(f"note = {_quoted(page.note)}")
    lines.append(f"columns = [{columns}]")
    for key in page.order:
        box = page.boxes[key]
        feeds = ", ".join(map(_quoted, box.feeds))
        lines += ["", f"[box.{key}]", f"title = {_quoted(box.title)}", f"feeds = [{feeds}]"]
        lines += [f"{name} = {_quoted(getattr(box, name))}" for name in _BOX_CHOICES]
        if box.note:
            lines.append(f"note = {_quoted(box.note)}")
    return "\n".join(lines) + "\n"


def parse(text: str, feeds: Collection[str] | None = None) -> Page:
    """The page a file holds; :class:`PageError` for the first thing in it that is not right.

    ``feeds`` are the ids of the feeds there are; ``None`` when they are not known yet, and then
    a feed's name is taken as it is. A box that no column names goes to the end of the first
    column, so a box can be added to a file without touching ``columns``.
    """
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise _not_toml(text, exc) from None
    except RecursionError:
        raise PageError(1, "This is nested too deep to read.") from None
    for key in data:
        if key not in _PAGE_KEYS:
            raise _unknown(text, (), key, _PAGE_KEYS)
    boxes_in = data.get("box", {})
    if not isinstance(boxes_in, dict):
        raise PageError(_line_of(text, (), "box"), "A box is a table, such as [box.waits].")
    boxes = {key: _box(text, key, values, feeds) for key, values in boxes_in.items()}
    return Page(
        name=one_line(_text(text, (), "name", data.get("name", DEFAULT_NAME)), 60) or DEFAULT_NAME,
        columns=_columns(text, data.get("columns", []), boxes),
        boxes=boxes,
        note=_text(text, (), "note", data.get("note", "")),
    )


def _box(text: str, key: str, values: Any, feeds: Collection[str] | None) -> Box:
    where = ("box", key)
    if not _ID.fullmatch(key):
        said = f"The box name {_shown(key)} may only have letters, digits, - and _."
        raise PageError(_line_of(text, where), said)
    if not isinstance(values, dict):
        raise PageError(_line_of(text, ("box",), key), f"A box is a table, such as [box.{key}].")
    for name in values:
        if name not in _BOX_KEYS:
            raise _unknown(text, where, name, _BOX_KEYS)
    texts = {n: _text(text, where, n, values[n]) for n in _BOX_TEXTS if n in values}
    for name, choices in _BOX_CHOICES.items():
        if name in texts and texts[name] not in choices:
            raise PageError(
                _line_of(text, where, name),
                f"{_shown(texts[name])} is no {name} rlx knows. Use {_either(choices)}.",
            )
    wanted = values.get("feeds")
    if not isinstance(wanted, list) or not wanted or not all(isinstance(f, str) for f in wanted):
        line = _line_of(text, where, "feeds" if "feeds" in values else None)
        raise PageError(line, 'A box needs its feeds by name, such as feeds = ["asks"].')
    for feed in wanted:
        if feeds is not None and feed not in feeds:
            raise PageError(
                _line_of(text, where, "feeds", value=feed),
                f"{_shown(feed)} is no feed rlx knows here. Use {_either(tuple(feeds))}.",
            )
    texts["title"] = one_line(texts.get("title", "")) or key
    return Box(id=key, feeds=tuple(dict.fromkeys(wanted)), **texts)


def _columns(text: str, columns: Any, boxes: Mapping[str, Box]) -> tuple[tuple[str, ...], ...]:
    line = _line_of(text, (), "columns")
    if not isinstance(columns, list) or not all(
        isinstance(column, list) and all(isinstance(box, str) for box in column)
        for column in columns
    ):
        raise PageError(line, 'Columns are lists of box names, such as [["waits"], ["reviews"]].')
    if len(columns) > MAX_COLUMNS:
        raise PageError(line, f"A page has at most {MAX_COLUMNS} columns.")
    placed: list[str] = []
    for box in (box for column in columns for box in column):
        if box not in boxes:
            raise PageError(line, f"There is no [box.{one_line(box, 40)}] in this file.")
        if box in placed:
            raise PageError(line, f"The box {_shown(box)} is in the columns twice.")
        placed.append(box)
    left = [key for key in boxes if key not in placed]
    first, *others = [list(column) for column in columns] or [[]]
    return _frozen([[*first, *left], *others])


def _text(text: str, where: tuple[str, ...], key: str, value: Any) -> str:
    if not isinstance(value, str):
        raise PageError(_line_of(text, where, key), f'{key} is a text: write {key} = "…".')
    return value


def _unknown(text: str, where: tuple[str, ...], key: str, known: tuple[str, ...]) -> PageError:
    of = "a box" if where else "a page"
    return PageError(
        _line_of(text, where, key), f"{_shown(key)} is no setting of {of}. Use {_either(known)}."
    )


def _has_comments(text: str) -> bool:
    """Whether a file has comments, near enough to tell the person that they are gone."""
    return re.search(r"^\s*#|[\]\"'\w]\s+#[^\"']*$", text, re.MULTILINE) is not None


def _not_toml(text: str, exc: tomllib.TOMLDecodeError) -> PageError:
    said = str(exc)
    found = re.search(r"\s*\(at line (\d+), column \d+\)$", said)
    line = int(found.group(1)) if found else text.count("\n") + 1
    why = re.sub(r"\s*\(at [^()]*\)$", "", said)
    return PageError(line, f"This is not TOML: {one_line(why, 100)}.")


def _shown(value: str) -> str:
    return f'"{one_line(value, 40)}"'


def _either(choices: tuple[str, ...]) -> str:
    *most, last = choices
    return f"{', '.join(most)} or {last}" if most else last


def _quoted(value: str) -> str:
    """``value`` as a TOML basic string."""
    out = []
    for char in value:
        if char in '"\\':
            out.append("\\" + char)
        elif char.isprintable():
            out.append(char)
        else:
            code = ord(char)
            code = 0xFFFD if 0xD800 <= code <= 0xDFFF else code  # half a character is none
            out.append(f"\\U{code:08X}")
    return '"' + "".join(out) + '"'


def _line_of(
    text: str, where: tuple[str, ...], key: str | None = None, *, value: str | None = None
) -> int:
    """The line a table, or a ``key`` in it, starts on, for the common ways to write one; the
    line inside it that holds ``value``, when a list goes over several. 1 when not found."""
    header = re.sub(r"\s", "", ".".join(where))
    at = "" if where else None  # before the first header is the page's own table
    current = ""
    found = 0
    for number, line in enumerate(text.split("\n"), start=1):
        bare = line.strip()
        if bare.startswith("[") and "=" not in bare:
            if found:
                break
            current = re.sub(r"[\s\"'\[\]]", "", bare.partition("#")[0])
            if current == header and key is None:
                return number
            continue
        if not found and current == (header if at is not None else ""):
            name = re.sub(r"[\s\"']", "", bare.partition("=")[0])
            if key is not None and name == key:
                if value is None:
                    return number
                found = number
        if found and value is not None and re.search(rf"[\"']{re.escape(value)}[\"']", line):
            return number
    if found:
        return found
    return 1 if key is None or not where else _line_of(text, where)


# --- the file on disk, with its undo -----------------------------------------------------------


@dataclass(frozen=True)
class Step:
    """One change undo can take back: what the file held on its other side, and its name."""

    text: str | None
    """``None``: there was no file."""
    label: str


FILE_CHANGED = "the change in the file"


class PageFile:
    """One page's file as this process has it: the page, what is wrong with the file, and undo.

    Every method reads or writes the disk, so a UI calls them off its thread. They exclude each
    other in the process, and a lock file excludes another rlx on the same home.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.page = Page()
        """The page as it was last right."""
        self.error: PageError | None = None
        """What is wrong with the file now, while :attr:`page` is an earlier one."""
        self.dropped_comments = False
        """Whether the last :meth:`edit` rewrote a file that had comments: undo has them."""
        self._text: str | None = None
        self._broken: str | None = None
        self._feeds: tuple[str, ...] | None = None
        self._undo: list[Step] = []
        self._redo: list[Step] = []
        self._opened = False
        self._lock = threading.RLock()

    # reading

    def look(self, feeds: Collection[str] | None = None) -> bool:
        """Take over what the file says now; whether that changed the page or its error.

        ``feeds`` are the ids of the feeds there are, as for :func:`parse`; ``None`` keeps the
        ones last given.
        """
        with self._lock:
            known = self._feeds if feeds is None else tuple(feeds)
            on_disk = self._read()
            held = self._broken if self.error is not None else self._text
            if self._opened and on_disk == held and known == self._feeds:
                return False
            before = (self.page, self.error and str(self.error))
            first, self._opened = not self._opened, True
            self._feeds = known
            was = self._text
            if self._adopt(on_disk) and not first and on_disk != was:
                self._remember(Step(was, FILE_CHANGED))
            return before != (self.page, self.error and str(self.error))

    def _read(self) -> str | None:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return None
        return raw.decode("utf-8-sig", errors="replace")

    def _adopt(self, text: str | None) -> bool:
        """Make ``text`` the page, or keep the page and say what is wrong; whether it was right."""
        try:
            page = Page() if text is None else parse(text, self._feeds)
        except PageError as exc:
            self.error, self._broken = exc, text
            return False
        self.page, self._text = page, text
        self.error = self._broken = None
        return True

    # changing

    @property
    def can_undo(self) -> bool:
        return bool(self._undo) if self.error is None else self._text is not None

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def edit(self, label: str, change: Callable[[Page], Page]) -> bool:
        """Apply ``change`` to the page the file holds now, and save it; whether it changed.

        Raises :class:`PageChangeRefused` in words for the person, and ``OSError`` when the
        file cannot be written: the page is then as it was.
        """
        with self._lock, self._alone():
            self.look()
            if self.error is not None:
                raise PageChangeRefused(
                    f"The page's file has a mistake on line {self.error.line}. Fix it there"
                    + (", or press u to go back to the page before it." if self.can_undo else ".")
                )
            changed = change(self.page)
            if changed == self.page:
                return False
            before, text = self._text, dump(changed)
            try:
                parse(text, self._feeds)
            except PageError as exc:  # nothing is written that the next look would refuse
                raise PageChangeRefused(exc.said) from None
            self._write(text)
            self._adopt(text)
            self._remember(Step(before, label))
            self.dropped_comments = before is not None and _has_comments(before)
            return True

    def undo(self) -> str | None:
        """Take the last change back; its name, or ``None`` when there is none."""
        with self._lock, self._alone():
            self.look()
            if self.error is not None:
                if self._text is None:  # going back would delete what the person wrote
                    raise PageChangeRefused(
                        f"There is no earlier page. Fix line {self.error.line} of the page's file."
                    )
                self._redo.append(Step(self._broken, FILE_CHANGED))
                self._write(self._text)
                self._adopt(self._text)
                return FILE_CHANGED
            return self._step(self._undo, self._redo)

    def redo(self) -> str | None:
        """Make the change last taken back again; its name, or ``None`` when there is none."""
        with self._lock, self._alone():
            self.look()
            if self.error is not None:
                raise PageChangeRefused("Press u first: the page's file has a mistake in it.")
            return self._step(self._redo, self._undo)

    def _step(self, taken: list[Step], given: list[Step]) -> str | None:
        if not taken:
            return None
        step = taken[-1]
        self._write(step.text)
        taken.pop()
        before = self._text
        if self._adopt(step.text):  # a file that was wrong is wrong again, and undoes as one
            given.append(Step(before, step.label))
        return step.label

    def _remember(self, step: Step) -> None:
        self._undo.append(step)
        del self._undo[:-HISTORY]
        self._redo.clear()

    def _alone(self) -> AbstractContextManager[None]:
        paths.ensure_home()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return locking.holding(self.path.parent / ".lock", wait_s=LOCK_WAIT_S)

    def _write(self, text: str | None) -> None:
        target = Path(os.path.realpath(self.path))  # through a link, never over it
        if text is None:
            target.unlink(missing_ok=True)
        else:
            write_replacing(target, text.encode("utf-8"))


_OPEN: dict[Path, PageFile] = {}
_OPEN_LOCK = threading.Lock()


def is_page_name(name: str) -> bool:
    """Whether ``name`` can be a page's file: a plain word, never a path."""
    return _ID.fullmatch(name) is not None


def open_page(name: str = DEFAULT_PAGE) -> PageFile:
    """The page of that name, one for the whole process, so that every project's view of it
    shows the same page and has the same undo."""
    path = paths.pages_dir() / f"{name}.toml"
    with _OPEN_LOCK:
        return _OPEN.setdefault(path, PageFile(path))
