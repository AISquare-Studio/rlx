"""Themes for the fleet UI: the board's stays-open picker and its autosave, reused.

``board -w`` already solved this (docs/plans/fleet-tui.md §4.3: "the theme
picker and its autosave in ``state.json`` are reused verbatim"): a modal that
applies every highlighted theme instantly and persists it under one key, so the
board and the fleet UI share a look and a user picks it once. The loader and
the theme's key are IMPORTED from ``cli.watch`` (the file itself has one reader
and writer in ``core.state_file``; the save is ``cli.ui.autosave``'s), and only
the widget is rebuilt here, because the board's picker is a local class inside
its app factory and cannot be imported.

Both apps also register our own theme, ``rlx`` (:data:`RLX_THEME`), start in it
while nothing is saved (:func:`restore_theme`), and give every theme the
product mark's colour (:data:`MARK_VARIABLE`, :func:`theme_variable_defaults`).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from typing import Any, ClassVar, cast

from rich.color import Color as RichColor
from rich.style import Style as RichStyle
from rich.terminal_theme import TerminalTheme
from textual.app import App, ComposeResult
from textual.color import Color, rgb_to_lab
from textual.containers import Vertical
from textual.content import Content
from textual.filter import dim_color
from textual.screen import ModalScreen
from textual.style import Style
from textual.theme import Theme
from textual.visual import VisualType
from textual.widget import Widget
from textual.widgets import Checkbox, OptionList, Static
from textual.widgets.option_list import Option

from aisquare.cli.ui.autosave import Autosave
from aisquare.cli.watch import _THEME_KEY, _load_saved_theme
from aisquare.core.config import SILENCE_ALL, SILENCE_CRITICAL, SILENCE_OFF, Silence

RLX_BLUE = "#2F74F0"
"""The rlx brand colour: the wordmark's on aisquare.studio/rlx, and the mark's under ``rlx``."""

MARK_VARIABLE = "rlx-mark"
"""The theme variable the product mark is drawn in: the sidebar's logo, ``r\\x`` (R23), and
Welcome's heading, ``rlx``.

``rlx`` sets it to :data:`RLX_BLUE`. Every other theme leaves it unset, and
:func:`theme_variable_defaults` gives it that theme's ``primary``, or its ``foreground`` where
the primary does not read as text (:func:`mark_colour`), so the mark changes colour with the
theme that ``t`` picks.
"""

TEXT_CONTRAST = 4.5
"""WCAG 2's floor for text (1.4.3): the mark is the product's name or logo, and it must read."""

MARK_STYLE = f"${MARK_VARIABLE}"
"""The mark's style, for a ``textual.content.Content`` span.

The variable is looked up when the span is drawn, so a theme change repaints the mark
with no rebuild. An app that does not define the variable draws the mark in its plain
text colour. It does not raise.
"""

RLX_GROUND = "#08090B"
"""``rlx``'s background, near-black. #2F74F0 on it is 4.63:1, above text's 4.5:1."""

HIGHLIGHT_VARIABLE = "rlx-highlight"
"""The sidebar's highlighted row while the sidebar holds the keyboard (R16, #149): a coloured
bar, the theme's ``primary`` (:func:`highlight_colours`), where the row is the neutral band
(:data:`BAND_VARIABLE`) otherwise. The contrast between the two is the cue for which pane has
the keyboard. Edge to edge, as the band is (SB1)."""

BAND_VARIABLE = "rlx-band"
"""The sidebar's highlighted row while the keyboard is elsewhere (SB1): a band across the
sidebar's whole width, under a one-cell accent at its left edge (:data:`BAND_ACCENT_VARIABLE`),
its text bold (:func:`band_colour`). The owner's pick: the band a group's header drew, a solid
line across the sidebar, in the lift's colour that band took (the theme's ``boost``)."""

BAND_ACCENT_VARIABLE = "rlx-band-accent"
"""The band's accent (SB1): ``▎`` over the highlighted row's first cell, in the theme's
``primary`` made to read on the band (:func:`band_accent_colour`), so the band reads as the
highlight and not as one more header. The keyboard's bar draws none: the bar is the signal."""

BAND_ACCENT_MARKED_VARIABLE = "rlx-band-accent-marked"
"""The band's accent on a marked card's header (SB1): its tint stays that line's ground, and its
title draws the band on its own cells (``sidebar.ProjectCard.show_marked``), where the tint and
the band can be all but one colour (gruvbox, nord). The accent says which line is highlighted:
``primary`` made to read on the tint (:func:`band_accent_marked_colour`)."""

MARKED_SHARE = 30
"""How much of the theme's ``secondary`` a marked card's header lays over its stripe, in percent:
the multi-selection's tint (``sidebar.ProjectCard``'s ``.marked``; :func:`marked_tints`)."""

HIGHLIGHT_TEXT_VARIABLE = "rlx-highlight-text"
"""The text on :data:`HIGHLIGHT_VARIABLE`'s bar, which reads at 4.5:1 or more on it."""

KEYBOARD_CLASS = "-keyboard"
"""The class the shell's panes put on the side that holds the keyboard (``Panes``), beside the
``-unfocused`` the other side takes."""

FADE_OPACITY = 0.82
"""The opacity of the side that does not hold the keyboard (``Panes > .-unfocused``): its text
is drawn at 82% over its ground. The product mark is not (:class:`MarkStatic`)."""

RLX_THEME = Theme(
    name="rlx",
    # #2F74F0 with a teal beside it (the owner's pick, 2026-11-17, for the pink), a lime, and
    # its complement (amber) around it. Nothing else is blue: the teal's hue, 173°, sits just
    # outside blue's. tests/test_ui_rlx_theme.py measures every colour against the grounds
    # it is drawn on.
    primary=RLX_BLUE,
    secondary="#E8FF3A",
    accent="#14B8A6",
    warning="#FF9F1C",
    error="#FF5A5F",
    success="#2BF07A",
    foreground="#F1F2F4",
    background=RLX_GROUND,
    surface="#121317",
    panel="#1A1B20",
    dark=True,
    variables={
        MARK_VARIABLE: RLX_BLUE,
        HIGHLIGHT_VARIABLE: RLX_BLUE,
        HIGHLIGHT_TEXT_VARIABLE: RLX_GROUND,  # 4.63:1 on the blue, as its buttons' labels
        # Over #2F74F0, white text is 4.31:1 and this ground is 4.63:1. A primary button's label
        # and a list's highlighted row take the ground, as nord's and gruvbox's do. Every other
        # fill is bright enough that Textual's automatic text on it is dark already.
        "button-color-foreground": RLX_GROUND,
        "block-cursor-foreground": RLX_GROUND,
        # Textual lifts a dark theme's rows by 4% white (``$boost``: Spawn agent, a group's
        # header, a focused account) and a hovered list row by 10%. It does so only when
        # it derives the panel, and this panel is our own neutral one, not a blue blend.
        # Both are set as textual-dark draws them, or neither lift would show.
        "boost": "#FFFFFF0A",
        "block-hover-background": "#FFFFFF19",
        # An input's placeholder and disabled text: Textual's 38% of the text colour is about
        # 3.5:1 here. 52% reads at 4.5:1 or more on every ground rlx draws.
        "text-disabled": "auto 52%",
    },
)
"""Our own theme, and the default one (:data:`DEFAULT_THEME`)."""

