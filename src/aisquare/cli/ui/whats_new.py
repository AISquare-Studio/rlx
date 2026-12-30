"""*What's new* in the app (WN1): a release's highlights in a dialog, once after an update.

``services.whats_new`` says what there is to show and whether it is due; this says when, and draws
it. A release with no notes builds none of this: ``FleetApp`` makes a :class:`WhatsNew` only when
the package has notes for the release that runs.

**When it opens by itself** (:class:`WhatsNew`). As rlx starts, off the start's own path: the
notes are looked for on a worker once the first frame is up. Then it gives way
(:meth:`WhatsNew.held_by`): to any other dialog, to a card that asks something (the star's, *Your
week*'s), to an agent that waits for an answer, to a pane
or a field the person has begun to type in, to a key they pressed a moment ago, and to a window too
small to hold it whole (one on a phone). It looks again every :data:`LOOK_EVERY` seconds, for
:data:`WAITS_AT_MOST`; after that it leaves this run alone and the next start tries again. Never
where no person sits: CI, no terminal, or an rlx an agent opened. Shown once, it is never shown
again by itself, and it leaves no mark behind (docs/relax-principle.md).

**The look** is one widget, :class:`WhatsNewNotes`, that holds the words and the buttons and says
what was pressed; :class:`WhatsNewScreen` puts it in a dialog, and :func:`show_news` is the one
place that picks the dialog. Another look (a page, a card) is another holder there.

A highlight may name the key or the place where the thing is (:func:`places`): it shows at the end
of its line and opens it. :func:`problems` says what is wrong with a file's notes; the tests ask it
of every file in the package, and ``python -m aisquare.cli.ui.whats_new <file>`` shows a file as
the app would.
"""

from __future__ import annotations

import contextlib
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

from aisquare.cli.ui import star_card
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.core.version import PRODUCT_NAME
from aisquare.services import whats_new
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

BOX_WIDTH = 78
"""The dialog's width, borders in: the widest that 80 columns hold with a cell to spare."""
SIDE = 2
"""Cells between its border and its words."""
INNER = BOX_WIDTH - 2 - 2 * SIDE
"""The cells its words have there."""

NARROWEST = 70
"""The narrowest window it opens in by itself: under it one side of the app shows at a time
(``Panes.ONE_PANE_BELOW``), as on a phone."""

TITLE_AT_MOST = 40
"""A title's most cells: with the release before it, two still fit the line of skipped ones."""
TEXT_ROWS = 2
"""The most rows a highlight's text takes at :data:`INNER` cells."""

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


def places() -> dict[str, Place]:
    """Every place a highlight can name, by its name: each link of Settings by its stem
    (``your-week``), and App settings' tabs."""
    from aisquare.cli.ui.sidebar import AppSettingsSelected
    from aisquare.cli.ui.views import settings_hub
    from aisquare.cli.ui.views.app_settings import AGENT_TAB, DISPLAY_TAB, PREFERENCES_TAB

    def link(stem: str) -> Callable[[App[Any]], object]:
        return lambda app: settings_hub.open_link(app, stem)

    def tab(name: str) -> Callable[[App[Any]], object]:
        return lambda app: app.post_message(AppSettingsSelected(name))

    found = {
        stem: Place(
            f"Settings ▸ {label}", link(stem), _remote_on if stem == "remote" else lambda _app: True
        )
        for stem, label, _ in settings_hub.links()
        if stem != settings_hub.WHATS_NEW
    }
    for name, label, pane in (
        ("agent-settings", "Agent settings", AGENT_TAB),
        ("preferences", "User preferences", PREFERENCES_TAB),
        ("display", "Display", DISPLAY_TAB),
    ):
        found[name] = Place(f"App settings ▸ {label}", tab(pane))
    return found


