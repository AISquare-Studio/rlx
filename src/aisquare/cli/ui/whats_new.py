"""*What's new* in the app (WN1): a release's highlights in a dialog, once after an update.

``services.whats_new`` says what there is to show and whether it is due; this says when, and draws
it. A release with no notes builds none of this: ``FleetApp`` makes a :class:`WhatsNew` only when
the package has notes for the release that runs.

**When it opens by itself** (:class:`WhatsNew`). As rlx starts, off the start's own path: the notes
are looked for on a worker once the first frame is up. Then it gives way
(:meth:`WhatsNew.gives_way_to`): to any other dialog, to a card that asks something (the star's,
*Your week*'s), to an agent that waits for an answer, to a pane or a field the person has begun to
type in, to a key they pressed a moment ago, and to a window too small to hold it whole (one on a
phone). It looks again every :data:`LOOK_EVERY` seconds, for :data:`WAITS_AT_MOST`; after that it
leaves this run alone and the next start tries again. Never where no person sits: CI, no terminal,
or an rlx an agent opened. Shown once, it is never shown again by itself, and it leaves no mark
behind (docs/relax-principle.md).

**The look** is one widget, :class:`WhatsNewNotes`, that holds the words and the buttons and says
what was pressed; :class:`WhatsNewScreen` puts it in a dialog, and :func:`show_news` is the one
place that picks the dialog. Another look (a page, a card) is another holder there.

Where a highlight has a scene (``whats_new_scene``), it plays beside the list for the highlight
chosen, the first one, then whichever ↑ and ↓ or a click choose. :func:`layout_for` sets it all by
the window: the whole list with the scene beside it; in a smaller one, 80x24 too, the names with
the scene beside them and the chosen one's words under both; and the list alone where neither
fits, or where no highlight has a scene.

A highlight may name the key or the place where the thing is (:func:`highlight_places`): it shows at
the end of its line and opens it. :func:`problems` says what is wrong with a file's notes; the tests
ask it of every file in the package, and ``python -m aisquare.cli.ui.whats_new <file>`` shows a file
as the app would.
"""

from __future__ import annotations

import contextlib
import functools
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from rich.cells import cell_len
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.color import Color
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static, TextArea

from aisquare.cli.ui import star_card, whats_new_scene
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.whats_new_scene import Scene
from aisquare.core.version import release_name
from aisquare.services import agent_marks, whats_new
from aisquare.services.whats_new import Highlight, News, Notes

if TYPE_CHECKING:
    from aisquare.models import FleetAgentStatus

WHATS_NEW_WORKER = "whats-new"
"""The thread worker that looks for notes, and writes down that they are shown."""

NAME = "What's new"
"""Its name in Settings and in the command palette."""

AGAIN = f"See this again: Settings ▸ {NAME}"
GOT_IT = "Got it"
RESTART = "Restart agents…"
WHY_RESTART = "Restart your agents once so they get this too; each resumes its work."
"""Over *Restart agents…*, while one runs that the last release started."""
CHOOSE = "↑ ↓ look at each"
"""Beside the title, where a scene follows the highlight chosen."""

BOX_WIDTH = 78
"""The dialog's width, borders in: the widest that 80 columns hold with a cell to spare."""
SIDE = 2
"""Cells between its border and its words."""
INNER = BOX_WIDTH - 2 - 2 * SIDE
"""The cells its words have there."""
MARK = 2
"""Cells before a highlight's name where one is chosen: the chosen one's ``▸`` stands there."""
SCENE_GAP = 2
"""Cells between the names and the scene."""
WIDE_GAP = 3
"""The same beside the whole list."""
WIDE_BOX = BOX_WIDTH + 40
"""The dialog's width with the scene beside the whole list, whose words then have as many cells
as alone: :data:`INNER`, and one more."""

NARROWEST = 70
"""The narrowest window it opens in by itself: under it one side of the app shows at a time
(``Panes.ONE_PANE_BELOW``), as on a phone."""

TITLE_AT_MOST = 40
"""A title's most cells: with the release before it, two still fit the line of skipped ones."""
NAME_AT_MOST = INNER - MARK - SCENE_GAP - whats_new_scene.BOX_WIDTH
"""A highlight's name's most cells: one row beside the scene."""
TEXT_ROWS = 2
"""The most rows a highlight's text takes at :data:`INNER` cells, less where it points."""

