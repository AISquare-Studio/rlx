"""A slider: one number on a track, stepped by keys or set by a click (PS1).

Textual 8.2.8 has no slider, and App settings' *Power saver* needs two. This one is the app's
one slider, kept free of what any page puts in it, so the settings' component kit (SU1) can
take it as it is:

- ``minimum``, ``maximum`` and ``step`` bound it, and every value it holds is on a step inside
  them (a value given off a step is put on the nearest one);
- ``formatter`` says a value in words, drawn after the track (``25% · about 3.5 of 14 cores``),
  in a column as wide as the widest value it can say, so the track keeps its length as the
  words change; ``value_width`` widens that column, for sliders stacked one over another;
- ← and → step it, Home and End go to the ends, and a click on the track sets the value under
  the pointer;
- each change posts :class:`Slider.Changed`, as a ``Switch`` posts its own (a value set from
  code too: a page that shows what the file holds sets it inside ``prevent(Slider.Changed)``).

It is drawn as a ``Switch`` is, so it looks like the controls around it: a tall border in
``$border-blurred``, ``$border`` and a faint tint while it has the keyboard, on ``$surface``;
``compact``, one line with no border, as a compact ``Input`` or ``Select``, the tint and the
thumb's colour saying it has the keyboard.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual import events
from textual.binding import Binding, BindingType
from textual.message import Message
from textual.reactive import reactive
from textual.widget import Widget

FILL = "━"
"""The track up to the value."""
THUMB = "●"
"""The value's place on the track."""
REST = "─"
"""The track past the value."""
MIN_TRACK = 5
"""The fewest cells the track is drawn in, however narrow the slider: the value's words give
way first."""
GAP = 2
"""Cells between the track and the value's words."""


def _plain(value: int) -> str:
    return str(value)


