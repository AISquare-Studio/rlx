"""``cli.ui.alt_enter``: alt+enter's ``ESC CR`` reaches the app as alt+enter, and an agent's
pane sends it as that agent's newline.

A terminal without the kitty keyboard protocol (macOS Terminal.app, whose Option+Enter is
``ESC CR`` once its "Use Option as Meta key" is on) sends alt+enter as those two bytes, and
Textual's own parser made a plain ``enter`` of them, after its ``ESCAPE_DELAY``: in an
agent's pane, the Enter that sends the prompt. The parser tests feed the bytes to Textual's
own ``XTermParser`` on a faked clock, as ``tests/test_keys.py`` does, and read what it emits
on the read itself and what only once the delay has passed.

The canary tests (``test_canary_*``) fail naming ``cli/ui/alt_enter.py`` when the private
method it wraps changes its shape, or when Textual starts reading ``ESC CR`` as alt+enter
itself: then the wrapper can go. The pane's own regression, from the bytes to tmux, is in
``tests/test_terminal_pane.py``.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable

import pytest
from textual import _parser, events
from textual._xterm_parser import XTermParser

from aisquare.cli.ui import alt_enter
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.keys import Translation, translate

Keys = list[tuple[str, str | None]]
Parse = Callable[[str], tuple[Keys, Keys]]

CANARY = "cli/ui/alt_enter.py wraps XTermParser._sequence_to_key_events: "


@pytest.fixture
def parse(monkeypatch: pytest.MonkeyPatch) -> Parse:
    """The keys the parser makes of a terminal's bytes, as ``(key, character)``: those it
    emits on the read itself, and those it emits only once the clock is past
    ``ESCAPE_DELAY`` (it is faked, and jumped after the feed)."""
    clock = [0.0]
    monkeypatch.setattr(_parser, "get_time", lambda: clock[0])

    def keys(tokens: list[object]) -> Keys:
        return [(t.key, t.character) for t in tokens if isinstance(t, events.Key)]

    def feed(sequence: str) -> tuple[Keys, Keys]:
        parser = XTermParser()
        at_once = keys(list(parser.feed(sequence)))
        clock[0] += 10.0
        return at_once, keys(list(parser.tick()))

    return feed


@pytest.fixture
def textuals_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """Textual's own method in place for one test, whatever this process installed. The
    method the process had is put back after it, over any install the test made, so no
    later test passes on an install it never made itself."""
    own = alt_enter.textual_sequence_to_key_events()
    assert own is not None
    monkeypatch.setattr(XTermParser, "_sequence_to_key_events", own)


@pytest.fixture
def installed(textuals_own: None) -> None:
    """The wrapper around Textual's own method, for this test only (``textuals_own``)."""
    assert alt_enter.install(), "Textual 8.2.8 has the method the wrapper needs"


@pytest.mark.usefixtures("textuals_own")
def test_canary_textuals_own_parser_reads_alt_enter_as_enter_after_the_delay(
    parse: Parse,
) -> None:
    """The defect: nothing on the read, then a plain Enter, the alt lost. Passing ``enter``
    with an alt is what Textual's parse would need to do itself; once it does, this fails
    and the wrapper can go."""
    assert parse(alt_enter.ALT_ENTER) == ([], [("enter", "\r")]), (
        CANARY + "Textual's own parse no longer reads ESC CR as a late plain Enter"
    )


def test_canary_the_wrapped_method_keeps_its_shape() -> None:
    own = alt_enter.textual_sequence_to_key_events()
    assert own is not None, CANARY + "the method is gone"
    assert inspect.isgeneratorfunction(own), CANARY + "the method is no longer a generator"
    parameters = inspect.signature(own).parameters
    assert list(parameters) == ["self", "sequence", "alt"], CANARY + str(parameters)
    assert parameters["alt"].default is False, CANARY + "alt has another default"


