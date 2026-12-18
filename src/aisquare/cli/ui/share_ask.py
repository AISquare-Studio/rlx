"""*Your week*, pointed out (SHR1): at a milestone, a small card in the corner says what got done in
it and asks whether the person wants to see it. And the quiet word when their own agent has made
something for it.

``services.share.state`` says when it may and what an answer does; this decides when to look, from
what the app already sees, as ``cli.ui.star_ask`` does for the star: at a **calm moment**, the frame
where every agent has come to rest, or once :data:`state.START_WAIT` has passed since the open with
nobody at work. Then, off the UI thread, for a milestone (a record week, a round number of hours, a
month just over, a first full week), and for that period's figures. **It shows at the person's next
key or click**, never to an empty chair: agents come to rest when people are away
(:meth:`ShareAsk.person_is_here`).

The card (:class:`ShareCard`) is the star's own (``cli.ui.star_card``), so it has all its manners:
docked in the corner on its own layer, never a modal, never the keyboard, gone by itself. It says
nothing of sharing. *See your week* opens the page; *Not now* rests it a month, longer the next time
(no answer rests it once, and counts for nothing); *Don't ask again* turns the setting off (App
settings ▸ Display), and says where the page is. Its button is the theme's primary and its picture
the card's own sky, so it is never taken for the star's gold.

On a short screen (under :data:`SHORT_UNDER` rows) it stands at the top of the main pane with no
picture, clear of the prompt a person may be typing at. Where the screen is too small even for that
there is none: the page is in *⚙ Settings* at any time.

**What their agent made** (:meth:`ShareAsk.watch_for_made`): while one is at work on the card, a
look every :data:`MADE_EVERY` seconds at whether it has handed something in. Then one toast, and the
page shows it, now or when it is next looked at.

Never a need (RELAX): no bell, no needs-you mark, no phone push; not while power saver or silence
mode is on, nor in a run that asked for a star.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from textual.app import ComposeResult
from textual.color import Color
from textual.containers import Horizontal
from textual.content import Content
from textual.message import Message
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import Static

from aisquare.cli.ui import star_card, toasts
from aisquare.cli.ui.star_ask import all_at_rest, any_need, any_working
from aisquare.cli.ui.star_card import CardButton, StarCard, StarCorner
from aisquare.cli.ui.theme import contrast_ratio
from aisquare.core import paths
from aisquare.services import star
from aisquare.services.share import card, maker, state, words
from aisquare.services.share.card import CardChoices
from aisquare.services.share.highlight import Highlight, measure

if TYPE_CHECKING:
    from textual.app import App
    from textual.screen import Screen

    from aisquare.models import FleetAgentStatus

SHARE_WORKER = "share-ask"
"""The thread worker that looks for a milestone and reads its figures."""

ANSWER_WORKER = "share-ask-answer"
"""The thread worker that writes an answer down in ``share.json``."""


class MakerStarted(Message):
    """Their agent was started for the card (``views.your_week``): the app watches for what it
    hands in."""


class ShareOfferOff(Message):
    """*Don't ask again*: the app turns ``[ui] offer_your_week`` off, as a Display switch is saved
    and applied, and tells the offer it did (:meth:`ShareAsk.offer_is_off`)."""


PICTURE_ROWS = 6
"""The picture's rows on the card."""

EYEBROWS = {"week": "your week", "month": "your month"}

MADE_WORKER = "your-week-made"
"""The thread worker that looks whether their agent has handed something in."""

MISSED_FRAMES = 2
"""Frames in a row that must leave their agent out, with no end of it on record, before a window
takes it for gone."""

MADE_EVERY = 3.0
MADE_FOR = timedelta(hours=2)
"""How long it is watched for after the start."""
MADE_SAID = "Your agent made three versions of your card. They are in Your week."

SEE_LABEL = "See your week"
NOT_NOW_LABEL = "Not now"
NEVER_LABEL = "Don't ask again"

NEVER_SAID = "Won't point it out again. Your week stays in Settings."

ROOMY = 52
"""The card's width from which its buttons stand apart; under it, closer together."""

