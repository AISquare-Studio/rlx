"""Kimi Code's screen, read (KB3, #112): its empty prompt, a turn running, and its own dialogs.

Measured on 2.9.0 under tmux 3.8 in a fleet window (120x40, the fleet's own tmux config) and at
80x24, in the regular view a launch keeps (``KIMI_CODE_TUI_FULL_SCREEN=0``), every screen in
``tests/fixtures/agent_screens/kimi.json`` (``tests/capture_kimi_screens.py`` measures them):

- **Its prompt** is a box at the bottom, ``╭─╮`` / ``│ > <draft> │`` / ``╰─╯``, with its footer
  under it (the model, the folder and branch, a hint; then ``context: N%``). A turn running
  keeps the box: a line typed there is sent into the turn (:func:`working_on_screen`).
- **A turn running** draws one spinner row right above the box: a moon (🌑…🌘) while it waits
  for the model or runs a tool, or Braille (⠋…⠏) with ``Working for 3s`` while the model
  answers, a ``· Tip: …`` after either, and ``Retrying (2/10) · rate_limit · in 4s`` with its
  reason on the next row while the service limits it. A line sent into the turn sits between
  the spinner and the box, in a pane of its own (a rule, the line after its cursor, U+276F,
  then ``↑ to edit · ctrl-s to steer immediately``). A finished turn leaves ``Worked for 11s ·
  done 5:22 AM`` there.
- **Its dialogs** replace the box: the approval panel (``▶ Run this command?``, the command,
  ``1. Approve once`` … ``4. Reject with feedback``, ``↑/↓ select · 1/2/3/4 choose · ↵
  confirm``) and the folder-trust question (``Trust this project?``, its cursor, U+276F, on
  ``Trust and continue`` over ``Exit``), each between two rules; and before its start the
  forced upgrade, drawn at the margin (``Kimi Code Upgrade Required``, ``Current`` and
  ``Minimum``, its cursor on ``Install update now (<v>)`` or ``Retry update``, then ``Skip for
  this run (10s)``), where an Enter installs.

- **Its suggestion** (2.12.0, on unless its ``config.toml`` says otherwise: :data:`kimi.
  CONFIG_DEFAULTS`): after a turn it asks its model what the person might type next and draws it
  in the EMPTY box, after the cursor's cell, in a colour of its own (``│ > ▮run the tests now``).
  Only Tab or the right arrow takes it: typing and a paste replace it, an Enter sends nothing. As
  plain text it reads as a draft, so every reader of plain rows gets them without it
  (:func:`plain_rows`). Measured on 2.12.0 in its dark and light themes
  (``tests/fixtures/agent_screens/kimi_suggestion.json``).

A command menu (a draft's leading ``/``) is drawn under the box, the box still there: a draft,
never a dialog. The fullscreen view, a real model's footer and its quota screens are not
measured here.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from aisquare.core import sgr
from aisquare.core.agent_adapters import types
from aisquare.core.agent_adapters.types import AgentScreen, PaneText, ScreenPrompt

TRUST_QUESTION = "Trust this project?"
"""The folder-trust question's title (2.9.0): asked where ``KIMI_CODE_TRUST_WORKSPACE`` is not
set, a person's terminal; a launch sets it."""
UPGRADE_TITLE = "Kimi Code Upgrade Required"
"""The forced upgrade's title: drawn before its start whenever its service names a least
version above it, whatever ``KIMI_CODE_NO_AUTO_UPDATE`` says."""
SKIP_UPGRADE = "Skip for this run"
"""The forced upgrade's last option, its last row while the first (``Install update now``,
``Retry update``) is chosen, as it starts: :attr:`AgentScreen.start_dialog_mark`, so neither a
spawn's prompt nor a ``tell`` is typed there, whose Enter would install."""

_RULE = re.compile(r"─{8,}")
#: Its spinner's frames: the moon while it waits or runs a tool, Braille while the model answers.
_SPINNER = re.compile(r" {1,3}[🌑🌒🌓🌔🌕🌖🌗🌘⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏](?: |$)")
#: The row a dialog of its own is chosen on: its cursor, then the option.
_CHOSEN = re.compile("(\\s*)[\u276f\u25b6] (\\S.*)")  # its cursor: U+276F or U+25B6
_NUMBERED = re.compile(r"(\d)\. (\S.*)")
#: A dialog's key hint: ``↑/↓ select · 1/2/3/4 choose · ↵ confirm``, ``↑↓ navigate · Enter
#: select · Esc exit``, ``↑↓ choose · Enter confirm``.
_KEY_HINT = re.compile(r"↑/?↓ \w+ · .*(?:Enter|↵) \w+")
#: A line sent into a running turn waits in its own pane above the box, this its last row.
_SENT_HINT = "ctrl-s to steer immediately"
_COUNTDOWN = re.compile(r" \(\d+s\)$")
PASTE_CHIP = re.compile(r"^\[paste #\d+ (?:\+(?P<lines>\d+) lines|(?P<chars>\d+) chars)\]")
"""What its box shows for a long paste in place of the text, whose Enter sends it whole: over 10
lines its lines (``[paste #1 +60 lines]``), else over 1,000 characters its characters (``[paste #1
1321 chars]``, one long paragraph; #1044). Shorter, it sits there a row each. Measured on 2.9.0
(#117, ``tests/fixtures/agent_screens/kimi_kickoff.json``) and read in the ``handlePaste`` of 2.9.0
and 2.12.0, which draw no third form. What it counts: ``services.delivery.holds``."""


