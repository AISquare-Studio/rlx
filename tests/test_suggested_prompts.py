"""GS1: Claude Code's suggested next prompt is never read as the owner's unsent words.

Claude Code draws a suggestion for the next prompt in its empty input box, and hints there
(a command's argument hint, the queued-message hint during a turn), in a style of its own
after its prompt mark. With its escapes stripped (``tmux capture-pane -p``) it is text after
the prompt, and agents reading another agent's pane so took it for the owner's words, typed
and not sent: they held off typing, logged it as the owner's decision, called it tampering,
and told the owner to press Enter on it.

Measured on Claude Code 2.1.352 in a scratch tmux pane, its model a loopback stub, in each of
its themes (dark, light, dark-daltonized, light-daltonized, dark-ansi, light-ansi, and auto on
a dark and on a light terminal), at 256 colours and in truecolour, and in each permission
mode. The rows in ``tests/screens/claude_input_box_2_1_352.json`` are those captures
(:data:`CAPTURED`); the rows built here have their shapes, in this file's own words:

- its own text is dim (SGR 2) in the dark themes, and in the light ones in the colour of the
  footer's hint (``(shift+tab to cycle)``) with no SGR 2: ``38;5;240``, ``38;2;95;95;95``,
  ``90``. dark-ansi draws the hint itself dim and white;
- the suggestion alone: the mark, a no-break space, the cursor cell on its first letter, then
  the rest in that style; where no cursor is drawn (the manager's capture), the run alone;
- during a turn the mark is drawn in the hint colour (dim in dark-ansi), and the cursor cell
  can carry a colour change before its letter;
- typed text is in the default colour or a command's (``/compact``), and typing dismisses the
  suggestion;
- on a pane too narrow for it, one row cut with ``…``, its reset at the start of the next row;
- Enter alone, pressed once or twice, sends nothing and leaves it showing; Tab, Right, S-Right,
  C-Right, M-Right and M-f place it in the box as typed text; Esc leaves it; a bracketed paste
  replaces it;
- in a truecolour pane (``COLORTERM=truecolor``), a typed slash command is drawn in an RGB
  colour, whose ``38;2;…`` the dim reader took for SGR 2: the draft read as an empty box;
- a custom theme (``<config dir>/themes/<name>.json``) can give the hint colour to a command
  (``"inactive": "ansi256(153)"`` on dark): a typed ``/compact``, drawn in it while the cursor
  is at its end, read as Claude Code's suggestion, and rlx typed into it (round 2's review). The
  command is drawn in the default colour once the cursor leaves its end;
- only ``!`` changes the box's mark: Claude Code's shell mode, ``!`` in a colour of its own and
  ``! for shell mode`` under the box, a dim placeholder after a bare ``!``. A paste that starts
  with ``!`` into an empty box turns it into the shell mode; ``#``, ``&``, ``%``, ``$``, ``>``,
  ``*``, ``~``, ``/``, ``@``, ``:``, ``|`` and ``=`` stay text after the prompt; ``?`` opens its
  shortcuts under the box, which then reads as no box. rlx typed a tell into an owner's shell
  draft, and Claude Code ran the joined text as a command (round 2's tester);
- a light theme's mode row with a background shell running (``⏵⏵ auto mode on · 1 shell``, text
  in the box), or a coloured custom status line in manual mode (``⏸ manual mode on``), showed
  none of the hints the colour was learned from.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import experimental, harness, prompt_origin
from aisquare.core import program as prog
from aisquare.core.agent_adapters import DEFAULT_AGENT, claude_screen, get_adapter
from aisquare.core.agent_adapters.types import PaneText, screen_of
from aisquare.core.tmux import Capture, TmuxUnavailable
from aisquare.models import ProjectInfo
from aisquare.services import autostop, delivery, fleet_top, remote_actions, tmux_panes
from aisquare.services import fleet as fleet_service
from aisquare.services.captain import screen as captain_screen
from aisquare.services.fleet import NUDGE_TEXT
from tests import test_fleet_service as fleet_suite
from tests.test_delivery_guards import _deferred, _waiting
from tests.test_fleet_service import FakeTmux, _board_session, _coder

# The fleet suite's fixtures, bound here so pytest finds them for this module's tests.
tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
typed_first_lines = fleet_suite.typed_first_lines

MARK = "\u276f"
SAID = "run the tests again"
TOP_RULE = "\x1b[38;5;244m" + "─" * 49 + " coder-1 ─"
RULE = "\x1b[38;5;244m" + "─" * 60
FOOTER = "\x1b[39m  \x1b[38;5;220m⏵⏵ auto mode on\x1b[38;5;248m (shift+tab to cycle)\x1b[39m"
TURN_FOOTER = (
    "\x1b[39m  \x1b[38;5;220m⏵⏵ auto mode on"
    "\x1b[38;5;248m (shift+tab to cycle) · esc to interrupt\x1b[39m"
)
LIGHT_FOOTER = "\x1b[39m  \x1b[38;5;130m⏵⏵ auto mode on\x1b[38;5;240m (shift+tab to cycle)\x1b[39m"
#: A light theme's footer with no hint to learn its colour from (a mode line cut short).
LIGHT_FOOTER_NO_HINT = "\x1b[39m  \x1b[38;5;130m⏵⏵ auto mode on\x1b[39m"
DARK_ANSI_TURN_FOOTER = (
    "\x1b[39m  \x1b[93m⏵⏵ auto mode on"
    "\x1b[2m\x1b[37m (shift+tab to cycle) · esc to interrupt\x1b[0m"
)
ARG_HINT = "<optional custom summarization instructions>"
QUEUED = "Press up to edit queued messages"

#: The suggestion alone, the cursor cell on its first letter (2.1.352, the pane focused).
SUGGESTED = f"\x1b[39m{MARK}\xa0\x1b[7m{SAID[0]}\x1b[0;2m{SAID[1:]}\x1b[0m"
#: The suggestion alone with no cursor drawn: the shape the manager's capture had.
SUGGESTED_NO_CURSOR = f"\x1b[39m{MARK}\xa0\x1b[2m{SAID}\x1b[0m"
#: A pane too narrow for it: cut with an ellipsis, its reset on the rule's row.
SUGGESTED_NARROW = f"\x1b[39m{MARK}\xa0\x1b[7m{SAID[0]}\x1b[0;2m{SAID[1:10]}…"
NARROW_RULE = "\x1b[0m\x1b[38;5;244m" + "─" * 30
#: A light theme's suggestion: the footer hint's grey, no SGR 2.
LIGHT_SUGGESTED = f"\x1b[39m{MARK}\xa0\x1b[7m{SAID[0]}\x1b[0m\x1b[38;5;240m{SAID[1:]}\x1b[39m"
#: Typed text, the cursor after it: no SGR 2.
TYPED = f"\x1b[39m{MARK}\xa0ru\x1b[7m \x1b[0m"
#: Typed text with Claude Code's own text after it, dim, the cursor on its first letter.
TYPED_WITH_TAIL = f"\x1b[39m{MARK}\xa0ru\x1b[7mn\x1b[0;2m the tests again\x1b[0m"
#: The suggestion as `capture-pane -p` gives it: no escapes, nothing to tell it by.
STRIPPED = f"{MARK}\xa0{SAID}"
#: A typed slash command in a truecolour pane (2.1.352, COLORTERM=truecolor).
RGB_DRAFT = f"\x1b[39m{MARK}\xa0\x1b[38;2;177;185;249m/compact\x1b[39m now\x1b[7m \x1b[0m"
#: A typed command and its argument hint in the hint colour (dark: no SGR 2 either).
WITH_ARG_HINT = (
    f"\x1b[39m{MARK}\xa0\x1b[38;5;153m/compact\x1b[39m \x1b[7m \x1b[0m"
    f"\x1b[38;5;248m{ARG_HINT}\x1b[39m"
)
#: A custom theme whose hint colour is the command's (dark, ``"inactive": "ansi256(153)"``):
#: its mode row, and a typed command, the cursor at its end, drawn in that colour.
CUSTOM_FOOTER = "\x1b[39m  \x1b[38;5;220m⏵⏵ auto mode on\x1b[38;5;153m (shift+tab to cycle)\x1b[39m"
CUSTOM_COMMAND = f"\x1b[39m{MARK}\xa0\x1b[38;5;153m/compact\x1b[7m\x1b[39m \x1b[0m"
#: The cursor moved onto a typed command's last letter, its argument hint after it.
CURSOR_IN_COMMAND = f"\x1b[39m{MARK}\xa0/compac\x1b[7mt\x1b[0m\x1b[38;5;248m{ARG_HINT}\x1b[39m"
#: The cursor on the box's first cell in the hint colour's own place, typed text after the hint.
HINT_THEN_TYPED = f"\x1b[39m{MARK}\xa0\x1b[7mr\x1b[0m\x1b[38;5;248mun\x1b[39m now"
#: Claude Code's shell mode: its mark ``!`` in a colour of its own, and its footer.
SHELL_FOOTER = "\x1b[39m  \x1b[38;5;211m! for shell mode\x1b[39m"
SHELL_DRAFT = "\x1b[38;5;211m!\xa0\x1b[39mls -la"
#: A bare ``!``: nothing typed after it, its dim placeholder.
BARE_SHELL = '\x1b[38;5;211m!\xa0\x1b[7m\x1b[39mT\x1b[0;2mry "how do I log an error?"\x1b[0m'
#: During a turn: the mark grey, a colour change between the cursor and its letter.
QUEUED_HINT = f"\x1b[38;5;248m{MARK}\xa0\x1b[7m\x1b[39m{QUEUED[0]}\x1b[0;2m{QUEUED[1:]}\x1b[0m"
#: dark-ansi during a turn: the mark itself dim.
DARK_ANSI_TURN = f"\x1b[2m{MARK}\xa0\x1b[0;7m \x1b[0m"


def _screen(line: str, rule: str = RULE, footer: str = FOOTER) -> list[str]:
    """A Claude Code screen, ``line`` its input line."""
    return ["\x1b[38;5;231m⏺\x1b[39m done", "", TOP_RULE, line, rule, footer]


def _said(text: str) -> str:
    return f'(Claude Code suggests: "{text}", not typed)'


def _hinted(text: str) -> str:
    return f'(Claude Code\'s hint: "{text}", not typed)'


#: Each screen: what the box holds as typed, its input row as shown in plain text, and what
#: the reader says it could not tell.
SCREENS: dict[str, tuple[list[str], str, str, str | None]] = {
    "suggestion": (_screen(SUGGESTED), "", f"{MARK} {_said(SAID)}", None),
    "no cursor": (_screen(SUGGESTED_NO_CURSOR), "", f"{MARK} {_said(SAID)}", None),
    "narrow": (
        _screen(SUGGESTED_NARROW, NARROW_RULE),
        "",
        f"{MARK} {_said(SAID[:10] + '…')}",
        None,
    ),
    "light": (_screen(LIGHT_SUGGESTED, footer=LIGHT_FOOTER), "", f"{MARK} {_said(SAID)}", None),
    "typed": (_screen(TYPED), "ru", f"{MARK}\xa0ru", None),
    # The cursor after typed text, before a dim run: its letter is that run's first, Claude
    # Code's, a completion's (round 4; read as typed before, ``/com`` with the cursor on the
    # ``p`` of a dim ``act`` read ``/comp``).
    "typed + tail": (
        _screen(TYPED_WITH_TAIL),
        "ru",
        f"{MARK}\xa0ru {_hinted('n the tests again')}",
        None,
    ),
    # The hint colour where Claude Code's own text does not stand: typed, and said.
    "argument hint": (
        _screen(WITH_ARG_HINT),
        f"/compact {ARG_HINT}",
        f"{MARK}\xa0/compact  {ARG_HINT}",
        claude_screen.HINT_TYPED_SAID,
    ),
    "custom theme command": (
        _screen(CUSTOM_COMMAND, footer=CUSTOM_FOOTER),
        "/compact",
        f"{MARK}\xa0/compact",
        claude_screen.HINT_TYPED_SAID,
    ),
    "custom theme suggestion": (
        _screen(SUGGESTED, footer=CUSTOM_FOOTER),
        "",
        f"{MARK} {_said(SAID)}",
        None,
    ),
    "cursor in a command": (
        _screen(CURSOR_IN_COMMAND),
        f"/compact{ARG_HINT}",
        f"{MARK}\xa0/compact{ARG_HINT}",
        claude_screen.HINT_TYPED_SAID,
    ),
    "hint colour, then typed": (
        _screen(HINT_THEN_TYPED),
        "run now",
        f"{MARK}\xa0run now",
        claude_screen.HINT_TYPED_SAID,
    ),
    "stripped": (_screen(STRIPPED), SAID, STRIPPED, None),
    "rgb draft": (_screen(RGB_DRAFT), "/compact now", f"{MARK}\xa0/compact now", None),
    "light, no hint shown": (
        _screen(LIGHT_SUGGESTED, footer=LIGHT_FOOTER_NO_HINT),
        SAID,
        f"{MARK}\xa0{SAID}",
        claude_screen.NO_HINT_SAID,
    ),
    "queued, mid-turn": (
        _screen(QUEUED_HINT, footer=TURN_FOOTER),
        "",
        f"{MARK} {_hinted(QUEUED)}",
        None,
    ),
    "dark-ansi, mid-turn": (_screen(DARK_ANSI_TURN, footer=DARK_ANSI_TURN_FOOTER), "", MARK, None),
}
MID_TURN = ("queued, mid-turn", "dark-ansi, mid-turn")
AT_REST = [name for name in SCREENS if name not in MID_TURN]

_FIXTURE: dict[str, dict[str, Any]] = json.loads(
    (Path(__file__).parent / "screens" / "claude_input_box_2_1_352.json").read_text(
        encoding="utf-8"
    )
)
CAPTURED: dict[str, list[str]] = _FIXTURE["captures"]
"""Claude Code 2.1.352's own rows by ``<theme>/<state>`` (the module's docstring), from its
input box's top rule (two rows above it during a turn, where a spinner is read) to the end of
the screen, a dialog's last 24 rows (round 5: the transcript above it included): each rule cut
to 16 cells, each run of five or more spaces to four, and the kit's folder named
``/work/repo``; nothing else changed."""
SAME_AS: dict[str, str] = _FIXTURE["same_as"]
"""The captures that came out the same as one in :data:`CAPTURED`, and which."""


# --- the reader ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(SCREENS))
def test_the_box_reads_claude_codes_own_text_as_empty_and_typed_text_as_typed(name: str) -> None:
    """A suggestion or a hint is no draft, in a dark theme and a light one; typed text is, in
    any colour; text whose style was stripped, or drawn grey with no hint in the footer to learn
    the grey from, cannot be told from typed, and reads as typed: nothing types over it. The RGB
    draft read empty before (its ``38;2`` read as dim), and a tell or a nudge would have joined
    it; the light suggestion and the argument hint read as typed."""
    lines, typed, _, _ = SCREENS[name]
    assert claude_screen.composer_text(lines) == typed
    assert claude_screen.input_text(lines) == typed


@pytest.mark.parametrize("name", list(SCREENS))
def test_the_rows_in_plain_text_say_what_claude_code_drew_itself(name: str) -> None:
    """``shown_rows``: every row as ``capture-pane -p`` gives it, and the input row's own text
    written out as Claude Code's, a suggestion in an empty box at rest, a hint anywhere else,
    never as words after the prompt. One row per row; the mark is the box's, in whatever style
    a turn draws it; what cannot be told is shown as it came, and said."""
    lines, _, row, unread = SCREENS[name]
    shown = claude_screen.shown_rows(lines)
    assert len(shown.rows) == len(lines)
    assert shown.rows[3] == row
    assert shown.unread == unread
    plain = [claude_screen.PANE_ESCAPES.sub("", line).rstrip() for line in lines]
    assert shown.rows[:3] + shown.rows[4:] == plain[:3] + plain[4:], "only the input row changes"


def test_text_outside_the_box_is_left_as_it_is_and_no_box_is_said() -> None:
    """Claude Code draws more than its suggestion dim or grey (its spinner's words, a footer's
    hint): only the box's input rows are its own text's place. With no box drawn, the rows are
    shown as they are, and the reader says it found none."""
    lines = ["\x1b[2m✻ Worked for 3s\x1b[0m", TOP_RULE, TYPED, RULE, f"\x1b[2m{SAID}\x1b[0m"]
    assert claude_screen.shown_rows(lines) == PaneText(
        [
            "✻ Worked for 3s",
            *[claude_screen.PANE_ESCAPES.sub("", line).rstrip() for line in lines[1:]],
        ]
    )
    nothing = claude_screen.shown_rows(["no box", f"\x1b[2m{SAID}\x1b[0m"])
    assert nothing == PaneText(["no box", SAID], claude_screen.NO_BOX_SAID)


@pytest.mark.parametrize(
    ("params", "dim", "colour"),
    [
        ("2", True, None),
        ("0;2", True, None),
        ("22", False, None),
        ("", False, None),
        ("38;5;244", False, "38;5;244"),
        ("38;2;177;185;249", False, "38;2;177;185;249"),
        ("38;2;2;2;2", False, "38;2;2;2;2"),
        ("38;2;1;2;3;2", True, "38;2;1;2;3"),
        ("48;5;236;2", True, None),
        ("48;2;2;2;2", False, None),
        ("48;2;1;2;3;2", True, None),
        ("58;5;2", False, None),
        ("58;2;2;2;2;2", True, None),
        ("38:2::255:2:0", False, "38;2;255;2;0"),
        ("38:5:240", False, "38;5;240"),
        ("1;2", True, None),
        ("90", False, "90"),
        ("2;37", True, "37"),
        ("38;5;240;39", False, None),
    ],
)
def test_a_colour_is_read_as_one_and_never_as_dim(
    params: str, dim: bool, colour: str | None
) -> None:
    """A colour's own parameters (``38``, ``48`` and ``58``, each as ``5;n`` or ``2;r;g;b``, and
    the colon form) are skipped: read one by one, the ``2`` of an RGB colour set dim, and typed
    text drawn in one read as Claude Code's own words. The foreground is read as one spelling,
    for the hint colour to be matched by."""
    [run] = claude_screen._runs(f"\x1b[{params}mword")
    assert (run.text, run.dim, run.colour) == ("word", dim, colour)


SUGGESTION = "push it and open the PR once the gate passes"
"""The suggestion the stub model gave in every capture."""
CUT = "push it and open the PR once the …"
#: The suggestion as a 30-column pane cuts it (round 5).
CUT30 = "push it and open the PR onc…"
"""It, as a 36-column pane draws it."""
CUT33 = "push it and open the PR once t…"
"""It, as a 33-column pane draws it (round 6)."""
AGENT_BOX = "Message @general-purpose…"
"""The placeholder Claude Code draws in its box while a background agent's view is open."""
WRAPPED = "this is my own long draft that wraps over the rows of the box in a pane this short ok"
"""A draft of one line, wrapped over three rows of a 60-column box (round 7)."""
NEW_SESSION = "describe a task for a new session"
LONG_AGENT_BOX = "Message @security-and-code-r……"
"""A background agent's view whose type name is too long for the box: Claude Code cuts it with an
ellipsis of its own before the placeholder's (round 7's review)."""
SPACED_AGENT_BOX = "Message @Code Reviewer…"
"""A background agent's view whose type name has a space in it."""
DRAFT_FOR_AGENT = "my draft for the agent"
"""The placeholder in the box of Claude Code's agents screen (the left arrow on an empty box)."""
#: What was pasted into an empty box, and what 2.1.352 drew of it: an accent joined to its letter,
#: nothing for a character with no width, U+FFFD for one that sets a run's direction.
REDRAWN: dict[str, tuple[str, str]] = {
    "nfd": (
        "look at cafe\u0301 and nai\u0308ve, then u\u0308ber",
        "look at caf\u00e9 and na\u00efve, then \u00fcber",
    ),
    "hangul": (
        "\u1112\u1161\u11ab\u1100\u1173\u11af name",
        "\ud55c\uae00 name",
    ),
    "zwsp": ("a zero\u200bwidth space here", "a zerowidth space here"),
    "bom": ("a byte\ufeffmark", "a bytemark"),
    "bidi": (
        "an iso\u2068lated\u2069 run and \u202abidi\u202c",
        "an iso\ufffdlated\ufffd run and \ufffdbidi\ufffd",
    ),
}