NARROWEST = 4 + len(SEE_LABEL) + 2 + len(NOT_NOW_LABEL) + 2 + len(NEVER_LABEL) + 2
"""The narrowest card its three answers fit in, on one row."""

FIXED_ROWS = 8
"""The card's rows besides its headline, its words and its picture: the star card's."""

SHORT_UNDER = 32
"""The screen's height under which the card stands at the top, with no picture."""

TOP_AT = 3
"""Its first row there: under the tabs and the agent's name."""

PROMPT_ROOM = 8
"""The rows kept clear under it there: the prompt, what is typed, and the footer."""

WAITS_AT_MOST = timedelta(hours=12)
"""How long an offer waits for the person: past it, its figures are looked at again."""

Measurer = Callable[[state.Milestone], Highlight]


def measure_for(found: state.Milestone) -> Highlight:
    """The milestone's period, for the card's picture: from this machine alone."""
    return measure(found.period, back=found.back, use_gh=False)


def _label_on(fill: Color, colours: dict[str, str]) -> str:
    """The label's colour on the theme's primary: whichever of the theme's background, its text
    and white reads best there; the terminal's own white on its own colours."""
    if fill.ansi is not None:
        return "ansi_white"
    named = (Color.parse(colours["background"]), Color.parse(colours["foreground"]))
    inks = [ink for ink in (*named, Color(255, 255, 255)) if ink.ansi is None]
    return max(inks, key=lambda ink: contrast_ratio(ink, fill)).hex


def picture_text(week: Highlight, columns: int, rows: int = PICTURE_ROWS) -> Content:
    """The week's own sky and lights, ``columns`` by ``rows`` cells: the wide card's picture from
    a little above its horizon to the last row of its water."""
    from aisquare.core.drawing import hexed

    place = card.place_of("wide")
    top, bottom = place.horizon / place.height - 0.3, place.water_end / place.height
    full = round(rows * 2 / (bottom - top))
    picture = card.preview(week, "wide", CardChoices(), columns, full)
    first = round(top * full)
    band = picture[first : first + rows * 2]
    parts: list[tuple[str, str]] = []
    for row in range(rows):
        upper, lower = band[row * 2], band[row * 2 + 1]
        parts += [
            ("▀", f"{hexed(one)} on {hexed(two)}") for one, two in zip(upper, lower, strict=True)
        ]
        if row < rows - 1:
            parts.append(("\n", ""))
    return Content.assemble(*parts)


def words_for(week: Highlight) -> str:
    """Under the headline, in the muted ink: what got done, first, then that there is more."""
    done = [f"{one.figure} {one.what}" for one in words.outcomes_of(week)[:2]]
    return f"{' and '.join(done)}. See what got done, and keep a card of it."


def side_room(width: int) -> int:
    """Cells between the card's border and its words."""
    return 2 if width >= ROOMY else 1


def share_card_rows(width: int, headline: str, said: str, *, picture: bool = True) -> int:
    """How many rows the card takes at ``width`` cells."""
    column = width - 2 - 2 * side_room(width)
    text_rows = star_card._card_text_rows
    rows = text_rows(headline, column) + text_rows(said, column)
    return FIXED_ROWS + rows + (PICTURE_ROWS + 1 if picture else 0)


def stands_at_the_top(screen: Screen[Any]) -> bool:
    return screen.size.height < SHORT_UNDER


def share_card_fits(screen: Screen[Any], headline: str, said: str, main: Any = None) -> bool:
    """Whether the card fits on ``screen``: its three answers on one row, and its rows where it
    stands, the prompt clear of it on a short screen."""
    width = star_card.star_card_width(screen, main)
    if width < NARROWEST:
        return False
    short = stands_at_the_top(screen)
    rows = share_card_rows(width, headline, said, picture=not short)
    room = TOP_AT + PROMPT_ROOM if short else star_card.TOP_ROOM + star_card.BOTTOM_GAP
    return rows + room <= screen.size.height