def keys() -> dict[str, Place]:
    """Every key a highlight can name, as the app shows it (``Q``): the app's own, but the ones
    that open nothing (:data:`OPEN_NOTHING`)."""
    from aisquare.cli.ui.app import FleetApp

    def press(action: str) -> Callable[[App[Any]], object]:
        # The action itself: the app takes these keys only while the sidebar has the keyboard.
        return lambda app: app.call_later(getattr(app, f"action_{action}"))

    found = {FleetApp.COMMAND_PALETTE_BINDING.upper(): ("command_palette", "Command palette")}
    for binding in FleetApp.BINDINGS:
        if isinstance(binding, Binding) and binding.action not in OPEN_NOTHING:
            found[binding.key_display or binding.key] = (binding.action, binding.description)
    return {
        key: Place(
            f"{said[:1].upper()}{said[1:]} ({key})",
            press(action),
            _remote_on if action == "remote_panel" else lambda _app: True,
        )
        for key, (action, said) in found.items()
    }


def place_of(one: Highlight) -> Place | None:
    """Where ``one`` points; ``None`` when it names nowhere, or nowhere the app has."""
    if one.key is not None:
        return keys().get(one.key)
    return None if one.place is None else places().get(one.place)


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
        place = place_of(one)
        if one.key is not None and place is None:
            found.append(f"{one.name!r}: no key {one.key!r} opens anything ({', '.join(keys())})")
        if one.place is not None and place is None:
            found.append(f"{one.name!r}: no place {one.place!r} ({', '.join(places())})")
        room = INNER if place is None else INNER - LINK_GAP - cell_len(link_words(place))
        if cell_len(one.name) > room:
            found.append(f"{one.name!r} is {cell_len(one.name)} long: {room} at most here")
        if _rows(one.text, INNER) > TEXT_ROWS:
            found.append(f"{one.name!r}: its text takes more than {TEXT_ROWS} lines of {INNER}")
    return found


# --- how much room it takes -----------------------------------------------------------------

LINK_GAP = 2
"""Cells between a highlight's name and where it points."""

ROOMY, SHORT, TIGHT, TIGHTEST = range(4)
"""How the dialog is set: with air around it; without; with none between the highlights; and with
none over the line about the agents. The first that fits the window is taken."""
_CLASSES = ("-short", "-tight", "-tightest")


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


def room_for(news: News, restart: bool, width: int, setting: int) -> Room:
    """The rows it takes at ``width`` cells, borders in, set as ``setting``."""
    inner = width - 2 - 2 * SIDE
    between = 0 if setting >= TIGHT else 1
    notes = 0
    for at, one in enumerate(news.notes.highlights):
        place = place_of(one)
        beside = 0 if place is None else cell_len(link_words(place)) + LINK_GAP
        notes += (between if at else 0) + _rows(one.name, inner - beside) + _rows(one.text, inner)
    skipped = skipped_words(news, inner)
    if skipped:
        notes += between + _rows(skipped, inner)
    # The borders; the release and the title, the row under them; the buttons, the row over them.
    rest = 2 + 1 + _rows(news.notes.title, inner) + 1 + 2
    if setting == ROOMY:
        rest += 3  # over and under it all, and between the release and the title
    if restart:
        rest += (0 if setting >= TIGHTEST else 1) + _rows(WHY_RESTART, inner)
    return Room(notes, rest)


def setting_for(news: News, restart: bool, width: int, height: int) -> int | None:
    """The airiest setting that holds all of it in ``width`` by ``height``; ``None`` for none."""
    box = min(BOX_WIDTH, width)
    return next(
        (at for at in range(TIGHTEST + 1) if room_for(news, restart, box, at).rows <= height), None
    )


# --- the look -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Answer:
    """What was pressed: *Restart agents…*, a highlight's place, or neither, which closes it."""

    restart: bool = False
    place: Place | None = None


class PlaceLink(GuardedButton):
    """Where a highlight's thing is, at the end of its line: a press opens it."""

    DEFAULT_CSS = """
    PlaceLink { min-width: 0; height: 1; margin-left: 2; background: transparent;
                text-style: none; }
    """

    def __init__(self, place: Place) -> None:
        said = link_words(place)
        super().__init__(Content(said), compact=True)
        self.place = place
        self.styles.line_pad = 0
        self.styles.width = cell_len(said)