LOOK_EVERY = 0.5
"""Seconds between looks at whether the moment has come."""
WAITS_AT_MOST = 60.0
"""Seconds after the start in which it may still open by itself: later, it would interrupt."""
QUIET = 3.0
"""Seconds without a key or a press before it opens."""
KEYS_AFTER = 0.4
"""Seconds after it opened by itself before a key closes it: one already on its way was meant for
what was there before."""

# --- where a highlight points ---------------------------------------------------------------


@dataclass(frozen=True)
class Place:
    """Somewhere in the app a highlight can open."""

    label: str
    """What it is called at the end of the highlight's line."""
    open: Callable[[App[Any]], object]
    there: Callable[[App[Any]], bool] = lambda _app: True
    """Whether the app has it now: Remote's only while Remote is on."""


OPEN_NOTHING = frozenset({"quit", "quit_anywhere", "refresh_now", "toggle_captured"})
"""The app's keys that act at once and open nothing: no highlight may offer to press one."""


def _remote_on(app: App[Any]) -> bool:
    return bool(getattr(app, "remote_on", False))


def highlight_places() -> dict[str, Place]:
    """Every place a highlight can name, by its name: each link of Settings by its stem
    (``your-week``), and App settings' tabs."""
    from aisquare.cli.ui.sidebar import AppSettingsSelected
    from aisquare.cli.ui.views import settings_hub
    from aisquare.cli.ui.views.app_settings import AGENT_TAB, DISPLAY_TAB, PREFERENCES_TAB

    def opens_tab(name: str) -> Callable[[App[Any]], object]:
        return lambda app: app.post_message(AppSettingsSelected(name))

    found = {
        stem: Place(
            f"Settings ▸ {label}",
            functools.partial(settings_hub.open_link, stem=stem),
            _remote_on if stem == "remote" else lambda _app: True,
        )
        for stem, label, _ in settings_hub.links()
        if stem != settings_hub.WHATS_NEW
    }
    for name, label, pane in (
        ("agent-settings", "Agent settings", AGENT_TAB),
        ("preferences", "User preferences", PREFERENCES_TAB),
        ("display", "Display", DISPLAY_TAB),
    ):
        found[name] = Place(f"App settings ▸ {label}", opens_tab(pane))
    return found


def highlight_keys() -> dict[str, Place]:
    """Every key a highlight can name, as the app shows it (``Q``): the app's own, but the ones
    that open nothing (:data:`OPEN_NOTHING`)."""
    from aisquare.cli.ui.app import FleetApp

    def presses(action: str) -> Callable[[App[Any]], object]:
        # The action itself: the app takes these keys only while the sidebar has the keyboard.
        return lambda app: app.call_later(getattr(app, f"action_{action}"))

    found = {FleetApp.COMMAND_PALETTE_BINDING.upper(): ("command_palette", "Command palette")}
    for binding in FleetApp.BINDINGS:
        if isinstance(binding, Binding) and binding.action not in OPEN_NOTHING:
            found[binding.key_display or binding.key] = (binding.action, binding.description)
    return {
        key: Place(
            f"{said[:1].upper()}{said[1:]} ({key})",
            presses(action),
            _remote_on if action == "remote_panel" else lambda _app: True,
        )
        for key, (action, said) in found.items()
    }


def pointed_at(one: Highlight) -> Place | None:
    """Where ``one`` points; ``None`` when it names nowhere, or nowhere the app has."""
    if one.key is not None:
        return highlight_keys().get(one.key)
    return None if one.place is None else highlight_places().get(one.place)


def link_words(place: Place) -> str:
    return f"{place.label} \u203a"


_RELEASE = re.compile(r"(0|[1-9]\d*)(\.(0|[1-9]\d*)){2,3}")