class ShareCard(StarCard):
    """The offer: the star card's manners, its own picture, words and three answers."""

    DEFAULT_CSS = """
    ShareCard { width: 58; height: auto; padding: 1 2; visibility: visible; }
    ShareCard > #share-card-eyebrow { height: 1; margin-bottom: 1; }
    ShareCard > #share-card-picture { height: 6; margin-bottom: 1; }
    ShareCard.-short > #share-card-picture { display: none; }
    ShareCard > #share-card-headline { height: auto; }
    ShareCard > #share-card-words { height: auto; }
    ShareCard > #share-card-buttons { height: 1; margin-top: 1; }
    ShareCard #share-card-not-now, ShareCard #share-card-never { margin-left: 3; }
    ShareCard.-tight { padding: 1 1; }
    ShareCard.-tight #share-card-see { padding: 0 1; }
    ShareCard.-tight #share-card-not-now, ShareCard.-tight #share-card-never { margin-left: 2; }
    """

    def __init__(
        self,
        headline: str,
        week: Highlight,
        *,
        pressed: Callable[[], object],
        closed: Callable[[], object],
        never: Callable[[], object],
        timeout: float,
    ) -> None:
        super().__init__(
            headline, words=words_for(week), pressed=pressed, closed=closed, timeout=timeout
        )
        self.week = week
        self.never = never
        """*Don't ask again*: the setting turned off."""
        self._eyebrow = Static(id="share-card-eyebrow")
        self._picture = Static(id="share-card-picture")
        self._headline = Static(id="share-card-headline")
        self._ask = Static(id="share-card-words")
        self.star_button = CardButton(SEE_LABEL, id="share-card-see", classes="-star")
        self.not_now_button = CardButton(NOT_NOW_LABEL, id="share-card-not-now", classes="-not-now")
        self.never_button = CardButton(NEVER_LABEL, id="share-card-never", classes="-not-now")
        self._buttons = Horizontal(
            self.star_button, self.not_now_button, self.never_button, id="share-card-buttons"
        )

    def compose(self) -> ComposeResult:
        yield self._eyebrow
        yield self._picture
        yield self._headline
        yield self._ask
        yield self._buttons

    # --- the look ---------------------------------------------------------------------

    def on_mount(self) -> None:
        self.stand(stands_at_the_top(self.screen))

    def _paint_card(self) -> None:
        """The theme's colours, as the star card's; the picture is its own sky on every theme."""
        inks = self.inks = star_card.star_card_inks(self.app.current_theme)
        self.styles.background = inks.ground
        self.styles.border = ("solid", inks.line)
        said = EYEBROWS[self.week.period]
        self._eyebrow.update(Content.assemble(("//", inks.eyebrow), (f" {said}", inks.text)))
        self._picture.update(picture_text(self.week, self.picture_width(self.card_width)))
        self._paint_card_words()
        for button in (self.star_button, self.not_now_button, self.never_button):
            self.paint_card_button(button)

    def _paint_card_words(self) -> None:
        inks = self.inks
        if inks is None:
            return
        headline = self.headline if self.outcome is None else self.outcome
        self._headline.update(Content.styled(headline, f"bold {inks.text}"))
        self._ask.update(Content.styled(self.words, inks.muted))
        self._ask.display = self.outcome is None
        if self.outcome is not None:
            self._picture.display = False

    def paint_card_button(self, button: CardButton) -> None:
        """*See your week* filled with the theme's primary; the other two quiet."""
        inks = self.inks
        if inks is None:
            return
        if button is self.star_button:
            colours = self.app.current_theme.to_color_system().generate()
            fill = Color.parse(colours["primary"])
            button.styles.background = fill.lighten(0.06) if button.hover else fill
            button.styles.color = _label_on(fill, colours)
        else:
            button.styles.background = inks.ground
            button.styles.color = inks.text if button.hover else inks.muted

    # --- the room ---------------------------------------------------------------------

    def _refit_star_card(self) -> None:
        """Narrower or wider as a fresh card would be; gone where one would not fit, the offer
        neither answered nor rested further."""
        self._refit_due = False
        if self._gone or not self.is_attached:
            return
        if not share_card_fits(self.screen, self.headline, self.words, self.main_pane):
            self.close_card()
            return
        width = star_card.star_card_width(self.screen, self.main_pane)
        if width != self.card_width:
            self.set_card_width(width)
            self._picture.update(picture_text(self.week, self.picture_width(width)))
        self.stand(stands_at_the_top(self.screen))

    def stand(self, short: bool) -> None:
        """At the top with no picture on a ``short`` screen, else in the corner."""
        self.set_class(short, "-short")
        holder = self.parent
        if isinstance(holder, StarCorner):
            holder.styles.dock = "top" if short else "bottom"
            holder.styles.margin = (TOP_AT, 0, 0, 0) if short else (0, 0, star_card.BOTTOM_GAP, 0)

    @staticmethod
    def picture_width(width: int) -> int:
        return max(width - 2 - 2 * side_room(width), 10)

    def set_card_width(self, width: int) -> None:
        self.card_width = width
        self.styles.width = width
        self.set_class(width < ROOMY, "-tight")

    # --- the answers ------------------------------------------------------------------

    def on_card_button_pressed(self, event: CardButton.Pressed) -> None:
        event.stop()
        if event.button is self.star_button:
            self.see_your_week()
        elif event.button is self.never_button:
            self.never_again()
        else:
            self.card_not_now()

    def see_your_week(self) -> None:
        """*See your week*: gone, and the page opens."""
        if self.answer is not None or self._gone:
            return
        self.answer = "see"
        self.close_card()
        self.pressed()

    def never_again(self) -> None:
        """*Don't ask again*: the setting off, said in the card for a moment."""
        if self.answer is not None or self._gone:
            return
        self.answer = "never"
        self._card_leaves_the_keyboard()
        self._buttons.display = False
        self.never()