RLX_CSS = """
/* rlx's buttons (#139). Every label in a coloured button is the near-black ground (the theme's
   button-color-foreground) on a bright fill, so no state may darken that fill: Textual darkens
   it on hover (-darken-2) and on a press (a 30% tint of the background), which took a label to
   3:1. Under rlx, a hover brightens the fill and a press keeps it. A disabled button reads too
   (4.5:1 or more): the muted text colour on the surface, at full opacity, where Textual
   dims the whole button. Colours only, never a border or a size: a compact button has no
   border, and one given here grew a row in the Accounts table. */
App.-theme-rlx Button.-style-default {
    &.-primary:hover { background: $primary-lighten-1; }
    &.-success:hover { background: $success-lighten-1; }
    &.-warning:hover { background: $warning-lighten-1; }
    &.-error:hover { background: $error-lighten-1; }
    &.-active { tint: transparent; }
    &:disabled, &:disabled:hover {
        opacity: 1;
        text-opacity: 1;
        color: $text-muted;
        background: $surface;
    }
}
/* The side without the keyboard fades (Panes > .-unfocused, 82%), and Textual fades a button's
   fill twice, its label once: a dark label on the blue fill fell to 2.61:1 there, and on the
   coral one to 3.36:1. In the faded side those two take the light text colour instead, which
   the fade leaves at 4.56:1 and 3.54:1 (the most the coral allows; the manager's ruling on
   #508). Under that light label a hover darkens the fill, as Textual's own does, where the
   brighter fill above would take it to 3.79:1. A disabled one stays muted. Green and amber keep
   their dark label (6.09, 4.70). */
App.-theme-rlx Panes > .-unfocused Button.-style-default {
    &.-primary, &.-error { color: $foreground; }
    &.-primary:hover { background: $primary-darken-1; }
    &.-error:hover { background: $error-darken-1; }
    &:disabled, &:disabled:hover { color: $text-muted; background: $surface; }
}
/* Every theme from here on (M8). An agent's bar (Pause, Resume, Stop, Restart): Textual's label
   on a coloured fill is its text colour at 87-90%, which fell to 1.78:1 on catppuccin-latte's
   amber and 3.41:1 on solarized's blue. Black or white, whichever the fill sets off better by
   WCAG (label_colours), reads at 4.58:1 or more on any fill; the plain button takes Textual's
   auto. Fewer classes than rlx's rules above, so those still win on the faded side. */
AgentView Button { color: auto 100%; }
/* The sidebar's Spawn agent and Start captain, and the + beside Fleet: its accent, readable
   on their grounds (action_colour); a light theme's accent was 1.49:1 to 2.74:1 there. */
ActionRow, AddButton { color: $rlx-action; }
/* The sidebar's highlighted row on its neutral bar, the keyboard elsewhere (selected_text_colour),
   and on the coloured bar while the sidebar holds it, as the shell's Panes draws that bar. */
Activatable.selected { color: $rlx-selected-text; }
Panes > .-keyboard Activatable.selected { color: $rlx-highlight-text; }
AgentView Button.-primary { color: $rlx-label-on-primary; }
/* One of several managers' tabs, and its board's way to the shared one: words, not fills. The
   tab shown is on the sidebar's two bars: neutral, and coloured while it has the keyboard. */
AgentView ViewTab { color: $text-muted; }
AgentView ViewTab.-shown { color: $rlx-selected-text; background: $rlx-band; }
AgentView ViewTabs:focus ViewTab.-shown {
    color: $rlx-highlight-text; background: $rlx-highlight;
}
AgentView #to-project-board, ProjectView > #add-manager { color: $rlx-action; }
AgentView Button.-warning { color: $rlx-label-on-warning; }
AgentView Button.-error { color: $rlx-label-on-error; }
AgentView Button.-success { color: $rlx-label-on-success; }
"""
"""The rules our apps need beyond Textual's. Both add them to their own CSS. The first ones
apply only while the theme is ``rlx`` (Textual puts ``-theme-rlx`` on the app), the rest under
every theme; those read our own variables, so an app that adds this CSS merges
:func:`theme_variable_defaults` into its ``get_theme_variable_defaults``, as both do."""

ACTION_BUTTON = "action-button"
"""The class of a view's one large action: a primary :class:`Button` at Textual's own height
(:data:`ACTION_BUTTON_CSS`). The Manager tab's *Start manager* and *Resume agents…*, and the
*Resume* under a suspended agent's pane (CZ1: the owner asked for the one look of all three)."""

ACTION_BUTTON_CSS = f"""
.{ACTION_BUTTON} {{ margin: 1 1; }}
"""
""":data:`ACTION_BUTTON`'s rule. Each widget that holds such a button adds it to its own
``DEFAULT_CSS``, where Textual scopes it to that widget: the one rule, never a copy of it."""

FADE_RELABELLED = frozenset({"primary", "error"})
"""The button variants whose label :data:`RLX_CSS` changes on the faded side. The shell's fade
matches the CSS again for these, and for nothing else below a side (``Panes._fade``)."""

DEFAULT_THEME = RLX_THEME.name
"""The theme both apps start in while neither ``state.json`` nor ``TEXTUAL_THEME`` names one
they can show (:func:`restore_theme`)."""


CHECK_MARK = "✓"
"""What a ticked checkbox shows (Q13); an unticked one shows nothing. Textual drew a dim ``X``
in both states, told apart by its colour alone."""


def _check_glyph(button: Checkbox) -> str:
    """A checkbox's glyph for its state (:data:`CHECK_MARK`, or blank)."""
    return CHECK_MARK if button.value else " "


def register_themes(app: App[Any]) -> None:
    """Make ``rlx`` one of ``app``'s themes, beside Textual's built-in ones, and draw every
    checkbox ✓ or blank (:data:`CHECK_MARK`, Q13).

    Call it in the app's ``__init__``, before :func:`restore_theme`, and in every app that
    offers or restores the saved theme. The fleet UI and ``board -w`` share that theme, and
    each must be able to show a pick made in the other.
    """
    app.register_theme(RLX_THEME)
    # The public Checkbox's glyph, read per box as it is drawn: every checkbox in either app,
    # whoever builds it. Never ToggleButton's own: SelectionList reads that one off the class
    # as a string (Textual 8.2.8, ``_selection_list.py``), and a property there broke every
    # SelectionList (review of #563, seq 463). A RadioButton keeps its own glyph as well.
    setattr(Checkbox, "BUTTON_INNER", property(_check_glyph))  # noqa: B010


class OutlinedCheckbox(Checkbox):
    """A checkbox with an outline: ``[ ]``, ``[✓]`` ticked, on the three cells every checkbox's
    box takes. Textual draws the sides in the box's fill, all but the page's own colour, so an
    unticked one shows nothing to click. Here they are in the widget's text colour on its own
    ground. For a checkbox that stands alone on a page: build this in place of ``Checkbox``."""

    BUTTON_LEFT = "["
    BUTTON_RIGHT = "]"

    @property
    def _button(self) -> Content:
        tick = Style(foreground=self.get_visual_style("toggle--button").foreground)
        return Content.assemble(self.BUTTON_LEFT, (self.BUTTON_INNER, tick), self.BUTTON_RIGHT)


def _luminance(colour: Color) -> float:
    def channel(value: int) -> float:
        share = value / 255
        return share / 12.92 if share <= 0.03928 else ((share + 0.055) / 1.055) ** 2.4

    red, green, blue = colour.rgb
    return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)


def contrast_ratio(one: Color, other: Color) -> float:
    """WCAG 2's contrast ratio of two opaque colours, 1 to 21."""
    light, dark = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def faded(colour: Color, ground: Color) -> Color:
    """``colour`` as the faded side draws it: at :data:`FADE_OPACITY` over ``ground``."""
    return ground.blend(colour, FADE_OPACITY)


