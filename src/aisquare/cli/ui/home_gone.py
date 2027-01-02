"""The app while rlx's files are not there (0.10.8): the disk they are on is not connected, or
something has changed around them (``core.home_away``).

One page for both moments. At the start it is all there is (:func:`wait_on_a_page`): nothing of
the app reads the home, so none of it runs. In an app that runs it covers everything
(``FleetApp._home_has_left``), and the app opens again once the files are back, as what it has
read may be of before. The page looks for them by itself. It never makes a home: starting without
the disk is a button only the start has, and asks the person to type it in words.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any, ClassVar, Literal

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from aisquare.cli.ui.theme import DEFAULT_THEME, RLX_CSS, register_themes, theme_variable_defaults
from aisquare.core import home_away, paths
from aisquare.services import home_change, home_forecast, home_place

LOOK_WORKER = "home-look"
"""The worker that looks whether the files are there again."""
LOOK_SECONDS = 2.0
"""How often the page looks for the files."""

Look = Callable[[], "home_away.Away | None"]
Answer = Literal["back", "quit"]

_BOX = """
    {name} {{ align: center middle; }}
    {name} > Vertical {{ width: 76; max-width: 96%; height: auto; max-height: 96%;
                         border: heavy $accent; background: $surface; padding: 1 2;
                         border-title-color: $text; }}
    {name} Static {{ height: auto; margin-bottom: 1; }}
    {name} .said {{ color: $text-warning; }}
    {name} Input {{ margin-bottom: 1; }}
    {name} Horizontal {{ height: auto; align-horizontal: right; }}
    {name} Button {{ margin-left: 2; min-width: 10; }}