def problems(notes: Notes) -> list[str]:
    """What is wrong with ``notes``, each in words the person writing them can act on; none for
    notes that can ship."""
    found = []
    if _RELEASE.fullmatch(notes.version) is None:
        found.append(f"{notes.version!r} is not a release's version, such as 0.10.7")
    if cell_len(notes.title) > TITLE_AT_MOST:
        found.append(f"the title is {cell_len(notes.title)} long: {TITLE_AT_MOST} at most")
    if len(notes.highlights) > whats_new.MOST_HIGHLIGHTS:
        found.append(
            f"{len(notes.highlights)} highlights: {whats_new.MOST_HIGHLIGHTS} at most, the ones "
            "a person would tell a friend about"
        )
    for one in notes.highlights:
        place = pointed_at(one)
        if one.key is not None and place is None:
            known = ", ".join(highlight_keys())
            found.append(f"{one.name!r}: no key {one.key!r} opens anything ({known})")
        if one.place is not None and place is None:
            known = ", ".join(highlight_places())
            found.append(f"{one.name!r}: no place {one.place!r} ({known})")
        if cell_len(one.name) > NAME_AT_MOST:
            found.append(f"{one.name!r} is {cell_len(one.name)} long: {NAME_AT_MOST} at most")
        room = INNER - _beside(place)
        if _rows(one.text, room) > TEXT_ROWS:
            found.append(f"{one.name!r}: its text takes more than {TEXT_ROWS} lines of {room}")
        found += [f"{one.name!r}, scene: {said}" for said in whats_new_scene.problems(one.scene)]
    return found


def _fit_to_show(news: News | None) -> News | None:
    """``news``, or ``None`` where its notes have :func:`problems`: the package's tests refuse such
    a file, and should one get past them, a colour rlx does not have, say, shows nothing rather
    than end the app as it is drawn. Off the UI thread: it reads every frame."""
    try:
        return news if news is not None and not problems(news.notes) else None
    except Exception:
        return None


# --- how much room it takes -----------------------------------------------------------------

LINK_GAP = 2
"""Cells between a highlight's name and where it points."""


def _beside(place: Place | None) -> int:
    """The cells ``place``'s link takes from the words before it."""
    return 0 if place is None else LINK_GAP + cell_len(link_words(place))


LIST, WIDE, NAMES = "list", "wide", "names"
"""How the highlights are set: all their words; the same with the scene beside them; and their
names alone, with the scene beside and the chosen one's words under."""

ROOMY, SHORT, TIGHT, TIGHTEST = range(4)
"""How much air it has: around it; none there; none between the highlights; and none over the line
about the agents. The first that fits the window is taken."""
_CLASSES = ("-short", "-tight", "-tightest")
AROUND = 2
"""The rows of the app that show over and under it before it takes air of its own."""


def _rows(text: str, width: int) -> int:
    """How many rows ``text`` wraps to at ``width`` cells, as Textual wraps it."""
    return max(1, Content(text).get_height({}, max(width, 1)))


@dataclass(frozen=True)
class Room:
    """The rows the dialog takes: the highlights', which scroll where they must, and the rest."""

    notes: int
    rest: int

    @property
    def rows(self) -> int:
        return self.notes + self.rest


def skipped_words(news: News, width: int = INNER) -> str:
    """The line about the releases in between: their titles, newest first, as many as fit on one
    row, and how many more there are."""
    if not news.skipped or news.since is None:
        return ""
    head = f"Also since {news.since}: "
    for shown in range(len(news.skipped), 0, -1):
        left = len(news.skipped) - shown
        said = head + ", ".join(news.skipped[:shown]) + (f" and {left} more" if left else "")
        if cell_len(said) <= width or shown == 1:
            return said
    return ""


@dataclass(frozen=True)
class Layout:
    """How the dialog is set in a window (:func:`layout_for`)."""

    look: str
    """:data:`LIST`, :data:`WIDE` or :data:`NAMES`."""
    setting: int
    """:data:`ROOMY` to :data:`TIGHTEST`."""
    width: int
    """Its cells, borders in."""

    @property
    def inner(self) -> int:
        """The cells its words have."""
        return self.width - 2 - 2 * SIDE

    @property
    def list_width(self) -> int:
        """The cells the highlights have, beside the scene where it shows."""
        gap = {LIST: 0, WIDE: WIDE_GAP, NAMES: SCENE_GAP}[self.look]
        return self.inner - (gap + whats_new_scene.BOX_WIDTH if gap else 0)