def mark_colour(theme: Theme) -> str:
    """The mark's colour under ``theme`` when it sets none: its ``primary``, read as text.

    Where the primary is under :data:`TEXT_CONTRAST` on the theme's own background (6 of
    Textual's built-ins, textual-dark's #0178D4 at 4.14:1 among them), the mark takes the
    theme's ``foreground``, the colour its text is drawn in, which reads. The mark is drawn at
    that colour on either side, the faded one included (:class:`MarkStatic`). A theme of the
    terminal's own ANSI colours keeps its primary: its real colours are the terminal's, and
    no ratio can be known.
    """
    colours = theme.to_color_system().generate()
    primary = Color.parse(colours["primary"])
    if theme.ansi or primary.ansi is not None:
        return theme.primary
    background = Color.parse(colours["background"])
    if contrast_ratio(primary, background) >= TEXT_CONTRAST:
        return colours["primary"]
    return colours["foreground"]


def highlight_colours(theme: Theme) -> tuple[str, str]:
    """The sidebar's highlighted row under ``theme`` while the sidebar holds the keyboard: the
    bar, the theme's ``primary``, and the text on it, black or white, whichever reads better
    (WCAG: one of the two always reads at 4.58:1 or more, on any colour). A theme of the
    terminal's own ANSI colours, whose ratios no one can know, takes :func:`_terminal_bar`."""
    colours = theme.to_color_system().generate()
    primary = Color.parse(colours["primary"])
    if theme.ansi or primary.ansi is not None:
        return _terminal_bar(colours)
    return colours["primary"], text_on(primary).hex


BAND_SHARE = 0.10
"""How much of its lift's colour the band lays over the card stripe nearer that colour
(:func:`band_colour`). A group header's 4% boost over one stripe lands on the other (a card's
``panel`` is about a boost above its ``surface``): the band would read as one more stripe. At
10% it stands clear of both stripes and the list's ground in every built-in theme, 1.13:1 or
more from the nearer stripe (solarized); rlx's is ``#303136`` on stripes of ``#121317`` and
``#1A1B20``."""


def band_colour(theme: Theme) -> str:
    """:data:`BAND_VARIABLE` under ``theme``: solid, the same on every ground its row is on (the
    list's, a card's either stripe). Its colour is the lift a group's header drew, the theme's
    ``boost`` (a light theme whose boost is transparent: its text colour), laid at
    :data:`BAND_SHARE` over the stripe nearer that colour: a step past both stripes, lighter in
    a dark theme, darker in a light one. A theme of the terminal's own ANSI colours, which has
    no alpha, takes its ``primary``, the neutral row's colour before (``_terminal_bar`` keeps
    its bar off it)."""
    colours = theme.to_color_system().generate()
    primary = Color.parse(colours["primary"])
    if theme.ansi or primary.ansi is not None:
        return colours["primary"]
    boost = Color.parse(colours["boost"])
    lift = (boost if boost.a > 0 else Color.parse(colours["foreground"])).with_alpha(1.0)
    ground = Color.parse(colours["background"])
    stripes = [ground + Color.parse(colours[stripe]) for stripe in ("surface", "panel")]
    nearer = min(stripes, key=lambda stripe: abs(stripe.brightness - lift.brightness))
    return (nearer + lift.with_alpha(BAND_SHARE)).hex


def band_accent_colour(theme: Theme) -> str:
    """:data:`BAND_ACCENT_VARIABLE` under ``theme``: its ``primary``, moved as little as it must
    to read as a mark on the band (:func:`readable`, 3:1, on the faded side too): ``primary``
    itself measured 1.69:1 on flexoki's band and 2.23:1 on textual-dark's. A theme of the
    terminal's own ANSI colours, whose band is its ``primary``, takes its text colour."""
    colours = theme.to_color_system().generate()
    primary = Color.parse(colours["primary"])
    if theme.ansi or primary.ansi is not None:
        return colours["foreground"]
    band = Color.parse(band_colour(theme))
    return readable(primary, band, floor=MARK_CONTRAST, faded_floor=MARK_CONTRAST).hex


def marked_tints(theme: Theme) -> list[Color]:
    """A marked card's header under ``theme``, on each card stripe (``surface``, ``panel``): its
    ``secondary`` at :data:`MARKED_SHARE` over the stripe."""
    colours = theme.to_color_system().generate()
    ground = Color.parse(colours["background"])
    tint = Color.parse(colours["secondary"]).with_alpha(MARKED_SHARE / 100)
    return [ground + Color.parse(colours[stripe]) + tint for stripe in ("surface", "panel")]


def band_accent_marked_colour(theme: Theme) -> str:
    """:data:`BAND_ACCENT_MARKED_VARIABLE` under ``theme``: its ``primary``, moved as little as it
    must to read as a mark on a marked header's tint, either stripe (:func:`readable`, 3:1, the
    faded side too): rlx's band accent measured 2.00:1 there. A theme of the terminal's own ANSI
    colours takes its text colour, as the band's accent does."""
    colours = theme.to_color_system().generate()
    primary = Color.parse(colours["primary"])
    if theme.ansi or primary.ansi is not None:
        return colours["foreground"]
    tints = marked_tints(theme)
    return readable(primary, *tints, floor=MARK_CONTRAST, faded_floor=MARK_CONTRAST).hex


def text_on(ground: Color) -> Color:
    """Black or white, whichever reads better on ``ground``: one of the two always reads at
    4.58:1 or more, on any colour. The text of a keyboard's bar (:func:`highlight_colours`, the
    Stream's row, ``board.StreamList``)."""
    black, white = Color.parse("#000000"), Color.parse("#FFFFFF")
    return max((black, white), key=lambda ink: contrast_ratio(ink, ground))


def _terminal_bar(colours: dict[str, str]) -> tuple[str, str]:
    """An ANSI theme's bar: reverse video of the terminal's own text, its ``ansi-foreground``
    as the bar and its ``ansi-background`` as the text, the pair the terminal draws its text
    in. The neutral row is the theme's ``primary`` (:func:`band_colour`: ANSI has no alpha), and
    ansi-light's focused cursor is that same blue, so its pair left the two rows one colour,
    only the text changing (#518's tester, seq 12727). ansi-dark's cursor pair IS that reverse
    video, unchanged. A theme without the two takes its cursor's pair, reversed should its
    ground be the neutral row's."""
    neutral = Color.parse(colours["primary"])
    ink, ground = colours.get("ansi-foreground"), colours.get("ansi-background")
    if ink and ground and Color.parse(ink) != neutral:
        return ink, ground
    bar, text = colours["block-cursor-background"], colours["block-cursor-foreground"]
    return (text, bar) if Color.parse(bar) == neutral else (bar, text)


TONES: tuple[str, ...] = ("success", "warning", "error", "accent", "primary", "muted")
"""The tones a state is drawn in (``sidebar.STATE_TONE``): the theme's own colour of each name,
and ``muted``, its text colour toned down, read off the theme by :func:`tone_colours`."""

TONE_PREFIX = "rlx-tone-"
"""The theme variable of each tone in :data:`TONES`: ``$rlx-tone-success`` and so on."""

ACTION_VARIABLE = "rlx-action"
"""The ink of the sidebar's two actions, *Spawn agent* and *Start captain*, on their ``$boost``
row (M8): the theme's ``accent``, as readable as :func:`readable` makes it. Light themes'
accents were 1.49:1 (textual-light) to 2.74:1 (atom-one-light) there."""

MUTED_SHARE = 0.6
"""How much of the text colour ``muted`` keeps over the ground, before :func:`readable`."""

_BLACK, _WHITE = Color(0, 0, 0), Color(255, 255, 255)


FADED_TEXT_CONTRAST = 3.0
"""The floor for text on the side that does not hold the keyboard, drawn at
:data:`FADE_OPACITY` (the manager's call on #6): the fade marks the side as not the one typed
into, and it stays clickable, so its text keeps a readable floor."""