def show_share_card(
    app: App[Any],
    headline: str,
    week: Highlight,
    *,
    pressed: Callable[[], object],
    closed: Callable[[], object],
    never: Callable[[], object],
    timeout: float,
) -> ShareCard | None:
    """Show the offer on ``app``'s screen; ``None``, and nothing shown, where it does not fit."""
    screen = app.screen
    main = star_card.star_card_main_pane(screen)
    if not share_card_fits(screen, headline, words_for(week), main):
        return None
    shown = ShareCard(headline, week, pressed=pressed, closed=closed, never=never, timeout=timeout)
    shown.set_card_width(star_card.star_card_width(screen, main))
    shown.main_pane = main
    screen.mount(StarCorner(shown))
    return shown


class ShareAsk:
    """The offer in one app run (``FleetApp(star=True)``, the asq a person opens)."""

    def __init__(self, app: App[Any], *, measurer: Measurer = measure_for) -> None:
        self.app = app
        self._measure = measurer
        self.opened_at: datetime | None = None
        self.asked = False
        """The offer showed in this run: no other will."""
        self.looking = False
        self.waiting: tuple[state.Milestone, Highlight, datetime] | None = None
        """An offer with its figures and when it was found, until the person is here."""
        self.card: ShareCard | None = None
        self._was_working = False
        self._made_seen: float | None = None
        self._made_until: datetime | None = None
        self._made_timer: Timer | None = None
        self._agents: dict[str, list[FleetAgentStatus]] = {}
        self._theirs: str | None = None
        """Their agent of Your week in the last frame, by its row's id."""
        self._missed = 0
        """Frames in a row that did not list it, though it had not ended."""

    # --- the good moments -------------------------------------------------------------

    def share_opened(self) -> None:
        """At the app's start: a look once the first minutes have passed, if nobody works then."""
        self.opened_at = state._now()
        self._look_for_made(first=True)  # one at work since before this run is watched for too
        wait = state.START_WAIT.total_seconds() + 1.0
        self.app.set_timer(wait, self._after_the_open)

    def _after_the_open(self) -> None:
        if not any_working(self._agents.values()):
            self.consider()

    def share_frame(self, agents: dict[str, list[FleetAgentStatus]]) -> None:
        """One painted frame: a look where every agent has just come to rest."""
        self._agents = agents
        self._their_agent(agents)
        working = any_working(agents.values())
        calm = self._was_working and all_at_rest(agents.values())
        self._was_working = working
        if calm:
            self.consider()

    # --- what their agent made --------------------------------------------------------

    def _their_agent(self, agents: dict[str, list[FleetAgentStatus]]) -> None:
        """Their agent of Your week, as every frame lists it: any window learns of it, not only
        the one that started it. Its pages are told, and what it hands in is watched for. While it
        is there, each frame has a page look whether another window turned a tick off for it."""
        from aisquare.cli.ui.views.your_week import YourWeekView

        rows = [
            status
            for statuses in agents.values()
            for status in statuses
            if status.agent.label == maker.LABEL and paths.in_your_week(status.agent.cwd)
        ]
        found = next(
            (
                status.agent
                for status in rows
                if status.agent.ended_at is None and status.state not in ("exited", "lost")
            ),
            None,
        )
        ended = any(
            status.agent.id == self._theirs
            and (status.agent.ended_at is not None or status.state == "exited")
            for status in rows
        )
        if found is None and self._theirs is not None and not ended:
            # A frame whose read of it failed, or that reads it lost for a moment: it is gone
            # only when two in a row say so, so one does not flip the page or bring the toast back.
            self._missed += 1
            if self._missed < MISSED_FRAMES:
                return
        self._missed = 0
        theirs = None if found is None else found.id
        if theirs == self._theirs:
            if found is not None:
                for page in self.app.query(YourWeekView):
                    page.look_again(found)
            return
        self._theirs = theirs
        if found is not None and self._made_timer is None:
            self._look_for_made(arm=True)  # what it handed in already is no news
        for page in self.app.query(YourWeekView):
            page.agent_seen(found)

    def watch_for_made(self) -> None:
        """Their agent was just started, here: look every :data:`MADE_EVERY` seconds, for
        :data:`MADE_FOR` at most, whether it has handed something in. *Start* took away the
        last draft, so whatever comes is new."""
        self._watch_from(None)

    def _watch_from(self, seen: float | None) -> None:
        """Watch for a hand-in other than the one at ``seen`` (``maker.made_at``)."""
        self._made_seen, self._made_until = seen, state._now() + MADE_FOR
        if self._made_timer is None:
            self._made_timer = self.app.set_interval(MADE_EVERY, self._look_for_made)

    def _look_for_made(self, *, first: bool = False, arm: bool = False) -> None:
        """One look at what was handed in. ``first``: this run's first, which watches on only for
        an agent at work with nothing handed in. ``arm``: a frame has just listed their agent, so
        watch on from what is there now."""

        def look() -> None:
            made = maker.made_at()
            there = arm or (first and made is None and maker.at_work() is not None)
            self._on_ui(self._made_looked, made, first or arm, there)

        self.app.run_worker(
            look, name=MADE_WORKER, group=MADE_WORKER, thread=True, exit_on_error=False
        )

    def _made_looked(self, made: float | None, first: bool, there: bool) -> None:
        if first:
            self._made_seen = made
            if there:
                self._watch_from(made)
            return
        over = self._made_until is not None and state._now() > self._made_until
        if made is None or made == self._made_seen:
            if over:
                self._stop_the_watch()
            return
        self._made_seen = made
        self._stop_the_watch()
        self.app.notify(MADE_SAID, severity="information", timeout=8, markup=False)
        from aisquare.cli.ui.views.your_week import YourWeekView

        for page in self.app.query(YourWeekView):
            page.made_came()

    def _stop_the_watch(self) -> None:
        if self._made_timer is not None:
            self._made_timer.stop()
            self._made_timer = None

    # --- the look ---------------------------------------------------------------------

    def _setting_on(self) -> bool:
        return bool(getattr(getattr(self.app, "ui_shown", None), "offer_your_week", True))

    def _star_asked(self) -> bool:
        return bool(getattr(getattr(self.app, "_star", None), "asked", False))

    def moment(self) -> state.AppMoment:
        """What the app knows now that ``share.json`` does not."""
        since = timedelta(0) if self.opened_at is None else state._now() - self.opened_at
        saver = getattr(getattr(self.app, "snapshot", None), "power_saver", None)
        return state.AppMoment(
            asked_this_run=self.asked or self._star_asked(),
            needs_you=any_need(self._agents.values()),
            dialog_open=isinstance(self.app.screen, ModalScreen),
            power_saver=bool(getattr(saver, "enabled", False)),
            since_start=since,
        )

    def share_why_not(self, kept: state.ShareState, starred: star.StarState) -> list[str]:
        return state.why_not(
            kept,
            starred,
            setting_on=self._setting_on(),
            silenced=bool(getattr(self.app, "silenced", False)),
            moment=self.moment(),
            terminal=star._terminal(),
        )

    def consider(self) -> None:
        """A good moment: the rules, then the milestone and its figures, off the UI thread."""
        if self.asked or self.looking or self.waiting is not None or not toasts.CALM:
            return
        if not self._setting_on():
            return
        self.looking = True
        self._off_ui(self._share_look)

    def _share_look(self) -> None:
        found: state.Milestone | None = None
        week: Highlight | None = None
        try:
            kept, starred = state.load_state(), star.load_state()
            if not self.share_why_not(kept, starred):
                found = state.look()
                week = None if found is None else self._measure(found)
        except Exception:
            found = None
        finally:
            self._on_ui(self._share_looked, found, week, state.load_state(), star.load_state())

    def _share_looked(
        self,
        found: state.Milestone | None,
        week: Highlight | None,
        kept: state.ShareState,
        starred: star.StarState,
    ) -> None:
        self.looking = False
        if found is None or week is None or week.empty or self.share_why_not(kept, starred):
            return  # nothing to say, or a need, a dialog or a switch came meanwhile
        self.waiting = (found, week, state._now())

    def person_is_here(self) -> None:
        """A key or a click, anywhere in the app: the offer that waits for one shows now, if every
        rule the app knows still allows it. What was pressed goes where it was going."""
        if self.waiting is None:
            return
        found, week, since = self.waiting
        if state._now() - since > WAITS_AT_MOST or not self._setting_on():
            self.waiting = None
            return
        now = self.moment()
        silenced = bool(getattr(self.app, "silenced", False))
        if now.asked_this_run:
            self.waiting = None
            return
        if silenced or now.needs_you or now.dialog_open or now.power_saver:
            return  # a later key, once that is over
        self.waiting = None
        self._offer(found, week)

    def _offer(self, found: state.Milestone, week: Highlight) -> None:
        self.card = show_share_card(
            self.app,
            found.headline,
            week,
            pressed=lambda: self._see(found),
            closed=self._closed,
            never=self._never,
            timeout=state.ASK_SECONDS,
        )
        if self.card is None:
            return
        self.asked = True
        stars = getattr(self.app, "_star", None)
        if stars is not None:
            stars.asked = True  # one ask a run, whichever came first
        self._keep(lambda: state.record_ask(found))

    def _closed(self) -> None:
        """*Not now*, or Escape, counts; the time running out does not."""
        if self.card is not None and self.card.answer == "not now":
            self._keep(state.not_now)

    # --- the answers ------------------------------------------------------------------

    def _see(self, found: state.Milestone) -> None:
        """The page, on the milestone's period."""
        from aisquare.cli.ui.sidebar import YourWeekSelected

        self._keep(state.opened)
        when = ("last-" if found.back else "this-") + found.period
        self.app.post_message(YourWeekSelected(when))

    def _never(self) -> None:
        self.app.post_message(ShareOfferOff())

    def offer_is_off(self, problem: str | None = None) -> None:
        """The app turned the setting off, or could not (``problem``): said in the card."""
        self._say_on_the_card(NEVER_SAID if problem is None else f"Not saved: {problem}")

    def _say_on_the_card(self, said: str) -> None:
        if self.card is not None and self.card.is_attached and not self.card.gone:
            self.card.show_card_outcome(said, 6.0)
            return
        self.app.notify(said, severity="information", markup=False)

    # --- threads ----------------------------------------------------------------------

    def _off_ui(self, work: Callable[[], None]) -> None:
        self.app.run_worker(
            work, name=SHARE_WORKER, group=SHARE_WORKER, thread=True, exit_on_error=False
        )

    def _keep(self, work: Callable[[], None]) -> None:
        """An answer written down: each in turn, never one replaced by the next."""
        self.app.run_worker(work, name=ANSWER_WORKER, thread=True, exit_on_error=False)

    def _on_ui(self, then: Callable[..., object], *args: object) -> None:
        """``then(*args)`` on the UI thread; nothing once the app has gone."""
        with contextlib.suppress(RuntimeError):
            self.app.call_from_thread(then, *args)