def room_for(news: News, restart: bool, layout: Layout) -> Room:
    """The rows it takes, set as ``layout``."""
    inner, setting = layout.inner, layout.setting
    between = 0 if setting >= TIGHT else 1
    each = layout.list_width - (0 if layout.look == LIST else MARK)
    highlights = news.notes.highlights
    notes = between * (len(highlights) - 1)
    for one in highlights:
        if layout.look == NAMES:
            notes += _rows(one.name, each)
        else:
            notes += _rows(one.name, each - _beside(pointed_at(one))) + _rows(one.text, each)
    # The borders; the release and the title, the row under them; the buttons, the row over them.
    rest = 2 + 1 + _rows(news.notes.title, inner) + 1 + 2
    if layout.look != LIST:
        notes = max(notes, whats_new_scene.BOX_ROWS)
    if layout.look == NAMES:
        rest += 1 + chosen_rows(news, inner)
    skipped = skipped_words(news, inner)
    if skipped:
        rest += between + _rows(skipped, inner)
    if setting == ROOMY:
        rest += 3  # over and under it all, and between the release and the title
    if restart:
        rest += (0 if setting >= TIGHTEST else 1) + _rows(WHY_RESTART, inner)
    return Room(notes, rest)


def chosen_rows(news: News, inner: int) -> int:
    """The rows for the chosen one's words under the names: the most any of them takes, so that
    nothing moves as another is chosen."""
    return max(_rows(one.text, inner - _beside(pointed_at(one))) for one in news.notes.highlights)


def layout_for(news: News, restart: bool, width: int, height: int) -> Layout | None:
    """The best way to set all of it in ``width`` by ``height``: with its scenes where they fit,
    beside as many words as fit, and with the most air. ``None`` where nothing holds it whole."""
    looks = [(LIST, min(BOX_WIDTH, width))]
    if any(one.scene for one in news.notes.highlights):
        looks = [(WIDE, WIDE_BOX), (NAMES, BOX_WIDTH), *looks]
    for look, box in looks:
        for setting in range(TIGHTEST + 1):
            layout = Layout(look, setting, box)
            spare = AROUND if setting == ROOMY else 0
            if box <= width and room_for(news, restart, layout).rows + spare <= height:
                return layout
    return None


# --- the look -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Answer:
    """What was pressed: *Restart agents…*, a highlight's place, or neither, which closes it."""

    restart: bool = False
    place: Place | None = None


class PlaceLink(GuardedButton):
    """Where a highlight's thing is, at the end of its line: a press opens it."""

    DEFAULT_CSS = """
    PlaceLink { min-width: 0; height: 1; margin-left: 2; background: transparent; }
    PlaceLink.-style-default { text-style: none; }
    PlaceLink.-style-default:focus { text-style: $button-focus-text-style; }
    """

    def __init__(self, place: Place, *, name: str | None = None) -> None:
        said = link_words(place)
        super().__init__(Content(said), name=name, compact=True)
        self.place = place
        self.styles.line_pad = 0
        self.styles.width = cell_len(said)


class HighlightItem(Vertical):
    """One highlight in the list: a click on it, or the keyboard on its link, chooses it."""

    class Chosen(Message):
        def __init__(self, at: int) -> None:
            super().__init__()
            self.at = at

    def __init__(self, at: int) -> None:
        super().__init__(classes="whats-new-item" + ("" if at else " -first"))
        self.at = at

    def on_click(self) -> None:
        self.post_message(self.Chosen(self.at))

    def on_descendant_focus(self) -> None:
        self.post_message(self.Chosen(self.at))