class WhatsNewNotes(Vertical):
    """The notes themselves, with their buttons: the same in whatever holds them. It posts
    :class:`Answered`, and its holder closes."""

    DEFAULT_CSS = """
    WhatsNewNotes { height: auto; padding: 1 2; }
    WhatsNewNotes #whats-new-title { height: auto; margin-top: 1; }
    WhatsNewNotes #whats-new-highlights { height: auto; margin-top: 1;
                                          scrollbar-size-vertical: 1; }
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
    WhatsNewNotes.-short #whats-new-title { margin-top: 0; }
    WhatsNewNotes.-tight .whats-new-item { margin-top: 0; }
    WhatsNewNotes.-tight #whats-new-skipped { margin-top: 0; }
    WhatsNewNotes.-tightest #whats-new-why { margin-top: 0; }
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

    def compose(self) -> ComposeResult:
        yield Static(id="whats-new-release")
        yield Static(id="whats-new-title")
        with VerticalScroll(id="whats-new-highlights", can_focus=False):
            for at, one in enumerate(self.news.notes.highlights):
                with Vertical(classes="whats-new-item" + ("" if at else " -first")):
                    with Horizontal(classes="whats-new-head"):
                        yield Static(classes="whats-new-name")
                        place = place_of(one)
                        if place is not None and place.there(self.app):
                            yield PlaceLink(place)
                    yield Static(classes="whats-new-text")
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
        self.paint()
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self.paint())

    def paint(self) -> None:
        """The theme's colours, the star card's: one look for what rlx says of itself."""
        inks = star_card.star_card_inks(self.app.current_theme)
        self.styles.background = inks.ground
        self.styles.border = ("solid", inks.line)

        def say(widget: Static, words: str, ink: str) -> None:
            widget.update(Content.styled(words, ink))

        notes = self.news.notes
        self.query_one("#whats-new-release", Static).update(
            Content.assemble(
                ("//", inks.eyebrow), (f" new in {PRODUCT_NAME} {notes.version}", inks.text)
            )
        )
        say(self.query_one("#whats-new-title", Static), notes.title, f"bold {inks.text}")
        names, texts = self.query(".whats-new-name"), self.query(".whats-new-text")
        for one, name, text in zip(
            notes.highlights, names.results(Static), texts.results(Static), strict=True
        ):
            say(name, one.name, inks.text)
            say(text, one.text, inks.muted)
        for link in self.query(PlaceLink):
            link.styles.color = Color.parse(inks.eyebrow)
        for widget in self.query("#whats-new-skipped").results(Static):
            say(widget, skipped_words(self.news, self._inner), inks.muted)
        for widget in self.query("#whats-new-why").results(Static):
            say(widget, WHY_RESTART, inks.muted)
        for widget in self.query("#whats-new-again").results(Static):
            say(widget, AGAIN, inks.muted)

    @property
    def _inner(self) -> int:
        return min(BOX_WIDTH, self.app.size.width) - 2 - 2 * SIDE

    def fit(self, width: int, height: int) -> None:
        """Set for a window of ``width`` by ``height``: the airiest setting that holds it all, and
        where none does the tightest, its highlights scrolling so the buttons stay in sight."""
        box = min(BOX_WIDTH, width)
        found = setting_for(self.news, self.restart, width, height)
        setting = TIGHTEST if found is None else found
        self.styles.width = box
        for at, name in enumerate(_CLASSES, 1):
            self.set_class(setting >= at, name)
        room = room_for(self.news, self.restart, box, setting)
        scroll = self.query_one("#whats-new-highlights", VerticalScroll)
        scroll.styles.max_height = max(1, height - room.rest) if found is None else None
        scroll.can_focus = found is None  # the keyboard scrolls it where it must be scrolled
        buttons = 10 + (2 + cell_len(RESTART) + 2 if self.restart else 0)
        for hint in self.query("#whats-new-again"):
            hint.display = buttons + 2 + cell_len(AGAIN) <= self._inner
        self.paint()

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
        self._fit()
        if self.takes_keys:
            self._take_keys()
        else:
            self.set_timer(KEYS_AFTER, self._take_keys)

    def on_resize(self, event: events.Resize) -> None:
        self._fit()

    def _fit(self) -> None:
        self.query_one(WhatsNewNotes).fit(self.app.size.width, self.app.size.height)

    def _take_keys(self) -> None:
        self.takes_keys = True
        self.query_one("#whats-new-ok", Button).focus()

    def action_step(self, by: int) -> None:
        """↑/↓: the link or button before or after."""
        if by > 0:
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
    restart = whats_new.from_before(news, _agents(app)) and _may_restart()

    def answered(answer: Answer | None) -> None:
        if answer is None:
            return
        if answer.restart:
            from aisquare.cli.ui import quit_menu

            quit_menu.open_menu(app, app.action_quit, ask=quit_menu.RESTART_AGENTS)
        elif answer.place is not None:
            answer.place.open(app)

    app.push_screen(WhatsNewScreen(news, restart=restart, by_itself=by_itself), answered)


def _agents(app: App[Any]) -> list[FleetAgentStatus]:
    snapshot = getattr(app, "snapshot", None)
    if snapshot is None:
        return []
    return [status for statuses in snapshot.agents.values() for status in statuses]


def _may_restart() -> bool:
    """Whether *Restart agents* would act here at all: for people alone, and not over SSH on a
    Mac (``services.quit_choices``)."""
    from aisquare.services import quit_choices

    return quit_choices.people_only_line() is None and quit_choices.no_restart_line() is None


def _off_ui(app: App[Any], work: Callable[[], None]) -> None:
    app.run_worker(
        work, name=WHATS_NEW_WORKER, group=WHATS_NEW_WORKER, thread=True, exit_on_error=False
    )


def _on_ui(app: App[Any], then: Callable[..., object], *args: object) -> None:
    """``then(*args)`` on the UI thread; nothing once the app has gone."""
    with contextlib.suppress(RuntimeError):
        app.call_from_thread(then, *args)


def open_again(app: App[Any]) -> None:
    """Settings ▸ *What's new*, and the command palette's: the newest notes, as often as asked."""

    def show(news: News | None) -> None:
        if news is not None and not any(isinstance(s, WhatsNewScreen) for s in app.screen_stack):
            show_news(app, news, by_itself=False)

    _off_ui(app, lambda: _on_ui(app, show, whats_new.again()))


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
        _off_ui(self.app, lambda: _on_ui(self.app, self._found, whats_new.due()))

    def _wanted(self) -> bool:
        """Whether a person sits here who wants it: the setting, a terminal, no agent's rlx."""
        from aisquare.services import quit_choices, star

        ui = getattr(self.app, "ui_shown", None)
        return (
            bool(getattr(ui, "show_whats_new", True))
            and star._terminal() is None
            and quit_choices.people_only_line() is None
        )

    def person_is_here(self) -> None:
        """A key, a press or a paste, on its way to whatever it was meant for."""
        self._pressed_at = time.monotonic()

    def held_by(self) -> str | None:
        """What it gives way to now, or ``None``: the moment is free."""
        from aisquare.cli.ui.terminal import TerminalPane
        from aisquare.services import needs

        app, news = self.app, self._news
        if len(app.screen_stack) > 1:
            return "a dialog is open"
        if app.screen.query(star_card.StarCorner):
            return "a card asks something"
        if any(needs.agent_need(status) == needs.WAITING for status in _agents(app)):
            return "an agent waits for an answer"
        if self._pressed_at is not None:
            # Never by the keyboard's place alone: rlx itself may put it in a pane as it starts.
            if isinstance(app.focused, TerminalPane | Input | TextArea):
                return "the person types there"
            if time.monotonic() - self._pressed_at < QUIET:
                return "a key was just pressed"
        width, height = app.size
        # As with the agents' line, which may come with it: whole either way.
        if width < NARROWEST or news is None or setting_for(news, True, width, height) is None:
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
        elif self.held_by() is not None:
            self.app.set_timer(LOOK_EVERY, self._look)
        else:
            _off_ui(self.app, lambda: _on_ui(self.app, self._claimed, whats_new.claim(news)))

    def _claimed(self, ours: bool) -> None:
        news = self._news
        if not ours or news is None:  # another window shows them
            self._news = None
        elif self.held_by() is None:
            self._news, self.shown = None, True
            show_news(self.app, news, by_itself=True)
        else:  # something came up as it was written down: not shown, so not on record

            def undo() -> None:
                whats_new.give_back(news)
                _on_ui(self.app, self._look)

            _off_ui(self.app, undo)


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
        sys.exit("usage: python -m aisquare.cli.ui.whats_new <file>")
    sys.exit(preview(Path(sys.argv[1])))