def _lines(rows: Sequence[str]) -> list[str]:
    lines = [row.rstrip() for row in rows]
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def _input_box(lines: Sequence[str]) -> tuple[int, int] | None:
    """The first and last row of its prompt's box, the lowest box whose first row inside is its
    prompt (``│ >``), never the welcome box; ``None`` with none on screen."""
    for bottom in range(len(lines) - 1, 0, -1):
        row = lines[bottom].strip()
        if not (row.startswith("╰") and row.endswith("╯")):
            continue
        top = bottom - 1
        while top >= 0 and lines[top].strip().startswith("│"):
            top -= 1
        inside = lines[top + 1] if top + 1 < bottom else ""
        if top >= 0 and lines[top].strip().startswith("╭") and inside.strip().startswith("│ >"):
            return top, bottom
    return None


def _under_box_is_footer(lines: Sequence[str], bottom: int) -> bool:
    """Whether only its footer is under the box (no command menu, no second box)."""
    under = [row.strip() for row in lines[bottom + 1 :] if row.strip()]
    return len(under) <= 3 and not any(row[0] in "│╭╰─" for row in under)


def idle_on_screen(rows: Sequence[str]) -> bool:
    """Whether ``rows``, Kimi Code's visible screen, show its EMPTY prompt with nothing drawn
    over it (``AgentScreen.idle_on_screen``): its box, one row inside holding ``>`` alone, and
    only its footer under it. A turn running keeps it (:func:`working_on_screen` tells), as
    Codex's composer is kept; a draft fills it; a command menu sits under it; a dialog of its
    own replaces it."""
    lines = _lines(rows)
    box = _input_box(lines)
    if box is None:
        return False
    top, bottom = box
    if bottom - top != 2:
        return False
    inside = lines[top + 1].strip()
    return (
        inside[:3] == "│ >"
        and inside[3:].rstrip("│").strip() == ""
        and (_under_box_is_footer(lines, bottom))
    )


_PLAN = re.compile(r"(?:(?:Never Ask|Ask When Needed) )?(?:plan|计划模式)(?: .*)?")


def in_plan_mode(rows: Sequence[str]) -> bool:
    """Whether its footer names Plan mode: in the first part of its first row, after its
    permission mode's name (``Never Ask plan  K3.1 Pro  /work/repo``; read in its source,
    ``footer.ts``, not measured)."""
    lines = _lines(rows)
    box = _input_box(lines)
    if box is None:
        return False
    first = next((row.strip() for row in lines[box[1] + 1 :] if row.strip()), "")
    return _PLAN.fullmatch(re.split(r" {2,}", first)[0]) is not None


_EMPTY_START = re.compile(r"\s*│ >  ")
"""Its box's first row up to its suggestion: the mark, a blank, and the cursor's cell, a blank
too, for an empty box (reversed, or plain in a window without the focus)."""


def _suggestion(rows: Sequence[str]) -> tuple[int, int, int] | None:
    """Where Kimi Code's own suggestion stands on ``rows`` (as captured): its row, and where its
    text starts and ends in that row's plain text; ``None`` for none.

    Only in an empty box, one row inside, after the cursor's cell, a blank: text in ONE colour of
    its own, neither bold nor reversed nor on a ground, and nothing after it but the ``…`` of one
    longer than the box, which is drawn in no colour. What a person typed is drawn in no colour,
    whatever the cursor stands on, and a command in it in bold (each recorded, in both themes): a
    draft is never taken for a suggestion. Its colour is not asked for by value, which a theme of
    the person's own changes; dim is nothing to go by, as a window without the focus is dim all
    over, a draft too."""
    shown = [types.plain_rows([row])[:1] for row in rows]
    box = _input_box([row[0] if row else "" for row in shown])
    if box is None or box[1] - box[0] != 2:
        return None
    at = box[0] + 1
    plain, styles = "", list[dict[str, str]]()
    for text, style in sgr.runs(sgr.each_alone(rows[: at + 1])[at]):
        drawn = types.without_escapes(text)
        plain += drawn
        styles += [style] * len(drawn)
    start = _EMPTY_START.match(plain)
    if start is None:
        return None
    first = len(start.group(0))
    style = styles[first] if first < len(plain) else {}
    if "38" not in style or style.keys() & {"1", "7", "48"}:
        return None
    last = first
    while last < len(plain) and styles[last] == style:
        last += 1
    last += plain[last:].startswith("…")
    if plain[last:].strip().strip("│").strip():
        return None
    return at, first, last