class WhatsNewNotes(Vertical):
    """The notes themselves, with their buttons: the same in whatever holds them. It posts
    :class:`Answered`, and its holder closes."""

    DEFAULT_CSS = """
    WhatsNewNotes { height: auto; padding: 1 2; }
    WhatsNewNotes #whats-new-head { height: auto; margin-top: 1; }
    WhatsNewNotes #whats-new-title { width: 1fr; height: auto; }
    WhatsNewNotes #whats-new-choose { width: auto; height: 1; margin-left: 2; }
    WhatsNewNotes #whats-new-body { height: auto; margin-top: 1; }
    WhatsNewNotes #whats-new-highlights { height: auto; scrollbar-size-vertical: 1; }
    WhatsNewNotes .whats-new-mark { width: 2; height: 1; }
    WhatsNewNotes #whats-new-chosen { height: auto; margin-top: 1; }
    WhatsNewNotes #whats-new-chosen-text { width: 1fr; height: auto; }
    WhatsNewNotes .whats-new-item { height: auto; margin-top: 1; }
    WhatsNewNotes .whats-new-item.-first { margin-top: 0; }
    WhatsNewNotes .whats-new-head { height: auto; }
    WhatsNewNotes .whats-new-name { width: 1fr; height: auto; }
    WhatsNewNotes .whats-new-text { height: auto; }
    WhatsNewNotes #whats-new-skipped { height: auto; margin-top: 1; }
    WhatsNewNotes #whats-new-why { height: auto; margin-top: 1; }
    WhatsNewNotes #whats-new-buttons { height: 1; margin-top: 1; }
    WhatsNewNotes #whats-new-ok { min-width: 10; width: 10; }
    WhatsNewNotes #whats-new-ok:focus { text-style: bold; background-tint: transparent; }
    WhatsNewNotes #whats-new-restart { min-width: 0; width: auto; margin-left: 2; }
    WhatsNewNotes #whats-new-again { width: 1fr; height: 1; text-align: right; }
    WhatsNewNotes.-short { padding: 0 2; }
    WhatsNewNotes.-short #whats-new-head { margin-top: 0; }
    WhatsNewNotes.-tight .whats-new-item { margin-top: 0; }
    WhatsNewNotes.-tight #whats-new-skipped { margin-top: 0; }
    WhatsNewNotes.-tightest #whats-new-why { margin-top: 0; }
    WhatsNewNotes.-list .whats-new-mark { display: none; }
    WhatsNewNotes.-list #whats-new-choose { display: none; }
    WhatsNewNotes.-list Scene { display: none; }
    WhatsNewNotes #whats-new-chosen { display: none; }
    WhatsNewNotes.-names #whats-new-chosen { display: block; }
    WhatsNewNotes.-names .whats-new-text { display: none; }
    WhatsNewNotes.-names .whats-new-head PlaceLink { display: none; }
    WhatsNewNotes.-wide .whats-new-text { padding-left: 2; }
    """

    class Answered(Message):
        """Something was pressed."""

        def __init__(self, answer: Answer) -> None:
            super().__init__()
            self.answer = answer

    def __init__(self, news: News, *, restart: bool, again: bool) -> None:
        super().__init__(id="whats-new-notes")
        self.news = news
        self.restart = restart
        """Whether it offers *Restart agents…*: one runs that the last release started."""
        self.again = again
        """Whether it says where to find it later: not to someone who just did."""
        self.chosen = 0
        """The highlight whose scene shows."""
        self.layout_now: Layout | None = None

    @property
    def look(self) -> str:
        """How the highlights are set now: :data:`LIST` before it knows its window."""
        return LIST if self.layout_now is None else self.layout_now.look

    def compose(self) -> ComposeResult:
        highlights = self.news.notes.highlights
        places = [pointed_at(one) for one in highlights]
        links = [place if place and place.there(self.app) else None for place in places]
        yield Static(id="whats-new-release")
        with Horizontal(id="whats-new-head"):
            yield Static(id="whats-new-title")
            if len(highlights) > 1:
                yield Static(id="whats-new-choose")
        with Horizontal(id="whats-new-body"):
            with VerticalScroll(id="whats-new-highlights", can_focus=False):
                for at, link in enumerate(links):
                    with HighlightItem(at):
                        with Horizontal(classes="whats-new-head"):
                            yield Static(classes="whats-new-mark")
                            yield Static(classes="whats-new-name")
                            if link is not None:
                                yield PlaceLink(link)
                        yield Static(classes="whats-new-text")
            yield Scene(id="whats-new-scene")
        with Horizontal(id="whats-new-chosen"):
            yield Static(id="whats-new-chosen-text")
            for at, link in enumerate(links):
                if link is not None:
                    yield PlaceLink(link, name=str(at))
        if self.news.skipped:
            yield Static(id="whats-new-skipped")
        if self.restart:
            yield Static(id="whats-new-why")
        with Horizontal(id="whats-new-buttons"):
            yield GuardedButton(GOT_IT, id="whats-new-ok", variant="primary", compact=True)
            if self.restart:
                yield GuardedButton(RESTART, id="whats-new-restart", compact=True)
            if self.again:
                yield Static(id="whats-new-again")

    def on_mount(self) -> None:
        self.paint_notes()
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self.paint_notes())

    def paint_notes(self) -> None:
        """The theme's colours, the star card's: one look for what rlx says of itself."""
        inks = star_card.star_card_inks(self.app.current_theme)
        self.styles.background = inks.ground
        self.styles.border = ("solid", inks.line)

        def put_words(widget: Static, words: str, ink: str) -> None:
            widget.update(Content.styled(words, ink))

        notes = self.news.notes
        self.query_one("#whats-new-release", Static).update(
            Content.assemble(
                ("//", inks.eyebrow), (f" new in {release_name(notes.version)}", inks.text)
            )
        )
        put_words(self.query_one("#whats-new-title", Static), notes.title, f"bold {inks.text}")
        marks, names, texts = (
            self.query(f".whats-new-{part}").results(Static) for part in ("mark", "name", "text")
        )
        for at, (one, mark, name, text) in enumerate(
            zip(notes.highlights, marks, names, texts, strict=True)
        ):
            here = at == self.chosen and self.look != LIST
            put_words(mark, "▸" if here else "", inks.eyebrow)
            put_words(name, one.name, f"bold {inks.text}" if here else inks.text)
            put_words(text, one.text, inks.muted)
        chosen = notes.highlights[self.chosen]
        put_words(self.query_one("#whats-new-chosen-text", Static), chosen.text, inks.muted)
        for link in self.query("#whats-new-chosen PlaceLink"):
            link.display = link.name == str(self.chosen)
        for widget in self.query("#whats-new-choose").results(Static):
            put_words(widget, CHOOSE, inks.muted)
        self.query_one(Scene).paint_scene()
        for link in self.query(PlaceLink):
            link.styles.color = Color.parse(inks.eyebrow)
        for widget in self.query("#whats-new-skipped").results(Static):
            put_words(widget, skipped_words(self.news, self._inner), inks.muted)
        for widget in self.query("#whats-new-why").results(Static):
            put_words(widget, WHY_RESTART, inks.muted)
        for widget in self.query("#whats-new-again").results(Static):
            put_words(widget, AGAIN, inks.muted)

    @property
    def _inner(self) -> int:
        return INNER if self.layout_now is None else self.layout_now.inner

    def fit_window(self, width: int, height: int) -> None:
        """Set for a window of ``width`` by ``height`` (:func:`layout_for`); where nothing holds it
        all, the tightest list, its highlights scrolling so the buttons stay in sight."""
        found = layout_for(self.news, self.restart, width, height)
        layout = found or Layout(LIST, TIGHTEST, min(BOX_WIDTH, width))
        before, self.layout_now = self.look, layout
        self.styles.width = layout.width
        for at, name in enumerate(_CLASSES, 1):
            self.set_class(layout.setting >= at, name)
        for look in (LIST, WIDE, NAMES):
            self.set_class(layout.look == look, f"-{look}")
        room = room_for(self.news, self.restart, layout)
        scroll = self.query_one("#whats-new-highlights", VerticalScroll)
        scroll.styles.width = layout.list_width
        scroll.styles.max_height = max(1, height - room.rest) if found is None else None
        scroll.can_focus = found is None  # the keyboard scrolls it where it must be scrolled
        self.query_one("#whats-new-chosen-text").styles.min_height = chosen_rows(
            self.news, layout.inner
        )
        scene = self.query_one(Scene)
        beside = layout.inner - layout.list_width - whats_new_scene.BOX_WIDTH
        over = (room.notes - whats_new_scene.BOX_ROWS) // 2 if layout.look == WIDE else 0
        scene.styles.margin = (max(0, over), 0, 0, max(0, beside))
        buttons = 10 + (2 + cell_len(RESTART) + 2 if self.restart else 0)
        for hint in self.query("#whats-new-again"):
            hint.display = buttons + 2 + cell_len(AGAIN) <= layout.inner
        if (before == LIST) != (layout.look == LIST):  # its place came, or went
            self._play()
        self.paint_notes()

    def _play(self) -> None:
        shows = self.look != LIST
        self.query_one(Scene).play(self.news.notes.highlights[self.chosen].scene if shows else ())

    def choose_highlight(self, at: int) -> None:
        """Show the scene of highlight ``at``, and its words where they show for one alone."""
        if self.look == LIST or at == self.chosen or not 0 <= at < len(self.news.notes.highlights):
            return
        self.chosen = at
        self._play()
        self.paint_notes()

    @on(HighlightItem.Chosen)
    def _item_chosen(self, event: HighlightItem.Chosen) -> None:
        event.stop()
        self.choose_highlight(event.at)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button = event.button
        self.post_message(
            self.Answered(
                Answer(
                    restart=button.id == "whats-new-restart",
                    place=button.place if isinstance(button, PlaceLink) else None,
                )
            )
        )