def readable(
    ink: Color,
    *grounds: Color,
    floor: float = TEXT_CONTRAST,
    faded_floor: float = FADED_TEXT_CONTRAST,
    at_least: Sequence[float] = (),
) -> Color:
    """``ink``, or the nearest colour of its hue toward black or white (whichever the first
    ground sets off better) that reads at ``floor`` or more on every one of ``grounds``, and at
    ``faded_floor`` or more on each once the side fades (:func:`faded`): M8, every offered
    theme's text at 4.5:1 where the keyboard is and 3:1 on the faded side. Moved in twentieths,
    so a theme's own colour is kept where it reads, and changed as little as it must where it
    does not; the far end, pure black or white, is the most any ink can do. ``at_least``, ground
    by ground, raises ``floor`` there: a mark never reads worse than it did (:func:`state_inks`)."""
    floors = [max([floor, *at_least[place : place + 1]]) for place in range(len(grounds))]

    def reads(colour: Color) -> bool:
        return all(
            contrast_ratio(colour, ground) >= least
            and contrast_ratio(faded(colour, ground), ground) >= faded_floor
            for ground, least in zip(grounds, floors, strict=True)
        )

    if reads(ink):
        return ink
    toward = max((_BLACK, _WHITE), key=lambda end: contrast_ratio(end, grounds[0]))
    for step in range(1, 21):
        moved = ink.blend(toward, step / 20)
        if reads(moved):
            return moved
    return toward


_READABLE_BY_THEME: dict[tuple[str, str], str] = {}


def readable_on(colour: str, theme: Theme) -> str:
    """``colour`` (a ``#rrggbb``) made :func:`readable` on ``theme``'s sidebar grounds
    (:data:`GROUNDS`), once per theme and colour: the status line's figure, in its dot's colour
    (Q8). Anything else, a name or nothing, is handed back as it is, as is any colour under a
    theme of the terminal's own ANSI colours."""
    if not colour.startswith("#") or theme.ansi:
        return colour
    key = (theme.name, colour)
    if key not in _READABLE_BY_THEME:
        colours = theme.to_color_system().generate()
        grounds = [Color.parse(colours[ground]) for ground in GROUNDS]
        _READABLE_BY_THEME[key] = readable(Color.parse(colour), *grounds).hex
    return _READABLE_BY_THEME[key]


def drawn_ink(style: str, terminal: TerminalTheme, foreground: Color, ground: Color) -> Color:
    """The ink Textual draws a Rich ``style`` in on ``ground``: a named colour through the app's
    ANSI theme (``App.ansi_theme``, Textual's ``ANSIToTruecolor``), no colour as the
    ``foreground``, and ``dim`` blended toward the ground (``textual.filter.dim_color``)."""
    parsed = RichStyle.parse(style)
    if parsed.color is None:
        ink = foreground.rich_color
    else:
        ink = RichColor.from_triplet(parsed.color.get_truecolor(terminal, foreground=True))
    if parsed.dim:
        ink = dim_color(ground.rich_color, ink)
    return Color.from_rich_color(ink)


_INKS: dict[tuple[str, int], dict[str, str]] = {}


def state_inks(
    theme: Theme, terminal: TerminalTheme, states: Mapping[str, tuple[str, str, bool]]
) -> dict[str, str]:
    """Each state's style under ``theme`` (M8, the manager's call on #6): ``states`` gives, per
    state, its tone (:data:`TONES`), the style 0.10.1 drew its mark in, and whether that style
    may stand. Where that style reads, at 4.5:1 on each of :data:`GROUNDS` and 3:1 faded, it
    stands, drawn as it was; else the tone, :func:`readable` and never under the old style's
    own ratio on either ground. Worked out once per theme and ANSI theme. A theme of the
    terminal's own ANSI colours has none: the old styles, which the terminal paints."""
    key = (theme.name, id(terminal))
    if key in _INKS:
        return _INKS[key]
    tones = theme_tones(theme)
    if not tones:
        _INKS[key] = {}
        return _INKS[key]
    colours = theme.to_color_system().generate()
    grounds = [Color.parse(colours[ground]) for ground in GROUNDS]
    foreground = Color.parse(colours["foreground"])
    inks = {}
    for state, (tone, old, may_stand) in states.items():
        drawn = [drawn_ink(old, terminal, foreground, ground) for ground in grounds]
        ratios = [contrast_ratio(ink, ground) for ink, ground in zip(drawn, grounds, strict=True)]
        stands = may_stand and all(
            ratio >= TEXT_CONTRAST
            and contrast_ratio(faded(ink, ground), ground) >= FADED_TEXT_CONTRAST
            for ink, ground, ratio in zip(drawn, grounds, ratios, strict=True)
        )
        if stands:
            inks[state] = old
        else:
            ink = Color.parse(tones.get(tone, tones["muted"]))
            inks[state] = readable(ink, *grounds, at_least=ratios).hex
    _INKS[key] = inks
    return inks


_TONES_BY_THEME: dict[str, dict[str, str]] = {}


def theme_tones(theme: Theme) -> dict[str, str]:
    """:func:`tone_colours` of ``theme`` on its background, worked out once per theme name:
    the sidebar paints every row with it, and a theme's colours do not change under its name.
    Read off the theme itself, never ``App.theme_variables``, which a row painted at a theme
    change still found holding the last theme's."""
    tones = _TONES_BY_THEME.get(theme.name)
    if tones is None:
        tones = _TONES_BY_THEME[theme.name] = tone_colours(theme)
    return tones


def icon_ink(theme: Theme, *, selected: bool = False) -> str:
    """The style a group's or a project's icon (``ui.icons``, IC1) is drawn in: the theme's
    muted ink, as a sidebar row's words beside its mark, Rich's ``dim`` under a theme of the
    terminal's own colours; on the highlight bar (``selected``) none, the bar's own text colour,
    as an agent row's whole line takes it there."""
    return "" if selected else theme_tones(theme).get("muted", "dim")


GROUNDS: tuple[str, ...] = ("background", "surface")
"""What the sidebar's rows are drawn on: the screen's ground, and a card's ``$surface``."""


def tone_colours(theme: Theme, grounds: tuple[str, ...] = GROUNDS) -> dict[str, str]:
    """Each tone of :data:`TONES` under ``theme``, readable on each of its ``grounds``
    variables: the theme's colour of that name, or for ``muted`` its foreground at
    :data:`MUTED_SHARE` over the first ground, through :func:`readable`. A theme of the
    terminal's own ANSI colours, whose ratios no one can know, has none."""
    colours = theme.to_color_system().generate()
    under = [Color.parse(colours[ground]) for ground in grounds]
    if theme.ansi or any(ground.ansi is not None for ground in under):
        # Textual's own ANSI names (``ansi_default``) are no Rich colour: none, and the sidebar
        # keeps its Rich styles (``STATE_CHIP``, ``dim``), which the terminal paints.
        return {}
    out = {}
    for tone in TONES:
        if tone == "muted":
            ink = under[0].blend(Color.parse(colours["foreground"]), MUTED_SHARE)
        else:
            ink = Color.parse(colours[tone])
        out[tone] = readable(ink, *under).hex
    return out


FILLS: tuple[str, ...] = ("primary", "warning", "error", "success")
"""The coloured fills a button takes (its variant), each with a label variable
(:data:`LABEL_PREFIX`)."""

LABEL_PREFIX = "rlx-label-on-"
"""The label on a fill of :data:`FILLS`: ``$rlx-label-on-primary`` and so on (M8)."""