def plain_rows(rows: Sequence[str]) -> list[str]:
    """``rows`` as captured as the plain rows its readers take (``AgentScreen.plain_on_screen``):
    their escapes stripped, and its own suggestion in an empty box blanked
    (:func:`_suggestion`), which leaves that box as it is drawn with none."""
    plain = types.plain_rows(rows)
    if (found := _suggestion(rows)) is not None:
        row, first, last = found
        plain[row] = plain[row][:first] + " " * (last - first) + plain[row][last:]
    return plain


SUGGESTED = 'Kimi Code suggests: "{}", not typed'


def shown_rows(rows: Sequence[str]) -> PaneText:
    """``rows`` as captured as one who cannot see their colours must read them
    (``AgentScreen.shown_on_screen``): their escapes stripped, and its own suggestion written out
    as what it is (``│ > (Kimi Code suggests: "run the tests now", not typed)``), never as words
    that someone typed and did not send. One row per row."""
    plain = [types.without_escapes(row).rstrip() for row in rows]
    if (found := _suggestion(rows)) is not None:
        row, first, last = found
        said = SUGGESTED.format(plain[row][first:last].strip())
        plain[row] = f"{plain[row][: first - 1]}({said}){plain[row][last:]}"
    return PaneText(plain)


def composer_text(rows: Sequence[str]) -> str | None:
    """What sits in Kimi Code's input box on ``rows``, its visible screen, as typed
    (``AgentScreen.composer_on_screen``): the rows inside its prompt's box, the ``>`` of the
    first and the indent of the rest dropped, joined with a space; ``""`` for its empty box,
    ``None`` with no box drawn (a dialog in its place, a screen before its start). Measured on
    2.9.0 (#117): a bracketed paste of a few lines sits there a row each (``│ > first``, then
    ``│   next``, a blank line a blank row), a long one as its :data:`PASTE_CHIP`, until its
    Enter takes it and leaves the box empty."""
    lines = _lines(rows)
    box = _input_box(lines)
    if box is None:
        return None
    top, bottom = box
    body = [row.strip().removeprefix("│").removesuffix("│") for row in lines[top + 1 : bottom]]
    body[0] = body[0].strip().removeprefix(">")
    return " ".join(" ".join(body).split())


def input_text(lines: Sequence[str]) -> str | None:
    """:func:`composer_text` off the rows as captured, escapes kept (``AgentScreen.
    input_on_screen``, TL1): what the dialog guard (``services.captain.screen.typing_refused``)
    asks right before the Enter of a line rlx pasted, where Kimi Code's own box holding that
    text, or read empty, is no dialog. Its empty box with no turn running reads ready
    (:func:`idle_on_screen`); a box holding the text just pasted reads as no prompt of its own,
    and without this the guard would look for a menu there instead."""
    return composer_text(plain_rows(lines))


def working_on_screen(rows: Sequence[str]) -> bool:
    """Whether ``rows``, Kimi Code's visible screen, show a turn running
    (``AgentScreen.working_on_screen``): its spinner row right above its prompt's box, past a
    line sent into the turn (its pane: a rule, the line, its hint) and the rows a retry draws
    under the spinner (indented four). The words only count there: the transcript above may
    say anything, and a finished turn's ``Worked for …`` row is no spinner."""
    lines = _lines(rows)
    box = _input_box(lines)
    if box is None:
        return False
    at = box[0] - 1
    if at >= 0 and lines[at].strip().endswith(_SENT_HINT):
        rule = next(
            (i for i in range(at, max(at - 30, -1), -1) if _RULE.fullmatch(lines[i].strip())), None
        )
        if rule is None:
            return False
        at = rule - 1
    for _ in range(3):  # a retry's reason, wrapped
        if at >= 0 and lines[at].startswith("    ") and not _SPINNER.match(lines[at]):
            at -= 1
    return at >= 0 and _SPINNER.match(lines[at]) is not None


def _options(region: Sequence[str]) -> tuple[int, int] | None:
    """The first and last row of the options in ``region``: the run of rows around the last
    one its cursor is on, each with its text at that option's column (a blank row ends it)."""
    chosen = next((i for i in range(len(region) - 1, -1, -1) if _CHOSEN.fullmatch(region[i])), None)
    if chosen is None:
        return None
    match = _CHOSEN.fullmatch(region[chosen])
    assert match is not None
    column = len(match.group(1)) + 2

    def option(row: str) -> bool:
        cursor = _CHOSEN.fullmatch(row)
        if cursor is not None:
            return len(cursor.group(1)) + 2 == column
        return len(row) > column and not row[:column].strip() and row[column] != " "

    first, last = chosen, chosen
    while first > 0 and option(region[first - 1]):
        first -= 1
    while last + 1 < len(region) and option(region[last + 1]):
        last += 1
    return first, last


