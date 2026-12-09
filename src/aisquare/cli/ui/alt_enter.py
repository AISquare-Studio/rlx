"""Option+Enter reaches the app as alt+enter, never as the Enter that sends a prompt.

A terminal that does not speak the kitty keyboard protocol sends alt+enter as two bytes,
``ESC CR``: macOS Terminal.app's Option+Enter with its "Use Option as Meta key" on, iTerm2's
with Option as Esc+, and Alt+Enter on xterm, VTE and Windows Terminal. Textual's
``XTermParser`` has no entry for them. It waits out ``ESCAPE_DELAY`` for a longer sequence,
then reissues the two as keys, and the alt it would put on a letter is lost on a control
character, so the app read a plain ``enter``. In an agent's pane that was the Enter that
sends the prompt, where Claude Code reads ``ESC CR`` as its newline.

:func:`install` wraps ``XTermParser._sequence_to_key_events``, once per process, so that
``ESC CR`` is ``Key("alt+enter")`` with no character, the event a kitty-protocol terminal
makes of the same chord, and at once rather than after the delay. Every other sequence is
Textual's own. The pane sends it as ``M-Enter`` (``core.keys.translate``), which is
``ESC CR`` again, under the agent's own spelling (``AgentAdapter.key_spellings``: Codex's
``C-j``). A widget of the app's own with no alt+enter binding now does nothing with it,
as under a kitty-protocol terminal, where Enter alone submits. An Escape and then an Enter
typed within ``ESCAPE_DELAY`` reach the parser in one read as the same two bytes, so they
are alt+enter too: a new line in an agent's prompt, where they used to be a plain Enter
that sent it (the Escape was lost either way).

It leans on one private Textual name, ``XTermParser._sequence_to_key_events``, which
Textual's parse reads off the parser each time it starts. ``tests/test_alt_enter.py`` pins
its signature and the behaviour this corrects, and fails naming this module. Should the
name be missing, or no longer a generator, Textual's parser stays as it is: a Textual
release must never stop rlx from starting.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, TypeAlias

from textual import events

if TYPE_CHECKING:  # at run time only install() reaches it, inside its try
    from textual._xterm_parser import XTermParser

    SequenceToKeys: TypeAlias = Callable[[XTermParser, str, bool], Iterable[events.Key]]
    """The shape of ``XTermParser._sequence_to_key_events``: the parser, a sequence of code
    points, and whether an alt came before it; the key events it makes of them."""

ALT_ENTER = "\x1b\r"
"""What a terminal without the kitty keyboard protocol sends for alt+enter."""

WRAP_MARK = "_rlx_alt_enter_wraps"
"""The attribute :func:`install` sets on its wrapper: the method it wraps. Installing reads
it on whatever the method is now, so a method already wrapped is never wrapped again."""


def textual_sequence_to_key_events() -> SequenceToKeys | None:
    """Textual's own ``_sequence_to_key_events``, whether or not :func:`install` wrapped it;
    ``None`` when the name is gone."""
    try:
        from textual._xterm_parser import XTermParser
    except ImportError:
        return None
    current = getattr(XTermParser, "_sequence_to_key_events", None)
    wrapped: SequenceToKeys | None = getattr(current, WRAP_MARK, current)
    return wrapped


def install() -> bool:
    """Wrap ``XTermParser._sequence_to_key_events`` (:func:`_with_alt_enter`), once per
    process: whether it is wrapped. Idempotent, and a no-op on a Textual whose method has
    moved or stopped being a generator."""
    try:
        import textual._xterm_parser as xterm_parser

        current = xterm_parser.XTermParser._sequence_to_key_events
    except (ImportError, AttributeError):
        return False
    if getattr(current, WRAP_MARK, None) is not None:
        return True
    if not inspect.isgeneratorfunction(current):
        return False
    wrapped = _with_alt_enter(current)
    setattr(wrapped, WRAP_MARK, current)
    xterm_parser.XTermParser._sequence_to_key_events = wrapped  # type: ignore[method-assign, assignment]
    return True


def _with_alt_enter(textual: SequenceToKeys) -> SequenceToKeys:
    """``textual``'s method with :data:`ALT_ENTER` read as one ``alt+enter``."""

    def sequence_to_key_events(
        self: XTermParser, sequence: str, alt: bool = False
    ) -> Iterable[events.Key]:
        if sequence == ALT_ENTER:
            yield events.Key("alt+enter", None)
            return
        yield from textual(self, sequence, alt)

    return sequence_to_key_events