def label_colours(theme: Theme) -> dict[str, str]:
    """The label for each fill of :data:`FILLS` under ``theme``: black or white, the one that reads
    at 4.5:1 on it and at 3:1 with its side faded (one always does, on every theme offered), else
    whichever reads better at rest by WCAG's ratio, which is 4.58:1 or more on any fill.
    Textual's ``auto`` asks the fill's brightness instead, and under rlx took white, 4.31:1 on
    its blue, where black is 4.87:1. An ANSI theme keeps Textual's own label."""
    colours = theme.to_color_system().generate()
    ground = Color.parse(colours["background"])
    out = {}
    for fill in FILLS:
        under = Color.parse(colours[fill])
        if theme.ansi or under.ansi is not None:
            out[fill] = colours["button-color-foreground"]
            continue

        def reads(end: Color, under: Color = under) -> tuple[bool, float]:
            # Both floors first (4.5:1 at rest, 3:1 with the side faded: the manager's call on
            # #6), then the better at rest: solarized-light's amber took white, 2.82:1 faded.
            # Textual fades a button's fill twice and its label once (RLX_CSS), as measured.
            rest = contrast_ratio(end, under)
            dimmed = contrast_ratio(faded(end, ground), faded(faded(under, ground), ground))
            return (rest >= TEXT_CONTRAST and dimmed >= FADED_TEXT_CONTRAST, rest)

        out[fill] = max((_BLACK, _WHITE), key=reads).hex
    return out


def action_colour(theme: Theme) -> str:
    """:data:`ACTION_VARIABLE` under ``theme``: its accent, readable on the ``$boost`` row of the
    two actions and on the sidebar's own ground, where the ``+`` beside Fleet is drawn in it."""
    colours = theme.to_color_system().generate()
    background = Color.parse(colours["background"])
    boosted = background + Color.parse(colours["boost"])
    accent = Color.parse(colours["accent"])
    if theme.ansi or accent.ansi is not None:
        return colours["accent"]
    return readable(accent, boosted, background).hex


SELECTED_TEXT_VARIABLE = "rlx-selected-text"
"""The text on the sidebar's neutral highlight (the band, :data:`BAND_VARIABLE`), the row's
while the keyboard is elsewhere: the theme's text colour, made :func:`readable` there and
faded (the selected row read 2.48:1 on solarized-dark's faded bar). Its marks take it too
(``sidebar.agent_row_text``)."""


def selected_text_colour(theme: Theme) -> str:
    """:data:`SELECTED_TEXT_VARIABLE` under ``theme``: readable on the band, one solid colour on
    every ground a row is drawn on (:func:`band_colour`)."""
    colours = theme.to_color_system().generate()
    primary = Color.parse(colours["primary"])
    if theme.ansi or primary.ansi is not None:
        return colours["foreground"]
    band = Color.parse(band_colour(theme))
    return readable(Color.parse(colours["foreground"]), band).hex


# --- each role's ink: the Board's team block and its Stream, one colour (BF13) ------------------

ROLE_INK_PREFIX = "rlx-role-"
"""The ink a role's name is drawn in on the Board (BF13): ``$rlx-role-coder`` and so on, one per
key of :func:`role_inks`, on the Stream's author chip. The team block, a Rich text that takes no
variable, draws the same colour resolved (:func:`role_ink`, :func:`rich_ink`)."""

ROLE_TONES: dict[str, str] = {
    "bossman": "primary",
    "manager": "primary",
    "planner": "primary",
    "coder": "accent",
    "tester": "success",
    "runner": "success",
    "reviewer": "secondary",
    "debugger": "warning",
    "remote": "warning",
}
"""The theme's tone a role's name is drawn in. The roles the Stream coloured keep theirs
(``cli.watch._ROLE_STYLE``: cyan a planner, magenta a coder, green a tester or a runner, yellow a
debugger or a remote); a manager and a reviewer, drawn in the text colour before, take the two no
role had. Two roles share a tone only where they share a job: a manager, its Bossman and a planner,
a tester and a runner, a debugger and a remote."""

OTHER_ROLE = "other"
"""Every role :data:`ROLE_TONES` does not name (an unassigned session, a ui-tester, a validator,
a ``team bind`` role): the theme's text colour, made readable."""

ROLE_ORDER: tuple[str, ...] = ("foreground", "primary", "accent", "success", "secondary", "warning")
"""The tones in the order :func:`role_inks` keeps them apart: each gives way to those before it,
so the text colour stays the text colour."""

ANSI_ROLE_TONES: dict[str, str] = {
    "foreground": "ansi_default",
    "primary": "ansi_blue",
    "accent": "ansi_magenta",
    "success": "ansi_green",
    "secondary": "ansi_cyan",
    "warning": "ansi_yellow",
}
"""Each tone's ink under a theme of the terminal's own ANSI colours, whose ratios no one can know:
one ANSI colour each, and the terminal's own text colour for the rest. Not the theme's own names:
ansi-dark's ``accent`` IS its ``success`` (``ansi_green``), so a coder and a tester were one
colour there."""

ROLE_APART = 8.0
"""The least CIE76 difference (ΔE) between two tones' inks, and between any of them and the
person's chip (the muted ink): closer, two read as one colour (two of #99's chips at 2.2 did). Of
the themes rlx offers, only textual-dark's and textual-light's ``warning`` IS their ``accent``;
every other pair of tones stands 9.6 or more apart. From the muted ink, only gruvbox's
``secondary`` stands nearer (4.1) than 8.2, the text colour aside (:data:`TEXT_OVER_MUTED`)."""

_ROLE_INKS_BY_THEME: dict[str, dict[str, str]] = {}


def _delta(one: Color, other: Color) -> float:
    """CIE76 ΔE of two colours: how far apart a person sees them."""
    a, b = rgb_to_lab(one), rgb_to_lab(other)
    return float(((a.L - b.L) ** 2 + (a.a - b.a) ** 2 + (a.b - b.b) ** 2) ** 0.5)


def _kept_apart(ink: Color, kept: Sequence[Color], ground: Color) -> Color:
    """``ink``, or the nearest colour of its hue further from ``ground`` (toward black or white,
    as :func:`readable` moves it, so it reads no worse) that stands :data:`ROLE_APART` from each
    of ``kept``; moved in twentieths. ``ink`` as it was where none does."""
    if all(_delta(ink, other) >= ROLE_APART for other in kept):
        return ink
    toward = max((_BLACK, _WHITE), key=lambda end: contrast_ratio(end, ground))
    for step in range(1, 21):
        moved = ink.blend(toward, step / 20)
        if all(_delta(moved, other) >= ROLE_APART for other in kept):
            return moved
    return ink


def role_key(role: str | None) -> str:
    """The key of ``role``'s ink in :func:`role_inks`: the role itself, or :data:`OTHER_ROLE`."""
    return role if role is not None and role in ROLE_TONES else OTHER_ROLE


def role_inks(theme: Theme) -> dict[str, str]:
    """Each role's ink under ``theme`` (BF13), by :func:`role_key`: its tone
    (:data:`ROLE_TONES`) made :func:`readable` on every ground a role's name is drawn on, the
    screen's and a card's (:data:`GROUNDS`) and the Stream's neutral chip (:func:`chip_colours`),
    at 4.5:1 and at 3:1 with its side faded; then kept :data:`ROLE_APART` from the tones before it
    (:data:`ROLE_ORDER`) and from the person's own chip, the muted ink (``chip_style("dim")``).
    The text colour's, an agent of no role's, also reads on the chip at :data:`TEXT_OVER_MUTED`
    times the muted's, as the chips' own text colour does: where a theme's text is faint
    (solarized-dark, atom-one-dark) it was the muted ink's twin, and an agent's lines carried the
    person's author colour, the fainter of the two (#815's tester: dE 2.2; #99's rule undone).
    The team block and the Stream draw these: one colour for one role. Worked out once per theme
    name, as :func:`chip_colours` is. A theme of the terminal's own ANSI colours takes
    :data:`ANSI_ROLE_TONES`."""
    inks = _ROLE_INKS_BY_THEME.get(theme.name)
    if inks is not None:
        return inks
    colours = theme.to_color_system().generate()
    under = [Color.parse(colours[ground]) for ground in GROUNDS]
    if theme.ansi or any(ground.ansi is not None for ground in under):
        by_tone = dict(ANSI_ROLE_TONES)
    else:
        chips = chip_colours(theme)
        neutral = Color.parse(chips[CHIP_VARIABLE])
        muted = Color.parse(chips[f"{CHIP_INK_PREFIX}muted"])
        under.append(neutral)
        # The chip is the last ground: the text colour's floor there, clear of the muted ink.
        clear_of_muted = (0.0, 0.0, contrast_ratio(muted, neutral) * TEXT_OVER_MUTED)
        by_tone = {}
        kept: list[Color] = [muted]  # the person's chip: no role's ink passes for it
        for tone in ROLE_ORDER:
            least = clear_of_muted if tone == "foreground" else ()
            ink = readable(Color.parse(colours[tone]), *under, at_least=least)
            ink = _kept_apart(ink, kept, under[0])
            kept.append(ink)
            by_tone[tone] = ink.hex
    inks = {role: by_tone[tone] for role, tone in ROLE_TONES.items()}
    inks[OTHER_ROLE] = by_tone["foreground"]
    _ROLE_INKS_BY_THEME[theme.name] = inks
    return inks