class WhatsNewScreen(ModalScreen[Answer]):
    """*What's new* as a dialog over the app: Escape or *Got it* closes it."""

    CSS = """
    WhatsNewScreen { align: center middle; }
    """
    AUTO_FOCUS = ""  # focused once a key counts (KEYS_AFTER)
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "close_whats_new", "close"),
        Binding("down", "step(1)", "next", show=False),
        Binding("up", "step(-1)", "previous", show=False),
    ]

    def __init__(self, news: News, *, restart: bool = False, by_itself: bool = False) -> None:
        super().__init__()
        self.news = news
        self.restart = restart
        self.by_itself = by_itself
        """Opened by rlx, not asked for: a key pressed as it came was for something else."""
        self.takes_keys = not by_itself

    def compose(self) -> ComposeResult:
        yield WhatsNewNotes(self.news, restart=self.restart, again=self.by_itself)

    def on_mount(self) -> None:
        self._fit_the_window()
        if self.takes_keys:
            self._take_keys()
        else:
            self.set_timer(KEYS_AFTER, self._take_keys)

    def on_resize(self, event: events.Resize) -> None:
        self._fit_the_window()

    def _fit_the_window(self) -> None:
        self.query_one(WhatsNewNotes).fit_window(self.app.size.width, self.app.size.height)

    def _take_keys(self) -> None:
        self.takes_keys = True
        self.query_one("#whats-new-ok", Button).focus()

    def action_step(self, by: int) -> None:
        """↑/↓: the highlight before or after, where its scene follows; else the link or button."""
        notes = self.query_one(WhatsNewNotes)
        if notes.look != LIST:
            notes.choose_highlight(notes.chosen + by)
        elif by > 0:
            self.focus_next(Button)
        else:
            self.focus_previous(Button)

    def action_close_whats_new(self) -> None:
        if self.takes_keys:
            self.dismiss(Answer())

    @on(WhatsNewNotes.Answered)
    def _answered(self, event: WhatsNewNotes.Answered) -> None:
        event.stop()
        self.dismiss(event.answer)