#: Each captured state (the module's docstring): what the box holds as typed (``None``: no
#: box), how its own text reads (``suggests``, ``hint`` or nothing) and its words (``None``: a
#: fresh session's placeholder, which varies).
MEASURED: dict[str, tuple[str | None, str | None, str | None]] = {
    "fresh": ("", "suggests", None),
    "suggest": ("", "suggests", SUGGESTION),
    "after": ("", "suggests", SUGGESTION),
    "typed": ("ru", None, None),
    "typed-home": ("ru", None, None),
    "slash": ("/compact", None, None),
    # The argument hint, in the hint colour (dim in dark-ansi) where Claude Code's own text
    # does not stand at rest: typed, and said (round 2's review).
    "slash-space": (f"/compact {ARG_HINT}", None, None),
    "slash-home": (f"/compact{ARG_HINT}", None, None),
    "turn-empty": ("", None, None),
    "turn-queued": ("", "hint", QUEUED),
    "turn-typed": ("ab", None, None),
    "pasted": ("[Pasted text #1 +5 lines]", None, None),
    "at-typed": ("look at @stu", None, None),
    # Its shell mode: a draft, its mark kept (round 2's tester).
    "bang": ("! ls", None, None),
    # Round 3: a custom theme whose hint colour is the command's, a background shell's footer,
    # a coloured status line in manual mode.
    "cmd": ("/compact", None, None),
    "cmd-home": ("/compact", None, None),
    "cmd-left": ("/compact", None, None),
    "cmd-space": (f"/compact {ARG_HINT}", None, None),
    "cmd-arg": ("/compact keep it", None, None),
    "cmd-arg-home": ("/compact keep it", None, None),
    "suggest-cmd": ("/compact", None, None),
    "bg-idle": ("", "suggests", SUGGESTION),
    "bg-cmd": ("/compact", None, None),
    "bg-cmd-home": ("/compact", None, None),
    "bg-cmd-space": (f"/compact {ARG_HINT}", None, None),
    "bg-cmd-arg": ("/compact keep it", None, None),
    "bg-typed": ("hello there", None, None),
    "bg-mode2": ("", "suggests", SUGGESTION),
    "bg-mode2-cmd": ("/compact", None, None),
    "mode1": ("", "suggests", SUGGESTION),
    "mode2": ("", "suggests", SUGGESTION),
    "mode3": ("", "suggests", SUGGESTION),
    "mode4": ("", "suggests", SUGGESTION),
    "mode4-cmd": ("/compact", None, None),
    # Round 4: two and three background agents listed one a row under the box, a status line
    # of three and of four rows, a keyword in a custom theme's hint colour, the shortcuts panel.
    "two-idle": ("", "suggests", SUGGESTION),
    "two-typed": ("my own draft", None, None),
    "three-idle": ("", "suggests", SUGGESTION),
    "three-typed": ("my own draft", None, None),
    "three-cmd": ("/compact", None, None),
    "ultracode": ("ultracode", None, None),
    "ultracode-home": ("ultracode", None, None),
    "ultrathink": ("ultrathink", None, None),
    "ultrathink-home": ("ultrathink", None, None),
    "com": ("/com", None, None),
    "help": ("", "suggests", None),
    "help-paste": ("panel paste", None, None),
    # Round 5: a status line that prints a rule under the box, one that prints a box of its own
    # (both indented two columns, as Claude Code draws every status line), a one-word
    # suggestion, and a permission prompt, a question and the /model picker over a transcript.
    "rule-fresh": ("", "suggests", None),
    "rule-suggest": ("", "suggests", SUGGESTION),
    "rule-typed": ("my own draft", None, None),
    "rule-shell": ("! echo owner-shell-draft", None, None),
    "rule-bang": ("!", None, None),
    "fake-fresh": ("", "suggests", None),
    "fake-typed": ("my own draft", None, None),
    "commit": ("", "suggests", "commit"),
    "perm": (None, None, None),
    "ask": (None, None, None),
    "model": (None, None, None),
    # Round 4's review's screens. A session renamed in several words, and a message recalled
    # with Up: the top rule says so (`── two words ─`, `─── History 64/65 ──`).
    "renamed": ("", None, None),
    "renamed-suggest": ("", "suggests", SUGGESTION),
    "renamed-typed": ("my own draft", None, None),
    "renamed-shell": ("! echo owner-shell-draft", None, None),
    "history-after": ("", "suggests", SUGGESTION),
    "history-shell": ("! echo probe-history", None, None),
    "history-up2": ("hello again", None, None),
    "history-up3": ("hello", None, None),
    # Its shell mode completes a command from history, the rest dim after the cursor.
    "history-complete": ("! echo probe-h", "hint", "istory"),
    # Two background agents listed under the box, the list selected with Down (the prompt
    # mark before `⏺ main`, then before an agent's row): the mode row gives way to the list's
    # keys.
    "list-idle": ("", "suggests", SUGGESTION),
    "list-down1": ("", "suggests", SUGGESTION),
    "list-down2": ("", "suggests", SUGGESTION),
    "list-paste": ("pasted while listed", None, None),
    "list-escaped": ("pasted while listed", None, None),
    # A pane 9 rows high (the mode row cut off) and one 30 columns wide.
    "small-fresh": ("", "suggests", None),
    "small-suggest": ("", "suggests", SUGGESTION),
    "narrow-fresh": ("", "suggests", None),
    "narrow-suggest": ("", "suggests", CUT30),
    # The shortcuts panel `?` opens, and the first Ctrl+C (`ctrl+c again to exit`), each in
    # the mode row's place.
    "panel-fresh": ("", "suggests", None),
    "panel-help": ("", "suggests", None),
    "panel-help-suggest": ("", "suggests", SUGGESTION),
    "panel-ctrlc": ("", "suggests", SUGGESTION),
    "panel-ctrlc-later": ("", "suggests", SUGGESTION),
    # Round 5's review: a session name too long for the pane's top rule (`── reviewer bridge
    # lifecycle windows round five ─` at 49 columns, `────── tester-bridge-lifecycle1 ─` at 33,
    # and one cut short with no dash in front: ` a name that is much longer than the pane
    # allo… ─`); a draft quoting one of Claude Code's menus (its highlighted `1. Yes` on a row);
    # rlx's own paste, folded in a pane of 11 rows (two line breaks) and of 10 (one).
    "name-fresh": ("", "suggests", None),
    "name-suggest": ("", "suggests", SUGGESTION),
    "name-typed": ("my own draft", None, None),
    "name-shell": ("! echo owner-shell-draft", None, None),
    "menu-quoted": ("why does it ask this \u276f 1. Yes 2. No", None, None),
    "menu-first": ("\u276f 1. Yes 2. No which one is it", None, None),
    "chip-two": ("[Pasted text #1 +2 lines]", None, None),
    "chip-one": ("[Pasted text #1 +1 line]", None, None),
    # The keyword twice, in a theme whose hint colour is its colour: read as one word that is
    # none, at Home it read as Claude Code's own (round 5's review).
    "ultracode-twice": ("ultracode ultracode", None, None),
    "ultracode-twice-home": ("ultracode ultracode", None, None),
    # Round 5's full review: a draft typed with a menu-like row under it (Ctrl+J), and a shell
    # one; a background agent's view open (its box that agent's); the transcript view
    # (``ctrl+o``, no box); five lines pasted with CRLF (two breaks a line, measured).
    "menu-typed": ("why does rlx read this as a menu: \u276f 1. Yes", None, None),
    "menu-shell": ("! echo owner ran \u276f 1. Yes", None, None),
    "agents-picked": ("", "suggests", SUGGESTION),
    "agent-view": ("", "hint", AGENT_BOX),
    "agent-view-typed": ("my draft for the agent", None, None),
    "agent-view-cleared": ("", "hint", AGENT_BOX),
    "agent-view-left": ("", "hint", AGENT_BOX),
    "transcript": (None, None, None),
    "chip-crlf": ("[Pasted text #1 +8 lines]", None, None),
    # A draft whose row ends in a space and a dash, as a named top rule does: alone, and over
    # a menu-like row (round 6's mutants).
    "dash-end": ("my own draft \u2500", None, None),
    "dash-menu": ("why does this end in a dash \u2500 \u276f 1. Yes", None, None),
    # Round 6's review: screens only the menu guess names, each over a draft (a numbered reply
    # in the transcript view, the owner's numbered message running there, the owner's numbered
    # draft in an external editor), and the box back from the editor; a background agent's
    # view at 14 rows, at 13 (no list drawn) and at 10, and nine agents at 24 and 16 rows, the
    # list scrolled.
    "tx-list": (None, None, None),
    "tx-running": (None, None, None),
    "editor": (None, None, None),
    "editor-back": ("1. Fix the login flow 2. Add the tests", None, None),
    "agents-two": ("", "suggests", SUGGESTION),
    "short-main": ("", "suggests", SUGGESTION),
    "agent-view-short": ("", "hint", AGENT_BOX),
    "agent-view-short-typed": ("my draft for the agent", None, None),
    "agent-view-short10": ("", "hint", AGENT_BOX),
    "nine-main": ("", "suggests", SUGGESTION),
    "nine-picked": ("", "suggests", SUGGESTION),
    "nine-picked-low": ("", "suggests", SUGGESTION),
    "agent-view-nine": ("", "hint", AGENT_BOX),
    # reviewer-gs1's round 6 verdict: a pane of 10 rows or fewer cuts the box's bottom rule under
    # a draft of three rows (two at 9 and 8), and no box is found; a draft tall enough to scroll
    # its box, ending in a menu-like row, at 24 and 14 rows (:data:`TALL_READ`); the ? panel open
    # over the main box with agents running and over an agent's view.
    "short-rows3": (None, None, None),
    "short-rows2": (None, None, None),
    "short-wrap3": (WRAPPED, None, None),
    "short-wrap3-home": (WRAPPED, None, None),
    "short-wrap2": (None, None, None),
    "short-wrap2-home": (None, None, None),
    "agents-help": ("", "suggests", SUGGESTION),
    "agent-view-help": ("", "hint", AGENT_BOX),
    # tester-gs1's early note on round 7: Claude Code's agents screen (the left arrow on an empty
    # box), whose box starts a new session, empty, typed into and cleared, with background
    # agents and without; a search in the transcript view at 110, 80 and 49 columns, empty and
    # typed; a draft cut short at 10 and 9 rows whose last row holds a dialog's words.
    "agents-screen": ("", "hint", NEW_SESSION),
    "agents-screen-cleared": ("", "hint", NEW_SESSION),
    "agents-screen-bg": ("", "hint", NEW_SESSION),
    "agents-screen-typed": ("my new task", None, None),
    # At 36 and 30 columns: the mode row cut short at 30, the placeholder wrapped over two rows.
    "agents-screen-36-typed": ("my new task", None, None),
    "agents-screen-30-typed": ("my new task", None, None),
    "agents-screen-30": (NEW_SESSION, None, None),
    "tx-search": (None, None, None),
    "tx-search-typed": (None, None, None),
    "cut-confirm": (None, None, None),
    "cut-numbered": (None, None, None),
    # The tester's full verdict on round 7: an agent whose type name is long (dark) or has a
    # space (light; its own rows in MEASURED_SO), main and its view at 24, 13 and 33 columns,
    # empty and with a draft; a view opened while the agent ran, still open after it finished;
    # and two views whose screen says nothing of a view, a draft typed in each (NIT 6).
    "main-one-agent": ("", "suggests", SUGGESTION),
    "agent-view-named": ("", "hint", LONG_AGENT_BOX),
    "agent-view-named13": ("", "hint", LONG_AGENT_BOX),
    "agent-view-named13-typed": (DRAFT_FOR_AGENT, None, None),
    "agent-view-named33-typed": (DRAFT_FOR_AGENT, None, None),
    "agent-view-running13-typed": (DRAFT_FOR_AGENT, None, None),
    "agent-view-finished13": ("", "hint", LONG_AGENT_BOX),
    "agent-view-finished24": ("", "hint", LONG_AGENT_BOX),
    "unmarked-view-finished13-typed": (DRAFT_FOR_AGENT, None, None),
    "unmarked-view-running33x13-typed": (DRAFT_FOR_AGENT, None, None),
    # The round 8 verdicts. A box the pane cuts short, no bottom rule drawn: rlx's own tell right
    # after its paste (:data:`CUT_READ`), and a draft scrolled under a long session name, or
    # ending in a whole dialog's rows, at 11 and 10 rows.
    **dict.fromkeys(
        (
            *(f"cut-tell-{size}" for size in (120, 160, 240, 400)),
            "cut-words-380",
            *(f"{kind}-{rows}" for kind in ("named-cut", "dialog-cut") for rows in (11, 10)),
            "dialog-shellcut-11",
        ),
        (None, None, None),
    ),
    # The agents screen in manual mode and, at 30 columns, in accept edits, after "/", "@", "!"
    # and an Enter on a text too short; and "/" and "@" in the session's own box beside it.
    "agents-screen-slash": ("/", None, None),
    "agents-screen-at": ("look at @", None, None),
    "agents-screen-short": ("ab", None, None),
    "agents-screen-bang": ("!ls", None, None),
    "main-slash": ("/", None, None),
    "main-at": ("look at @", None, None),
    # Characters Claude Code draws otherwise than they were pasted (:data:`REDRAWN`).
    **{f"chars-{name}": (drawn, None, None) for name, (_, drawn) in REDRAWN.items()},
}
#: Captures that read otherwise, and why.
MEASURED_SO: dict[str, tuple[str | None, str | None, str | None]] = {
    # Plan mode drew no suggestion.
    "m-plan-light/suggest": ("", None, None),
    "m-plan-light/after": ("", None, None),
    # At rest the footer kept only the mode line, so a light theme's grey had no hint to be
    # learned from: read as typed, and said.
    "narrow36-light/after": (CUT, None, None),
    # dark-ansi draws the argument hint dim: Claude Code's wherever it stands.
    "dark-ansi/slash-space": ("/compact", "hint", ARG_HINT),
    "dark-ansi/slash-home": ("/compact", "hint", ARG_HINT),
    "custom-clash256/typed": ("hello there", None, None),
    "custom-clashhex/typed": ("hello there", None, None),
    "status-light/typed": ("hello there", None, None),
    # Round 4's review: in a light theme, with none of Claude Code's hints under the box to
    # learn its hint colour from (the list selected, a pane cut short or too narrow for them,
    # the shortcuts panel, `ctrl+c again to exit`), its own grey text reads as typed, and said.
    "history-light/history-complete": ("! echo probe-history", None, None),
    "list-light/list-down1": (SUGGESTION, None, None),
    "list-light/list-down2": (SUGGESTION, None, None),
    "small9-light/small-fresh": ('Try "how does <filepath> work?"', None, None),
    "small9-light/small-suggest": (SUGGESTION, None, None),
    "narrow30-light/narrow-fresh": ('Try "fix typecheck errors"', None, None),
    "narrow30-light/narrow-suggest": (CUT30, None, None),
    "panel-light/panel-help": ('Try "fix typecheck errors"', None, None),
    "panel-light/panel-help-suggest": (SUGGESTION, None, None),
    "panel-light/panel-ctrlc": (SUGGESTION, None, None),
    "status3-dark/typed": ("my own draft", None, None),
    "status4-dark/typed": ("my own draft", None, None),
    # A 33-column pane cuts the suggestion, and the light theme's hints under the box with it.
    "label33-dark/name-suggest": ("", "suggests", CUT33),
    "label33-light/name-fresh": ('Try "edit <filepath> to…"', None, None),
    "label33-light/name-suggest": (CUT33, None, None),
    # After /rename the box keeps no placeholder; at 30 columns as at 33.
    "rename120-dark/name-fresh": ("", None, None),
    "rename120-light/name-fresh": ("", None, None),
    "label30-dark/name-suggest": ("", "suggests", CUT30),
    "label30-light/name-fresh": ('Try "fix lint errors"', None, None),
    "label30-light/name-suggest": (CUT30, None, None),
    # The list selected, in a light theme: its hints give way to the list's keys.
    "agentview-light/agents-picked": (SUGGESTION, None, None),
    "agentview-light/agent-view": (AGENT_BOX, None, None),
    "view14-light/agent-view": (AGENT_BOX, None, None),
    "view13-light/agent-view-short": (AGENT_BOX, None, None),
    # The ? panel takes the hints from under the box.
    "help-light/agents-help": (SUGGESTION, None, None),
    "help-light/agent-view": (AGENT_BOX, None, None),
    "help-light/agent-view-help": (AGENT_BOX, None, None),
    "namespaced-light/agent-view-named": (SPACED_AGENT_BOX, None, None),
    "namespaced-light/agent-view-named13": (SPACED_AGENT_BOX, None, None),
    # In manual mode the agents screen's row holds none of the hints the colour is learned from.
    "agentsmanual-dark/agents-screen": (NEW_SESSION, None, None),
    "agentsmanual-light/agents-screen": (NEW_SESSION, None, None),
}
#: What the reader says it could not tell, by capture (``theme/state``) or by state; nothing
#: anywhere else.
UNREAD: dict[str, str] = {
    "narrow36-light/after": claude_screen.NO_HINT_SAID,
    **{
        key: claude_screen.NO_HINT_SAID
        for key in (
            "history-light/history-complete",
            "list-light/list-down1",
            "list-light/list-down2",
            "small9-light/small-fresh",
            "small9-light/small-suggest",
            "narrow30-light/narrow-fresh",
            "narrow30-light/narrow-suggest",
            "panel-light/panel-help",
            "panel-light/panel-help-suggest",
            "panel-light/panel-ctrlc",
            "label33-light/name-fresh",
            "label33-light/name-suggest",
            "label30-light/name-fresh",
            "label30-light/name-suggest",
            "agentview-light/agent-view",
            "view14-light/agent-view",
            "view13-light/agent-view-short",
            "help-light/agents-help",
            "help-light/agent-view",
            "help-light/agent-view-help",
            "namespaced-light/agent-view-named",
            "namespaced-light/agent-view-named13",
            # Its mode row cut short, no hint is left to learn the hint colour from.
            "agentsnarrow-dark/agents-screen-30",
            "agentsaccept30-dark/agents-screen-30",
            "agentsmanual-dark/agents-screen",
            "agentsmanual-light/agents-screen",
        )
    },
    # A coloured "/", and no row under the box.
    "agents-screen-slash": claude_screen.NO_HINT_SAID,
    "slash-space": claude_screen.HINT_TYPED_SAID,
    "slash-home": claude_screen.HINT_TYPED_SAID,
    "cmd-space": claude_screen.HINT_TYPED_SAID,
    "bg-cmd-space": claude_screen.HINT_TYPED_SAID,
    # The custom theme: a typed command drawn in the hint colour, the cursor at its end.
    "custom-clash256/cmd": claude_screen.HINT_TYPED_SAID,
    "custom-clash256/cmd-arg": claude_screen.HINT_TYPED_SAID,
    "custom-clash256/suggest-cmd": claude_screen.HINT_TYPED_SAID,
    "custom-clashhex/cmd": claude_screen.HINT_TYPED_SAID,
    "custom-clashhex/cmd-arg": claude_screen.HINT_TYPED_SAID,
    "custom-clashhex/suggest-cmd": claude_screen.HINT_TYPED_SAID,
    # Round 4: a keyword Claude Code colours as it is typed, in a theme whose hint colour is
    # its colour: typed at Home too, and said.
    "ultracode": claude_screen.HINT_TYPED_SAID,
    "ultracode-home": claude_screen.HINT_TYPED_SAID,
    "ultracode-twice": claude_screen.HINT_TYPED_SAID,
    "ultracode-twice-home": claude_screen.HINT_TYPED_SAID,
}
#: Rows drawn otherwise than the mark, a no-break space and the typed text: the cursor's own
#: cell after a typed space, no space before a hint the cursor left at Home, the shell's mark.
DRAWN: dict[str, str] = {
    "slash-space": f"{MARK}\xa0/compact  {ARG_HINT}",
    "cmd-space": f"{MARK}\xa0/compact  {ARG_HINT}",
    "bg-cmd-space": f"{MARK}\xa0/compact  {ARG_HINT}",
    "slash-home": f"{MARK}\xa0/compact{ARG_HINT}",
    "bang": "!\xa0ls",
    "rule-shell": "!\xa0echo owner-shell-draft",
    "rule-bang": "!",
    "renamed-shell": "!\xa0echo owner-shell-draft",
    "history-shell": "!\xa0echo probe-history",
    "history-complete": "!\xa0echo probe-history",
    "name-shell": "!\xa0echo owner-shell-draft",
    "menu-quoted": f"{MARK}\xa0why does it ask this",
    "menu-first": f"{MARK}\xa0 {MARK} 1. Yes",
    "menu-typed": f"{MARK}\xa0why does rlx read this as a menu:",
    "menu-shell": "!\xa0echo owner ran",
    "dash-menu": f"{MARK}\xa0why does this end in a dash \u2500",
    "editor-back": f"{MARK}\xa01. Fix the login flow",
    "short-wrap3": f"{MARK}\xa0this is my own long draft that wraps over the rows of",
    "short-wrap3-home": f"{MARK}\xa0this is my own long draft that wraps over the rows of",
    # The agents screen draws a plain space after its mark, where the session's box draws a
    # no-break one.
    "agents-screen-typed": f"{MARK} my new task",
    "agents-screen-36-typed": f"{MARK} my new task",
    "agents-screen-30-typed": f"{MARK} my new task",
    "agents-screen-30": f"{MARK} describe a task for a new",
    "agents-screen": f"{MARK} {NEW_SESSION}",
    "agents-screen-slash": f"{MARK} /",
    "agents-screen-at": f"{MARK} look at @",
    "agents-screen-short": f"{MARK} ab",
    "agents-screen-bang": f"{MARK} !ls",
}
SHELL_SAID = claude_screen.SHELL_REFUSED
#: Every mark 2.1.352 can draw at its box (``marks-dark``, the module's docstring): what the box
#: holds as typed (``None``: no box), its mark, and its row as shown.
MARKS: dict[str, tuple[str | None, str | None, str | None]] = {
    # A bare `!`: its placeholder, dim, written out as Claude Code's (in single quotes, as it
    # holds double ones).
    "key-bang": ("!", "!", "! (Claude Code's hint: 'Try \"how do I log an error?\"', not typed)"),
    **{
        f"key-{name}": (char, MARK, f"{MARK}\xa0{char}")
        for name, char in (
            ("hash", "#"),
            ("amp", "&"),
            ("percent", "%"),
            ("dollar", "$"),
            ("gt", ">"),
            ("star", "*"),
            ("tilde", "~"),
            ("slash", "/"),
            ("at", "@"),
            ("colon", ":"),
            ("pipe", "|"),
            ("equals", "="),
        )
    },
    # `?` opens the shortcuts under the box, empty: the box and its placeholder, read past them.
    "key-help": (
        "",
        MARK,
        f"{MARK} (Claude Code suggests: 'Try \"how do I log an error?\"', not typed)",
    ),
    "bang-text": ("! echo owner", "!", "!\xa0echo owner"),
    "paste-bang": ("! echo pasted", "!", "!\xa0echo pasted"),
    "bang-then-paste": ("! tell text", "!", "!\xa0tell text"),
    "paste-hash": ("# a note", MARK, f"{MARK}\xa0# a note"),
    "paste-space-bang": ("!echo spaced", MARK, f"{MARK}\xa0 !echo spaced"),
    "vim-normal": ("", MARK, MARK),
    "vim-normal-paste": ("pasted in normal", MARK, f"{MARK}\xa0pasted in normal"),
}