def _option_text(row: str) -> str:
    match = _CHOSEN.fullmatch(row)
    return (match.group(2) if match is not None else row).strip()


def _dialog(rows: Sequence[str]) -> tuple[str, list[str], list[str]] | None:
    """A dialog of Kimi Code's own on ``rows``: its words, its rows from them down, and its
    options; ``None`` with none on screen, or with its prompt's box drawn."""
    lines = _lines(rows)
    if _input_box(lines) is not None:
        return None
    title = next(
        (i for i in range(len(lines) - 1, -1, -1) if lines[i].strip() == UPGRADE_TITLE), None
    )
    if title is not None:
        region = lines[title:]
    else:
        rules = [i for i, row in enumerate(lines) if _RULE.fullmatch(row.strip())]
        bottom = next(
            (
                i
                for i in reversed(rules)
                if len([row for row in lines[i + 1 :] if row.strip()]) <= 3
            ),
            None,
        )
        top = next((i for i in reversed(rules) if bottom is not None and i < bottom), None)
        if bottom is None or top is None:
            return None
        region = lines[top + 1 : bottom]
    found = _options(region)
    if found is None:
        return None
    first, last = found
    said = [i for i in range(first) if region[i].strip() and not _KEY_HINT.search(region[i])]
    words = " ".join(" ".join(_option_text(region[i]).split()) for i in said)
    options = [_option_text(row) for row in region[first : last + 1]]
    shown = region[said[0] if said else first :]
    return words, [row for row in shown if row.strip()], options


def dialog_on_screen(rows: Sequence[str]) -> str | None:
    """What a dialog of Kimi Code's own on ``rows``, its visible screen, asks
    (``AgentScreen.dialog_on_screen``): the words above its options, its key hint left out
    (``Run this command? cwd: /work/repo $ make deploy …``, ``Trust this project? …``,
    ``Kimi Code Upgrade Required This version must be upgraded …``); ``None`` with none up.
    Its approval panel reaches the board by its ``PermissionRequest`` hook as well; its
    folder-trust question and forced upgrade, before its start, by none."""
    found = _dialog(rows)
    return found[0] if found is not None else None


def screen_prompt(rows: Sequence[str]) -> ScreenPrompt | None:
    """The prompt a dialog of Kimi Code's own on ``rows`` shows (``AgentScreen.
    screen_prompt``), read where :func:`dialog_on_screen` reads one; ``None`` with none up.

    Its folder-trust question is ``trust``, the owner's. Its approval panel is a ``chooser``:
    ``1. Approve once`` takes its digit (its first option that approves) and Esc rejects
    (measured: ``Rejected: …``). The forced upgrade, and any other, is a ``dialog`` whose keys
    are the owner's: an Enter there may install a release. ``whole`` is the dialog from its
    words down, its cursor and the upgrade's countdown dropped, so a redraw reads the same."""
    found = _dialog(rows)
    if found is None:
        return None
    words, region, options = found
    text = " ".join(_COUNTDOWN.sub("", _option_text(row)) for row in region)
    whole = " ".join(text.split())
    if words.startswith(TRUST_QUESTION):
        return ScreenPrompt("trust", words, None, None, whole, options[0] if options else None)
    numbered = [match for match in map(_NUMBERED.fullmatch, options) if match is not None]
    yes = next((m.group(1) for m in numbered if m.group(2).startswith("Approve")), None)
    if numbered and yes is not None:
        return ScreenPrompt("chooser", words, yes, "Escape", whole)
    return ScreenPrompt("dialog", words, None, None, whole)


SCREEN = AgentScreen(
    idle_on_screen=idle_on_screen,
    working_on_screen=working_on_screen,
    dialog_on_screen=dialog_on_screen,
    start_dialog_mark=SKIP_UPGRADE,
    screen_prompt=screen_prompt,
    composer_on_screen=composer_text,
    paste_chip=PASTE_CHIP,
    input_on_screen=input_text,
    plain_on_screen=plain_rows,
    shown_on_screen=shown_rows,
)
"""Kimi Code's screen reader (``KimiAdapter.screen``). Ready for a typed line is its empty
prompt with no turn running (``AgentScreen.ready``'s default), and what a line must not go
into is a dialog of its own (``AgentScreen.modal``'s): Codex's shape. No ``ready_on_screen``.
A spawn's first prompt waits for that empty prompt and is read back off its box
(``composer_on_screen``, #117): typed as its process started, a kickoff was lost under load."""