def show_news(app: App[Any], news: News, *, by_itself: bool) -> None:
    """Show ``news`` over ``app``: the one place that picks the look."""
    from aisquare.cli.ui import quit_menu

    restart = whats_new.from_before(news, _agents(app)) and quit_menu.restart_acts_here()

    def answered(answer: Answer | None) -> None:
        if answer is None:
            return
        if answer.restart:
            quit_menu.open_menu(app, app.action_quit, ask=quit_menu.RESTART_AGENTS)
        elif answer.place is not None:
            answer.place.open(app)

    app.push_screen(WhatsNewScreen(news, restart=restart, by_itself=by_itself), answered)


def _agents(app: App[Any]) -> list[FleetAgentStatus]:
    snapshot = getattr(app, "snapshot", None)
    if snapshot is None:
        return []
    return [status for statuses in snapshot.agents.values() for status in statuses]


def _off_ui(app: App[Any], work: Callable[[], object]) -> None:
    app.run_worker(
        work, name=WHATS_NEW_WORKER, group=WHATS_NEW_WORKER, thread=True, exit_on_error=False
    )


def _on_ui(app: App[Any], then: Callable[..., object], *args: object) -> object:
    """``then(*args)`` on the UI thread, and what it answers; ``None`` once the app has gone."""
    with contextlib.suppress(RuntimeError):
        return app.call_from_thread(then, *args)
    return None


def open_again(app: App[Any]) -> None:
    """Settings ▸ *What's new*, and the command palette's: the newest notes, as often as asked."""

    def show(news: News | None) -> None:
        if news is not None and not any(isinstance(s, WhatsNewScreen) for s in app.screen_stack):
            show_news(app, news, by_itself=False)

    _off_ui(app, lambda: _on_ui(app, show, _fit_to_show(whats_new.news_again())))