class Slider(Widget, can_focus=True):
    """One whole number between ``minimum`` and ``maximum``, on a step of ``step``.

    ``formatter`` says a value (default: the number); ``value_width``, the fewest cells its
    words take (default: as many as the widest value in the range says)."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("left", "step(-1)", "Less", show=False),
        Binding("right", "step(1)", "More", show=False),
        Binding("home", "to_end(-1)", "Least", show=False),
        Binding("end", "to_end(1)", "Most", show=False),
    ]
    """
    | Key(s) | Description |
    | :- | :- |
    | left | One step less. |
    | right | One step more. |
    | home | The least it can be. |
    | end | The most it can be. |
    """

    COMPONENT_CLASSES: ClassVar[set[str]] = {
        "slider--fill",
        "slider--thumb",
        "slider--rest",
        "slider--value",
    }
    """
    | Class | Description |
    | :- | :- |
    | `slider--fill` | The track up to the value. |
    | `slider--thumb` | The value's mark on the track. |
    | `slider--rest` | The track past the value. |
    | `slider--value` | The value in words. |
    """

    ALLOW_SELECT = False

    DEFAULT_CSS = """
    Slider {
        border: tall $border-blurred;
        background: $surface;
        height: auto;
        width: 1fr;
        padding: 0 1;
        pointer: pointer;

        & > .slider--fill { color: $primary; }
        & > .slider--thumb { color: $primary; text-style: bold; }
        & > .slider--rest { color: $panel-lighten-2; }
        & > .slider--value { color: $foreground; }
        &:hover > .slider--thumb { color: $primary-lighten-1; }
        &:focus {
            border: tall $border;
            background-tint: $foreground 5%;
            & > .slider--thumb { color: $accent; }
        }
        &:disabled { opacity: 60%; }
        &.-textual-compact { border: none !important; padding: 0; }
        &:ansi {
            & > .slider--fill { color: ansi_blue; }
            & > .slider--thumb { color: ansi_bright_blue; }
            & > .slider--rest { color: ansi_bright_black; }
        }
    }
    """

    value: reactive[int] = reactive(0, init=False)
    """The value: on a step, inside the range."""

    compact: reactive[bool] = reactive(False, toggle_class="-textual-compact")
    """Drawn without its border, one line tall, as a compact ``Input`` or ``Select`` is: the
    faint tint and the thumb's colour then say it has the keyboard."""

    class Changed(Message):
        """The value moved: by a key, a click, or code that set it."""

        def __init__(self, slider: Slider, value: int) -> None:
            super().__init__()
            self.slider = slider
            self.value = value

        @property
        def control(self) -> Slider:
            """Alias for :attr:`slider`."""
            return self.slider

    def __init__(
        self,
        value: int,
        *,
        minimum: int,
        maximum: int,
        step: int = 1,
        formatter: Callable[[int], str] = _plain,
        value_width: int | None = None,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
        disabled: bool = False,
        tooltip: str | None = None,
        compact: bool = False,
    ) -> None:
        if step <= 0:
            raise ValueError(f"a slider's step is a positive number, not {step}")
        if maximum < minimum:
            raise ValueError(f"a slider's maximum ({maximum}) is under its minimum ({minimum})")
        super().__init__(name=name, id=id, classes=classes, disabled=disabled)
        self.minimum = minimum
        self.maximum = maximum
        self.step = step
        self.formatter = formatter
        self._value_width = value_width
        self.set_reactive(Slider.value, self.validate_value(value))
        if tooltip is not None:
            self.tooltip = tooltip
        self.compact = compact

    # --- the value ------------------------------------------------------------------------------

    @property
    def steps(self) -> int:
        """How many steps lie between the ends (none when they are one value)."""
        return (self.maximum - self.minimum) // self.step

    def validate_value(self, value: int) -> int:
        """``value`` on the nearest step, inside the range."""
        index = round((value - self.minimum) / self.step)
        return self.minimum + min(self.steps, max(0, index)) * self.step

    def watch_value(self, value: int) -> None:
        self.post_message(self.Changed(self, value))

    def action_step(self, by: int) -> None:
        """``by`` steps more (or less, below zero); at an end, it stays there."""
        self.value = self.validate_value(self.value + by * self.step)

    def action_to_end(self, end: int) -> None:
        """The least it can be (``end`` below zero), or the most."""
        self.value = self.maximum if end > 0 else self.minimum

    def set_formatter(
        self, formatter: Callable[[int], str], *, value_width: int | None = None
    ) -> None:
        """Say the value another way (the machine's size read, say), in a column at least
        ``value_width`` cells wide when given: drawn again at once."""
        self.formatter = formatter
        if value_width is not None:
            self._value_width = value_width
        self.refresh(layout=True)

    # --- drawing --------------------------------------------------------------------------------

    @property
    def value_width(self) -> int:
        """The cells the value's words are drawn in: the widest the range says, or more."""
        widest = max(
            cell_len(self.formatter(self.minimum + index * self.step))
            for index in range(self.steps + 1)
        )
        return max(widest, self._value_width or 0)

    def _track_width(self, width: int) -> int:
        """The track's cells in a content ``width``: what the value's words leave of it."""
        words = self.value_width
        return max(MIN_TRACK, width - words - GAP) if words else max(MIN_TRACK, width)

    def thumb_at(self, width: int) -> int:
        """The column of the value's mark on a track ``width`` cells long."""
        if self.steps == 0 or width <= 1:
            return 0
        index = (self.value - self.minimum) // self.step
        return round(index * (width - 1) / self.steps)

    def value_at(self, column: int, width: int) -> int:
        """The value under ``column`` of a track ``width`` cells long."""
        if self.steps == 0 or width <= 1:
            return self.minimum
        index = round(max(0, min(column, width - 1)) * self.steps / (width - 1))
        return self.minimum + index * self.step

    def get_content_width(self, container: object, viewport: object) -> int:
        return MIN_TRACK + GAP + self.value_width

    def get_content_height(self, container: object, viewport: object, width: int) -> int:
        return 1

    def render(self) -> Text:
        width = self.content_size.width or (MIN_TRACK + GAP + self.value_width)
        track = self._track_width(width)
        thumb = self.thumb_at(track)
        style = self.get_component_rich_style
        line = Text(no_wrap=True, overflow="ellipsis", end="")
        line.append(FILL * thumb, style("slider--fill"))
        line.append(THUMB, style("slider--thumb"))
        line.append(REST * (track - thumb - 1), style("slider--rest"))
        words = self.formatter(self.value)
        if words and width > track:
            room = width - track
            line.append(" " * GAP + words, style("slider--value"))
            line.truncate(track + room, overflow="ellipsis")
        return line

    # --- the mouse ------------------------------------------------------------------------------

    async def _on_click(self, event: events.Click) -> None:
        """A click on the track sets the value under it; on the words, nothing."""
        event.stop()
        offset = event.get_content_offset(self)
        if offset is None:
            return
        track = self._track_width(self.content_size.width)
        if offset.x >= track:
            return
        self.value = self.value_at(offset.x, track)