def role_ink(theme: Theme, role: str | None) -> str:
    """``role``'s ink under ``theme``: a ``#rrggbb``, or an ANSI theme's ``ansi_…`` name."""
    return role_inks(theme)[role_key(role)]


def rich_ink(ink: str) -> str:
    """``ink`` as a Rich style names it: a ``#rrggbb`` as it is, Textual's ``ansi_blue`` as Rich's
    ``blue`` (the same ANSI colour, which the terminal paints) and ``ansi_default`` as
    ``default``."""
    return ink.removeprefix("ansi_")


CHIP_VARIABLE = "rlx-chip"
"""The ground of the Board Stream's neutral chips (#99, the owner's "muted and relative to the
theme"): the theme's text colour at :data:`NEUTRAL_STRENGTH` over its ``surface``, the Stream's
own ground. A line's author, its kind and its task's status sit on it, in an ink of
:data:`CHIP_INK_PREFIX`. They were reverse video before: the role's colour, or the text colour
itself, as a solid fill."""

CHIP_INK_PREFIX = "rlx-chip-ink-"
"""The ink of each tone of :data:`CHIP_INKS` on the neutral chip: ``$rlx-chip-ink-success`` and
so on, the tone made :func:`readable` there."""

CHIP_INKS: tuple[str, ...] = (
    "foreground",
    "muted",
    "primary",
    "secondary",
    "accent",
    "success",
    "warning",
    "error",
)
"""The tones a neutral chip's text is drawn in: the theme's colour of each name, ``foreground``
its text colour, and ``muted`` that toned down (as :func:`tone_colours`' ``muted``)."""

NEUTRAL_STRENGTH = 0.08
"""How much of the text colour the neutral chip lays over the surface: enough to read as a chip."""

TEXT_OVER_MUTED = 1.4
"""How many times the muted ink's ratio on the neutral chip its text colour must read at, so a
``todo`` (the text colour) and a ``dropped`` (muted) stay apart. Where a theme's own text is
faint (solarized-dark, atom-one-dark), :func:`readable` raised both to the same 4.5:1 and the
two chips were one colour (#99's tester: dE 2.2, rc's 13.3)."""

_CHIPS_BY_THEME: dict[str, dict[str, str]] = {}


def chip_colours(theme: Theme) -> dict[str, str]:
    """The Board's chip variables under ``theme`` (#99): :data:`CHIP_VARIABLE` and each ink of
    :data:`CHIP_INKS` on it. Every ink reads at 4.5:1 or more on its ground, and at 3:1 with its
    side faded (:func:`readable`); the text colour's at :data:`TEXT_OVER_MUTED` times the
    muted's. Worked out once per theme name, as :func:`theme_tones` is.

    A theme of the terminal's own ANSI colours, whose ratios no one can know, lays the terminal's
    own background (``ansi_default``) as every chip's ground: its chips are the tone's ANSI colour
    as text on the terminal's own pair, which on a row reads as no fill at all, and on the
    keyboard's row keeps the chip readable where the cursor's bar would take its text colour."""
    chips = _CHIPS_BY_THEME.get(theme.name)
    if chips is not None:
        return chips
    colours = theme.to_color_system().generate()
    surface = Color.parse(colours["surface"])
    # Each tone a chip's ink is drawn from (muted is made from the text colour, below).
    tones = [Color.parse(colours[tone]) for tone in CHIP_INKS if tone != "muted"]
    if theme.ansi or any(colour.ansi is not None for colour in (surface, *tones)):
        inks = {tone: colours[tone] for tone in CHIP_INKS if tone in colours}
        inks["muted"] = "ansi_bright_black"
        chips = {CHIP_VARIABLE: "ansi_default"}
        chips.update({f"{CHIP_INK_PREFIX}{tone}": inks[tone] for tone in CHIP_INKS})
    else:
        foreground = Color.parse(colours["foreground"])
        neutral = surface.blend(foreground, NEUTRAL_STRENGTH)
        muted = readable(neutral.blend(foreground, MUTED_SHARE), neutral)
        clear_of_muted = (contrast_ratio(muted, neutral) * TEXT_OVER_MUTED,)
        own = {"foreground": readable(foreground, neutral, at_least=clear_of_muted), "muted": muted}
        chips = {CHIP_VARIABLE: neutral.hex}
        for tone in CHIP_INKS:
            ink = own[tone] if tone in own else readable(Color.parse(colours[tone]), neutral)
            chips[f"{CHIP_INK_PREFIX}{tone}"] = ink.hex
    _CHIPS_BY_THEME[theme.name] = chips
    return chips


NEEDS_YOU_VARIABLE = "rlx-needs-you"
"""The ink of the needs-you mark (``services.needs.MARK``, OA3) where a line names the theme's
variables, as a Stream chip does: :func:`needs_you_colour`, or under a theme of the terminal's own
colours its ``error`` (the terminal's red)."""

NEEDS_YOU_FALLBACK = "red"
"""The needs-you mark's style where no theme's colours can be known: a theme of the terminal's
own ANSI colours, and the Rich output of ``board`` and ``board -w``'s fallback. The terminal's
own red, never bold."""

NEEDS_YOU_STRENGTH = 0.8
"""How much of the theme's ``error`` the needs-you mark keeps over the card's ``surface``, before
:func:`readable` lifts it to its floors: a muted red, calmer than the error itself where the error
has room above them (``rlx``'s #FE5A5F becomes #D25C60), the same hue where it has none."""

MARK_CONTRAST = 3.0
"""WCAG 2's floor for a graphical object that must be told apart (1.4.11): the manager's call on
#6 holds every mark to it, the faded side included."""

_NEEDS_YOU_BY_THEME: dict[str, str | None] = {}


def needs_you_colour(theme: Theme) -> str | None:
    """The needs-you mark's ink under ``theme`` (OA3): :data:`NEEDS_YOU_STRENGTH` of its
    ``error`` over its ``surface``, made :func:`readable` at 4.5:1 on the sidebar's
    :data:`GROUNDS`, as every state's mark is (M8), and at :data:`MARK_CONTRAST` on the other
    grounds it is drawn on: the odd card's ``panel`` stripe, a group's header (``$boost`` on
    the background) and the Stream's neutral chip (:func:`chip_colours`); at 3:1 on each with
    its side faded too. One colour for every surface, so the mark reads the same everywhere.
    ``None`` under a theme of the terminal's own ANSI colours, whose ratios no one can know:
    :data:`NEEDS_YOU_FALLBACK` there. Worked out once per theme name."""
    if theme.name in _NEEDS_YOU_BY_THEME:
        return _NEEDS_YOU_BY_THEME[theme.name]
    colours = theme.to_color_system().generate()
    background, surface, panel, error = (
        Color.parse(colours[name]) for name in ("background", "surface", "panel", "error")
    )
    ink: str | None = None
    if not theme.ansi and all(c.ansi is None for c in (background, surface, panel, error)):
        header = background + Color.parse(colours["boost"])
        chip = Color.parse(chip_colours(theme)[CHIP_VARIABLE])
        muted = readable(surface.blend(error, NEEDS_YOU_STRENGTH), background, surface)
        ink = readable(muted, panel, header, chip, floor=MARK_CONTRAST).hex
    _NEEDS_YOU_BY_THEME[theme.name] = ink
    return ink