def _measured(key: str) -> tuple[str | None, str | None, str | None]:
    """What capture ``key`` reads as (:data:`MEASURED`, :data:`MEASURED_SO`, :data:`MARKS`): a
    36-column pane cuts the suggestion (:data:`CUT`)."""
    theme, state = key.split("/")
    if theme == "marks-dark":
        return MARKS[state][0], None, None
    typed, kind, words = MEASURED_SO.get(key) or MEASURED[state]
    if key.startswith("narrow36") and words == SUGGESTION:
        words = CUT
    return typed, kind, words


def _row_of(lines: list[str], shown: PaneText) -> str:
    """The input row of capture ``lines`` as shown: the one under the box's top rule, a rule in
    the first column (or a name that left it few dashes or none) with a mark in the first column
    under it (a status line's rules, under the box, are indented)."""
    plain = [claude_screen.PANE_ESCAPES.sub("", line) for line in lines]
    tops = [
        at
        for at, text in enumerate(plain[:-1])
        if (
            (claude_screen.RULE.match(text) and not text[:1].isspace())
            or claude_screen.NAMED_TOP.search(text)
        )
        and plain[at + 1][:1] in (MARK, "!")
    ]
    return shown.rows[tops[-1] + 1]


#: The tall and the scrolled drafts (rounds 5, 7 and 9), read by
#: :func:`test_a_tall_draft_is_read_at_every_width`.
TALL = sorted(
    key
    for key in CAPTURED
    if key.startswith("tall-")
    or key.split("/")[1].startswith(
        ("scrolled-menu", "named-draft-", "dialog-draft-", "dialog-shell-")
    )
)


@pytest.mark.parametrize(
    "key",
    sorted(key for key in CAPTURED if key not in TALL and not key.startswith(("marks-", "long"))),
)
def test_every_theme_and_mode_reads_as_measured(key: str) -> None:
    """Claude Code 2.1.352's own rows, in every theme it offers, at 256 colours and in
    truecolour, in every permission mode and in a narrow pane: its own text is never read as
    typed, typed text always is, and what it drew itself is written out as a suggestion at
    rest, a hint anywhere else. The light themes' grey read as typed before, the argument hint
    after ``/compact`` too, and a cursor with a colour change before its letter read as a typed
    letter. A custom theme whose hint colour is the command's read a typed ``/compact`` as
    Claude Code's own suggestion (round 2's review): typed now, wherever the cursor is."""
    lines = CAPTURED[key]
    typed, kind, words = _measured(key)
    assert claude_screen.composer_text(lines) == typed
    assert claude_screen.input_text(lines) == typed
    shown = claude_screen.shown_rows(lines)
    if typed is None:
        assert shown.unread == claude_screen.NO_BOX_SAID
        return
    state = key.split("/")[1]
    assert shown.unread == UNREAD.get(key, UNREAD.get(state) if kind is None else None)
    row = _row_of(lines, shown)
    if kind is None:
        assert row == DRAWN.get(state, f"{MARK}\xa0{typed}" if typed else MARK)
    elif kind == "hint" and typed.startswith("! "):
        assert row == f"!\xa0{typed[2:]} {_hinted(words or '')}"
    elif kind == "hint":
        assert row == (
            f"{MARK}\xa0{typed} {_hinted(words or '')}"
            if typed
            else f"{MARK} {_hinted(words or '')}"
        )
    elif words is None:
        assert row.startswith(f"{MARK} (Claude Code suggests: 'Try \""), row
        assert row.endswith("\"', not typed)"), row
    else:
        assert row == f"{MARK} {_said(words)}"


@pytest.mark.parametrize("state", sorted(MARKS))
def test_every_mark_claude_code_draws_at_its_box_reads_as_measured(
    state: str, tmux: FakeTmux, tmp_path: Path
) -> None:
    """Only ``!`` changes the box's mark (2.1.352): its shell mode, where typed words run as a
    shell command. It is read as the box, and what follows it as a draft, a bare ``!`` too; the
    box is no place for rlx's words (``box_unsafe``). Every other mark typed alone is text
    after the prompt; ``?`` opens the shortcuts under the empty box, which is read past them
    (round 4: read as no box before). The shell draft read as no box before, and a tell typed
    into it."""
    lines = CAPTURED[f"marks-dark/{state}"]
    typed, mark, row = MARKS[state]
    assert claude_screen.composer_text(lines) == typed
    assert claude_screen.box_mark(lines) == mark
    unsafe = {MARK: None, "!": SHELL_SAID, None: claude_screen.NO_BOX_REFUSED}[mark]
    assert claude_screen.box_unsafe(lines) == unsafe
    shown = claude_screen.shown_rows(lines)
    if typed is None:
        assert shown.unread == claude_screen.NO_BOX_SAID
    else:
        assert (_row_of(lines, shown), shown.unread) == (row, None)
    pane = _pane(tmux, tmp_path, lines)
    why = delivery.draft_guard(tmux, pane, quiet=5)
    assert why == ("a draft is in its input box" if typed else None)


def test_every_theme_was_measured() -> None:
    """Each theme 2.1.352 offers, auto on a dark and a light terminal, and each permission mode,
    is in :data:`CAPTURED`, its suggestion and its queued-message hint among the states; and
    round 3's: every mark at its box, a custom theme whose hint colour is the command's (in
    256 colours and as an RGB the pane draws in 256), a background shell's footer, and a
    coloured status line in manual mode."""
    every = {**{key: key for key in CAPTURED}, **SAME_AS}
    for twin, kept in SAME_AS.items():
        if twin in TALL_READ:
            assert kept in CAPTURED and TALL_READ[twin] == TALL_READ[kept], (twin, kept)
            continue
        assert kept in CAPTURED and _measured(twin) == _measured(kept), (twin, kept)
    themes = {key.split("/")[0] for key in every}
    assert {
        "dark-auto",
        "dark-true",
        "light-auto",
        "light-true",
        "dark-dalt",
        "dark-dalt-true",
        "light-dalt",
        "light-dalt-true",
        "dark-ansi",
        "light-ansi",
        "light-ansi-true",
        "autotheme-dark",
        "autotheme-light",
        "autotheme-light-true",
        "m-default-dark",
        "m-default-light",
        "m-plan-light",
        "m-edits-light",
        "m-bypass-light",
        "narrow50-light",
        "narrow36-light",
        "narrow36-dark",
        "marks-dark",
        "custom-clash256",
        "custom-clashhex",
        "bgshell-light",
        "status-light",
        "bgagents-light",
        "status3-dark",
        "status4-dark",
        "keyword-clash147",
        "keyword2-clash147",
        "rulestatus-dark",
        "rulestatus-light",
        "fakebox-dark",
        "commit-light",
        "commit-clash147",
        "commit-dark",
        "dialogs-dark",
        "tall-40",
        "tall-80",
        "tall-110",
        *(
            f"{kind}-{theme}"
            for kind in (
                "rename",
                "history",
                "list",
                "small9",
                "narrow30",
                "panel",
                "name49",
                "name49cut",
                "label33",
                "menudraft",
                "short11",
                "short10",
                "rename120",
                "label30",
                "menutyped",
                "agentview",
                "dashdraft",
                "short9",
                "short8",
                "scrolled24",
                "scrolled14",
                "help",
            )
            for theme in ("light", "dark")
        ),
        "transcript-dark",
        "crlf-dark",
        "menuguess-dark",
        "view14-light",
        "view14-dark",
        "view13-light",
        "view13-dark",
        "nine24-dark",
        "nine16-dark",
        "agents-dark",
        "agents-light",
        "agentsbg-dark",
        "search110-dark",
        "search80-dark",
        "search49-dark",
        "words10-dark",
        "words10-light",
        "words9-dark",
        "words9-light",
        "namelong-dark",
        "namespaced-light",
        "viewfin-dark",
        "view33-dark",
        "agentsnarrow-dark",
        "agentsmanual-dark",
        "agentsmanual-light",
        "agentsaccept30-dark",
        "nameddraft80-dark",
        "nameddraft49-dark",
        "nameddraft49-light",
        "dialogdraft-dark",
        "dialogdraft-light",
        "dialogshell-dark",
        "chars-dark",
    } <= themes
    for theme in ("dark-auto", "light-auto", "dark-ansi", "light-ansi", "light-dalt"):
        assert f"{theme}/suggest" in every and f"{theme}/turn-queued" in every, theme


@pytest.mark.parametrize(
    ("footer", "colours"),
    [
        (FOOTER, frozenset({"38;5;248"})),
        (LIGHT_FOOTER, frozenset({"38;5;240"})),
        (TURN_FOOTER, frozenset({"38;5;248"})),
        (
            "\x1b[39m  \x1b[38;5;240m⏸ manual mode on · ? for shortc…\x1b[39m",
            frozenset({"38;5;240"}),
        ),
        (
            "\x1b[39m  \x1b[38;5;130m⏵⏵ auto mode on\x1b[90m · ← for agents\x1b[39m",
            frozenset({"90"}),
        ),
        (DARK_ANSI_TURN_FOOTER, frozenset()),
        ("\x1b[39m  ⏵⏵ auto mode on (shift+tab to cycle)", frozenset()),
        # Not Claude Code's mode row: whatever it says, nothing is learned from it.
        ("\x1b[39m  \x1b[38;5;248mplain (shift+tab to cycle)", None),
        (LIGHT_FOOTER_NO_HINT, None),
        ("\x1b[39m  \x1b[38;5;163m! for shell mode\x1b[39m", None),
        # Round 3, measured: a background shell, at rest and with text in the box (its count in
        # a colour of its own), and manual mode alone under a custom status line.
        (
            "\x1b[39m  \x1b[38;5;130m⏵⏵ auto mode on\x1b[38;5;240m · \x1b[38;5;25m1 shell"
            "\x1b[38;5;240m · ↓ to manage\x1b[39m",
            frozenset({"38;5;240"}),
        ),
        (
            "\x1b[39m  \x1b[38;5;130m⏵⏵ auto mode on\x1b[38;5;240m · \x1b[38;5;25m1 shell\x1b[39m",
            frozenset({"38;5;240"}),
        ),
        ("\x1b[39m  \x1b[38;5;240m⏸ manual mode on\x1b[39m", frozenset({"38;5;240"})),
        # A custom status line's own text, on its own row: never learned, whatever it says.
        ("\x1b[39m  \x1b[34mready for agents\x1b[39m", None),
        ("\x1b[39m  \x1b[34m(shift+tab to cycle) · ↓ to manage\x1b[39m", None),
        ("\x1b[39m  \x1b[34m · \x1b[39m", None),
    ],
)
def test_the_hint_colour_is_learned_from_the_footer(
    footer: str, colours: frozenset[str] | None
) -> None:
    """The footer's own hints, read by their start (a narrow pane cuts them), give the colour
    Claude Code draws its own text in: never the mode's colour beside them, never a dim hint's
    colour (dark-ansi's white, read as dim already), never the default. ``None`` with no hint
    at all: then a grey in the box cannot be told, and is read as typed. Read off Claude Code's
    own mode row alone (``⏵⏵`` or ``⏸`` first): a custom status line's words teach nothing."""
    assert claude_screen._hint_colours([footer]) == colours


def test_a_status_line_beside_the_mode_row_teaches_nothing() -> None:
    """A coloured custom status line over the mode row (measured: blue ``ready for agents``,
    whose words a hint's pattern knows): only the mode row's grey is learned."""
    status = "\x1b[39m  \x1b[34mready for agents\x1b[39m"
    manual = "\x1b[39m  \x1b[38;5;240m⏸ manual mode on\x1b[39m"
    assert claude_screen._hint_colours([status, manual]) == frozenset({"38;5;240"})


def test_colour_alone_never_makes_text_in_the_box_claude_codes() -> None:
    """Round 2's review: with a custom theme whose hint colour is the command's, a typed
    ``/compact`` read as Claude Code's suggestion, and rlx typed into the draft. A run in the
    hint colour is Claude Code's only where its own text stands at rest: the cursor, plain, on
    the box's first cell, and every run after it dim or in the hint colour. Anything else is
    typed, and said."""
    for line in (CUSTOM_COMMAND, CURSOR_IN_COMMAND, HINT_THEN_TYPED, WITH_ARG_HINT):
        lines = _screen(line, footer=CUSTOM_FOOTER if line == CUSTOM_COMMAND else FOOTER)
        assert claude_screen.composer_text(lines), line
        assert claude_screen.shown_rows(lines).unread == claude_screen.HINT_TYPED_SAID, line
    # The cursor's letter is Claude Code's only on the box's first cell, nothing typed before.
    assert (claude_screen.composer_text(_screen(CURSOR_IN_COMMAND)) or "").startswith("/compact")
    # At rest, the custom theme's suggestion in its hint colour is Claude Code's.
    at_rest = f"\x1b[39m{MARK}\xa0\x1b[7m{SAID[0]}\x1b[0m\x1b[38;5;153m{SAID[1:]}\x1b[39m"
    assert claude_screen.composer_text(_screen(at_rest, footer=CUSTOM_FOOTER)) == ""


# --- where rlx types nothing: Claude Code's shell mode, a mark it does not know, no box -----------

#: Each screen whose box is no place for rlx's words, and what rlx says of it.
UNSAFE: dict[str, tuple[list[str], str]] = {
    "shell draft": ([TOP_RULE, SHELL_DRAFT, RULE, SHELL_FOOTER], SHELL_SAID),
    "bare shell": ([TOP_RULE, BARE_SHELL, RULE, SHELL_FOOTER], SHELL_SAID),
    "unknown mark": (
        [TOP_RULE, "\x1b[39m%\xa0probe", RULE, FOOTER],
        claude_screen.MARK_REFUSED.format("%"),
    ),
    "no box": (["\x1b[38;5;231m⏺\x1b[39m done", "", "working on it"], claude_screen.NO_BOX_REFUSED),
}


def test_the_box_says_where_typed_words_would_go() -> None:
    """``box_unsafe``, which every path that types into a Claude Code pane asks: Claude Code's
    own prompt, empty or not, is safe to read on (its draft guard decides); its shell mode, a
    mark no reader knows, and a screen with no box are not, each said as it is."""
    assert "shell mode" in SHELL_SAID
    for lines, said in UNSAFE.values():
        assert claude_screen.box_unsafe(lines) == said
    for line in (SUGGESTED, TYPED, LIGHT_SUGGESTED, CUSTOM_COMMAND):
        assert claude_screen.box_unsafe(_screen(line)) is None
    assert claude_screen.box_mark(_screen(TYPED)) == MARK
    assert claude_screen.box_mark(UNSAFE["no box"][0]) is None


def test_codexs_composer_is_never_read_as_claude_codes_box() -> None:
    """Codex draws its composer between two rules too, its mark U+203A: Claude Code's reader
    reads no draft there (only Claude Code's own marks are its box), and the captain asks the
    pane's own agent's reader, which for Codex says nothing (``AgentScreen.unsafe_on_screen``)."""
    lines = ["", TOP_RULE, "\u203a write the tests", RULE, "  gpt-5 high · 100% left"]
    assert claude_screen.composer_text(lines) is None
    codex = SimpleNamespace(agent="codex")
    assert captain_screen.input_unsafe(codex, lines) is None  # type: ignore[arg-type]
    claude = SimpleNamespace(agent=None)
    assert captain_screen.input_unsafe(claude, lines) == claude_screen.MARK_REFUSED.format("\u203a")  # type: ignore[arg-type]
    assert screen_of(get_adapter(DEFAULT_AGENT)).unsafe_on_screen is claude_screen.box_unsafe


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("!ls -la", True),
        ("!", True),
        (" !ls", False),
        ("run it !", False),
        ("", False),
        ("\u200b!ls", True),
        ("\u3164\ufeff!ls", True),
        ("\u200b !ls", False),
    ],
)
def test_a_text_that_starts_with_a_bang_is_never_typed(text: str, refused: bool) -> None:
    """Pasted into Claude Code's empty box, a text that starts with ``!`` turns it into its
    shell mode (measured: ``! echo pasted``), and its Enter would run it as a command. With a
    character of no width before it, 2.1.358 takes it for a prompt; it is refused all the same."""
    assert (claude_screen.text_unsafe(text) == claude_screen.SHELL_TEXT_REFUSED) is refused
    assert refused or claude_screen.text_unsafe(text) is None


def test_claude_codes_screen_shows_its_own_text_and_the_captain_asks_it() -> None:
    """The adapter declares the reader (``AgentScreen.shown_on_screen``), and the captain's
    pane reads go through it by the pane's own agent."""
    read = screen_of(get_adapter(DEFAULT_AGENT))
    assert read.shown_on_screen is claude_screen.shown_rows
    agent = SimpleNamespace(agent=None)  # a record from before adapters: Claude Code
    shown = captain_screen.pane_as_text(agent, _screen(SUGGESTED))  # type: ignore[arg-type]
    assert shown.rows[3] == f"{MARK} {_said(SAID)}"
    unknown = SimpleNamespace(agent="no-such-agent")
    plain = captain_screen.pane_as_text(unknown, _screen(SUGGESTED))  # type: ignore[arg-type]
    assert plain == PaneText([*plain.rows[:3], f"{MARK}\xa0{SAID}", *plain.rows[4:]])


# --- every reader of the input line --------------------------------------------------------------


def _pane(tmux: FakeTmux, tmp_path: Path, lines: list[str]) -> str:
    window = tmux.spawn_window("asq-t", name="coder-1", cwd=tmp_path, command=["c"])
    tmux.set_command(window.pane_id, "claude")
    tmux.screens[window.pane_id] = lines
    return window.pane_id


@pytest.mark.parametrize(
    "key",
    sorted(
        key
        for key in CAPTURED
        if key not in TALL and not key.startswith("long") and _measured(key)[0] is not None
    ),
)
def test_the_draft_guard_reads_every_real_capture_as_measured(
    key: str, tmux: FakeTmux, tmp_path: Path
) -> None:
    """The same, over Claude Code's own rows in every theme: an agent showing only its
    placeholder or suggestion, a fresh light-theme one too, takes a tell; a draft never does."""
    pane = _pane(tmux, tmp_path, CAPTURED[key])
    why = delivery.draft_guard(tmux, pane, quiet=5)
    assert why == ("a draft is in its input box" if _measured(key)[0] else None)


@pytest.mark.parametrize("name", list(SCREENS))
def test_the_draft_guard_types_over_a_suggestion_and_never_over_a_draft(
    name: str, tmux: FakeTmux, tmp_path: Path
) -> None:
    """``delivery.draft_guard``, which every tell, nudge, first message and the phone's typing
    ask first."""
    lines, typed, _, _ = SCREENS[name]
    pane = _pane(tmux, tmp_path, lines)
    why = delivery.draft_guard(tmux, pane, quiet=5)
    assert why == ("a draft is in its input box" if typed else None)