# --- once, by itself ------------------------------------------------------------------------


class WhatsNew:
    """The one time it opens by itself, in one app run (``FleetApp(whats_new=True)``)."""

    def __init__(self, app: App[Any]) -> None:
        self.app = app
        self.shown = False
        self._news: News | None = None
        self._until = 0.0
        self._pressed_at: float | None = None

    def app_opened(self) -> None:
        """At the app's start, after its first frame."""
        if not self._wanted():
            return
        _off_ui(self.app, lambda: _on_ui(self.app, self._found, _fit_to_show(whats_new.news_due())))

    def _wanted(self) -> bool:
        """Whether a person sits here who wants it: the setting, a terminal, no agent's rlx."""
        from aisquare.services import star

        ui = getattr(self.app, "ui_shown", None)
        return (
            bool(getattr(ui, "show_whats_new", True))
            and star._terminal() is None
            and not agent_marks.agent_marks_in()
        )

    def person_is_here(self) -> None:
        """A key, a press or a paste, on its way to whatever it was meant for."""
        self._pressed_at = time.monotonic()

    def gives_way_to(self) -> str | None:
        """What it gives way to now, or ``None``: the moment is free."""
        from aisquare.cli.ui.terminal import TerminalPane
        from aisquare.services import needs

        app, news = self.app, self._news
        if not app.screen_stack:
            return "rlx is closing"
        if len(app.screen_stack) > 1:
            return "a dialog is open"
        if app.screen.query(star_card.StarCorner):
            return "a card asks something"
        if any(needs.agent_need(status) in needs.ONLY_WAITING for status in _agents(app)):
            return "an agent waits for an answer"
        if self._pressed_at is not None:
            # Never by the keyboard's place alone: rlx itself may put it in a pane as it starts.
            if isinstance(app.focused, TerminalPane | Input | TextArea):
                return "the person types there"
            if time.monotonic() - self._pressed_at < QUIET:
                return "a key was just pressed"
        width, height = app.size
        # As with the agents' line, which may come with it: whole either way.
        if width < NARROWEST or news is None or layout_for(news, True, width, height) is None:
            return "the window is too small"
        return None

    def _found(self, news: News | None) -> None:
        if news is None:
            return
        self._news = news
        self._until = time.monotonic() + WAITS_AT_MOST
        self._look()

    def _look(self) -> None:
        news = self._news
        if news is None:
            return
        if time.monotonic() > self._until or not self._wanted():
            self._news = None  # not in this run: nothing is written down, the next start asks
        elif self.gives_way_to() is not None:
            if self.app.screen_stack:
                self.app.set_timer(LOOK_EVERY, self._look)
        else:
            _off_ui(self.app, lambda: self._claim_and_show(news))

    def _claim_and_show(self, news: News) -> None:
        """Off the UI thread: write down that this window shows them, then show them."""
        if not whats_new.claim_news(news):  # another window does
            self._news = None
        elif not _on_ui(self.app, self._show_if_free, news):
            # Something came up as it was written down, or rlx was quit: not shown, not on record.
            whats_new.give_back(news)
            _on_ui(self.app, self._look)

    def _show_if_free(self, news: News) -> bool:
        """Whether it shows them: the moment may have gone."""
        if self.gives_way_to() is not None:
            return False
        self._news, self.shown = None, True
        show_news(self.app, news, by_itself=True)
        return True


# --- a look at a file -----------------------------------------------------------------------


def preview(path: Path) -> int:
    """``python -m aisquare.cli.ui.whats_new <file>``: what is wrong with a notes file, and the
    dialog as the app would show it."""
    try:
        notes = whats_new.read_file(path)
    except whats_new.NotesError as exc:
        print(exc, file=sys.stderr)
        return 1
    found = problems(notes)
    if found:
        print("\n".join(found), file=sys.stderr)
        return 1

    class Preview(App[None]):
        def on_mount(self) -> None:
            screen = WhatsNewScreen(News(notes), restart=True, by_itself=True)
            self.push_screen(screen, lambda _answer: self.exit())

    Preview().run()
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Give one file to look at: a release's notes.")
    sys.exit(preview(Path(sys.argv[1])))