"""


class HomeGone(ModalScreen[Answer]):
    """Says why rlx's files cannot be used and looks for them until they can. ``starting``: the
    app has not opened yet, so the person may also go on without them."""

    DEFAULT_CSS = _BOX.format(name="HomeGone")
    BINDINGS: ClassVar = [Binding("q", "quit_rlx", "quit"), Binding("r", "look", "try again")]
    AUTO_FOCUS = "#home-look"

    def __init__(
        self, fact: str, *, starting: bool = False, look: Look = home_away.why_no_home
    ) -> None:
        super().__init__()
        self._fact, self._starting, self._look_for = fact, starting, look
        self._looking = False
        found = home_forecast.older() if starting else []
        beside = [one for one in found if one.folder.parent == paths.aisquare_home().parent]
        self._older = max(beside, key=lambda one: (one.left, one.folder), default=None)
        """The newest copy a move left on this computer's own disk: offered before an empty
        start."""

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "rlx cannot open its files"
            yield Static(Text(self._fact), id="home-fact")
            yield Static(Text(self._what_goes_on()), id="home-goes-on")
            said = Static("", id="home-said", classes="said")
            said.display = False
            yield said
            with Horizontal():
                yield Button("Use these files", id="home-use", variant="primary")
                yield Button("Try again", id="home-look")
                if self._starting:
                    if self._older is not None:
                        yield Button(f"Use those of {self._older.left}…", id="home-older")
                    yield Button("Start empty…", id="home-empty")
                yield Button("Quit", id="home-quit")

    def _what_goes_on(self) -> str:
        opens = "rlx opens" if self._starting else "rlx opens again"
        return (
            f"{opens} by itself as soon as it can. Agents that run keep running. What they write "
            "on their board until then is not kept."
        )

    def on_mount(self) -> None:
        self._offer_the_older(None)
        self.set_interval(LOOK_SECONDS, self.look_for_the_home)
        self.look_for_the_home()

    def look_for_the_home(self, *, asked: bool = False) -> None:
        """Look once more, in a thread: a disk that is slow to answer never holds the page."""
        if self._looking:
            return
        self._looking = True

        def ask_off_the_screen() -> None:
            away = self._look_for()
            self.app.call_from_thread(self._looked_for_the_home, away, asked)

        self.run_worker(ask_off_the_screen, thread=True, name=LOOK_WORKER, exit_on_error=False)

    def _looked_for_the_home(self, away: home_away.Away | None, asked: bool) -> None:
        self._looking = False
        if not self.is_attached:
            return
        if away is None:
            self.dismiss("back")
            return
        if away.fact != self._fact:
            self._fact = away.fact
            self.query_one("#home-fact", Static).update(Text(away.fact))
            self.say_on_the_page(None)
        elif asked:
            self.say_on_the_page("Not yet.")
        self._offer_the_older(away)

    def _offer_the_older(self, away: home_away.Away | None) -> None:
        """*Use these files*: they are there, and only the person can say that they are right."""
        use = self.query_one("#home-use", Button)
        use.display = away is not None and (away.usable or away.kind == "unlinked")

    def say_on_the_page(self, what: str | None) -> None:
        said = self.query_one("#home-said", Static)
        said.update(Text(what or ""))
        said.display = what is not None

    def action_look(self) -> None:
        self.look_for_the_home(asked=True)

    def action_quit_rlx(self) -> None:
        self.dismiss("quit")

    @on(Button.Pressed, "#home-look")
    def _try_again(self) -> None:
        self.look_for_the_home(asked=True)

    @on(Button.Pressed, "#home-quit")
    def _leave_the_page(self) -> None:
        self.dismiss("quit")

    @on(Button.Pressed, "#home-use")
    def _use(self) -> None:
        try:
            home_place.use_what_is_there(sure=True)
        except (home_place.PlaceRefused, OSError) as exc:
            self.say_on_the_page(str(exc))
            return
        self.look_for_the_home()

    @on(Button.Pressed, "#home-empty")
    def _empty(self) -> None:
        self.app.push_screen(StartEmpty(), self._emptied)

    @on(Button.Pressed, "#home-older")
    def _use_older(self) -> None:
        if self._older is not None:
            self.app.push_screen(UseOlder(self._older), self._emptied)

    def _emptied(self, done: bool | None) -> None:
        if done:
            self.look_for_the_home()


class UseOlder(ModalScreen[bool]):
    """Asks whether rlx goes on from the files it left on a known day, then does it."""

    DEFAULT_CSS = _BOX.format(name="UseOlder")
    BINDINGS: ClassVar = [Binding("escape", "back", "back")]
    AUTO_FOCUS = "#older-back"

    def __init__(self, older: home_forecast.Older) -> None:
        super().__init__()
        self._older = older

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = f"Go on from your files of {self._older.left}?"
            yield Static(
                Text(
                    f"They are in {paths.shown(self._older.folder)}. What came after that day is "
                    "only on the other disk: boards, memory, conversations."
                )
            )
            yield Static(
                "What is on the disk stays as it is. rlx does not go back to it by itself when "
                "you connect it."
            )
            yield Static(
                "Agents that run now keep running as they are. rlx does not start them a second "
                "time: stop one first, and it goes on from these files."
            )
            said = Static("", id="older-said", classes="said")
            said.display = False
            yield said
            with Horizontal():
                yield Button("Back", id="older-back")
                yield Button("Go on from them", id="older-go", variant="primary")

    @on(Button.Pressed, "#older-go")
    def _go_on(self) -> None:
        try:
            home_change.use_older(self._older.folder)
        except (home_place.PlaceRefused, OSError, sqlite3.Error) as exc:
            said = self.query_one("#older-said", Static)
            said.update(Text(f"Not done: {exc}"))
            said.display = True
            return
        self.dismiss(True)

    def action_back(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#older-back")
    def _older_back(self) -> None:
        self.dismiss(False)


class StartEmpty(ModalScreen[bool]):
    """Asks for the words that start an empty rlx without the disk, then does it."""

    DEFAULT_CSS = _BOX.format(name="StartEmpty")
    BINDINGS: ClassVar = [Binding("escape", "back", "back")]
    AUTO_FOCUS = "Input"

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "Start without your files?"
            yield Static(
                "rlx starts empty: no projects, no boards, no memory, and you sign in to your "
                "accounts again. Agents that run now are not in it."
            )
            yield Static(
                "What is on the disk stays as it is. rlx does not go back to it by itself when "
                "you connect it."
            )
            yield Static(Text(f"To do this, type: {home_place.START_EMPTY}"))
            yield Input(id="empty-words")
            said = Static("", id="empty-said", classes="said")
            said.display = False
            yield said
            with Horizontal():
                yield Button("Back", id="empty-back")
                yield Button("Start empty", id="empty-go", variant="error", disabled=True)

    def _meant(self) -> bool:
        typed = self.query_one("#empty-words", Input).value
        return " ".join(typed.split()).casefold() == home_place.START_EMPTY

    @on(Input.Changed, "#empty-words")
    def _typed_the_words(self) -> None:
        self.query_one("#empty-go", Button).disabled = not self._meant()

    @on(Input.Submitted, "#empty-words")
    @on(Button.Pressed, "#empty-go")
    def _start_it_empty(self) -> None:
        if not self._meant():
            return
        try:
            home_place.start_empty()
        except (home_place.PlaceRefused, OSError) as exc:
            said = self.query_one("#empty-said", Static)
            said.update(Text(f"Not done: {exc}"))
            said.display = True
            return
        self.dismiss(True)

    def action_back(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#empty-back")
    def _back_to_the_page(self) -> None:
        self.dismiss(False)


class HomeGoneApp(App[Answer]):
    """The page on its own, before the app: it reads nothing of the home, its theme included."""

    CSS = RLX_CSS
    ENABLE_COMMAND_PALETTE = False

    def __init__(self, away: home_away.Away, *, look: Look = home_away.why_no_home) -> None:
        super().__init__()
        self._away, self._look = away, look

    def get_theme_variable_defaults(self) -> dict[str, str]:
        return {**super().get_theme_variable_defaults(), **theme_variable_defaults(self)}

    def on_mount(self) -> None:
        register_themes(self)
        self.theme = DEFAULT_THEME
        self.push_screen(
            HomeGone(self._away.fact, starting=True, look=self._look), self._started_empty
        )

    def _started_empty(self, answer: Any) -> None:
        self.exit(answer)


def wait_on_a_page() -> bool:
    """Show the page until the home can be used; ``False`` when the person quit."""
    away = home_away.why_no_home()
    if away is None:
        return True
    return HomeGoneApp(away).run() == "back"