@pytest.mark.parametrize(
    "name", ["suggestion", "no cursor", "light", "stripped", "rgb draft", "light, no hint shown"]
)
def test_the_managers_nudge_goes_in_over_a_suggestion_and_waits_at_a_draft(
    name: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The nudge, typed by rlx itself (``deliver_typed``): over a suggestion it is pasted, which
    replaces the suggestion; at a draft, nothing is typed and it waits."""
    lines, typed, _, _ = SCREENS[name]
    manager = _waiting(tmux, project)
    tmux.screens[manager.pane_id] = lines

    went = fleet_service.nudge_manager(project.id, reason="task_done")

    if typed:
        assert went is False and tmux.typed == [], "the draft is intact"
        assert _deferred(manager) is not None
    else:
        assert went is True
        assert (manager.pane_id, "paste", NUDGE_TEXT) in tmux.typed


@pytest.mark.parametrize("name", AT_REST)
def test_an_auto_stop_and_a_quiet_compaction_read_the_box_the_same_way(
    name: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """``autostop.pane_refusal``, the last look before a worker is stopped, and
    ``fleet.quiet_prompt_refusal``, before ``/compact`` is typed: a suggestion is an empty box,
    a draft is never stopped with its agent nor joined by a command."""
    lines, typed, _, _ = SCREENS[name]
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = lines
    expected = "a draft is in its input box" if typed else None

    assert autostop.pane_refusal(agent) == expected
    assert fleet_service.quiet_prompt_refusal(agent) == expected


class _AdoptServer:
    """What ``tmux_panes._refuse_unless_at_its_prompt`` asks of a server: its screen, and its
    socket for the typing lease."""

    socket = "gs1"

    def __init__(self, lines: list[str]) -> None:
        self.lines = lines

    def capture(self, pane_id: str) -> SimpleNamespace:
        return SimpleNamespace(lines=list(self.lines))

    def socket_path(self) -> Path:
        raise TmuxUnavailable("no socket here")


@pytest.mark.parametrize("name", AT_REST)
def test_adopt_quits_an_agent_at_a_suggestion_and_refuses_at_a_draft(name: str) -> None:
    """``Adopt`` types the agent's exit command and its Enter: never into a draft, which the
    command would join."""
    lines, typed, _, _ = SCREENS[name]
    pane = SimpleNamespace(pane_id="%9", where="window 1 of main")
    plan = SimpleNamespace(conversation=SimpleNamespace(agent=DEFAULT_AGENT))
    refuse = tmux_panes._refuse_unless_at_its_prompt
    if typed:
        with pytest.raises(tmux_panes.PaneRefused, match="shows a draft"):
            refuse(pane, plan, _AdoptServer(lines))  # type: ignore[arg-type]
    else:
        refuse(pane, plan, _AdoptServer(lines))  # type: ignore[arg-type]


def _waiting_coder(tmux: FakeTmux, project: ProjectInfo, lines: list[str]) -> Any:
    """coder-1, waiting on the board, Claude Code in its pane showing ``lines``."""
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = lines
    return agent


@pytest.mark.parametrize("name", list(UNSAFE))
def test_a_tell_types_nothing_where_the_box_is_no_place_for_words(
    name: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Round 2's tester: ``fleet tell`` typed into the owner's shell-mode draft, and Claude Code
    ran the joined text as a shell command. At a shell box, bare or not, a mark no reader
    knows, or a screen whose box rlx cannot find, nothing is typed, the words say why (never
    "nothing types over", which is a draft's), and the message waits on the board."""
    lines, said = UNSAFE[name]
    agent = _waiting_coder(tmux, project, lines)

    told = fleet_service.tell(project, agent.label, "please rebase")

    assert not told.delivered and tmux.typed == []
    assert told.how.startswith(said), told.how
    assert "nothing types over" not in told.how and "board note" in told.how


def test_a_tell_that_starts_with_a_bang_is_never_typed(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Pasted into the empty box, it would turn it into Claude Code's shell mode, and its Enter
    run it: filed as a note instead, for which the agent is woken by rlx's own line (NW1)."""
    agent = _waiting_coder(tmux, project, _screen(f"\x1b[39m{MARK}\xa0\x1b[7m \x1b[0m"))

    told = fleet_service.tell(project, agent.label, "!rm -rf build")

    assert not told.delivered
    assert tmux.typed == [
        (agent.pane_id, "paste", fleet_service.NUDGE_TEXT),
        (agent.pane_id, "key", "Enter"),
    ]
    assert told.how.startswith(claude_screen.SHELL_TEXT_REFUSED), told.how


@pytest.mark.parametrize("name", list(UNSAFE))
def test_the_managers_nudge_waits_where_the_box_is_no_place_for_words(
    name: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The nudge, typed by rlx itself: held back, as at a draft, and retried later."""
    lines, _ = UNSAFE[name]
    manager = _waiting(tmux, project)
    tmux.screens[manager.pane_id] = lines

    went = fleet_service.nudge_manager(project.id, reason="task_done")

    assert went is False and tmux.typed == []
    assert _deferred(manager) is not None


@pytest.mark.parametrize("name", list(UNSAFE))
def test_compact_auto_stop_and_adopt_refuse_where_the_box_is_no_place_for_words(
    name: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The quiet ``/compact`` (``quiet_prompt_refusal``, then ``type_line``), the auto-stop's
    last look and Adopt each refuse, in the same words, and type nothing."""
    lines, said = UNSAFE[name]
    agent = _waiting_coder(tmux, project, lines)

    assert fleet_service.quiet_prompt_refusal(agent) == said
    assert autostop.pane_refusal(agent) == said
    done = fleet_service.type_line(agent, "/compact", acked=lambda: False)
    assert (done.refused, done.unsafe, done.told.typed) == (said, True, "no")
    assert tmux.typed == []
    pane = SimpleNamespace(pane_id="%9", where="window 1 of main")
    plan = SimpleNamespace(conversation=SimpleNamespace(agent=DEFAULT_AGENT))
    with pytest.raises(tmux_panes.PaneRefused, match=re.escape(said)):
        tmux_panes._refuse_unless_at_its_prompt(pane, plan, _AdoptServer(lines))  # type: ignore[arg-type]


def test_a_spawns_prompt_waits_for_a_box_it_can_find(
    tmux: FakeTmux,
    typed_first_lines: FakeTmux,
    clock: fleet_suite.FakeClock,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A typed first prompt, the agent up but no box drawn by the end of the wait: not typed
    (it was before, "prompt typed anyway"), and the receipt says how to send it."""
    original = tmux.pane_facts

    def up(pane_id: str) -> Any:
        tmux.set_command(pane_id, "claude")
        tmux.screens[pane_id] = ["\x1b[38;5;231m⏺\x1b[39m done", "", "working on it"]
        return original(pane_id)

    monkeypatch.setattr(tmux, "pane_facts", up)
    monkeypatch.setenv("AISQUARE_TEAM", "0")

    receipt = fleet_service.spawn(project, "coder", worktree=False, prompt="start on it")

    assert receipt.prompt_typed == "no" and tmux.typed == []
    [said] = receipt.failures
    assert "did not draw its input box" in said and "NOT typed" in said, said


def test_a_spawns_prompt_that_starts_with_a_bang_is_never_typed(
    tmux: FakeTmux,
    typed_first_lines: FakeTmux,
    clock: fleet_suite.FakeClock,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Up at its box, or not up yet (the line would wait in its pty for Claude Code to read):
    either way a prompt that starts with ``!`` is not typed."""
    monkeypatch.setenv("AISQUARE_TEAM", "0")
    original = tmux.pane_facts

    def up(pane_id: str) -> Any:
        tmux.set_command(pane_id, "claude")
        return original(pane_id)

    monkeypatch.setattr(tmux, "pane_facts", up)
    at_its_box = fleet_service.spawn(project, "coder", worktree=False, prompt="!make")
    monkeypatch.setattr(tmux, "pane_facts", original)
    not_up = fleet_service.spawn(project, "coder", worktree=False, prompt="!make")

    assert tmux.typed == []
    for receipt in (at_its_box, not_up):
        assert receipt.prompt_typed == "no"
        assert any(claude_screen.SHELL_TEXT_REFUSED in said for said in receipt.failures), receipt


# --- round 4: a box under any number of rows; the stop; a completion; a coloured word -------------

#: The captures with more rows under the box than the three a footer was bounded by (round 3's
#: review): two and three background agents listed one a row, a status line of three and of four.
UNDER_MANY = sorted(
    key
    for key in CAPTURED
    if key.startswith(("bgagents-light/", "status3-dark/", "status4-dark/"))
    or (
        key.startswith(("rulestatus-", "fakebox-"))
        and key.split("/")[1] not in ("rule-shell", "rule-bang")
    )
)


@pytest.mark.parametrize("key", UNDER_MANY)
def test_the_box_is_found_whatever_sits_under_it(key: str) -> None:
    """Round 3's review: with two background agents (the mode row, ``⏺ main``, one row each) or
    a status line of three rows, the box was read as none, and rlx typed no tell, nudge or
    first prompt where rc did. Round 4's: a status line that prints a rule under the box hid
    it the same way, and one that prints a box of its own was read for it. Found, its draft
    read, its agents counted (AS1 keeps an agent whose background agents run)."""
    lines = CAPTURED[key]
    assert claude_screen.box_mark(lines) == MARK
    assert claude_screen.box_unsafe(lines) is None
    assert claude_screen.box_idle(lines)
    running = {"two": ["2 background agents"], "three": ["3 background agents"]}
    state = key.split("/")[1]
    assert claude_screen.background_tasks(lines) == running.get(state.split("-")[0], [])


@pytest.mark.parametrize(
    "key", sorted(key for key in CAPTURED if key.startswith(("list-", "agentview-")))
)
def test_background_agents_are_counted_while_their_list_is_selected(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Round 4's review: Down from the box selects the list of background agents, and draws the
    prompt mark before ``⏺ main`` (then before an agent's row) where its indent stood. Unread,
    two running agents counted as none, and power saver and auto-stop would read the agent as
    idle and stop it with their work. Counted however the list is drawn, selected or not, a draft in
    the box or not, and with one agent's view open (round 5's review: the head drawn ``◯ main``
    counted none, and power saver read the agent as idle)."""
    lines = CAPTURED[key]
    assert claude_screen.background_tasks(lines) == ["2 background agents"]
    why = fleet_top.own_work_running(_coder(project), root=None, table=None, lines=lines)
    assert why == "its screen shows 2 background agents running"


@pytest.mark.parametrize(
    "row",
    [
        f"{MARK} \u23fa main",
        "  \u23fa main",
        "\u23fa main",
        "  \u25ef main",
        f"{MARK} \u25ef main",
        "  \u23fa main" + " " * 82 + "\u2191 4 more",
        "  \u25ef main" + " " * 82 + "\u2191 1 more  ",
    ],
)
def test_the_list_head_is_read_selected_or_not(row: str) -> None:
    """The head of the list, as each capture draws it, and only it: a selected agent's own row
    is not its head. ``◯ main`` is the head while one agent's view is open. A list longer than
    the pane leaves room for is scrolled, and its head says how many agents sit above the rows
    shown (round 6's review: read as no head, they counted none)."""
    head = claude_screen.AGENT_LIST.match(row)
    assert head
    assert head.group(2) == (row.split("\u2191 ")[1].split()[0] if "\u2191" in row else None)
    assert not claude_screen.AGENT_LIST.match(f"{MARK} \u25ef general-purpose  probe agent 0")
    assert not claude_screen.AGENT_LIST.match(f"{MARK} \u23fa general-purpose  probe agent 0")


#: How many background agents each of round 7's captures counts (round 6's review): the
#: list's head says how many sit above the rows shown once it scrolls; a pane of 13 rows or
#: fewer draws no list, and the row over the box says how many it waits for; in a view the pane
#: may cut the list to its head or draw none, and the agent shown counts at least.
COUNTED = {
    **{f"view14-{theme}/agents-two": 2 for theme in ("dark", "light")},
    **{f"view14-{theme}/agent-view": 1 for theme in ("dark", "light")},
    **{f"view13-{theme}/short-main": 2 for theme in ("dark", "light")},
    **{
        f"view13-{theme}/agent-view-short{shape}": 1
        for theme in ("dark", "light")
        for shape in ("", "-typed", "10")
    },
    **{
        f"nine{rows}-dark/nine-{state}": 9
        for rows in (24, 16)
        for state in ("main", "picked", "picked-low")
    },
    "nine24-dark/agent-view-nine": 9,
    "nine16-dark/agent-view-nine": 2,
    **{f"help-{theme}/agents-help": 2 for theme in ("dark", "light")},
    **{f"help-{theme}/agent-view": 2 for theme in ("dark", "light")},
    **{f"help-{theme}/agent-view-help": 1 for theme in ("dark", "light")},
    # The tester's full verdict on round 7: one agent, its type name long or with a space; its
    # view open while it runs and after it finished (the view counts the agent it shows).
    **{
        f"{folder}/{state}": 1
        for folder in ("namelong-dark", "namespaced-light")
        for state in (
            "main-one-agent",
            "agent-view-named",
            "agent-view-named13",
            "agent-view-named13-typed",
            "agent-view-named33-typed",
        )
    },
    **{
        f"viewfin-dark/agent-view-{state}": 1
        for state in ("running13-typed", "finished13", "finished24")
    },
}


@pytest.mark.parametrize(("key", "running"), sorted(COUNTED.items()))
def test_background_agents_are_counted_however_the_pane_cuts_their_list(
    key: str, running: int, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Round 6's review: nine agents scrolled the list (its head ``⏺ main      ↑ 4 more``), and
    a pane of 13 rows or fewer drew none of it: no agents counted, the box idle, and power
    saver and auto-stop could read the session as finished with nine at work. Counted now in
    each shape; a view open is never idle, and the session's own box is idle, its agents
    counted (``own_work_running``, which power saver and auto-stop ask)."""
    lines = CAPTURED[key]
    said = f"{running} background agent{'s' if running > 1 else ''}"
    assert claude_screen.background_tasks(lines) == [said]
    why = fleet_top.own_work_running(_coder(project), root=None, table=None, lines=lines)
    assert why == f"its screen shows {said} running"
    view = key.split("/")[1].startswith("agent-view")
    assert claude_screen.agent_view(lines) == view
    assert claude_screen.box_idle(lines) == (not view)


def test_every_shape_of_the_agents_was_counted() -> None:
    """Each of round 7's and round 8's agent captures is in :data:`COUNTED`, but the two views
    whose screen says nothing of one (:data:`UNMARKED`)."""
    folders = ("view14-", "view13-", "nine", "help-", "namelong-", "namespaced-", "viewfin-")
    shapes = {key for key in CAPTURED if key.startswith(folders) and key not in UNMARKED}
    assert shapes == set(COUNTED)


#: Each capture with a background agent's view open (round 5's review).
VIEWS = sorted(key for key in CAPTURED if key.split("/")[1].startswith("agent-view"))
VIEW_HELD = f"coder-1 was not stopped: {claude_screen.AGENT_VIEW_REFUSED}"
AGENTS_HELD = f"coder-1 was not stopped: {claude_screen.AGENTS_SCREEN_REFUSED}"


@pytest.mark.parametrize("key", VIEWS)
def test_nothing_is_typed_into_a_background_agents_view(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Round 5's review: Enter on an agent in the list under the box opens its view, and the box
    is that agent's (``Message @general-purpose…``): a fleet tell went to the background agent,
    and said it was typed into the agent's pane (rc did the same). Refused now, with words, and
    the stop holds (its ``/exit`` would go there too); the session is not idle, and its agents
    still count. A body of keys from Remote is refused there too. The list selected with main
    shown is no such view."""
    lines = CAPTURED[key]
    assert claude_screen.agent_view(lines)
    assert claude_screen.box_unsafe(lines) == claude_screen.AGENT_VIEW_REFUSED
    assert not claude_screen.box_idle(lines)
    agent = _waiting_coder(tmux, project, lines)
    told = fleet_service.tell(project, agent.label, "please rebase")
    assert not told.delivered and claude_screen.AGENT_VIEW_REFUSED in told.how, told.how
    assert tmux.typed == []
    with pytest.raises(fleet_service.ExitHeld) as held:
        fleet_service.stop(project, agent.label)
    assert str(held.value) == (
        f"{VIEW_HELD}. Pick main in the agent list under its input box, then try again; nothing "
        "was typed or killed"
    )
    assert tmux.typed == [] and tmux.killed == []
    said = remote_actions.action_held_sentence(agent.label, claude_screen.AGENT_VIEW_REFUSED)
    assert said.startswith(f"coder-1: {claude_screen.AGENT_VIEW_REFUSED}; pick main"), said


#: Two background agents' views whose screen draws no sign of one (the tester's NIT 6 on round
#: 7): at 13 rows, the agent finished, the owner's draft in its box; and at 33x13, the agent
#: running, its mode row cut before ``stop``. The list is not drawn, the placeholder is gone
#: under the draft, and the mode row says what the session's own says.
UNMARKED = sorted(key for key in CAPTURED if key.split("/")[1].startswith("unmarked-view"))


@pytest.mark.parametrize("key", UNMARKED)
def test_a_view_that_draws_no_sign_of_one_holds_as_a_draft(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Nothing on these screens tells the view from the session's own box but the top rule's
    name (the agent's task, where the session's is its name, which ``/rename`` changes too), and
    a mode row cut at 33 columns (``esc to …``, which main's ``esc to interrupt`` cut also
    reads). The owner's draft in the box is a draft still: no tell goes in, and a stop holds."""
    lines = CAPTURED[key]
    assert not claude_screen.agent_view(lines)
    assert claude_screen.input_text(lines) == DRAFT_FOR_AGENT
    agent = _waiting_coder(tmux, project, lines)
    told = fleet_service.tell(project, agent.label, "please rebase")
    assert not told.delivered and tmux.typed == []
    with pytest.raises(fleet_service.ExitHeld, match=re.escape(STOP_SAYS["draft"])):
        fleet_service.stop(project, agent.label)
    assert tmux.typed == [] and tmux.killed == []


@pytest.mark.parametrize("key", ["agentview-dark/agents-picked", "list-dark/list-down1"])
def test_the_agent_list_selected_is_no_agents_view(key: str) -> None:
    """Down from the box selects the list, main still shown: the box is the session's own."""
    lines = CAPTURED.get(key) or CAPTURED[SAME_AS[key]]
    assert not claude_screen.agent_view(lines)
    assert claude_screen.box_unsafe(lines) is None


@pytest.mark.parametrize("under", [0, 1, 3, 4, 6, 9, 12, 20])
def test_a_box_and_the_spinner_over_it_are_read_under_any_number_of_rows(under: int) -> None:
    """Any number of rows under the box, none of them a rule: its draft is read, and a turn's
    spinner just above it still says it is at work, past the fourteen rows read for the rest."""
    rows = [
        f"  \x1b[38;5;240m\u25ef general-purpose  probe agent {n}\x1b[39m" for n in range(under)
    ]
    lines = [*_screen(TYPED), *rows]
    assert claude_screen.composer_text(lines) == "ru"
    assert claude_screen.box_unsafe(lines) is None
    assert claude_screen.box_idle(lines)
    working = ["\x1b[38;5;174m\u273b\x1b[39m Cogitating\u2026 (esc to interrupt)", *lines[2:]]
    assert claude_screen.box_mark(working) == MARK
    assert not claude_screen.box_idle(working)


@pytest.mark.parametrize(
    "lines",
    [
        [*_screen(TYPED), RULE, "  Do you want to proceed?", "  \u276f 1. Yes"],
        [*_screen(TYPED), " \u276f 1. Yes", "   2. No"],
        # Options with no number, framed by rules in the first column: its mark is indented.
        ["\x1b[38;5;231m⏺\x1b[39m done", RULE, "  \u276f Yes, carry on", "    No, stop", RULE],
        CAPTURED["dialogs-dark/perm"],
        CAPTURED["dialogs-dark/ask"],
        CAPTURED["dialogs-dark/model"],
    ],
    ids=[
        "framed under its rule",
        "under its footer",
        "unnumbered",
        "permission",
        "question",
        "model picker",
    ],
)
def test_a_dialog_reads_as_no_box_whatever_sits_above_it(lines: list[str]) -> None:
    """Claude Code draws a dialog in its box's place (a permission prompt, a question, the
    ``/model`` picker, measured over a transcript): no box. The box is looked for past a rule
    that frames none (round 4's review), but never above a dialog's highlighted option: rows
    shaped like a box there are not where typed words go, and nothing is typed into one read as
    none."""
    assert claude_screen.box_mark(lines) is None
    assert claude_screen.box_unsafe(lines) == claude_screen.NO_BOX_REFUSED
    assert claude_screen.input_text(lines) is None


def test_a_box_drawn_off_the_first_column_is_read_by_its_last_two_rules() -> None:
    """A screen with no rule in its first column (drawn by hand, or a layout not measured) is
    read as round 4 read every screen: its last two rules, the mark under the top one."""
    rule = "  " + "─" * 30
    lines = ["  done", rule, f"  {MARK}\xa0my own draft", rule, "    ⏵⏵ auto mode on"]
    assert claude_screen.box_mark(lines) == MARK
    assert claude_screen.composer_text(lines) == "my own draft"
    assert claude_screen.box_mark([*lines, rule]) is None
    # Nor is a dialog's highlighted option framed by them a box.
    menu = [
        "  done",
        rule,
        "   Where should this go?",
        f"   {MARK} 1. Keep it",
        "     2. Move",
        rule,
    ]
    assert claude_screen.box_mark(menu) is None
    assert (
        claude_screen.box_mark(["  done", rule, f"  {MARK} 1. Keep it", "    2. Move", rule])
        is None
    )


@pytest.mark.parametrize(
    "row",
    ["  " + "─" * 30, "  ──────── a note ────────", "  ─── History 3/3 ──────────"],
    ids=["a rule", "a rule with words", "a recalled rule"],
)
def test_a_draft_row_drawn_like_a_rule_is_a_row_of_the_box(row: str) -> None:
    """The box is the pair of rules in the first column with none between them there: a draft
    that wraps onto a row drawn like a rule (indented, as every wrapped row is) is read as the
    box's own row, never as a rule that splits it into no box."""
    lines = [
        f"\x1b[38;5;244m{'─' * 40} coder-1 ─",
        f"\x1b[39m{MARK}\xa0my notes",
        f"\x1b[39m{row}",
        f"\x1b[38;5;244m{'─' * 40}",
        FOOTER,
    ]
    assert claude_screen.box_mark(lines) == MARK
    assert (claude_screen.composer_text(lines) or "").startswith("my notes")
    assert claude_screen.box_unsafe(lines) is None


#: A transcript over the box: a reply's last row ending in a space and a dash, right above a
#: message already sent, drawn with the prompt's mark in the first column (round 6's review).
DASHED_ABOVE = [
    "\u23fa the last line of a reply that ends in a dash \u2500",
    f"{MARK} a message already sent",
    "\u23fa done",
]


@pytest.mark.parametrize(
    ("key", "bare"),
    [
        ("marks-dark/bang-text", False),
        ("marks-dark/bang-text", True),
        ("rename120-dark/name-shell", False),
        ("label30-dark/name-shell", False),
        ("name49-dark/name-shell", False),
        ("rename120-dark/name-typed", False),
    ],
)
def test_a_row_ending_in_a_dash_over_a_sent_message_tops_no_box(key: str, bare: bool) -> None:
    """A row that ends in a space and a dash tops the box only as the top of the lowest pair:
    over a message already sent, high in the transcript, it read as a box of its own. Under a
    shell draft the reader passed over the real box (no prompt mark) for that one, read the
    sent message as the box's text, and the captain's Enter, which would run the shell
    draft, was not refused (round 6's review). The real box is read, under its rule, a long
    name or a short label; and under a bare rule, as a session with no name draws it (rlx
    names its own: ``--name``), the capture's name taken off its top rule."""
    box = list(CAPTURED.get(key) or CAPTURED[SAME_AS[key]])
    if bare:
        box[0] = "\x1b[38;5;244m" + "\u2500" * 16
    lines = [*DASHED_ABOVE, *box]
    typed = _measured(key)[0]
    assert claude_screen.input_text(lines) == typed
    shell = (typed or "").startswith("!")
    assert claude_screen.box_mark(lines) == ("!" if shell else MARK)
    assert claude_screen.box_unsafe(lines) == (SHELL_SAID if shell else None)
    agent: Any = SimpleNamespace(agent=DEFAULT_AGENT, label="coder-1")
    held = captain_screen.input_held(agent, lines, draft=False, unnamed_no_box=True)
    assert held == (SHELL_SAID if shell else None)


@pytest.mark.parametrize(
    "key", sorted(key for key in (*CAPTURED, *SAME_AS) if key.startswith("bgshell-"))
)
def test_a_background_shell_counts_as_itself_and_no_agent(key: str) -> None:
    """The mode row counts a background shell, then says there is work to manage
    (``· 1 shell · ↓ to manage``): that work is the shell, and no agent is counted for it."""
    lines = CAPTURED.get(key) or CAPTURED[SAME_AS[key]]
    assert claude_screen.background_tasks(lines) == ["1 shell"]


@pytest.mark.parametrize(
    "top",
    [
        "── reviewer bridge lifecycle windows round five ─",
        " a name that is much longer than the pane allo… ─",
        "────── tester-bridge-lifecycle1 ─",
        "─ x ─",
    ],
    ids=["two dashes", "none, cut short", "six dashes", "one"],
)
def test_a_name_too_long_for_the_top_rule_still_tops_the_box(top: str) -> None:
    """Round 5's review: Claude Code gives a long session name the room its top rule's dashes
    had (measured on 2.1.352 at 49 and 33 columns): too few left to read as a rule, its box was
    none, and a stop killed the window with the owner's draft in it. The row right above the
    box's first row, its mark in the first column, is its top rule whatever few dashes it kept;
    the bottom rule is whole."""
    bottom = "\x1b[38;5;244m" + "─" * 49
    for first, typed, mark in (
        (f"\x1b[39m{MARK}\xa0my own draft", "my own draft", MARK),
        ("\x1b[39m!\xa0echo owner", None, "!"),
    ):
        lines = ["  \u23bf  probe heard you", f"\x1b[38;5;244m{top}", first, bottom, FOOTER]
        assert claude_screen.box_mark(lines) == mark
        assert claude_screen.composer_text(lines) == (typed or "! echo owner")
        assert claude_screen.box_unsafe(lines) == (None if mark == MARK else SHELL_SAID)
        assert claude_screen.box_idle(lines) is (mark == MARK)  # shell mode: never idle


@pytest.mark.parametrize(
    "lines",
    [
        # Not right above a mark in the first column: a draft's own row, a transcript's.
        [f"{MARK}\xa0my notes", "  see the table ─", "  more notes", "─" * 49, FOOTER],
        ["  ⏺ the table ─", "  \u276f 1. Keep it", "─" * 49, FOOTER],
        # A dialog's highlighted option under its bottom rule.
        [
            " a name that is much longer than the pane allo… ─",
            f"{MARK}\xa0my own draft",
            "─" * 49,
            "  Do you want to proceed?",
            f" {MARK} 1. Yes",
            "   2. No",
        ],
    ],
    ids=["inside a draft", "over an indented option", "over a dialog"],
)
def test_a_row_ending_in_a_dash_tops_no_box_anywhere_else(lines: list[str]) -> None:
    """A row that ends in a dash is the box's top rule only right above its first row, the mark
    in the first column, and never over a dialog's highlighted option."""
    assert claude_screen.box_mark(lines) is None
    assert claude_screen.box_unsafe(lines) == claude_screen.NO_BOX_REFUSED


@pytest.mark.parametrize(
    "key",
    [
        f"menudraft-{theme}/{state}"
        for theme in ("dark", "light")
        for state in ("menu-quoted", "menu-first")
    ],
)
def test_a_draft_quoting_a_menu_is_a_draft_not_a_dialog(
    key: str, tmux: FakeTmux, tmp_path: Path
) -> None:
    """Round 5's review: a draft that quotes one of Claude Code's menus (``why does it ask
    this``, then the menu's highlighted ``1. Yes`` and ``2. No`` on rows of their own, measured
    on 2.1.352) was read
    as a dialog's highlighted option over the box, the box as none, and a stop killed the window
    with the draft in it. A highlighted option between the box's rules is a row of its draft:
    only one under its bottom rule is a dialog's."""
    lines = CAPTURED[key]
    assert claude_screen.box_mark(lines) == MARK
    assert claude_screen.box_unsafe(lines) is None
    assert claude_screen.composer_text(lines) == _measured(key)[0]
    why = delivery.draft_guard(tmux, _pane(tmux, tmp_path, lines), quiet=5)
    assert why == "a draft is in its input box"
    under = [*lines, f" {MARK} 1. Yes", "   2. No"]
    assert claude_screen.box_mark(under) is None
    # Under a first row with no mark of Claude Code's box, the option is a dialog's, as before.
    rule = "─" * 40
    menu = [rule, "● Done.", f" {MARK} 1. Keep it here", "   2. Move it", rule, "  esc to cancel"]
    assert claude_screen.input_text(menu) is None
    assert claude_screen.box_mark(menu) is None


@pytest.mark.parametrize("key", UNDER_MANY)
def test_a_tell_and_the_nudge_reach_a_box_under_many_rows_and_wait_at_its_draft(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """rc typed on these screens, and round 3 did not: typed over a suggestion or an empty box,
    filed (a tell) or held back (the nudge) at a draft."""
    lines = CAPTURED[key]
    draft = bool(_measured(key)[0])
    tmux.draws_box = True  # the paste lands in the box, and its Enter sends it
    agent = _waiting_coder(tmux, project, lines)
    told = fleet_service.tell(project, agent.label, "please rebase")
    assert told.delivered is not draft, told.how
    if draft:
        assert told.how.startswith("a draft is in its input box"), told.how
    manager = _waiting(tmux, project)
    tmux.screens[manager.pane_id] = lines
    went = fleet_service.nudge_manager(project.id, reason="task_done")
    assert went is not draft
    assert ((manager.pane_id, "paste", NUDGE_TEXT) in tmux.typed) is not draft


@pytest.mark.parametrize("key", ["bgagents-light/two-idle", "status4-dark/fresh"])
def test_a_spawns_prompt_is_typed_at_a_box_under_many_rows(
    key: str,
    tmux: FakeTmux,
    typed_first_lines: FakeTmux,
    clock: fleet_suite.FakeClock,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A spawn's typed first prompt waited 20 s for a box it read as none, and was not typed
    (round 3's review): typed now."""
    original = tmux.pane_facts

    def up(pane_id: str) -> Any:
        tmux.set_command(pane_id, "claude")
        tmux.screens.setdefault(pane_id, list(CAPTURED[key]))
        return original(pane_id)

    monkeypatch.setattr(tmux, "pane_facts", up)
    monkeypatch.setenv("AISQUARE_TEAM", "0")

    receipt = fleet_service.spawn(project, "coder", worktree=False, prompt="start on it")

    assert receipt.prompt_typed == "yes", receipt
    assert (receipt.agent.pane_id, "paste", "start on it") in tmux.typed


#: Each screen the stop holds at, nothing typed or killed, and what it says.
HELD: dict[str, tuple[list[str], str]] = {
    "draft": (_screen(TYPED), "coder-1 has unsent text in its input box; send or clear it"),
    "draft under agents": (
        CAPTURED["bgagents-light/two-typed"],
        "coder-1 has unsent text in its input box; send or clear it",
    ),
    "shell draft": (UNSAFE["shell draft"][0], f"coder-1 was not stopped: {SHELL_SAID}"),
    "bare shell": (UNSAFE["bare shell"][0], f"coder-1 was not stopped: {SHELL_SAID}"),
    "unknown mark": (
        UNSAFE["unknown mark"][0],
        f"coder-1 was not stopped: {claude_screen.MARK_REFUSED.format('%')}",
    ),
    # Round 4's review: under a status line's rule, and taller than eight rows at any width,
    # scrolled too: read as no box, the exit was typed, and the owner's command ran.
    "draft under a status rule": (
        CAPTURED["rulestatus-light/rule-typed"],
        "coder-1 has unsent text in its input box; send or clear it",
    ),
    "shell under a status rule": (
        CAPTURED["rulestatus-dark/rule-shell"],
        f"coder-1 was not stopped: {SHELL_SAID}",
    ),
    **{
        f"tall shell, {key}": (CAPTURED[key], f"coder-1 was not stopped: {SHELL_SAID}")
        for key in (
            "tall-40/tall-shell",
            "tall-40/tall-shell-up",
            "tall-80/tall-shell",
            "tall-110/tall-shell",
        )
    },
    "tall draft, 110": (
        CAPTURED["tall-110/tall-draft"],
        "coder-1 has unsent text in its input box; send or clear it",
    ),
    "tall draft scrolled, 40": (
        CAPTURED["tall-40/tall-draft"],
        f"coder-1 was not stopped: {claude_screen.HIDDEN_MARK_REFUSED}",
    ),
    # Round 5's review: under a name too long for the top rule (a stop killed the window, the
    # draft with it), and a draft quoting a menu (read as a dialog, killed the same way).
    **{
        f"draft under a long name, {key}": (
            CAPTURED[key],
            "coder-1 has unsent text in its input box; send or clear it",
        )
        for key in (
            "name49-dark/name-typed",
            "name49cut-light/name-typed",
            "label33-dark/name-typed",
            "menudraft-dark/menu-quoted",
            "menudraft-light/menu-first",
            # Round 5's full review: a long /rename at 120 columns, a label of 23 at 30, and
            # a draft typed with a menu-like row under it.
            "rename120-dark/name-typed",
            "rename120-light/name-typed",
            "label30-dark/name-typed",
            "label30-light/name-typed",
            "menutyped-dark/menu-typed",
            "menutyped-light/menu-typed",
            # A draft row that ends in a space and a dash, like a named top rule.
            "dashdraft-dark/dash-end",
            "dashdraft-light/dash-end",
            "dashdraft-dark/dash-menu",
            "dashdraft-light/dash-menu",
        )
    },
    **{
        f"shell under a long name, {key}": (CAPTURED[key], f"coder-1 was not stopped: {SHELL_SAID}")
        for key in (
            "name49cut-dark/name-shell",
            "rename120-light/name-shell",
            "label30-dark/name-shell",
            "menutyped-dark/menu-shell",
            "menutyped-light/menu-shell",
        )
    },
}


@pytest.mark.parametrize("name", list(HELD))
def test_a_stop_never_types_its_exit_over_a_draft_or_into_shell_mode(
    name: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Round 3's review: the stop typed ``/exit`` and Enter whatever the box held, and Claude
    Code ran the owner's ``!`` draft joined with it as a shell command; a draft was joined and
    sent. Held now: nothing typed, the window not killed in its place, the row live, and the
    words say what to do. A restart, a pause and a stop by the fleet (shutdown) hold the same
    way, and say so; "try again" fits each (round 4's review: a held pause said "stop
    again")."""
    lines, said = HELD[name]
    agent = _waiting_coder(tmux, project, lines)

    with pytest.raises(fleet_service.ExitHeld, match=re.escape(said)) as held:
        fleet_service.stop(project, agent.label)
    assert str(held.value).endswith(
        (
            "then try again. Nothing was typed or killed",
            "then try again; nothing was typed or killed",
        )
    ), held.value
    for verb in (fleet_service.restart, fleet_service.pause_agent):
        with pytest.raises(fleet_service.ExitHeld, match=re.escape(said)):
            verb(project, agent.label)
    report = fleet_service.shutdown(project)
    assert [row.agent.label for row in report.failed] == [agent.label], report
    assert said in report.failed[0].reason
    assert tmux.typed == [] and tmux.killed == []
    assert [row.agent.label for row in fleet_service.list_agents(project)] == [agent.label]


@pytest.mark.parametrize(
    "key",
    [
        "bgagents-light/two-idle",
        "rulestatus-light/rule-suggest",
        "fakebox-dark/fake-fresh",
        "commit-light/commit",
        "commit-clash147/commit",
        "name49-light/name-suggest",
        "name49cut-dark/name-suggest",
        "label33-dark/name-suggest",
        "rename120-light/name-suggest",
        "label30-dark/name-suggest",
    ],
)
def test_a_stop_types_its_exit_over_a_suggestion(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Claude Code's own suggestion is no draft: the exit replaces it, under any rows, and a
    one-word one too (round 4's review: ``commit`` in the light theme's hint colour held the
    stop, with nothing to send or clear), and under a name too long for the top rule (round
    5's review)."""
    agent = _waiting_coder(tmux, project, CAPTURED[key])
    fleet_service.stop(project, agent.label)
    assert tmux.typed[:2] == [(agent.pane_id, "literal", "/exit"), (agent.pane_id, "key", "Enter")]


#: A draft under a top row no reader knows (a name with no space before its last dashes): no
#: box is found, and no dialog is named.
UNKNOWN_TOP = [
    "\x1b[38;5;244m\u2500\u2500\u2500\u2500name-with-no-space\u2500\u2500\x1b[39m",
    f"\x1b[39m{MARK}\xa0my unsent draft\x1b[0m",
    "\x1b[38;5;244m" + "\u2500" * 24 + "\x1b[39m",
    "  \x1b[2m? for shortcuts\x1b[0m",
]
#: What a stop says where it finds no box and no dialog is named (``fleet._exit_held``), before
#: ``. Nothing was typed or killed``.
NO_BOX_HELD = (
    "rlx cannot find coder-1's input box on its screen, so it cannot tell where its exit "
    "command would go; look at its pane, then try again, or stop it with --force"
)
#: What a stop's receipt says where a dialog a reader names stands instead of its box.
DIALOG_KILLED = (
    "its exit command could not be typed: its screen shows a numbered choice, not its input "
    "box, so its window was killed without one, and its session-end note may be missing"
)


#: Screens with no box that only the menu guess names (``captain.screen.MENU_SAID``), each over
#: a draft the box reader cannot see (round 6's review).
MENU_GUESSED = [
    "menuguess-dark/tx-list",
    "menuguess-dark/tx-running",
    "menuguess-dark/editor",
    "short10-dark/short-rows3",
    "short9-light/short-wrap2",
]


@pytest.mark.parametrize(
    "lines",
    [
        UNSAFE["no box"][0],
        [],
        CAPTURED["transcript-dark/transcript"],
        UNKNOWN_TOP,
        *(CAPTURED[key] for key in MENU_GUESSED),
    ],
    ids=["no box", "blank", "transcript view", "unknown top", *MENU_GUESSED],
)
def test_a_stop_types_and_kills_nothing_where_no_box_is_found(
    lines: list[str], tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Round 4's review: where no box was found, the exit was typed into whatever showed. Round
    5 killed the window instead, and took with it a draft the box reader could not find (a name
    too long for the top rule, a draft with a menu-like row: its review). Where no box is found
    and no dialog or menu is named either, a plain stop never kills (the manager's ruling): it
    types nothing, kills nothing, says why and names ``--force``, which stops it as before. The
    transcript view (``ctrl+o``) is one. A restart, a pause and a shutdown hold the same way (the
    captain's Enter there: ``test_captain_actions``). Round 6's review: two numbered rows near
    the bottom read as "a menu of choices rlx can't name", taken for a dialog named, and the
    stop killed the window with the owner's draft in it: a numbered reply in the transcript
    view, the owner's numbered message running there, the owner's draft in an external editor
    (``ctrl+g``); a draft of two or three rows in a pane of 10 rows or fewer, which cuts the
    box's bottom rule (a draft tall enough to scroll its box, ending in a menu-like row, was one
    too; it is found now, its mark out of sight: :data:`TALL_READ`). Only a dialog its own
    reader names counts (the manager's ruling)."""
    agent = _waiting_coder(tmux, project, lines)
    with pytest.raises(fleet_service.ExitHeld) as held:
        fleet_service.stop(project, agent.label)
    assert str(held.value) == f"{NO_BOX_HELD}. Nothing was typed or killed"
    for verb in (fleet_service.restart, fleet_service.pause_agent):
        with pytest.raises(fleet_service.ExitHeld, match=re.escape(NO_BOX_HELD)):
            verb(project, agent.label)
    report = fleet_service.shutdown(project)
    assert [row.agent.label for row in report.failed] == [agent.label], report
    assert NO_BOX_HELD in report.failed[0].reason
    assert tmux.typed == [] and tmux.killed == []
    assert [row.agent.label for row in fleet_service.list_agents(project)] == [agent.label]
    fleet_service.stop(project, agent.label, force=True)
    assert agent.pane_id in tmux.killed and tmux.typed == []


@pytest.mark.parametrize("key", sorted(key for key in CAPTURED if key.startswith("dashdraft-")))
def test_a_draft_row_ending_in_a_dash_tops_no_box(key: str) -> None:
    """A row that ends in a space and rule characters tops the box only right above a mark in
    the first column: a draft whose own row ends so (``my own draft ─``), alone or over a
    menu-like row Claude Code indents (its mark, then ``1. Yes``), is the box's text. Taken
    for a top, the first read an empty box, and a tell went into the draft; the second read no
    box, and the stop killed the window as at a numbered choice."""
    lines = CAPTURED[key]
    typed = MEASURED[key.split("/")[1]][0]
    assert claude_screen.box_mark(lines) == MARK
    assert claude_screen.input_text(lines) == typed
    assert claude_screen.box_unsafe(lines) is None


@pytest.mark.parametrize("key", ["dialogs-dark/perm", "dialogs-dark/ask", "dialogs-dark/model"])
def test_a_stop_at_a_dialog_a_reader_names_kills_the_window_and_types_nothing(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Round 4's review: where Claude Code showed a dialog in place of its box, the stop's
    ``/exit`` and its Enter answered it. A dialog a reader names (a permission prompt, a
    question, the model picker) is no draft rlx missed: the window is killed with no key
    pressed, as ``--force`` kills it, and the receipt names what showed and says its session-end
    note may be missing. A shutdown does the same."""
    agent = _waiting_coder(tmux, project, CAPTURED[key])
    receipt = fleet_service.stop(project, agent.label)
    assert receipt.killed == DIALOG_KILLED
    assert tmux.typed == []
    assert agent.pane_id in tmux.killed
    other = _waiting_coder(tmux, project, CAPTURED[key])
    report = fleet_service.shutdown(project)
    assert [row.label for row in report.stopped] == [other.label], report
    assert tmux.typed == []


@pytest.mark.parametrize("key", MENU_GUESSED)
def test_the_menu_guess_names_no_dialog_for_the_stop_or_the_captains_enter(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The menu guess still keeps a tell out (an Enter there may pick a choice), but names
    nothing a stop may kill or the captain's Enter may answer: only the agent's own reader
    names a dialog (``modal_showing``), and these it does not. The box back from the editor
    holds the owner's draft."""
    lines = CAPTURED[key]
    agent = _waiting_coder(tmux, project, lines)
    assert captain_screen.typing_refused(agent, lines) == captain_screen.MENU_SAID
    assert captain_screen.modal_showing(agent, lines) is None
    for draft in (True, False):
        held = captain_screen.input_held(agent, lines, draft=draft, unnamed_no_box=True)
        assert held == claude_screen.NO_BOX_REFUSED
    pane: Any = SimpleNamespace(captured=lambda: lines)
    assert fleet_service._dialog_to_exit(pane, agent) is None
    named: Any = SimpleNamespace(captured=lambda: CAPTURED["dialogs-dark/perm"])
    assert fleet_service._dialog_to_exit(named, agent) == DIALOG_KILLED
    back = CAPTURED["menuguess-dark/editor-back"]
    assert captain_screen.input_held(agent, back, unnamed_no_box=True) == captain_screen.DRAFT_HELD


#: Screens whose own reader names a dialog that is none (tester-gs1's early note on round 7): a
#: search in the transcript view (``ctrl+o``, then ``/``) over the owner's unsent draft, its row
#: ``⌕ … esc to cancel`` read as a dialog waiting for Enter or Esc (at 49 columns it draws no
#: keys, and nothing is named); and a draft cut short by a pane of 10 rows or fewer, its box's
#: bottom rule gone, whose last row holds a dialog's words. From the round 8 verdicts, at 11 rows
#: too: such a draft scrolled under a long session name, and one ending in a whole dialog's rows.
DOUBTED = sorted(
    key
    for key in CAPTURED
    if key.split("/")[1].startswith(
        ("tx-search", "cut-", "named-cut-", "dialog-cut-", "dialog-shellcut-")
    )
)


@pytest.mark.parametrize("key", DOUBTED)
def test_a_dialog_its_reader_doubts_is_none_for_the_stop_or_the_captains_enter(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """tester-gs1's early note on round 7: ``fleet stop`` and ``fleet pause`` killed the window
    at a search in the transcript view, and the owner's draft with it, and the captain pressed
    Enter there; and a stop killed a draft cut short in a pane of 10 rows or fewer, its last row
    a dialog's words (``Enter to confirm, or Esc to cancel``; a numbered ``Esc to cancel``).
    Claude Code's reader doubts what it names there (``dialog_doubted``): the stop holds as
    where no box is found, nothing typed or killed, and the captain's Enter is refused. A tell
    still keeps out (the reader's name for it, or no box). The dialogs it names are not
    doubted."""
    lines = CAPTURED[key]
    assert claude_screen.dialog_doubted(lines)
    agent = _waiting_coder(tmux, project, lines)
    assert captain_screen.dialog_named(agent, lines) is None
    assert captain_screen.prompt_showing(agent, lines) is None
    for draft in (True, False):
        held = captain_screen.input_held(agent, lines, draft=draft, unnamed_no_box=True)
        assert held == claude_screen.NO_BOX_REFUSED
    pane: Any = SimpleNamespace(captured=lambda: lines)
    assert fleet_service._dialog_to_exit(pane, agent) is None
    told = fleet_service.tell(project, agent.label, "please rebase")
    assert not told.delivered and tmux.typed == []
    for verb in (fleet_service.stop, fleet_service.pause_agent):
        with pytest.raises(fleet_service.ExitHeld, match=re.escape(NO_BOX_HELD)):
            verb(project, agent.label)
    assert tmux.typed == [] and tmux.killed == []


@pytest.mark.parametrize(
    "key",
    [
        "dialogs-dark/perm",
        "dialogs-dark/ask",
        "dialogs-dark/model",
        "transcript-dark/transcript",
        "menuguess-dark/tx-list",
        "tall-40/tall-shell",
        "tall-40/tall-draft-up",
        "tall-40/tall-shell-up",
        "short11-dark/chip-two",
    ],
)
def test_a_named_dialog_or_a_whole_box_is_not_doubted(key: str) -> None:
    """The permission prompt, a question and the model picker stay named: a stop kills the
    window there (``test_a_stop_at_a_dialog_a_reader_names_kills_the_window_and_types_nothing``).
    The transcript view with no search open, the menu guess, a tall draft whose box is scrolled
    (its bottom rule ``↓ N more``), and a whole box at 11 rows are not doubted."""
    lines = CAPTURED.get(key) or CAPTURED[SAME_AS[key]]
    assert not claude_screen.dialog_doubted(lines)


@pytest.mark.parametrize(
    ("rows", "doubted"),
    [
        (["─" * 20, f"{MARK}\xa0my draft", "  Enter to confirm, or Esc to cancel"], True),
        (["─" * 8 + " gs1probe ─", f"{MARK}\xa01. first", "  2. Esc to cancel"], True),
        (["─" * 8 + " ↑ 1 more ─", "  2. Esc to cancel"], True),
        (["─" * 20, "!\xa0ls", "  Esc to cancel"], True),
        (["─" * 20, f"{MARK}\xa0my draft", "─" * 20, "  Enter to confirm"], False),
        (["─" * 20, "  Do you want to proceed?", "  Enter to confirm · Esc to cancel"], False),
        (["  ─" * 6, f"{MARK}\xa0my draft", "  Esc to cancel"], False),
        (["─" * 20, f"  {MARK} 1. Yes", "  2. No", "  Esc to cancel"], False),
        (["─" * 20, "  ⌕ Search transcript…   esc to cancel"], True),
        (["─" * 20, "  ⌕ probe   1 of 1 · enter to keep · esc to cancel"], True),
        (["  ⌕ probe   esc to cancel"], False),
        (["  my draft row one", "  ⌕ probe   esc to cancel"], False),
    ],
)
def test_a_box_cut_short_or_a_search_row_is_doubted_and_a_dialog_is_not(
    rows: list[str], doubted: bool
) -> None:
    """A rule in the first column over a mark in the first column (a named top rule or a
    scrolled one too), with no rule in the first column under it, is a box cut short; a search
    row under a rule is the transcript's search. A rule over a dialog's own rows, a box whose
    bottom rule is drawn, a rule off the first column, and a search mark with no rule over it
    are none of those."""
    assert claude_screen.dialog_doubted(rows) is doubted


#: Each capture of Claude Code's agents screen (tester-gs1's early note on round 7).
AGENTS_SCREENS = sorted(
    key for key in {**CAPTURED, **SAME_AS} if key.split("/")[1].startswith("agents-screen")
)


@pytest.mark.parametrize("key", AGENTS_SCREENS)
def test_nothing_is_typed_into_claude_codes_agents_screen(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """tester-gs1's early note on round 7, a regression from rc: the left arrow on an empty box
    opens Claude Code's agents screen (``← for agents``), whose box starts a new session
    (``describe a task for a new session``) while the session moves to the background. Its
    placeholder read as Claude Code's hint, the box as empty and idle, and a tell was pasted
    there and Enter pressed nine times (rc read the placeholder as a draft). Refused now, with
    words, empty, typed into or cleared, light or dark; the stop holds (its ``/exit`` would go
    there too), the session is not idle, and Remote and the captain say why."""
    lines = CAPTURED.get(key) or CAPTURED[SAME_AS[key]]
    assert claude_screen.agents_screen(lines)
    assert claude_screen.box_unsafe(lines) == claude_screen.AGENTS_SCREEN_REFUSED
    assert not claude_screen.box_idle(lines)
    agent = _waiting_coder(tmux, project, lines)
    told = fleet_service.tell(project, agent.label, "please rebase")
    assert not told.delivered and claude_screen.AGENTS_SCREEN_REFUSED in told.how, told.how
    assert tmux.typed == []
    for verb in (fleet_service.stop, fleet_service.pause_agent):
        with pytest.raises(fleet_service.ExitHeld) as held:
            verb(project, agent.label)
        assert str(held.value) == (
            f"{AGENTS_HELD}. Go back to its session in its pane, then try again; nothing was "
            "typed or killed"
        )
    assert tmux.typed == [] and tmux.killed == []
    held_by = captain_screen.input_held(agent, lines, draft=False, unnamed_no_box=True)
    assert held_by == claude_screen.AGENTS_SCREEN_REFUSED
    said = remote_actions.action_held_sentence(agent.label, claude_screen.AGENTS_SCREEN_REFUSED)
    assert said.startswith(f"coder-1: {claude_screen.AGENTS_SCREEN_REFUSED}; go back"), said


@pytest.mark.parametrize("sign", ["its placeholder", "its mode row"])
def test_either_sign_alone_reads_the_agents_screen(sign: str) -> None:
    """Each sign of the agents screen is read on its own: its placeholder alone in the box, on one
    row or wrapped over two at 30 columns, with its mode row cut off; and its mode row under the
    owner's text, whole or cut short at 30 columns (``enter to cre…``)."""
    keys = {
        "its placeholder": ["agents-light/agents-screen", "agentsnarrow-dark/agents-screen-30"],
        "its mode row": [
            "agents-dark/agents-screen-typed",
            "agentsnarrow-dark/agents-screen-36-typed",
            "agentsnarrow-dark/agents-screen-30-typed",
        ],
    }[sign]
    for key in keys:
        lines = list(CAPTURED[key])
        assert claude_screen.agents_screen(lines), key
        if sign == "its placeholder":
            lines = lines[:-1]
        assert claude_screen.agents_screen(lines), (key, sign)
        assert claude_screen.box_unsafe(lines) == claude_screen.AGENTS_SCREEN_REFUSED


@pytest.mark.parametrize(
    ("mode", "agents"),
    [
        ("  ⏵⏵ auto mode · enter to return · space to reply", True),
        ("  ⏵⏵ auto mode · enter to create · esc twice to clear", True),
        ("  ⏵⏵ auto mode · enter to ret…", True),
        ("  ⏵⏵ auto mode · enter to cre…", True),
        ("  enter to create · esc twice to clear · ctrl+f to find", True),
        ("  enter to return · space to reply · ctrl+x to remove", True),
        ("  press enter to create it", False),
        ("  ⏵⏵ auto mode on (shift+tab to cycle) · enter to view", False),
        ("  ⏵⏵ auto mode on (shift+tab to cycle) · enter to v…", False),
        ("  enter to view · x to stop · ctrl+x ctrl+k to stop all agents", False),
    ],
)
def test_only_return_or_create_in_the_mode_row_says_agents_screen(mode: str, agents: bool) -> None:
    """A box with the owner's text in it, no other sign of the agents screen, over a mode row: the
    agents screen's own words, whole or cut short, say so, in manual mode too, whose row starts
    with them (the round 8 verdicts: unread there, the captain's Enter was pressed); ``enter
    to`` anything else, as main's ``enter to view`` with its agent list selected, does not."""
    box = CAPTURED["autotheme-dark/typed"][:-1]
    assert claude_screen.agents_screen(box) is False
    assert claude_screen.agents_screen([*box, mode]) is agents


def test_no_other_screen_reads_as_the_agents_screen() -> None:
    """No other screen 2.1.352 was captured at reads as the agents screen: not main's ``enter to
    view``, with its agent list selected, nor its box under the lists ``/`` and ``@`` open, nor
    2.1.332's unnamed session, its top rule bare. Claude Code draws a no-break space after the
    mark of the session's own box, in each of them."""
    from tests.captain_screens import REAL_SURVEY_2_1_332

    assert not claude_screen.agents_screen(REAL_SURVEY_2_1_332)
    assert claude_screen.box_unsafe(REAL_SURVEY_2_1_332) is None
    others = [key for key in CAPTURED if not key.split("/")[1].startswith("agents-screen")]
    assert "list-dark/list-down2" in others and "nine16-dark/nine-picked-low" in others
    assert "mainlistmanual-dark/main-slash" in others
    assert not [key for key in others if claude_screen.agents_screen(CAPTURED[key])]


def test_a_bare_top_rule_over_a_plain_space_is_the_agents_screens_box() -> None:
    """The round 8 verdicts: under the owner's words the agents screen loses its mode row's sign
    after ``/`` or ``@`` (its list stands over the box, no row under it), ``!`` (``! for shell
    mode``), an Enter on a text too short, and at 30 columns in accept edits; the captain's
    Enter was pressed there. Its box is told by its top rule, which names no session, over a
    mark and a plain space. Each alone says nothing: an unnamed session's box has the no-break
    space, and a Claude Code that drew a plain one in a named session's is still typed into."""
    bare, named = "\u2500" * 40, "\u2500" * 30 + " coder-1 \u2500"
    for under in ([], ["  Too short. Describe the task"], ["  ⏵⏵ accept edits · enter to …"]):
        assert claude_screen.agents_screen([bare, f"{MARK} my words", bare, *under]), under
        assert not claude_screen.agents_screen([bare, f"{MARK}\xa0my words", bare, *under])
        assert not claude_screen.agents_screen([named, f"{MARK} my words", bare, *under])
    assert not claude_screen.agents_screen([bare, MARK, bare, "  ⏵⏵ auto mode on"])


@pytest.mark.parametrize(
    ("line", "read"),
    [
        # A command's completion: the cursor on its first letter, the rest dim.
        (f"\x1b[39m{MARK}\xa0/com\x1b[7mp\x1b[0;2mact\x1b[0m", "/com"),
        # Its shell mode's history: the rest of a word, dim after the cursor.
        ("\x1b[38;5;211m!\xa0\x1b[39mecho owner \x1b[7mh\x1b[0;2mello\x1b[0m", "! echo owner"),
        # A typed letter under the cursor, nothing dim after it: typed.
        (f"\x1b[39m{MARK}\xa0/com\x1b[7mp\x1b[0m", "/comp"),
        (f"\x1b[39m{MARK}\xa0my dr\x1b[7ma\x1b[0mft", "my draft"),
    ],
    ids=["completion", "shell history", "typed under the cursor", "cursor inside"],
)
def test_a_completions_first_letter_under_the_cursor_is_never_typed(line: str, read: str) -> None:
    """Round 3's review: ``/com`` with the cursor on a dim completion's first letter read
    ``/comp``, and ``echo owner`` with a word from its history read ``echo owner h``. The letter
    under the cursor before a dim run is that run's, Claude Code's."""
    assert (claude_screen.composer_text(_screen(line)) or "").rstrip() == read


@pytest.mark.parametrize(
    "line",
    [
        # Typed at Home in a theme whose hint colour is its colour (keyword-clash147).
        f"\x1b[39m{MARK}\xa0\x1b[7mu\x1b[0m\x1b[38;5;153mltracode\x1b[39m",
        f"\x1b[39m{MARK}\xa0\x1b[7mU\x1b[0m\x1b[38;5;153mltrathink\x1b[39m",
        # A keyword among other words in it.
        f"\x1b[39m{MARK}\xa0\x1b[7mu\x1b[0m\x1b[38;5;153mltracode the fix\x1b[39m",
    ],
    ids=["ultracode", "ultrathink", "keyword among words"],
)
def test_a_keyword_at_home_is_typed_never_claude_codes(line: str) -> None:
    """Round 3's review: ``ultracode``, drawn in its colour as it is typed, in a custom theme
    whose hint colour is that colour, read as Claude Code's suggestion with the cursor at Home,
    and rlx typed over it. A keyword Claude Code colours is never its own text: typed, and
    said."""
    lines = _screen(line, footer=CUSTOM_FOOTER)
    assert claude_screen.composer_text(lines), line
    assert claude_screen.shown_rows(lines).unread == claude_screen.HINT_TYPED_SAID


@pytest.mark.parametrize(
    "key", ["commit-light/commit", "commit-clash147/commit", "commit-dark/commit"]
)
def test_a_one_word_suggestion_is_claude_codes_and_a_tell_goes_in(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Round 4's review: round 4 read one word in the hint colour at Home as typed, and the
    light theme's one-word suggestion (``commit``, ``38;5;240``) held every tell and stop with
    nothing to send or clear. Claude Code's again, said as its suggestion; a tell types over
    it. A typed word is in the default colour at Home, measured (``keyword-clash147``): only a
    keyword is coloured there."""
    lines = CAPTURED[key]
    assert claude_screen.composer_text(lines) == ""
    assert _row_of(lines, claude_screen.shown_rows(lines)) == f"{MARK} {_said('commit')}"
    tmux.draws_box = True
    agent = _waiting_coder(tmux, project, lines)
    told = fleet_service.tell(project, agent.label, "please rebase")
    assert told.delivered, told.how


#: What each tall draft reads as (round 5): its mark (``""``: scrolled out of sight) and the
#: start of its text.
TALL_READ: dict[str, tuple[str, str]] = {
    "tall-40/tall-shell": ("!", "! word032 word033"),
    "tall-40/tall-shell-up": ("!", "! echo word000 word001"),
    "tall-40/tall-draft": ("", "word032 word033"),
    "tall-40/tall-draft-home": ("", "word032 word033"),
    "tall-40/tall-draft-up": (MARK, "word000 word001"),
    "tall-80/tall-shell": ("!", "! echo word000 word001"),
    "tall-80/tall-shell-up": ("!", "! echo word000 word001"),
    "tall-80/tall-draft": (MARK, "word000 word001"),
    "tall-110/tall-shell": ("!", "! echo word000 word001"),
    "tall-110/tall-draft": (MARK, "word000 word001"),
    # Scrolled and ending in a menu-like row, which read as that menu until round 9.
    **{
        f"scrolled{rows}-{theme}/scrolled-menu": ("", "line ")
        for rows in (24, 14)
        for theme in ("dark", "light")
    },
    # Scrolled under a session name longer than the pane's width less 20, the last row ``and then
    # press Esc to cancel``: the top rule keeps three dashes, and no box was found.
    **{
        f"nameddraft{pane}/named-draft-{rows}": ("", "row 7 of my own note row 8")
        for pane in ("80-dark", "49-dark", "49-light")
        for rows in (14, 12)
    },
    # Scrolled, its last rows a whole dialog's: the mark and ``1. Yes``, ``2. No``, ``Esc to
    # cancel``.
    **{
        f"dialogdraft-{theme}/dialog-draft-{rows}": ("", start)
        for theme in ("dark", "light")
        for rows, start in ((24, "row 3"), (13, "1. Yes 2. No"), (12, "1. Yes 2. No"))
    },
    **{
        f"dialogshell-dark/dialog-shell-{rows}": ("!", start)
        for rows, start in ((24, "! row 3"), (13, f"! {MARK} 1. Yes"), (12, f"! {MARK} 1. Yes"))
    },
}


@pytest.mark.parametrize("key", TALL)
def test_a_tall_draft_is_read_at_every_width(key: str, tmux: FakeTmux, tmp_path: Path) -> None:
    """Round 4's review: a hand-typed ``!echo`` of 130 words (10 rows at 110 columns, 15 at
    80, scrolled at 40) read as no box, and the stop and the captain's Enter ran it: the tall
    reader took the prompt's mark alone. Read now at any height, its mark too, and a box Claude
    Code scrolled (``─── ↑ 8 more ──``, read as no rule before) is found, its mark said where it
    is out of sight. No typing path types into any of them."""
    mark, text = TALL_READ[key]
    lines = CAPTURED[key]
    assert claude_screen.box_mark(lines) == mark
    assert (claude_screen.input_text(lines) or "").startswith(text)
    unsafe = {MARK: None, "!": SHELL_SAID, "": claude_screen.HIDDEN_MARK_REFUSED}[mark]
    assert claude_screen.box_unsafe(lines) == unsafe
    assert claude_screen.shown_rows(lines).unread is None
    why = delivery.draft_guard(tmux, _pane(tmux, tmp_path, lines), quiet=5)
    assert why == "a draft is in its input box"


def test_every_tall_draft_was_read() -> None:
    """:data:`TALL_READ` names each tall capture, at 40, 80 and 110 columns, and each scrolled
    one (a twin of another capture aside)."""
    assert sorted(key for key in TALL_READ if key not in SAME_AS) == TALL
    assert {"tall-40", "tall-80", "tall-110"} < {key.split("/")[0] for key in TALL}


@pytest.mark.parametrize(
    "key", [key for key in TALL if key.split("/")[1].startswith(("named-", "dialog-", "scrolled"))]
)
def test_no_row_of_a_scrolled_draft_is_a_dialog(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The round 8 verdicts, finding 1: under a long session name a scrolled draft's box was not
    found, its last row (``and then press Esc to cancel``) read as a dialog, and a stop killed the
    window with the draft in it, at 12 rows too, where the box's bottom rule is drawn. Found now,
    nothing in it is a dialog, whatever its rows: ended by a whole menu and its footer, in a pane
    of 13 or 12 rows that draws no mode row under the box, it read as a numbered choice under any
    name, and the captain's Enter went into it. A stop, a pause and a tell hold."""
    lines = CAPTURED[key]
    assert claude_screen.modal_showing(lines) is None
    assert claude_screen.prompt_showing(lines) is None
    assert not claude_screen.account_prompt(lines) and not claude_screen.picker_opened(lines)
    agent = _waiting_coder(tmux, project, lines)
    assert captain_screen.dialog_named(agent, lines) is None
    assert captain_screen.prompt_showing(agent, lines) is None
    held = captain_screen.input_held(agent, lines, draft=False, unnamed_no_box=True)
    assert held in (claude_screen.HIDDEN_MARK_REFUSED, SHELL_SAID)
    for verb in (fleet_service.stop, fleet_service.pause_agent):
        with pytest.raises(fleet_service.ExitHeld, match=re.escape(held)):
            verb(project, agent.label)
    assert not fleet_service.tell(project, agent.label, "please rebase").delivered
    assert tmux.typed == [] and tmux.killed == []


@pytest.mark.parametrize(
    ("row", "rule"),
    [
        ("─── ↑ 4 more ─── a long name for this session t ─", True),
        ("─── ↑ 6 more  a long name for this session tha… ─", True),
        ("─── ↑ 12 more ─", True),
        ("─── ↓ 3 more ─", True),
        ("  ─── ↑ 4 more ─── indented ─", False),
        ("─── ↑ 4 more words and no dash", False),
        ("─── 4 more ─── a name ─", False),
        ("── ↑ 4 more ─── a name ─", False),
    ],
)
def test_a_scrolled_rule_is_one_however_few_its_dashes(row: str, rule: bool) -> None:
    """A scrolled box's top rule under a session name longer than the pane's width less 20, as
    2.1.352 draws it at 49 columns: three dashes, ``↑ N more``, what is left of the name, a dash.
    A row of fewer than eight dashes is no rule otherwise."""
    assert bool(claude_screen.RULE.match(row)) is rule


def shows(key: str) -> str:
    """What capture ``key`` shows, by the tables it is measured against (:data:`MEASURED`,
    :data:`MARKS`, :data:`TALL_READ`, :data:`LONG_READ`, :data:`UNREAD`), not by the reader:
    ``none`` (no input box: a dialog in its place, or the transcript view), ``shell`` (its shell
    mode), ``hidden`` (a mark scrolled out of sight), ``view`` (a background agent's view open:
    its box that agent's), ``agents`` (Claude Code's agents screen: its box starts a new
    session), ``unsure`` (text the reader cannot tell from Claude Code's own), ``draft`` or
    ``empty`` (its own text alone, or nothing)."""
    theme, state = key.split("/")
    if key in TALL_READ:
        return {"!": "shell", "": "hidden"}.get(TALL_READ[key][0], "draft")
    if key in LONG_READ:
        return "hidden" if LONG_READ[key] == "" else "draft"
    if theme == "marks-dark":
        typed, mark, _ = MARKS[state]
        if typed is None:
            return "none"
        return "shell" if mark == "!" else ("draft" if typed else "empty")
    typed, kind, _ = _measured(key)
    if typed is None:
        return "none"
    if typed == "!" or typed.startswith("! "):
        return "shell"
    if state.startswith("agent-view"):
        return "view"
    if state.startswith("agents-screen"):
        return "agents"
    if not typed:
        return "empty"
    unread = UNREAD.get(key, UNREAD.get(state) if kind is None else None)
    return "unsure" if unread else "draft"


#: What a stop says at each, as it starts (``fleet._exit_held``); ``empty`` types its exit.
STOP_SAYS = {
    "none": NO_BOX_HELD,
    "draft": "coder-1 has unsent text in its input box; send or clear it, then try again",
    "unsure": "rlx cannot tell whether the text in coder-1's input box is yours",
    "shell": f"coder-1 was not stopped: {SHELL_SAID}",
    "hidden": f"coder-1 was not stopped: {claude_screen.HIDDEN_MARK_REFUSED}",
    "view": VIEW_HELD,
    "agents": AGENTS_HELD,
}


@pytest.mark.parametrize("key", sorted(CAPTURED))
def test_every_capture_through_the_tell_and_the_stop(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Every screen 2.1.352 was captured at (round 4's review: rounds kept finding new ones),
    through the reader, a tell and a stop, what each does set by what the screen shows
    (:func:`shows`): a tell goes in only where the box holds nothing typed; a stop types its
    exit only there; at a dialog a reader names it kills the window, nothing typed; and
    anywhere else holds, saying why, nothing typed or killed (the stop's words where it finds
    no box, or cannot tell Claude Code's text from typed text, name ``--force``)."""
    lines = CAPTURED[key]
    kind = shows(key)
    assert (claude_screen.box_mark(lines) is None) == (kind == "none")
    tmux.draws_box = True
    agent = _waiting_coder(tmux, project, lines)
    told = fleet_service.tell(project, agent.label, "please rebase")
    assert told.delivered == (kind == "empty"), (kind, told.how)
    if kind != "empty":
        assert tmux.typed == []
    tmux.typed.clear()
    tmux.screens[agent.pane_id] = lines
    if kind == "none" and key.startswith("dialogs-"):
        receipt = fleet_service.stop(project, agent.label)
        assert receipt.killed == DIALOG_KILLED and tmux.typed == [], receipt
        return
    if kind in STOP_SAYS:
        with pytest.raises(fleet_service.ExitHeld, match=re.escape(STOP_SAYS[kind])) as held:
            fleet_service.stop(project, agent.label)
        assert str(held.value).endswith("Nothing was typed or killed") or str(held.value).endswith(
            "nothing was typed or killed"
        ), held.value
        assert tmux.typed == [] and tmux.killed == []
        return
    fleet_service.stop(project, agent.label)
    assert tmux.typed[:2] == [(agent.pane_id, "literal", "/exit"), (agent.pane_id, "key", "Enter")]


@pytest.mark.parametrize(
    "key", ["small9-light/small-fresh", "panel-light/panel-help", "list-light/list-down1"]
)
def test_a_stop_where_rlx_cannot_tell_says_so_and_force_stops_it(
    key: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Round 4's review: a light theme's own placeholder or suggestion, with none of its hints
    under the box to learn their colour from (a pane 9 rows high, the ``?`` panel, the list of
    background agents selected), held the stop as the owner's text, with nothing to send or
    clear and no way on said. Said now: rlx cannot tell whether it was typed, and ``--force``
    stops it, killing the window."""
    agent = _waiting_coder(tmux, project, CAPTURED[key])
    with pytest.raises(fleet_service.ExitHeld) as held:
        fleet_service.stop(project, agent.label)
    assert str(held.value) == (
        "rlx cannot tell whether the text in coder-1's input box is yours or Claude Code's own "
        "suggestion; send or clear it, then try again, or stop it with --force. Nothing was "
        "typed or killed"
    )
    fleet_service.stop(project, agent.label, force=True)
    assert agent.pane_id in tmux.killed and tmux.typed == []


def test_the_app_is_never_told_to_stop_with_a_flag(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The app shows a held stop's words as they are, and names no flag (R13): where rlx cannot
    tell, it says so and asks to send or clear the text, ``--force`` the shell's alone."""
    agent = _waiting_coder(tmux, project, CAPTURED["small9-light/small-fresh"])
    prog.enter_app()
    try:
        with pytest.raises(fleet_service.ExitHeld) as held:
            fleet_service.stop(project, agent.label)
    finally:
        prog.leave_app()
    assert str(held.value) == (
        "rlx cannot tell whether the text in coder-1's input box is yours or Claude Code's own "
        "suggestion; send or clear it, then try again. Nothing was typed or killed"
    )


#: Claude Code 2.1.352's chip for a paste, as measured (GS1, rounds 5 and 6), read after rlx
#: pasted the text: the text, and whether the chip is its.
CHIPS: list[tuple[str, str, bool]] = [
    ("[Pasted text #1]", "x" * 801, True),
    ("[Pasted text #2]", "x" * 3000, True),
    ("[Pasted text #6 +5 lines]", "\n".join(f"line {at}" for at in range(6)), True),
    ("[Pasted text #8 +3 lines]", "a\nb\nc\n", True),
    ("[Pasted text #9 +1 line]", "y" * 450 + "\n" + "z" * 449, True),
    # Folded in a short pane (round 5's review: two line breaks at 11 rows, one at 10 and 9).
    ("[Pasted text #1 +2 lines]", "tell line one\ntell line two\ntell line three", True),
    ("[Pasted text #1 +1 line]", "tell line one\ntell line two", True),
    # A short line is never folded (round 6's review: read as rlx's own, the owner's long
    # paste of one line was sent in its place); 800 characters are drawn, 801 folded.
    ("[Pasted text #1]", "please rebase", False),
    ("[Pasted text #1]", "x" * 800, False),
    ("[Pasted text #1]", "\u00e9" * 801, True),
    ("[Pasted text #1]", "x" * 900 + "\n", False),
    # Claude Code counts a tab as four (the tester's round 7 verdict, measured live): 100 tabs
    # and 400 other characters are drawn, 401 folded. Counted as one each, rlx read its own
    # folded tell as the owner's chip and left it in the box.
    ("[Pasted text #1]", "\t" * 100 + "x" * 401, True),
    ("[Pasted text #1]", "\t" * 100 + "x" * 400, False),
    # Claude Code counts a CRLF as two breaks (measured: five lines gave ``+8 lines``).
    ("[Pasted text #1 +8 lines]", "\r\n".join(f"crlf line {at}" for at in range(1, 6)), True),
    ("[Pasted text #1 +4 lines]", "\r\n".join(f"crlf line {at}" for at in range(1, 6)), False),
    # Another paste's: other line breaks.
    ("[Pasted text #1 +5 lines]", "please rebase", False),
    ("[Pasted text #6 +5 lines]", "\n".join(f"line {at}" for at in range(4)), False),
    ("[Pasted text #6 +3 lines]", "\n".join(f"line {at}" for at in range(6)), False),
    ("[Pasted text #1 +2 lines]", "a\nb", False),
    # A chip and words typed after it.
    ("[Pasted text #2] and more", "x" * 1000, False),
]


@pytest.mark.parametrize(("box", "text", "ours"), CHIPS)
def test_a_paste_chip_after_rlxs_paste_is_its_text_where_its_line_breaks_are(
    box: str, text: str, ours: bool
) -> None:
    """Read once rlx has pasted the text (``delivery.holds``), a chip alone in the box with the
    text's line breaks is the text, whatever its length: Claude Code folds shorter pastes in a
    short pane, and round 5, which took a chip only for a text over 800 characters or of three
    line breaks, refused its own three-line tell at 11 rows as a draft and left its chip in the
    box to block every tell and stop after it (its review). A chip that says no lines is a text
    of one line over 800 characters alone, never a short one, which Claude Code never folds.
    Before rlx pastes, any chip is a draft
    (:func:`test_a_paste_chip_before_the_paste_is_a_draft_whatever_is_typed`)."""
    assert delivery.holds(box, text) is ours


@pytest.mark.parametrize(
    "ours",
    [None, "\n".join(f"line {at}" for at in range(6)), "x" * 1000],
    ids=["a tell", "as many line breaks", "a long one"],
)
def test_a_paste_chip_before_the_paste_is_a_draft_whatever_is_typed(
    ours: str | None, tmux: FakeTmux, tmp_path: Path
) -> None:
    """Asked before rlx pastes (``delivery.draft_guard``), a chip cannot say whose paste it is:
    the owner's long paste, unsent, is a draft, whatever text the delivery is about to paste,
    one that would show the same chip too."""
    lines = CAPTURED["m-default-dark/pasted"]
    pane = _pane(tmux, tmp_path, lines)
    assert delivery.draft_guard(tmux, pane, ours=ours, quiet=5) == "a draft is in its input box"


# --- no key rlx presses can send a suggestion ---------------------------------------------------


class _SuggestingClaude:
    """A Claude Code pane as 2.1.352 behaves at its suggestion (the module's docstring): Enter
    alone sends nothing, any of :data:`ACCEPTS` takes the suggestion into the box, a paste
    replaces it."""

    socket = "gs1"

    def __init__(self) -> None:
        self.box = ""
        self.suggesting = True
        self.keys: list[str] = []
        self.sent: list[str] = []

    def capture(self, pane_id: str, **_: object) -> SimpleNamespace:
        line = TYPED.replace("ru", self.box) if self.box else SUGGESTED
        if not self.box and not self.suggesting:
            line = f"\x1b[39m{MARK}\xa0\x1b[7m \x1b[0m"
        return SimpleNamespace(lines=_screen(line))

    def socket_path(self) -> Path:
        raise TmuxUnavailable("no socket here")

    def paste(self, pane_id: str, text: str) -> None:
        self.keys.append("paste")
        self.box, self.suggesting = text, False

    def send_keys(self, pane_id: str, *keys: str) -> None:
        for key in keys:
            self.keys.append(key)
            if key in ACCEPTS and not self.box and self.suggesting:
                self.box = SAID
            elif key == "Enter" and self.box:
                self.sent.append(self.box)
                self.box = ""


def test_rlx_types_its_message_over_a_suggestion_and_sends_only_its_own() -> None:
    """``deliver_typed`` over a box showing a suggestion: the paste replaces it, one Enter
    sends the message, and the suggestion is never sent, nor taken into the box."""
    pane = _SuggestingClaude()
    clock = fleet_suite.FakeClock()

    done = delivery.deliver_typed(
        pane,  # type: ignore[arg-type]
        "%1",
        "start on tsk_1",
        "the agent",
        agent=None,  # a Claude Code pane, as a record from before adapters
        press="press Enter in its pane",
        acked=lambda: bool(pane.sent),
        reads_box=True,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        guard=5,
    )

    assert done.told.typed == "yes", done
    assert pane.sent == ["start on tsk_1"]
    assert pane.keys == ["paste", "Enter"]


class _ShortPane(_SuggestingClaude):
    """A short pane where Claude Code folds rlx's own paste into its chip (round 5's review):
    the chip as captured once the text is in, its empty box before and after the Enter."""

    def __init__(self, chip: list[str]) -> None:
        super().__init__()
        self.suggesting = False
        self.chip = chip

    def capture(self, pane_id: str, **_: object) -> SimpleNamespace:
        return SimpleNamespace(lines=self.chip) if self.box else super().capture(pane_id)


@pytest.mark.parametrize(
    ("key", "text"),
    [
        *(
            (f"short11-{theme}/chip-two", "tell line one\ntell line two\ntell line three")
            for theme in ("dark", "light")
        ),
        *(
            (f"short10-{theme}/chip-one", "tell line one\ntell line two")
            for theme in ("dark", "light")
        ),
    ],
)
def test_rlxs_own_paste_folded_in_a_short_pane_is_sent(key: str, text: str) -> None:
    """A tell of two or three lines to an agent in a pane of 10 or 11 rows, folded into Claude
    Code's chip as it went in (measured on 2.1.352): read as the tell's own, sent with one Enter.
    Round 5 refused it as a draft that appeared while it was typed, its chip left unsent."""
    pane = _ShortPane(CAPTURED[key])
    clock = fleet_suite.FakeClock()

    done = delivery.deliver_typed(
        pane,  # type: ignore[arg-type]
        "%1",
        text,
        "the agent",
        agent=None,  # a Claude Code pane, as a record from before adapters
        press="press Enter in its pane",
        acked=lambda: bool(pane.sent),
        reads_box=True,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        guard=5,
    )

    assert done.told.typed == "yes", done
    assert pane.sent == [text]
    assert pane.keys == ["paste", "Enter"]


FILLER = (
    "the fox walks along the river in the early morning and looks for a dry place to sit while "
    "the birds sing in the tall trees above the water and the sun slowly warms the grass on the "
    "far side of the hill where the old stone wall runs down to the village and the road turns "
    "east toward the sea, past a mill with a red roof, a field of wheat, two quiet ponds and a "
    "small bridge where children throw sticks into the stream and count how long each one takes "
    "to come out on the other side before they run home for breakfast with muddy shoes and many "
    "stories to tell "
)
"""The words of the long tells captured: plain filler."""


def _filler(size: int) -> str:
    """``size`` characters of :data:`FILLER` on one line, as pasted for the capture."""
    text = (FILLER * 3)[:size].rstrip()
    return text + "x" * (size - len(text))


def _told(key: str) -> str:
    """The tell pasted for capture ``key``, by its name: so many characters of one line; with a
    menu quoted after it (``long-menu-…``), a blank line and ``ok`` (``long-ok-…``), or a
    dialog's words (``long-words-…``, ``cut-words-…``)."""
    kind, _, size = key.split("/")[1].rpartition("-")
    ends = {"menu": f"\n{MARK} 1. Yes\n2. No", "ok": "\n\nok", "words": " then press Esc to cancel"}
    return _filler(int(size)) + ends.get(kind.rpartition("-")[2], "")


#: Each long tell captured right after its paste into an empty box, before any Enter: the box's
#: mark (``""``: scrolled out of sight). Claude Code scrolls its box once the text has more rows
#: than the box may show (measured on 2.1.352).
LONG_READ: dict[str, str] = {
    "long80x24-dark/long-paste-520": MARK,
    "long80x24-dark/long-paste-560": "",
    "long80x24-dark/long-paste-645": "",
    "long80x24-light/long-paste-645": "",
    "long80x28-dark/long-paste-790": "",
    "long80x30-dark/long-paste-790": "",
    "long100x24-dark/long-paste-790": "",
    "long49x40-dark/long-paste-500": MARK,
    "long49x40-dark/long-paste-700": "",
    # The round 8 verdicts: under a session name longer than the pane's width less 20 (69
    # characters at 80 columns, 34, 30 and 69 at 49, 23 at 40).
    "longname80x24-dark/long-paste-645": "",
    "longname80x24-light/long-paste-645": "",
    "longname49x40-dark/long-paste-700": "",
    "longname49x22-dark/long-paste-400": "",
    "longname40x24-dark/long-paste-400": "",
    "longnamecut49x22-dark/long-paste-400": "",
    # Ending in a quoted menu; in a blank line and "ok", under 40 characters in sight; in a
    # dialog's words, in a pane that draws no row under the box.
    "longmenu80x24-dark/long-menu-620": "",
    "longmenu80x24-light/long-menu-620": "",
    "longnamemenu49x22-dark/long-menu-400": "",
    "longok80x14-dark/long-ok-400": "",
    "longok80x12-dark/long-ok-400": "",
    "longwords80x13-dark/long-words-380": "",
}
SCROLLED_LONG = sorted(key for key, mark in LONG_READ.items() if mark == "")
#: Each tell captured so in a box the pane cuts short, no bottom rule drawn (11 rows or fewer),
#: and whether its rows in sight are the tell's own, whole or its end: a pane of 9 rows hides the
#: last of three.
CUT_READ: dict[str, bool] = {
    "cuttell80x11-dark/cut-tell-160": True,
    "cuttell80x11-light/cut-tell-160": True,
    "cuttell80x10-dark/cut-tell-160": True,
    "cuttell49x11-dark/cut-tell-160": True,
    "cuttell120x11-dark/cut-tell-240": True,
    "cuttell120x9-dark/cut-tell-120": True,
    "cuttell80x11-dark/cut-tell-400": True,
    "cuttell80x10-dark/cut-tell-400": True,
    "cuttell80x10-light/cut-tell-400": True,
    "cutwords80x11-dark/cut-words-380": True,
    "cuttell80x9-dark/cut-tell-160": False,
    "cuttell80x9-dark/cut-tell-400": False,
}
CUT_WHOLE = sorted(key for key, ours in CUT_READ.items() if ours)
AND_MORE = " and one more clause of mine"


def _deliver(pane: Any, text: str, guard: float | None = 5) -> delivery.Delivered:
    """``text`` through ``deliver_typed`` as a tell sends it, the dialog reader asked with it
    (``captain.screen.typing_refused``)."""
    clock = fleet_suite.FakeClock()
    agent: Any = SimpleNamespace(agent=DEFAULT_AGENT, label="coder-1")
    return delivery.deliver_typed(
        pane,
        "%1",
        text,
        "the agent",
        agent=None,  # a Claude Code pane, as a record from before adapters
        press="press Enter in its pane",
        acked=lambda: bool(pane.sent),
        reads_box=True,
        dialog=lambda lines, typed: captain_screen.typing_refused(agent, lines, typed),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        guard=guard,
    )


def test_every_long_paste_was_read() -> None:
    """:data:`LONG_READ` and :data:`CUT_READ` name each capture of a tell."""
    assert sorted(LONG_READ) == sorted(key for key in CAPTURED if key.startswith("long"))
    cut = [key for key in CAPTURED if key.startswith(("cuttell", "cutwords"))]
    assert sorted(CUT_READ) == sorted(cut)


@pytest.mark.parametrize("key", sorted(LONG_READ))
def test_a_long_tells_box_is_read_scrolled_or_whole(key: str) -> None:
    """Read alone, with nothing to say whose text it is, a box scrolled with its mark out of
    sight is held as before (``HIDDEN_MARK_REFUSED``): it may be the owner's. Its rows in sight
    are the end of the tell (:func:`delivery.scrolled_with`); a box that fits shows its mark."""
    mark = LONG_READ[key]
    lines = CAPTURED[key]
    assert claude_screen.box_mark(lines) == mark
    hidden = claude_screen.HIDDEN_MARK_REFUSED if mark == "" else None
    assert claude_screen.box_unsafe(lines) == hidden
    assert delivery.scrolled_with(lines, _told(key)) == (mark == "")
    assert not delivery.scrolled_with(lines, _told(key) + AND_MORE)
    assert not delivery.cut_with(lines, _told(key))


@pytest.mark.parametrize("key", sorted(LONG_READ))
def test_rlxs_own_long_tell_that_scrolls_the_box_is_sent(key: str) -> None:
    """reviewer-gs1's round 7 verdict, finding 1: a one-line tell of 560 characters and more at
    80x24 (790 at 80x28, 80x30 and 100x24; 700 at 49x40) scrolls Claude Code's box, its mark out
    of sight. rlx read its own paste as a mark out of sight, pressed nothing, and left it in the
    box, where it held every tell, pause and stop after it (rc's next tell sent both). Right
    after rlx's own paste into the box it read empty, the box scrolled with the end of the tell
    in sight is the tell's (the manager's ruling): sent with one Enter, as one that fits is.

    So is one under a session name that leaves the scrolled top rule few dashes, one that ends
    by quoting a menu or a dialog's words, and one whose last rows hold few characters: the
    round 8 verdicts, where each stayed in the box the same way."""
    pane = _ShortPane(CAPTURED[key])
    done = _deliver(pane, _told(key))
    assert done.told.typed == "yes", done
    assert pane.sent == [_told(key)]
    assert pane.keys == ["paste", "Enter"]


@pytest.mark.parametrize("key", SCROLLED_LONG)
def test_a_scrolled_box_that_does_not_end_rlxs_text_is_held(key: str) -> None:
    """The same scrolled box after a paste whose text does not end with its rows in sight (a
    human's words came in after ours, or it is not ours): nothing is pressed, and the words say
    the text may sit unsent, as before."""
    pane = _ShortPane(CAPTURED[key])
    done = _deliver(pane, _told(key) + AND_MORE)
    assert isinstance(done.told, fleet_service.TellResult), done.told
    assert done.told.typed == "no" and done.in_box, done
    assert claude_screen.HIDDEN_MARK_REFUSED in done.told.how, done.told.how
    assert pane.keys == ["paste"] and pane.sent == []


@pytest.mark.parametrize("key", CUT_WHOLE)
def test_rlxs_own_tell_in_a_box_the_pane_cuts_short_is_sent(key: str) -> None:
    """The round 8 verdicts, finding 2: in a pane of 11 rows or fewer an ordinary tell of three
    rows pushed the box's bottom rule out of the pane, no box was found, and the tell stayed
    unsent and held everything after it. Right after rlx's own paste into the box it read empty,
    a box cut short whose rows in sight are the tell, whole or (scrolled) its end, is the
    tell's: sent with one Enter, a dialog's words in it or not."""
    assert claude_screen.box_mark(CAPTURED[key]) is None
    pane = _ShortPane(CAPTURED[key])
    done = _deliver(pane, _told(key))
    assert done.told.typed == "yes", done
    assert pane.sent == [_told(key)]
    assert pane.keys == ["paste", "Enter"]


@pytest.mark.parametrize("key", sorted(CUT_READ))
def test_a_box_cut_short_that_shows_anything_else_is_held(key: str) -> None:
    """A box cut short that shows more than the tell, less than it, or only its start (a pane of
    9 rows hides the rest, and what else the box holds with it): nothing is pressed."""
    shown = _told(key)
    others = [shown + AND_MORE, shown[:-3]]
    for text in others if CUT_READ[key] else [shown, *others]:
        assert not delivery.cut_with(CAPTURED[key], text)
        pane = _ShortPane(CAPTURED[key])
        done = _deliver(pane, text)
        assert done.told.typed == "no" and done.in_box, done
        assert pane.keys == ["paste"] and pane.sent == []


def test_a_cut_box_in_shell_mode_is_never_rlxs() -> None:
    """Cut short, a box under the shell mode's mark that shows the tell is not the tell's: its
    Enter would run it. Nor is a whole box, or a dialog under a rule, a box cut short."""
    lines = list(CAPTURED["cuttell80x11-dark/cut-tell-160"])
    at = next(at for at, row in enumerate(lines) if f"{MARK}\xa0" in row)
    lines[at] = lines[at].replace(MARK, "!")
    text = _told("cuttell80x11-dark/cut-tell-160")
    cut = claude_screen.cut_box(lines)
    assert cut is not None and cut[0] == "!"
    assert not delivery.cut_with(lines, text)
    assert claude_screen.cut_box(CAPTURED["autotheme-dark/typed"]) is None
    assert claude_screen.cut_box(CAPTURED["dialogs-dark/perm"]) is None


@pytest.mark.parametrize("name", sorted(REDRAWN))
def test_a_tell_claude_code_draws_otherwise_is_still_its_own(name: str) -> None:
    """The round 8 verdicts, finding 2: Claude Code draws a letter and its combining accent (as
    macOS spells a file's name) as one letter, and nothing for a character with no width. The box
    never equalled the tell, its Enter was held as at a draft, and it held every tell and stop
    after it. Compared as drawn now, in the owner's text's place too: other words are theirs."""
    text, drawn = REDRAWN[name]
    lines = CAPTURED[f"chars-dark/chars-{name}"]
    assert claude_screen.input_text(lines) == drawn != text
    pane = _ShortPane(lines)
    done = _deliver(pane, text)
    assert done.told.typed == "yes", done
    assert pane.sent == [text] and pane.keys == ["paste", "Enter"]
    assert not delivery.holds(drawn, text + AND_MORE)
    assert not delivery.holds(drawn.replace("a", "e"), text)


@pytest.mark.parametrize("name", sorted(REDRAWN))
def test_a_tell_claude_code_keeps_otherwise_is_not_said_typed_by_a_person(name: str) -> None:
    """Claude Code submits such a tell as it drew it (measured: ``cafe`` and a combining accent
    reach its hook as ``caf\u00e9``), so the marker rlx leaves for the tell's text was never taken
    and its turn was recorded as typed by a person. The marker is the same text's now; another
    text's, or one whose words are joined, is not."""
    text, drawn = REDRAWN[name]
    digest = prompt_origin.origin_digest
    assert digest(text) == digest(drawn) == digest(f"  {text}\n")
    assert digest(text) != digest(text + AND_MORE)
    assert digest(text) != digest("".join(text.split()))
    assert prompt_origin.as_kept("plain words\n\tand a tab") == "plain words\n\tand a tab"


class _DraftThenScrolled(_ShortPane):
    """A box that held the owner's draft before the paste, scrolled once the paste joined it."""

    def __init__(self, chip: list[str]) -> None:
        super().__init__(chip)
        self.box = "my own draft"
        self.pasted = False

    def capture(self, pane_id: str, **_: object) -> SimpleNamespace:
        if self.pasted:
            return SimpleNamespace(lines=self.chip)
        return SimpleNamespace(lines=_screen(TYPED.replace("ru", self.box)))

    def paste(self, pane_id: str, text: str) -> None:
        self.keys.append("paste")
        self.box, self.pasted = self.box + text, True


def test_a_scrolled_box_that_held_a_draft_before_the_paste_is_held() -> None:
    """Only a paste into a box read empty makes the scrolled box rlx's: with no draft guard asked
    (a caller that passes none), a box that held the owner's words before the paste, scrolled
    with the end of rlx's text in sight, would send both; it is held, nothing pressed."""
    key = "long80x24-dark/long-paste-645"
    pane = _DraftThenScrolled(CAPTURED[key])
    clock = fleet_suite.FakeClock()

    done = delivery.deliver_typed(
        pane,  # type: ignore[arg-type]
        "%1",
        _told(key),
        "the agent",
        agent=None,  # a Claude Code pane, as a record from before adapters
        press="press Enter in its pane",
        acked=lambda: bool(pane.sent),
        reads_box=True,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert done.told.typed == "no" and done.in_box, done
    assert pane.keys == ["paste"] and pane.sent == []


class _StuckScrolled(_ShortPane):
    """The scrolled box stays after the first Enter (the turn has not started yet), then empties
    on the second: the press-again loop keeps pressing a box that still holds rlx's tell."""

    def send_keys(self, pane_id: str, *keys: str) -> None:
        self.keys.append(keys[0])
        if keys[0] == "Enter" and self.keys.count("Enter") >= 2 and self.box:
            self.sent.append(self.box)
            self.box = ""


def test_the_press_again_loop_keeps_pressing_rlxs_own_scrolled_tell() -> None:
    """A first Enter that did not take: the box still scrolled, holding the end of the tell, is
    pressed again (``RE_PRESS``), not stopped as a mark out of sight."""
    key = "long80x24-dark/long-paste-645"
    pane = _StuckScrolled(CAPTURED[key])
    clock = fleet_suite.FakeClock()
    text = _told(key)

    done = delivery.deliver_typed(
        pane,  # type: ignore[arg-type]
        "%1",
        text,
        "the agent",
        agent=None,  # a Claude Code pane, as a record from before adapters
        press="press Enter in its pane",
        acked=lambda: bool(pane.sent),
        reads_box=True,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        guard=5,
    )

    assert done.told.typed == "yes", done
    assert pane.sent == [text]
    assert pane.keys == ["paste", "Enter", "Enter"]


class _TurnsToShell(_SuggestingClaude):
    """A box that turns into Claude Code's shell mode as the text goes in (the owner typed
    ``!`` first, just then): the Enter would run the line as a shell command."""

    def capture(self, pane_id: str, **_: object) -> SimpleNamespace:
        if self.box:
            return SimpleNamespace(
                lines=[TOP_RULE, f"\x1b[38;5;211m!\xa0\x1b[39m{self.box}", RULE, SHELL_FOOTER]
            )
        return super().capture(pane_id)


def test_no_enter_follows_a_paste_into_a_box_that_turned_to_shell_mode() -> None:
    """Read right before the Enter: a shell box holding the text is not pressed, and the words
    say the text may sit unsent in it."""
    pane = _TurnsToShell()
    clock = fleet_suite.FakeClock()

    done = delivery.deliver_typed(
        pane,  # type: ignore[arg-type]
        "%1",
        "start on tsk_1",
        "the agent",
        agent=None,  # a Claude Code pane, as a record from before adapters
        press="press Enter in its pane",
        acked=lambda: bool(pane.sent),
        reads_box=True,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        guard=5,
    )

    assert pane.keys == ["paste"] and pane.sent == []
    assert done.told.typed == "no" and done.in_box and done.unsafe
    assert done.refused == (
        f"once the text went in, {SHELL_SAID}: nothing was pressed, and the text may sit unsent "
        "in its input box"
    )


class _ShellAtTheEnter(_SuggestingClaude):
    """A box seen holding the text, then in Claude Code's shell mode at the look right before
    the Enter (the owner pressed ``!`` at Home just then)."""

    def __init__(self) -> None:
        super().__init__()
        self.looks = 0

    def capture(self, pane_id: str, **_: object) -> SimpleNamespace:
        if self.box:
            self.looks += 1
            if self.looks > 1:
                return SimpleNamespace(
                    lines=[TOP_RULE, f"\x1b[38;5;211m!\xa0\x1b[39m{self.box}", RULE, SHELL_FOOTER]
                )
        return super().capture(pane_id)


def test_no_enter_follows_when_the_box_turns_to_shell_mode_right_before_it() -> None:
    """The look right before the first Enter (``held_at_the_enter``) reads the box's mark too."""
    pane = _ShellAtTheEnter()
    clock = fleet_suite.FakeClock()

    done = delivery.deliver_typed(
        pane,  # type: ignore[arg-type]
        "%1",
        "start on tsk_1",
        "the agent",
        agent=None,  # a Claude Code pane, as a record from before adapters
        press="press Enter in its pane",
        acked=lambda: False,
        reads_box=True,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        guard=5,
    )

    assert pane.keys == ["paste"] and pane.looks == 2
    assert (done.told.typed, done.in_box) == ("no", True)
    assert done.refused == (
        f"once the text went in, {SHELL_SAID}: nothing was pressed, and the text may sit unsent "
        "in its input box"
    )


class _ShellAfterTheEnter(_SuggestingClaude):
    """A box whose Enter was swallowed, turned to Claude Code's shell mode right after it (the
    owner pressed ``!`` at Home): another Enter would run the line as a shell command."""

    def __init__(self) -> None:
        super().__init__()
        self.shell = False

    def capture(self, pane_id: str, **_: object) -> SimpleNamespace:
        if self.shell:
            return SimpleNamespace(
                lines=[TOP_RULE, f"\x1b[38;5;211m!\xa0\x1b[39m{self.box}", RULE, SHELL_FOOTER]
            )
        return super().capture(pane_id)

    def send_keys(self, pane_id: str, *keys: str) -> None:
        self.keys.extend(keys)
        self.shell = self.shell or "Enter" in keys


def test_enter_is_never_pressed_again_once_the_box_turned_to_shell_mode() -> None:
    """Each Enter after the first follows a look at the box: in its shell mode, none, and the
    words say so."""
    pane = _ShellAfterTheEnter()
    clock = fleet_suite.FakeClock()

    done = delivery.deliver_typed(
        pane,  # type: ignore[arg-type]
        "%1",
        "start on tsk_1",
        "the agent",
        agent=None,  # a Claude Code pane, as a record from before adapters
        press="press Enter in its pane",
        acked=lambda: False,
        reads_box=True,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        done="typed into its pane",
        guard=5,
    )

    assert pane.keys == ["paste", "Enter"] and done.presses == 1
    assert isinstance(done.told, fleet_service.TellResult), done.told
    assert done.told.how == f"typed into its pane, but no turn has started on it yet ({SHELL_SAID})"


ACCEPTS = frozenset({"Tab", "Right", "S-Right", "C-Right", "M-Right", "M-f", "C-i"})
"""Every key that takes Claude Code's suggestion into its box as typed text, by tmux's name,
measured on 2.1.352 (the module's docstring): ``C-i`` is Tab's own byte. ``C-f``, ``C-e``,
``End``, ``Up`` and ``Down`` do not take it (the review of PR 999)."""

_OWNERS_KEYS = {
    "src/aisquare/core/keys.py": "asq's keys, which the person at the pane presses",
    "src/aisquare/core/agent_adapters/claude_code.py": "a person's word moves, respelled",
    "src/aisquare/services/captain/actions.py": "the captain's press, on the owner's words",
    "src/aisquare/services/remote_needs.py": "a needs card's keys, pressed on the phone",
    "src/aisquare/services/remote_server.py": "the phone's pad, named in a refusal",
}
"""The only modules that name a key of :data:`ACCEPTS`: each relays a key a person pressed,
never one rlx picks."""

_SENDS = frozenset({"send_keys", "send_literal", "send_bytes"})


def test_no_key_rlx_presses_on_its_own_can_take_a_suggestion() -> None:
    """Any key of :data:`ACCEPTS` on a box showing a suggestion takes it in as typed text,
    which the next Enter sends (2.1.352). Enter alone sends nothing there. So rlx never sends
    one of its own accord: no ``send_keys``, ``send_literal`` or ``send_bytes`` passes one, or
    a tab or an escape byte in a text of its own, and only the modules that relay a person's
    keys spell them at all."""
    root = Path(__file__).resolve().parents[1]
    spelled: set[str] = set()
    pressed: list[str] = []
    for path in sorted((root / "src" / "aisquare").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        where = path.relative_to(root).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value in ACCEPTS:
                spelled.add(where)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _SENDS
                and any(_takes_a_suggestion(arg) for arg in node.args)
            ):
                pressed.append(f"{where}:{node.lineno}")
    assert pressed == []
    assert spelled == set(_OWNERS_KEYS)


def _takes_a_suggestion(arg: ast.expr) -> bool:
    """Whether a literal passed to a pane would press a key of :data:`ACCEPTS`: one by name, or
    a text holding a tab or an escape (Right's and M-f's bytes)."""
    if not isinstance(arg, ast.Constant):
        return False
    value = arg.value
    if isinstance(value, bytes):
        value = value.decode("latin-1")
    return isinstance(value, str) and (value in ACCEPTS or "\t" in value or "\x1b" in value)


# --- fleet peek ---------------------------------------------------------------------------------


def _history(tmux: FakeTmux, pane: str, older: list[str]) -> None:
    """``capture_history`` on the fake: ``older`` rows above the screen, then the screen."""

    def capture_history(pane_id: str, *, history: int) -> Capture:
        assert pane_id == pane
        above = older[-history:] if history else []
        facts = tmux.facts[pane_id]
        return Capture([*above, *tmux.screens[pane_id]], facts, len(above))

    tmux.capture_history = capture_history  # type: ignore[method-assign]


def test_peek_prints_a_suggestion_as_one_and_types_nothing(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """``fleet peek``: an agent's last rows, read where its record places it, its suggestion
    written out as one. Nothing typed, nothing pressed."""
    agent = _coder(project)
    tmux.screens[agent.pane_id] = [*_screen(SUGGESTED), "", ""]
    _history(tmux, agent.pane_id, [f"old {n}" for n in range(8)])

    seen = fleet_service.peek(project, agent.label, lines=9)

    assert seen.agent.label == agent.label
    assert seen.lines == [
        "old 5",
        "old 6",
        "old 7",
        "⏺ done",
        "",
        claude_screen.PANE_ESCAPES.sub("", TOP_RULE),
        f"{MARK} {_said(SAID)}",
        claude_screen.PANE_ESCAPES.sub("", RULE),
        "  ⏵⏵ auto mode on (shift+tab to cycle)",
    ]
    assert seen.unread is None
    assert tmux.typed == []


def test_peek_says_when_it_finds_no_box_to_read(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, runner: CliRunner
) -> None:
    """A screen whose box rlx cannot find (a dialog framed under it): its rows print as they
    are, and peek says it could not tell Claude Code's own text there from typed text, never
    printing it as typed without a word."""
    agent = _coder(project)
    tmux.screens[agent.pane_id] = [*_screen(SUGGESTED), " \u276f 1. Yes", "   2. No"]
    _history(tmux, agent.pane_id, [])

    seen = fleet_service.peek(project, agent.label)
    assert seen.unread == claude_screen.NO_BOX_SAID
    assert f"{MARK}\xa0{SAID}" in seen.lines

    shown = runner.invoke(app, ["fleet", "peek", "-P", project.id, agent.label])
    assert shown.exit_code == 0, shown.output
    assert claude_screen.NO_BOX_SAID not in shown.stdout
    assert shown.stderr.strip() == f"{claude_screen.NO_BOX_SAID}."
    raw = runner.invoke(app, ["--json", "fleet", "peek", "-P", project.id, agent.label])
    assert json.loads(raw.stdout)["unread"] == claude_screen.NO_BOX_SAID


def test_peek_refuses_an_agent_that_is_not_live(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    with pytest.raises(fleet_service.NoSuchAgent, match="no live agent 'coder-9'"):
        fleet_service.peek(project, "coder-9")


def test_the_peek_command_prints_the_rows_and_their_json(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, runner: CliRunner
) -> None:
    agent = _coder(project)
    tmux.screens[agent.pane_id] = _screen(SUGGESTED)
    _history(tmux, agent.pane_id, [":smile: [bold]old[/bold]"])

    shown = runner.invoke(app, ["fleet", "peek", "-P", project.id, agent.label, "-n", "7"])
    assert shown.exit_code == 0, shown.output
    printed = shown.stdout.splitlines()
    assert printed[0] == ":smile: [bold]old[/bold]", "pane text printed as it is"
    assert printed[-3] == f"{MARK} {_said(SAID)}"

    raw = runner.invoke(app, ["--json", "fleet", "peek", "-P", project.id, agent.label])
    assert raw.exit_code == 0, raw.output
    payload: dict[str, Any] = json.loads(raw.stdout)
    assert payload["label"] == agent.label
    assert f"{MARK} {_said(SAID)}" in payload["lines"]
    assert payload["unread"] is None
    assert shown.stderr == ""
    assert tmux.typed == []


# --- what every agent is told ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "role",
    ["coder", "manager", "planner", "reviewer", "runner", "tester", "ui-tester", "validator"],
)
def test_every_role_is_told_what_the_faint_text_is_and_how_to_read_a_pane(role: str) -> None:
    """One plain sentence in every cycle, the manager's included: the faint or grey text is
    Claude Code's own suggestion or hint, not the owner's words, and ``fleet peek`` reads a
    pane, saying which is which or that it cannot tell, never raw ``tmux capture-pane``. Its
    command names the session's project, as every cycle's does."""
    cycle = " ".join(
        harness.role_cycle(role, "abcd1234", fleet=lambda verb: f"rlx fleet {verb} -P amber")
    )
    assert (
        "Faint or grey text after the \u276f in a Claude Code input box is Claude Code's own "
        "suggestion or hint, not the owner's words."
    ) in cycle
    assert (
        "`rlx fleet peek -P amber <label>`, which says which is which (or that it cannot "
        "tell), not raw `tmux capture-pane`."
    ) in cycle


def test_the_captain_is_told_in_its_own_words(monkeypatch: pytest.MonkeyPatch) -> None:
    """The captain has no shell: its ``read_pane`` writes Claude Code's own text out, or says
    it could not, and its cycle says what those lines mean."""
    monkeypatch.setenv(experimental.CAPTAIN_ENV, "1")
    cycle = " ".join(harness.role_cycle("captain", "abcd1234", fleet=lambda verb: verb))
    assert (
        "A pane line that reads (Claude Code suggests: …, not typed) or (Claude Code's hint: …, "
        "not typed) is text Claude Code drew itself, not the owner's words; a read's `unread` "
        "(a since's `pane_unread`) says when that could not be told."
    ) in cycle
    assert "fleet peek" not in cycle and "capture-pane" not in cycle