@pytest.mark.usefixtures("installed")
def test_alt_enter_is_alt_enter_on_the_read_itself(parse: Parse) -> None:
    """With no character, the event a kitty-protocol terminal makes of the same chord, and at
    once: no ``ESCAPE_DELAY`` before the agent sees it."""
    assert parse("\x1b\r") == ([("alt+enter", None)], [])
    assert parse("\x1b[13;3u") == ([("alt+enter", None)], []), "the kitty chord it matches"


@pytest.mark.usefixtures("installed")
@pytest.mark.parametrize(
    ("sequence", "at_once", "later"),
    [
        pytest.param("\r", [("enter", "\r")], [], id="Enter alone"),
        pytest.param("\n", [("ctrl+j", "\n")], [], id="ctrl+j"),
        pytest.param("\x1b", [], [("escape", "\x1b")], id="a lone Escape"),
        pytest.param("\x1bp", [], [("alt+p", "p")], id="alt+p"),
        pytest.param("\x1bb", [("ctrl+left", None)], [], id="Option+Left on Terminal.app"),
        pytest.param("\x1b\n", [], [("ctrl+j", "\n")], id="ESC LF"),
        pytest.param("\x1b\x7f", [("ctrl+w", None)], [], id="Option+Delete"),
        pytest.param(
            "\x1b\x1b\r", [("escape", "\x1b"), ("alt+enter", None)], [], id="Escape, alt+enter"
        ),
    ],
)
def test_every_other_sequence_is_textuals_own(
    parse: Parse, sequence: str, at_once: Keys, later: Keys
) -> None:
    assert parse(sequence) == (at_once, later)


@pytest.mark.usefixtures("textuals_own")
def test_install_wraps_once_and_keeps_textuals_method() -> None:
    own = alt_enter.textual_sequence_to_key_events()
    assert alt_enter.install() and alt_enter.install()
    current = XTermParser._sequence_to_key_events
    assert getattr(current, alt_enter.WRAP_MARK) is own, "wrapped once, around Textual's own"
    assert alt_enter.textual_sequence_to_key_events() is own


def test_a_textual_whose_method_is_no_generator_keeps_its_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def changed(self: XTermParser, sequence: str, alt: bool = False) -> list[events.Key]:
        return []

    monkeypatch.setattr(XTermParser, "_sequence_to_key_events", changed)
    assert not alt_enter.install()
    assert XTermParser._sequence_to_key_events is changed


@pytest.mark.usefixtures("textuals_own")
def test_an_asq_app_installs_it_before_its_driver_parses() -> None:
    """From Textual's own method, whatever an earlier test or app in this process installed,
    so only this app's own install can pass it."""
    from aisquare.cli.ui.clipboard import ClipboardApp

    assert getattr(XTermParser._sequence_to_key_events, alt_enter.WRAP_MARK, None) is None
    ClipboardApp()
    assert getattr(XTermParser._sequence_to_key_events, alt_enter.WRAP_MARK, None) is not None


@pytest.mark.usefixtures("installed")
@pytest.mark.parametrize(("agent", "newline"), [("claude-code", "M-Enter"), ("codex", "C-j")])
def test_option_enter_is_each_agents_newline_and_enter_alone_still_sends(
    parse: Parse, agent: str, newline: str
) -> None:
    """Claude Code reads ``ESC CR`` as its newline, so ``M-Enter`` goes as it is; Codex gets
    ``C-j``, its newline as measured (0.162.1). Enter alone is Enter to both, and ctrl+j
    their newline, on every tmux."""
    spellings = get_adapter(agent).key_spellings

    def sent(sequence: str, *, extended: bool = True) -> list[Translation | object]:
        at_once, later = parse(sequence)
        return [
            translate(key, character, printable=bool(character and character.isprintable()),
                      extended_keys=extended, spellings=spellings)
            for key, character in at_once + later
        ]  # fmt: skip

    for extended in (True, False):
        assert sent("\x1b\r", extended=extended) == [Translation("key", newline)]
        assert sent("\r", extended=extended) == [Translation("key", "Enter")]
        assert sent("\n", extended=extended) == [Translation("key", "C-j")]