def needs_you_style(app: App[Any]) -> str:
    """The needs-you mark's style in ``app``'s theme now: :func:`needs_you_colour`, read off the
    theme itself (never ``App.theme_variables``, which a widget painted at a theme change still
    found holding the last theme's), or :data:`NEEDS_YOU_FALLBACK`."""
    return needs_you_colour(app.current_theme) or NEEDS_YOU_FALLBACK


def silenced(node: App[Any] | Widget) -> bool:
    """Whether ``node``'s app is in silence mode (OA2): no terminal bell, and no needs-you mark
    drawn anywhere (``services.needs.drawn``). The mark's render gate: asq and ``board -w`` each
    say so (their ``silenced``, from ``[ui] bell`` off); any other host, and a widget built
    before an app runs it, draws the mark."""
    if isinstance(node, App):
        app: object = node
    else:
        try:
            app = node.app
        except RuntimeError:  # Textual's NoActiveAppError: no app runs it yet
            return False
    return getattr(app, "silenced", False) is True


def silence_level(node: App[Any] | Widget) -> Silence:
    """How silent ``node``'s app is (``core.config.UiSettings.silence``): what the project's
    needs-you dot and the bell still hear (``services.needs.heard_kinds``). asq and ``board -w``
    each say so (their ``silence``); any other host, and a widget built before an app runs it,
    is not silent, as :func:`silenced` says."""
    if isinstance(node, App):
        app: object = node
    else:
        try:
            app = node.app
        except RuntimeError:  # Textual's NoActiveAppError: no app runs it yet
            return SILENCE_OFF
    level = getattr(app, "silence", None)
    if level in (SILENCE_OFF, SILENCE_CRITICAL, SILENCE_ALL):
        return cast(Silence, level)
    return SILENCE_ALL if silenced(node) else SILENCE_OFF


GUIDE_PREFIX = "rlx-guide-"
"""A sidebar group's guide line (OA8), one per ground it is drawn on: ``$rlx-guide-surface`` and
``$rlx-guide-panel``, a member card's two stripes, and ``$rlx-guide-background``, an empty group's
line, on the list's own ground."""

GUIDE_GROUNDS: tuple[str, ...] = ("background", "surface", "panel")

GUIDE_STRENGTH = 0.25
"""How much of the text colour the guide line lays over its ground: 1.37:1 to 2.23:1 there in
every theme of known colours, visible, and well below text (4.5:1)."""


def guide_colours(theme: Theme) -> dict[str, str]:
    """The guide line's colour on each of :data:`GUIDE_GROUNDS` under ``theme`` (OA8): the theme's
    text at :data:`GUIDE_STRENGTH` over that ground, worked out here and opaque. Textual lays a
    translucent border colour over the PARENT's ground, never the card's own stripe, so one
    ``$foreground 25%`` measured 1.00:1 on a stripe in catppuccin-mocha and atom-one-light.

    A theme of the terminal's own ANSI colours, whose ratios no one can know, draws it in the
    terminal's own dim grey, ``ansi_bright_black``, as the Board's muted ink is there."""
    colours = theme.to_color_system().generate()
    grounds = {ground: Color.parse(colours[ground]) for ground in GUIDE_GROUNDS}
    foreground = Color.parse(colours["foreground"])
    if theme.ansi or any(c.ansi is not None for c in (foreground, *grounds.values())):
        return {f"{GUIDE_PREFIX}{ground}": "ansi_bright_black" for ground in GUIDE_GROUNDS}
    return {
        f"{GUIDE_PREFIX}{ground}": colour.blend(foreground, GUIDE_STRENGTH).hex
        for ground, colour in grounds.items()
    }


LANE_PREFIX = "rlx-lane-"
"""The soft ground of a selected manager's own agents, one per card stripe: ``$rlx-lane-surface``
and ``$rlx-lane-panel``. Below the band's (:data:`BAND_SHARE`), which the manager's own row is."""

LANE_SHARE = 0.035
"""How much of the band's lift a selected manager's agents take over their card's stripe."""


def lane_colours(theme: Theme) -> dict[str, str]:
    """:data:`LANE_PREFIX`'s grounds under ``theme``: each stripe moved :data:`LANE_SHARE` toward
    the lift :func:`band_colour` lays, so the group reads as one with the manager's band and
    stays well under it. A theme of the terminal's own ANSI colours has no alpha: the stripe as
    it is, and the rail alone says whose the agents are."""
    colours = theme.to_color_system().generate()
    primary = Color.parse(colours["primary"])
    stripes = ("surface", "panel")
    if theme.ansi or primary.ansi is not None:
        return {f"{LANE_PREFIX}{stripe}": colours[stripe] for stripe in stripes}
    boost = Color.parse(colours["boost"])
    lift = (boost if boost.a > 0 else Color.parse(colours["foreground"])).with_alpha(LANE_SHARE)
    ground = Color.parse(colours["background"])
    return {
        f"{LANE_PREFIX}{stripe}": (ground + Color.parse(colours[stripe]) + lift).hex
        for stripe in stripes
    }


RAIL_STRENGTH = 0.38
"""How much of the text colour a manager's rail lays over its ground: more than a project group's
guide line (:data:`GUIDE_STRENGTH`), which runs beside it, and well under the text's own."""

RAIL_TONES: tuple[str, ...] = ("primary", "accent", "secondary", "success", "warning")
"""The tones a project's managers take in turn, for a rail in each one's own soft colour."""

RAIL_TINT = 0.55
"""How much of its tone such a rail keeps over the ground: soft, never a signal."""


_RAIL_INKS: dict[tuple[str, int | None, bool], str] = {}


def rail_ink(theme: Theme, index: int | None = None, *, lit: bool = False) -> str:
    """A rail's ink under ``theme``: the text's colour, faint; ``index``, the manager's place
    among its project's, its own soft colour instead, or its own of the terminal's colours under
    a theme of those (:data:`ANSI_ROLE_TONES`). ``lit``: its manager is selected, and the
    rail takes the band's accent. Worked out once per theme name, as :func:`role_inks` is:
    every row of every frame asks."""
    key = (theme.name, index, lit)
    ink = _RAIL_INKS.get(key)
    if ink is None:
        ink = _RAIL_INKS[key] = _rail_ink(theme, index, lit=lit)
    return ink


def _rail_ink(theme: Theme, index: int | None, *, lit: bool) -> str:
    if theme.ansi:
        # Each manager's own of the terminal's colours, whole: nothing can be mixed from them.
        if index is None:
            return "bright_black"
        return rich_ink(ANSI_ROLE_TONES[RAIL_TONES[index % len(RAIL_TONES)]])
    if lit:
        return band_accent_colour(theme)
    colours = theme.to_color_system().generate()
    ground = Color.parse(colours["surface"])
    if index is None:
        return ground.blend(Color.parse(colours["foreground"]), RAIL_STRENGTH).hex
    tone = Color.parse(colours[RAIL_TONES[index % len(RAIL_TONES)]])
    return ground.blend(tone, RAIL_TINT).hex


def theme_variable_defaults(app: App[Any]) -> dict[str, str]:
    """The variables our apps add to every theme: the mark's (:data:`MARK_VARIABLE`, as
    :func:`mark_colour`), the sidebar's highlight while it holds the keyboard
    (:data:`HIGHLIGHT_VARIABLE`, :data:`HIGHLIGHT_TEXT_VARIABLE`, as :func:`highlight_colours`),
    the band it is while the keyboard is elsewhere and its accent (:data:`BAND_VARIABLE`,
    :data:`BAND_ACCENT_VARIABLE`, :data:`BAND_ACCENT_MARKED_VARIABLE`),
    each state's tone (:data:`TONE_PREFIX`, as :func:`tone_colours`), the sidebar actions'
    ink (:data:`ACTION_VARIABLE`), the Board's chips (:func:`chip_colours`), the needs-you
    mark's ink (:data:`NEEDS_YOU_VARIABLE`) and the sidebar groups' guide line
    (:func:`guide_colours`).

    Merge it into the app's ``get_theme_variable_defaults``, Textual's place for an app's
    own variables. A theme that sets one (``rlx`` sets the first three) overrides it there.

    Each role's ink on the Board is one of them too (:data:`ROLE_INK_PREFIX`, as
    :func:`role_inks`, BF13): no theme sets it.
    """
    theme = app.current_theme
    bar, text = highlight_colours(theme)
    return {
        MARK_VARIABLE: mark_colour(theme),
        HIGHLIGHT_VARIABLE: bar,
        HIGHLIGHT_TEXT_VARIABLE: text,
        **{f"{TONE_PREFIX}{tone}": colour for tone, colour in theme_tones(theme).items()},
        ACTION_VARIABLE: action_colour(theme),
        **{f"{LABEL_PREFIX}{fill}": colour for fill, colour in label_colours(theme).items()},
        SELECTED_TEXT_VARIABLE: selected_text_colour(theme),
        BAND_VARIABLE: band_colour(theme),
        BAND_ACCENT_VARIABLE: band_accent_colour(theme),
        BAND_ACCENT_MARKED_VARIABLE: band_accent_marked_colour(theme),
        **{f"{ROLE_INK_PREFIX}{role}": ink for role, ink in role_inks(theme).items()},
        **chip_colours(theme),
        NEEDS_YOU_VARIABLE: needs_you_colour(theme) or theme.to_color_system().generate()["error"],
        **guide_colours(theme),
        **lane_colours(theme),
    }


def on_faded_side(widget: Widget) -> bool:
    """Whether ``widget`` is on the side that does not hold the keyboard (``-unfocused``)."""
    return any(node.has_class("-unfocused") for node in widget.ancestors_with_self)


class MarkStatic(Static):
    """A ``Static`` that draws the product mark, which the fade never reaches.

    The manager's ruling on #508's F1. The side without the keyboard is drawn at
    :data:`FADE_OPACITY`, and the mark faded with it: #2F74F0 became #2760C6, 3.39:1 under
    rlx, and ten other themes' marks fell under 4.5:1. Textual applies opacity widget by
    widget as it paints (``Widget.opacity``, its ancestors' product), so this one reports
    full strength and is never blended. While its side is faded, the rest of its text is
    handed, through ``build(dim)``, the colour the fade would have drawn it in
    (:meth:`faded_ink`): only the mark is left out of the fade.

    It looks again whenever its styles change (``notify_style_update``): the shell's fade
    tells everything below the side it fades, and a theme change restyles everything.
    :meth:`rebuild` takes new content (the sidebar's live count)."""

    def __init__(self, build: Callable[[str | None], VisualType], **kwargs: Any) -> None:
        self._build = build
        self._dim: str | None = None
        super().__init__(build(None), **kwargs)

    @property
    def opacity(self) -> float:
        """Full strength while it is shown at all: the fade is not the mark's."""
        return 1.0 if super().opacity > 0 else 0.0

    def faded_ink(self) -> str | None:
        """The colour the fade would draw this widget's text in, or ``None`` when its side is
        not faded: its text colour at :data:`FADE_OPACITY` over its ground."""
        if not on_faded_side(self):
            return None
        style = self.rich_style
        if style.color is None or style.bgcolor is None:
            return None
        ground = Color.from_rich_color(style.bgcolor)
        return faded(Color.from_rich_color(style.color), ground).hex

    def rebuild(self) -> None:
        self._dim = self.faded_ink()
        self.update(self._build(self._dim))

    def on_mount(self) -> None:
        self.rebuild()

    def notify_style_update(self) -> None:
        super().notify_style_update()
        if self.is_mounted and self.faded_ink() != self._dim:
            self.rebuild()


class ThemePicker(ModalScreen[None]):
    """Browse themes; every highlight applies (and autosaves) at once. Esc closes.

    Selection deliberately does NOT close the dialog: the point of a picker is
    to compare, and closing on the first pick forces a reopen per comparison.
    """

    CSS = """
    ThemePicker { align: center middle; }
    #themebox { width: 44; height: 70%; border: heavy $accent;
                background: $surface; padding: 1; }
    #themehint { height: 2; color: $text-muted; }
    #themelist { height: 1fr; }
    """
    BINDINGS: ClassVar = [("escape", "close_picker", "close")]

    def compose(self) -> ComposeResult:
        with Vertical(id="themebox"):
            yield Static(
                "browse themes — ↑/↓ or click applies instantly (autosaved) · Esc closes",
                id="themehint",
            )
            yield OptionList(id="themelist")

    def on_mount(self) -> None:
        picker = self.query_one("#themelist", OptionList)
        current = self.app.theme
        for index, name in enumerate(sorted(self.app.available_themes)):
            picker.add_option(Option(name, id=name))
            if name == current:
                picker.highlighted = index
        picker.focus()

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option.id is not None:
            self.app.theme = event.option.id  # applied live; the app's watcher autosaves

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        # Enter / click applies too — and the picker stays open on purpose.
        if event.option.id is not None:
            self.app.theme = event.option.id

    def action_close_picker(self) -> None:
        self.dismiss(None)


THEME_ENV = "TEXTUAL_THEME"
"""Textual's own setting for the start theme, which a user may have exported before ``rlx``
became the default. It still ranks above :data:`DEFAULT_THEME`, and below a saved pick."""


def _environment_theme(app: App[Any]) -> str | None:
    """The first theme :data:`THEME_ENV` names that ``app`` offers, as Textual reads it: one
    name, or several separated by commas."""
    for name in os.environ.get(THEME_ENV, "").split(","):
        if name.strip() in app.available_themes:
            return name.strip()
    return None


def restore_theme(app: App[Any]) -> bool:
    """Apply the start theme to ``app``; ``True`` only when it is the autosaved one.

    The first of these that ``app`` offers: the theme saved in ``state.json``, the one
    ``TEXTUAL_THEME`` names (:data:`THEME_ENV`), then :data:`DEFAULT_THEME`. A name the
    running textual no longer ships is passed over rather than raised: a theme is a
    preference, and losing it costs a look, not the app.
    """
    saved = _load_saved_theme()
    if saved and saved in app.available_themes:
        app.theme = saved
        return True
    app.theme = _environment_theme(app) or DEFAULT_THEME
    return False


def theme_autosave(app: App[Any]) -> Autosave:
    """The theme's saver for ``app``: debounced and off the event loop, under the board's key.

    Every picker highlight is a theme change, at key autorepeat, and each save
    is a lock, a read, a write, an fsync and a rename. ``Autosave`` collapses a
    burst into one write on a worker thread and says a refusal once — the
    picker has already shown the theme applied, and silence would promise a
    memory the file has refused. Flush it at unmount: a pick inside the debounce
    before ``q`` is a preference the user expressed.

    The fleet UI and ``board -w`` both build it here. It reads nothing: its
    ``latest`` is consulted by nobody (whether the file already says so is
    ``update_state``'s to decide, under its lock), and reading the file for it
    was a second read at every start-up beside :func:`restore_theme`'s
    (review of the #167 fold, F8).
    """
    return Autosave(app, _THEME_KEY, what="the theme")
