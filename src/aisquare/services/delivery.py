"""The one door every write into an agent goes through (P0-W1a, #122).

A prompt the fleet sends either reaches the agent and starts a turn, or the board says it
did not. Three ways in, chosen per write:

- **The command line** (``argv``), for a Claude Code agent's first message: a spawn's
  ``--prompt``, a ``--task`` kickoff, a restart's or a switch's resume line, a fresh
  hand-off. Claude Code runs ``claude -- "<prompt>"`` (and ``claude --resume <path> --
  "<prompt>"``) as its first turn, behind the folder-trust question too, on 2.1.309 and
  on 2.1.223 (P0-W0, ``docs/plans/handoff-p0-reliability.md`` "W0 results"). Nothing is
  typed, so there is no Enter to lose. The text travels in a file
  (:func:`write_prompt_file`), never in the window's command: the tmux client refuses a
  command over 16 KB, and the row's recorded launch must not hold it.
- **Typed** (:func:`deliver_typed`), for every other binary, for ``[fleet] first_prompt =
  "type"``, and for ``tell`` until W2: pasted once Claude Code's input box is drawn,
  checked in the box, sent with Enter as its own tmux call, acknowledged by the agent's
  ``UserPromptSubmit``, and pressed again only while the text provably still waits. W0
  measured what the old one-Enter rule lost: an Enter that reaches Claude Code before it
  draws its input box is dropped while the text is kept (10 of 10, both versions), and
  one Enter once the box is drawn sends it within 0.3 s.
- **The inbox socket** (``socket``): W2's, behind ``[fleet] inbox_delivery``; nothing here
  posts to it yet.

None of them types over a human (P0-W2, #276). Every typed write asks :func:`draft_guard`
first: nothing goes in while Claude Code's input box holds a draft (read by structure, its
own dim placeholder and suggestion left out), or while someone has typed into the pane in
``asq`` within ``[fleet] draft_quiet_seconds`` (the typing lease ``asq`` touches,
:func:`touch_typing_lease`). A refused nudge waits and is sent once the box is clear; a
refused tell is filed as a note, which the agent is handed at the end of its turn.

How each write into a pane ended is said in one vocabulary (:data:`Typed`,
:class:`PaneWrite`, :class:`TellResult`), which lived in ``services.fleet`` and is
re-exported there under the same names.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Final, Literal

from aisquare.core import claude_screen as screen
from aisquare.core import paths, prompt_origin
from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.store import ContextStore, store_session
from aisquare.core.tmux import (
    TmuxError,
    TmuxPartlyTyped,
    TmuxServer,
    TmuxTimedOut,
    TmuxUnavailable,
)
from aisquare.models import FleetAgent

FIRST_PROMPT_FLAG = "--first-prompt-file"
"""``aisquare launch``'s option naming the file a first message waits in."""

Way = Literal["argv", "typed"]
"""How a first message reaches an agent: on its command line, or typed into its pane."""

Delivery = Literal["argv", "typed", "socket"]
"""How a write reached an agent, as a receipt's ``prompt_delivery`` says it."""

RENDER_POLL = 0.1
RENDER_WAIT = 3.0
"""How often, and for how long, a typed delivery reads the input box for its text before
it presses Enter."""
ENTER_GAP = 0.1
"""The pause between the text in the box and its Enter, sent as a tmux call of its own."""
ACK_POLL = 0.25
"""How often an acknowledgement is asked for."""
RE_PRESS: tuple[float, ...] = (2.0, 3.0, 5.0, 5.0, 5.0, 10.0, 10.0, 10.0)
"""The waits before each Enter pressed again, at most eight: only while no turn has
started, the input box still holds the text, and no dialog is drawn."""
LAST_WAIT = 10.0
"""The wait for an acknowledgement after the last press: 60 s in all with :data:`RE_PRESS`."""

_UNSEEN = frozenset({"Cc", "Cf", "Zs", "Zl", "Zp"})
"""The Unicode categories an agent's prompt drops before it reads how a typed line opens:
control characters (Kimi Code 2.9.0's ``handlePaste`` keeps none below U+0020 but the line
break), format characters (a byte order mark, which its ``submitValue``'s ``trim()`` drops,
as it does every space and line separator). :func:`typed_command` drops them all, and every
character ``str.isspace`` calls blank."""

_PASTE_CHIP = re.compile(r"^\[Pasted text #\d+(?: \+(\d+) lines?)?\]")
"""What Claude Code draws in the box for a long paste, in place of its text: ``#N`` counts the
session's pastes, ``+N lines`` the paste's line breaks, said where it has any (measured on
2.1.352, GS1: ``[Pasted text #6 +5 lines]`` for six lines, ``+3 lines`` for ``a\nb\nc\n``,
``[Pasted text #1]`` for 801 characters on one line). Which pastes it folds depends on the
pane: over 800 characters, or of three line breaks or more, in a pane of 12 rows or more; two
breaks at 11 rows, one at 10 and at 9 (measured, GS1's review, round 5). A short line alone is
never folded, at any height (12, 10, 9 and 8 rows measured, round 6's review)."""
_CHIP_OVER = 800
"""Claude Code folds a paste of one line longer than this into its chip, ``+N lines`` unsaid
(:data:`_PASTE_CHIP`), counted in UTF-16 units as its strings are, and a tab as four: 800
characters on one line are drawn, 801 folded; 100 tabs and 400 other characters are drawn, and
401 folded (2.1.352; GS1's review, round 7: a tell with tabs counted each as one, read the chip
as the owner's, and left it to hold every tell and stop after it)."""
_TAB_WIDTH = 4
"""What Claude Code counts a tab as, for :data:`_CHIP_OVER`, and Kimi Code in its chip."""
_FOLDED_PASTE = re.compile(r"\[Pasted Content (\d+) chars\](?: #\d+)?")
"""What Codex draws in its composer for a paste of more than 1000 characters, in place of its
text: ``[Pasted Content N chars]``, ``N`` the paste's characters, `` #2`` on for a second
pending paste of the same size (its ``next_large_paste_placeholder``, 0.174.0)."""

DialogRead = Callable[[Sequence[str], str | None], str | None]
"""An agent's dialog guard, as the one door asks it (``services.captain.screen.typing_refused``,
TL1): the pane's captured rows, escapes kept, and the text just pasted (``None`` before the
paste), to what is open there that an Enter would answer, in the owner's words, or ``None``.
Given the text, the agent's own input holding it is no dialog; nothing else is."""


# --- a line an agent takes as its own command -------------------------------------------------


class TypedCommand(Exception):
    """:func:`paste` refused ``text``: :func:`typed_command`'s words, and nothing typed."""


def typed_command(agent: str | None, text: str | None) -> str | None:
    """Why ``text`` is not typed into a pane whose launch record says ``agent`` runs there, or
    ``None``: once every character its prompt drops first is gone (:data:`_UNSEEN`, and
    blanks), it opens with one that makes a typed line one of the agent's own commands
    (``capabilities.command_prefixes``: Kimi Code's ``/`` and ``!``). The fleet cannot see what
    such a command opens: ``/auto`` opens Kimi Code's mode picker and the next Enter chose
    Never Ask, and a ``!`` line runs in its shell (#110, rounds 3 and 4: ``\ufeff/auto``,
    ``\x01!touch``). A message's later lines are its own: one of more than one line is typed
    as one bracketed paste or not at all. The one check of every message the fleet types
    (:func:`paste`); a caller asks it first only to refuse before anything else it does."""
    adapter = recorded_adapter(agent) if agent else None
    if adapter is None or not text or not adapter.capabilities.command_prefixes:
        return None
    opens = opener(text)
    if not opens or opens not in adapter.capabilities.command_prefixes:
        return None
    return (
        f"{adapter.label} takes a line that opens with {opens} as a command of its own, not a "
        "message, even with blanks or unseen characters before it, and rlx cannot see what such "
        "a command opens (one of them sets its permission mode), so it types none into it — say "
        f"it without the {opens} first"
    )


def opener(text: str) -> str:
    """The first character of ``text`` that a prompt keeps; ``""`` for none."""
    return next((c for c in text if not _dropped(c)), "")


def _dropped(char: str) -> bool:
    return char.isspace() or unicodedata.category(char) in _UNSEEN


def without_controls(text: str) -> str:
    """``text`` without its control characters but the line breaks and the tab: as it is typed, so
    that what is typed is what is checked and marked before (C0, DEL and C1 all go)."""
    return "".join(char for char in text if char in "\n\t\r" or unicodedata.category(char) != "Cc")


def paste(
    server: TmuxServer, pane_id: str, text: str, *, agent: str | None, marked: bool = False
) -> None:
    """Paste ``text`` into ``pane_id``, where ``agent`` runs as its launch record says (``None``:
    no agent's, as a pane the fleet did not start): the one step every message the fleet,
    the remote and the captain type into an agent goes through, and the one place
    :func:`typed_command` is enforced. A line the agent takes as its own command raises
    :class:`TypedCommand` before tmux is asked anything (a guard holds every other paste out
    of ``services``: ``tests/test_one_paste_types_every_message.py``).

    It leaves the text's marker, a ``tell`` of this process's sender, unless its caller has
    (``marked``): a text rlx typed that said nothing of it would read as the person's typing."""
    refused = typed_command(agent, text)
    if refused is not None:
        raise TypedCommand(refused)
    if not marked:
        prompt_origin.mark_origin(text, prompt_origin.TELL)
    server.paste(pane_id, text)


# --- the first message on the command line ---------------------------------------------------


def prompts_dir() -> Path:
    """Where first messages wait for their launcher: ``$AISQUARE_HOME/run/prompts``."""
    return paths.run_dir() / "prompts"


def write_prompt_file(agent_id: str, text: str) -> Path:
    """``text`` in a file only this user can read, named for the agent: the launcher reads
    and deletes it (:func:`take_prompt_file`). Written before the window opens, so the
    launch finds it; the spawn removes it when no window opened (:func:`discard_prompt_file`)."""
    folder = prompts_dir()
    folder.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        folder.chmod(0o700)
    path = folder / f"{agent_id}.txt"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    prompt_origin.mark_origin(
        text, prompt_origin.SPAWN
    )  # its first turn is the spawn's, not a person's
    return path


_PROMPT_FILE = re.compile(r"^agt_[0-9a-z]+\.txt$")
"""The name :func:`write_prompt_file` gives a first message: the agent's id, ``.txt``."""


class NotAPromptFile(ValueError):
    """A path ``launch --first-prompt-file`` was handed that no spawn wrote."""


def take_prompt_file(path: Path) -> str | None:
    """The first message at ``path``, and the file gone: read once, by the launch it was
    written for. ``None`` when it is not there, which is every launch after the first, a
    restart replaying the recorded command included: a restart is given a line of its own,
    never the old prompt.

    Only a file :func:`write_prompt_file` wrote is taken: ``<agent id>.txt`` directly in
    :func:`prompts_dir`, its real path (a link is followed first) and a regular file.
    Anything else raises :class:`NotAPromptFile` and is neither read nor deleted. The option
    is hidden, not private: pointed at ``~/.ssh/config``, the launch read it into the agent's
    first message and deleted it (review of #330, round 1)."""
    try:
        real = path.resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, RuntimeError) as exc:  # a link loop, a folder it may not read
        raise NotAPromptFile(f"{path} cannot be resolved ({exc})") from exc
    folder = prompts_dir().resolve()
    if real.parent != folder or not _PROMPT_FILE.match(real.name) or not real.is_file():
        raise NotAPromptFile(f"{path} is not a first-message file the fleet wrote")
    try:
        text = real.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    with contextlib.suppress(OSError):
        real.unlink()
    return text


def discard_prompt_file(path: Path) -> None:
    """Remove a first message no launch will read: its window never opened."""
    with contextlib.suppress(OSError):
        path.unlink()


def first_prompt_way(*, on_line: bool, setting: str) -> Way:
    """How an agent's first message reaches it: on the command line for one that takes it
    there (``capabilities.prompt_on_line``: Claude Code's ``claude -- "<prompt>"``,
    measured in P0-W0, and Codex's ``codex -- "<prompt>"``), typed for any other, and typed
    for every agent under ``[fleet] first_prompt = "type"``."""
    if setting == "type":
        return "typed"
    return "argv" if on_line else "typed"


def with_first_prompt(argv: Sequence[str], text: str, *, flag: str | None = None) -> list[str]:
    """``argv`` with ``text`` as the agent's first prompt: last, after ``--``, without which a
    prompt that starts with ``-`` is read as an option and Claude Code exits (P0-W0). Or with
    ``flag`` (``capabilities.prompt_flag``) as one word, ``<flag>=<text>``, for the same
    reason, and before a literal ``--`` of the line's own, behind which it is no option."""
    line = list(argv)
    if flag is None:
        return [*line, "--", text]
    at = line.index("--") if "--" in line else len(line)
    return [*line[:at], f"{flag}={text}", *line[at:]]


# --- acknowledgement -----------------------------------------------------------------------


def acked_reader(store: ContextStore, agent_id: str) -> Callable[[], bool]:
    """Whether ``agent_id``'s first message has started a turn, asked of ``store`` each time:
    its row reads ``acked`` (``store.mark_prompted``). The caller holds the one connection
    for the whole wait, as :func:`await_ack` does."""

    def acked() -> bool:
        row = store.get_fleet_agent(agent_id)
        return row is not None and row.first_prompt == "acked"

    return acked


def await_ack(
    agent_id: str,
    seconds: float,
    *,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
    over: Callable[[], bool] = lambda: False,
) -> bool:
    """Whether ``agent_id``'s first message starts a turn within ``seconds``, or before ``over``
    says that nothing more will come of it (its agent has ended; asked once a second): its
    ``UserPromptSubmit`` flips the row to ``acked`` (``store.mark_prompted``). One store
    connection for the whole wait, asked every :data:`ACK_POLL` (a store opened per look
    contends with the very write it waits for: ``cli.launch._await_fleet_row``). ``0``
    asks once."""
    deadline = monotonic() + seconds
    looks = 0
    with store_session() as store:
        while True:
            looks += 1
            if looks % round(1 / ACK_POLL) == 0 and over():
                return False
            row = store.get_fleet_agent(agent_id)
            if row is None or row.first_prompt is None:
                return False
            if row.first_prompt == "acked":
                return True
            if monotonic() >= deadline:
                return False
            sleep(ACK_POLL)


_FAILED_START = "failed-start:"
"""Store meta ``failed-start:<fleet row id>``: why the row's agent ended before its session
began, in the words of the launch that refused it or the last its window showed."""


def note_failed_start(agent_id: str, why: str) -> None:
    """Keep ``why`` for the row ``agent_id``, whose window alone says it otherwise. Never raises:
    the launch it is of has failed already."""
    with contextlib.suppress(Exception), store_session() as store:
        store.set_meta(f"{_FAILED_START}{agent_id}", " ".join(why.split())[:500])


def failed_start(agent_id: str) -> str | None:
    with contextlib.suppress(Exception), store_session() as store:
        return store.get_meta(f"{_FAILED_START}{agent_id}")
    return None


def overdue(agent: FleetAgent, now: datetime, seconds: float) -> bool:
    """Whether ``agent``'s first message is still ``pending`` past ``seconds``."""
    given = agent.first_prompt_at
    return (
        agent.first_prompt == "pending"
        and given is not None
        and (now - given).total_seconds() > seconds
    )


# --- typed, acknowledged -------------------------------------------------------------------


@dataclass(frozen=True)
class Delivered:
    """How a typed delivery ended (:func:`deliver_typed`)."""

    told: TellResult | PaneWrite
    """The writes, as :func:`type_then_enter` says them: a :class:`PaneWrite` when the paste
    did not go through, else a :class:`TellResult`."""
    acked: bool | None
    """``True``, a turn started on it; ``False``, none had when the delivery stopped;
    ``None``, nothing could say (a pane whose screen this reader does not know)."""
    presses: int
    """How many times Enter was pressed: 1, or more when the first one was swallowed."""
    refused: str | None = None
    """Why nothing was sent: a human's draft in the input box, or a human typing in the pane
    (:func:`draft_guard`), and nothing was typed; or a draft that landed beside the paste,
    and no Enter was pressed. ``told`` then says it too, as ``no``."""
    in_box: bool = False
    """``refused`` came after the paste: a draft appeared beside it, so the text sits in the
    input box with the human's, unsent, and ``refused`` says so. Nothing typed over a draft
    then, but the text was typed, and a caller says that, not "nothing types over" (#337)."""
    dialog: str | None = None
    """What was on the pane's screen, in the owner's words, when ``refused`` is a dialog's: the
    one its Enter would have answered (``deliver_typed``'s ``dialog``, TL1). Nothing was typed,
    or, with ``in_box``, typed and never sent: it came up as the text went in. A caller says
    what is open, never "nothing types over"."""
    unsafe: bool = False
    """``refused`` is the input box's or the text's own, no draft's (GS1): Claude Code's shell
    mode, a mark no reader knows, no box found on the screen, or a text that starts with ``!``.
    Nothing was typed, or, with ``in_box``, the text went in as the box turned to its shell
    mode and no Enter followed; either way a caller says ``refused`` as it stands, never
    "nothing types over" or "once the box is clear"."""


def holds(
    composer: str | None,
    text: str,
    *,
    chip: re.Pattern[str] | None = _PASTE_CHIP,
    chips: bool = True,
) -> bool:
    """Whether the input box (``composer``, :func:`screen.input_text`) holds ``text`` as it
    was pasted and nothing else: all of it, a part of it a wrapped box shows, the agent's
    chip for a paste alone in the box (``chip``: Claude Code's unless its reader names
    another, Kimi Code's, :class:`_BoxReader`), Claude Code's with its line breaks this
    text's, or Codex's (:data:`_FOLDED_PASTE`, its count this text's). A box a human
    cleared, or typed into, holds something else, and is never pressed again.

    A chip is ``text`` whatever its length: Claude Code folds shorter pastes in a short pane
    (:data:`_PASTE_CHIP`), and a three-line tell read as no chip of ours at 11 rows was
    refused as a draft, its chip left in the box to block every tell and stop after it (GS1's
    review, round 5). Asked so only once the text is pasted: before a paste, a chip is the
    owner's, and :func:`draft_guard` refuses it first. Claude Code counts a CRLF as two line
    breaks (five lines so pasted said ``+8 lines``; measured). A chip that says no lines is a
    text of one line longer than :data:`_CHIP_OVER` alone: read as any one-line text, the
    owner's long paste of one line, made while rlx waited to press Enter again on its own short
    tell, was taken for the tell and sent (round 6's review).
    Another agent's chip (Kimi Code's, #117) is the paste when it stands alone in the box and
    counts what ``text`` has: its lines (``[paste #1 +60 lines]``), or its characters
    (``[paste #1 1321 chars]``, #1044), so a person's own long paste is never taken for it.

    ``chips=False``: ``text`` is a line no agent folds into a chip (one short line: NR1's
    continue), so a chip in the box is never it but a person's own paste, which a chip alone
    hides whatever it holds (review of NR1, round 2).

    Compared with the whitespace out, as the box can show it neither way: its rows are read
    joined with a space, and Claude Code wraps a word that is wider than its box inside the
    word (a long path, a URL), so a space was read where there is none; and where it wraps
    at a space, it draws none. Compared with each run of whitespace read as one space, a tell
    holding such a word read as a human's draft beside ours, and was never sent: measured on
    Claude Code 2.1.318, as 0.9.2 read it too (#95, the manager's tell to a busy coder). And with
    Codex's scroll marks out, which its reader cannot tell from a text's own (:func:`_squashed`)."""
    if not composer:
        return False
    found = chip.match(composer) if chip is not None else None
    if found is not None:
        if not chips:
            return False  # none of the caller's words is ever a chip (NR1)
        alone = not composer[found.end() :].strip()
        breaks = text.count("\n") + text.count("\r")
        if chip is not _PASTE_CHIP:  # another agent's chip for a long paste (Kimi Code's, #117)
            said = found.groupdict()
            if said.get("lines") is not None:
                return alone and int(said["lines"]) == breaks + 1
            return alone and said.get("chars") == str(_units(text))
        if found[1] is None:
            return alone and not breaks and _units(text) > _CHIP_OVER
        return alone and int(found[1]) == breaks
    folded = _FOLDED_PASTE.fullmatch(composer.strip())
    if folded is not None:
        return chips and int(folded[1]) == len(text)
    shown, ours = _squashed(composer), _squashed(text)
    return shown == ours or (len(shown) >= min(len(ours), 40) and shown in ours)


def _units(text: str) -> int:
    """``text``'s length as Claude Code and Kimi Code count a paste: in UTF-16 units, as their
    strings are, a tab as :data:`_TAB_WIDTH`."""
    return len(text.replace("\t", " " * _TAB_WIDTH).encode("utf-16-le", "surrogatepass")) // 2


def holds_whole(composer: str | None, text: str) -> bool:
    """Whether the input box (``composer``) shows all of ``text`` and nothing else, compared as
    :func:`holds` compares: never a part of it, and no chip for it."""
    return bool(composer) and _squashed(composer or "") == _squashed(text)


_SCROLL_MARKS = str.maketrans("", "", "\u2191\u2193")
"""The arrows Codex draws at the right edge of a box that shows a text in part. Its reader takes
them off every row (``codex.input_text``), one the text ends a row with too."""


def _squashed(text: str) -> str:
    """``text`` as :func:`holds` compares it, as the input box can show it: its whitespace out,
    its accents and characters with no width as Claude Code keeps them
    (``prompt_origin.as_kept``), and none of :data:`_SCROLL_MARKS`. Compared as they are, a tell
    that named a file as macOS spells it never matched the box it was in, its Enter was held, and
    it held every tell and stop after it (GS1's review, round 8)."""
    return "".join(prompt_origin.as_kept(text).split()).translate(_SCROLL_MARKS)


def scrolled_with(lines: Sequence[str], text: str) -> bool:
    """Whether Claude Code's input box on ``lines`` (the captured rows) is scrolled with its
    mark out of sight (``screen.box_mark`` says ``""``) and its rows in sight are the end of
    ``text``, compared with the whitespace out as :func:`holds` compares: what the box shows
    once ``text`` is pasted into it empty and has more rows than the box may show. Claude Code
    keeps the end in sight, where the cursor is (measured on 2.1.352: a one-line text of 560
    characters and more at 80x24, 790 at 80x28, 80x30 and 100x24, 700 at 49x40; 520 and 500
    fit).

    Asked only right after rlx's own paste into a box :func:`deliver_typed` read empty, under
    the prompt's mark, of a text that does not start with ``!``: there the mark scrolled out of
    sight is the prompt's, and the text is rlx's. Read as a mark out of sight, which every
    typing path refuses (``screen.HIDDEN_MARK_REFUSED``), the Enter was held, the text left
    in the box, and every tell, pause and stop after it refused (GS1's review, round 7; rc's
    next tell sent both). Anywhere else such a box is the owner's, and held as before. However
    few characters are in sight: in a pane of 12 to 14 rows the box shows three rows, and a text
    that ends in a blank line and ``ok`` filled them with fewer than the 40 :func:`holds` asks
    for (round 8's review)."""
    if screen.box_mark(lines) != "":
        return False
    shown = _squashed(screen.input_text(lines) or "")
    return bool(shown) and _squashed(text).endswith(shown)


def cut_with(lines: Sequence[str], text: str) -> bool:
    """Whether Claude Code's input box on ``lines`` (the captured rows) is cut short by the pane,
    its bottom rule out of sight (:func:`screen.cut_box`), and its rows in sight are ``text``,
    compared as :func:`holds` compares: all of it under the prompt's mark, or its end where the
    box is scrolled. A pane of 11 rows or fewer shows so any text of three rows or more.

    Asked only where :func:`scrolled_with` is, right after rlx's own paste into a box read empty:
    found no box there, rlx left its own ordinary tell in it, and every tell, pause and stop
    after it was refused (GS1's review, round 8). Rows that only start ``text`` (a pane of 9 rows
    hides the last) are held: what else the box holds is out of sight."""
    cut = screen.cut_box(lines)
    if cut is None:
        return False
    mark, inside = cut
    shown, ours = _squashed(inside), _squashed(text)
    if mark == screen.PROMPT_MARK:
        return bool(shown) and shown == ours
    return mark == "" and bool(shown) and ours.endswith(shown)


def _own_box(lines: Sequence[str], text: str) -> bool:
    """Whether the box on ``lines``, part of it out of sight, holds rlx's ``text`` right after its
    paste (:func:`scrolled_with`, :func:`cut_with`): then it is no dialog, whatever its words."""
    return scrolled_with(lines, text) or cut_with(lines, text)


@dataclass(frozen=True)
class _BoxReader:
    """How a typed delivery reads an agent's input box off its screen (escapes kept): what sits
    in it, what dialog is drawn over it, and what it draws for a long paste."""

    composer: Callable[[Sequence[str]], str | None]
    modal: Callable[[Sequence[str]], str | None]
    chip: re.Pattern[str] | None


_CLAUDE_BOX = _BoxReader(screen.input_text, screen.modal_showing, _PASTE_CHIP)
"""Claude Code's input box, read by its own module: every box a delivery reads but an agent's
that reads its own (:func:`_box_reader`)."""


def _box_reader(agent: str | None) -> _BoxReader:
    """The reader of ``agent``'s input box: its own where its screen declares one
    (``AgentScreen.composer_on_screen``: Kimi Code's, #117), read off its rows with the escapes
    stripped, as each reader of its screen is, its dialogs its screen's (``AgentScreen.
    modal``) and its paste its chip; else Claude Code's (:data:`_CLAUDE_BOX`), as before."""
    adapter = recorded_adapter(agent)
    own = adapter.screen if adapter is not None else None
    if own is None or own.composer_on_screen is None:
        return _CLAUDE_BOX
    found, reads = own, own.composer_on_screen

    def composer(lines: Sequence[str]) -> str | None:
        return reads(screen.strip_escapes(lines))

    def modal(lines: Sequence[str]) -> str | None:
        return found.modal(screen.strip_escapes(lines))

    return _BoxReader(composer, modal, own.paste_chip)


def _box(server: TmuxServer, pane_id: str) -> list[str] | None:
    """The pane's screen, escapes kept, or ``None`` when tmux would not show it."""
    try:
        return server.capture(pane_id).lines
    except TmuxError:
        return None


def deliver_typed(
    server: TmuxServer,
    pane_id: str,
    text: str,
    label: str,
    *,
    press: str,
    acked: Callable[[], bool] | None,
    reads_box: bool,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
    agent: str | None,
    done: str = "typed into its pane at its prompt",
    what: str = "the text",
    guard: float | None = None,
    re_press: tuple[float, ...] = RE_PRESS,
    last_wait: float = LAST_WAIT,
    gap: float = ENTER_GAP,
    origin: str | None = None,
    ours: tuple[str, ...] = (),
    dialog: DialogRead | None = None,
    may_paste: bool = True,
    chips: bool = True,
    ack_grace: float = 0.0,
    claude_box: bool = True,
) -> Delivered:
    """Paste ``text`` into a ready pane, check it is in the input box, press Enter, and see a
    turn start; press Enter again only while it provably did not.

    ``dialog``, when given, reads the pane's screen as its own agent reads it (the captured
    rows, escapes kept: ``services.captain.screen.typing_refused``, a :data:`DialogRead`) for
    what an Enter there would answer, in the owner's words. It is asked last before the paste:
    anything named, and nothing is typed (``Delivered.refused`` and ``Delivered.dialog``), as at
    a draft; and with the text pasted before each Enter, where the agent's own input holding
    that text is no dialog. Again
    right before the first Enter (step 3), and nothing is pressed. At a
    dialog an Enter picks its highlighted choice, which at Claude Code's account prompt was
    Exit Claude Code (TL1). And it is what stops a press again (step 5); without it, the box
    reader's own (:func:`_box_reader`: Claude Code's :func:`screen.modal_showing`, or the
    agent's screen's) does, as before. A screen tmux will not
    show names nothing, as the draft guard reads it: the paste meets that tmux next.

    ``guard``, when given, is ``[fleet] draft_quiet_seconds``, and :func:`draft_guard` is
    asked first: a human's draft in the box, or a human typing, and nothing is typed
    (``Delivered.refused``); the box read there only with ``claude_box``, where the pane runs
    Claude Code (any other agent's pane is asked the typing lease alone). A box that already
    holds exactly this text — a nudge whose Enter was dropped last time — is not pasted into
    again: it is sent. So is one holding
    any of ``ours``, the other words this same delivery has been typed as (the nudge an older
    rlx typed, ``core.prompt_origin.WAKE_TEXTS``, left there before an upgrade): what the box
    holds is then the text pressed, read and marked. ``may_paste=False`` sends only that: a
    box that holds none of them is typed nothing (``Delivered.refused`` is :data:`NOT_IN_BOX`),
    for a caller whose earlier paste may never have arrived, where a second copy must not land
    beside a late first (NR1's continue after a ``maybe``; ``fleet.type_line``'s ``paste``,
    named so here as :func:`paste` is the one step it pastes through). ``chips=False``: neither
    ``text`` nor ``ours`` is ever folded into a paste chip (:func:`holds`), so a box showing one
    holds a person's paste, in the guard, the box read before the paste and every read after it.
    ``re_press`` and ``last_wait`` are the schedule; a caller that must not wait a minute (a
    nudge, inside another agent's board write) passes a shorter one.

    The caller has waited for the pane to be ready (``fleet._type_prompt``: Claude Code's
    input box drawn, no dialog). ``reads_box``: the pane is Claude Code's, whose box this
    module reads (:func:`screen.input_text`: its box at whatever height a long text grew it to,
    TL1), or the agent's screen reads its own (:func:`_box_reader`: Kimi Code's, for a spawn's
    first prompt, #117). Into Claude Code's box nothing is typed (``Delivered.refused``,
    GS1) for a text that starts with
    ``!``, which turns an empty box into Claude Code's shell mode as it is pasted, nor at a box
    drawn under a mark other than the prompt's (its shell mode, where the Enter runs the box as
    a shell command, or a mark no reader here knows), asked before the draft guard, whose words
    for it would be a draft's; nor, after the dialog reader, at a screen where no box is found:
    a layout no reader here knows, where the text and its Enter could land anywhere. fleet tell
    typed into an owner's ``!`` draft, and Claude Code ran the two joined as one command. An
    agent's own box (Kimi Code's) is read by its own reader alone, never Claude Code's: its
    commands are refused before (:func:`typed_command`), and its box not drawn is one Enter,
    as before. Then:

    1. Paste (bracketed, as every paste is).
    2. Render check: read the box every :data:`RENDER_POLL`, up to :data:`RENDER_WAIT`,
       until it holds the text (:func:`holds`). A box that by then holds something else —
       a human typed between the guard and the paste — is never pressed: the delivery is
       ``refused``, as by the guard (a tell is filed as a note, a nudge waits).
    3. ``gap`` (:data:`ENTER_GAP` unless given: the fleet gives Codex's longer one), then
       Enter as its own tmux call. With ``dialog`` given, the screen is read once more right
       before that Enter (:func:`held_at_the_enter`): a dialog that came up as the text went
       in, or an input box no longer drawn, and nothing is pressed (``refused``, with
       ``in_box``: the text may sit unsent behind it; ``dialog``, what is open).
    4. Acknowledge: ``acked()`` (the agent's ``UserPromptSubmit``), asked every
       :data:`ACK_POLL`. With no ``acked`` (an agent without hooks), the box no longer
       holding the text is the screen's word that it was sent.
    5. Press again, at most eight times after the waits in :data:`RE_PRESS`, **only while**
       no acknowledgement has come, the box still holds the text, and no dialog is drawn.
       Stop at once when the box is empty, holds anything else, or a dialog shows: a human
       is typing, or the Enter brought up a question an Enter would answer.

    ``ack_grace``: once the box no longer holds the text, how long its acknowledgement may still
    take before none is said to have come; ``0`` asks once, as before. Kimi Code's first prompt
    makes its session, two hooks of their own before the acknowledgement, which took longer than
    the first wait on a loaded machine though the box had let go of it (#117).

    ``origin``, when given, is the kind of prompt this is (``core.prompt_origin``: ``tell``,
    ``spawn``, ``wake``…): a marker for the text is left before the paste, so the turn it starts
    records who sent it, and withdrawn when the paste did not go through.

    ``agent`` is the pane's, as its launch record says: a line it takes as its own command
    (:func:`typed_command`) raises :class:`TypedCommand`, nothing typed, before the guard.

    This narrows ``type_then_enter``'s "never a second Enter" rule (review of #259, round
    10) rather than dropping it: a second Enter is pressed only when the first one provably
    did not submit, with the text still there and nothing else on the screen (W0: one
    Enter after the box submitted every stranded prompt). Without ``reads_box`` nothing
    proves that, so one Enter is all there is, as before.
    """
    _refuse_a_command(agent, text)
    owned = (text, *(one for one in ours if one != text))
    reader = _box_reader(agent)
    # GS1's checks of the box's marks are Claude Code's, read by its own module; an agent
    # whose screen reads its own box (Kimi Code's, #117) is read by that reader alone.
    claude = reader is _CLAUDE_BOX
    unsafe = _unsafe_box(server, pane_id, text) if reads_box and claude else None
    if unsafe is not None:
        return Delivered(TellResult("no", unsafe), None, 0, refused=unsafe, unsafe=True)
    if guard is not None:
        why = draft_guard(
            server, pane_id, ours=owned, quiet=guard, chips=chips, claude_box=claude_box
        )
        if why is not None:
            return Delivered(TellResult("no", why), None, 0, refused=why)
    if dialog is not None:
        showing = dialog_up(server, pane_id, dialog)
        if showing is not None:
            why = f"its pane shows {showing}, where an Enter would answer it"
            return Delivered(TellResult("no", why), None, 0, refused=why, dialog=showing)
    # No box drawn is a screen this reader does not know (a layout it does not parse, a pane
    # past its wait): in Claude Code's box its words could land anywhere, and nothing is
    # typed there (GS1; one Enter went in before); an agent's own box not drawn is one
    # Enter, as before (#117). A screen tmux will not show is the paste's to meet next.
    seen = _box(server, pane_id) if reads_box else None
    box = reader.composer(seen) if seen is not None else None
    if seen is not None and box is None and claude:
        why = screen.NO_BOX_REFUSED
        return Delivered(TellResult("no", why), None, 0, refused=why, unsafe=True)
    reads_box = reads_box and box is not None
    left = (
        next((one for one in owned if holds(box, one, chip=reader.chip, chips=chips)), None)
        if guard is not None and reads_box
        else None
    )
    waiting = left is not None
    if not waiting and not may_paste:
        return Delivered(TellResult("no", NOT_IN_BOX), None, 0, refused=NOT_IN_BOX)
    if left is not None:
        text = left  # the words in the box are what the Enter sends: read and marked as such
    # Pasted into a box read empty under the prompt's mark (``_unsafe_box`` passed, and no
    # text of ours or anyone's was in it): its mark scrolled out of sight is the prompt's, and
    # rows in sight that end the text are ours (:func:`scrolled_with`), as are the text's own
    # rows in a box the pane cuts short (:func:`cut_with`).
    fresh = reads_box and claude and box == "" and not waiting
    marker = prompt_origin.mark_origin(text, origin) if origin is not None else None
    pasted = (
        PaneWrite("yes", what)
        if waiting
        else pane_write(
            what,
            lambda: paste(server, pane_id, text, agent=agent, marked=origin is not None),
        )
    )
    if pasted.typed != "yes":
        if pasted.typed == "no":
            prompt_origin.unmark_origin(marker)
        return Delivered(pasted, None, 0)
    if reads_box:
        deadline = monotonic() + RENDER_WAIT
        while not (
            holds(
                shown := reader.composer(drawn := _box(server, pane_id) or []),
                text,
                chip=reader.chip,
                chips=chips,
            )
            or (fresh and _own_box(drawn, text))
        ):
            if monotonic() >= deadline:
                if claude and screen.box_mark(drawn) not in (None, screen.PROMPT_MARK):
                    # Its box turned to Claude Code's shell mode as the text went in (the
                    # owner's `!`): an Enter would run it as a shell command (GS1).
                    why = (
                        f"once {what} went in, {screen.box_unsafe(drawn)}: nothing was "
                        f"pressed, and {what} may sit unsent in its input box"
                    )
                    return Delivered(
                        TellResult("no", why), None, 0, refused=why, in_box=True, unsafe=True
                    )
                if shown:
                    # A human typed between the guard and the paste: their keys sit beside
                    # ours, and Enter would send both (review of #337). Nothing is pressed.
                    why = (
                        f"a draft appeared in its input box while {what} was being typed; ours "
                        "is in the box with it, unsent, and nothing was sent"
                    )
                    return Delivered(TellResult("no", why), None, 0, refused=why, in_box=True)
                break
            sleep(RENDER_POLL)
    sleep(gap)
    if dialog is not None or reads_box:
        # Right before the first Enter, the screen as it is now: a dialog that came up as the
        # text went in (a start's question, a permission prompt, Claude Code's account prompt)
        # takes the Enter for its highlighted choice, and a box no longer drawn was replaced by
        # something (TL1, review of #940). Each Enter after it is pressed straight after the
        # same reading of the screen (step 5).
        held = held_at_the_enter(
            server,
            pane_id,
            dialog,
            text,
            what,
            reads_box=reads_box,
            reader=reader,
            fresh=fresh,
        )
        if held is not None:
            showing, why = held
            return Delivered(
                TellResult("no", why), None, 0, refused=why, in_box=True, dialog=showing
            )
    presses = 0
    stopped: str | None = None
    for wait in (*re_press, last_wait):
        entered = pane_write("Enter", lambda: server.send_keys(pane_id, "Enter"))
        presses += 1
        if entered.typed != "yes":
            refused = replace(
                entered, typed="unsent" if entered.typed == "no" else entered.typed, went=(what,)
            )
            return Delivered(pasted_unsent(refused, label, press=press), False, presses)
        if not reads_box:
            taken = acked() if acked is not None else None
            return Delivered(TellResult("yes", done), taken, presses)
        if _ack_within(wait, acked, sleep=sleep, monotonic=monotonic):
            return Delivered(TellResult("yes", done), True, presses)
        lines = _box(server, pane_id)
        if lines is None:
            stopped = "tmux would not show its screen"
            break
        if fresh and _own_box(lines, text):
            continue  # still there, part of it out of sight: no dialog, and nothing but ours
        came_up = dialog(lines, text) if dialog is not None else reader.modal(lines)
        if came_up is not None:
            stopped = f"{came_up} came up"
            break
        if claude and screen.box_mark(lines) not in (None, screen.PROMPT_MARK):
            stopped = screen.box_unsafe(lines)  # its shell mode: an Enter would run it (GS1)
            break
        if not holds(reader.composer(lines), text, chip=reader.chip, chips=chips):
            if acked is None:  # no hook to ask: the box let go of it
                return Delivered(TellResult("yes", done), None, presses)
            if ack_grace and _ack_within(ack_grace, acked, sleep=sleep, monotonic=monotonic):
                return Delivered(TellResult("yes", done), True, presses)
            stopped = "its input box no longer holds it"
            break
    if acked is not None and acked():
        return Delivered(TellResult("yes", done), True, presses)
    if stopped is None:
        return Delivered(
            TellResult(
                "unsent",
                f"pasted it at its prompt and pressed Enter {presses} times, and it is still in "
                f"its input box — {press} to send it",
            ),
            False,
            presses,
        )
    return Delivered(
        TellResult("yes", f"{done}, but no turn has started on it yet ({stopped})"),
        False,
        presses,
    )


def dialog_up(server: TmuxServer, pane_id: str, read: DialogRead) -> str | None:
    """What ``read`` names on ``pane_id``'s screen now (the captured rows, escapes kept), that an
    Enter typed there would answer: ``deliver_typed``'s ``dialog``, asked before its paste, so
    with no text (a draft is no place to type). A screen tmux will not show names nothing, as
    :func:`draft_guard` reads it."""
    lines = _box(server, pane_id)
    return read(lines, None) if lines is not None else None


def held_at_the_enter(
    server: TmuxServer,
    pane_id: str,
    read: DialogRead | None,
    text: str,
    what: str,
    *,
    reads_box: bool = False,
    reader: _BoxReader = _CLAUDE_BOX,
    fresh: bool = False,
) -> tuple[str | None, str] | None:
    """Why no Enter may follow the paste of ``text`` into ``pane_id``, read off its screen right
    before the Enter, or ``None``: ``(what read names, why)`` for a dialog ``read`` names, asked
    with ``text`` (the agent's own input holding it is no dialog; an Enter at anything else it
    names answers that), or ``(None, why)`` where the pane's input box is one this module reads
    (``reads_box``, drawn before the paste, read by ``reader``: the agent's own, Kimi Code's,
    or Claude Code's) and none is drawn now: something no reader names
    took its place; or one drawn under a mark other than the prompt's (Claude Code's shell
    mode, :func:`screen.box_unsafe`, read in its box alone), where the Enter would run it as
    a shell command (GS1).
    Either way the text went in and may sit unsent behind it, and ``why`` says so. A box still
    drawn, empty, is a paste not drawn yet, and its Enter is pressed as before: an Enter in an
    empty box sends nothing. A screen tmux will not show names nothing: the Enter meets that
    tmux. ``read`` ``None``: no dialog is read, the box alone. ``fresh``: ``text`` was pasted
    into the box read empty under the prompt's mark, so a box scrolled with that mark out of
    sight and the end of ``text`` in sight is ``text`` (:func:`scrolled_with`), as is one the
    pane cuts short that shows it (:func:`cut_with`): pressed, whatever dialog its words name."""
    lines = _box(server, pane_id)
    if lines is None or (fresh and _own_box(lines, text)):
        return None
    showing = read(lines, text) if read is not None else None
    if showing is not None:
        return showing, (
            f"its pane shows {showing}, which came up as {what} went in, where an Enter would "
            f"answer it: nothing was pressed, and {what} may sit unsent in its input box"
        )
    mark = screen.box_mark(lines) if reader is _CLAUDE_BOX else None
    if reads_box and mark not in (None, screen.PROMPT_MARK):
        return None, (
            f"once {what} went in, {screen.box_unsafe(lines)}: nothing was pressed, and {what} "
            "may sit unsent in its input box"
        )
    if reads_box and reader.composer(lines) is None:
        return None, (
            f"its input box was gone once {what} went in, so nothing was pressed: {what} may "
            "sit unsent in it"
        )
    return None


def _unsafe_box(server: TmuxServer, pane_id: str, text: str) -> str | None:
    """Why ``text`` may not go into Claude Code's input box on ``pane_id`` whatever its draft
    and its dialogs, in plain words, or ``None`` (GS1): a text that starts with its shell mark,
    which turns an empty box into its shell mode as it is pasted (:func:`screen.text_unsafe`),
    or a box drawn under a mark other than the prompt's (:func:`screen.box_unsafe`: its shell
    mode, where an Enter runs the box as a shell command, or a mark no reader here knows). No
    box found at all is :func:`deliver_typed`'s to refuse, after the dialog reader, which names
    what stands there instead. A screen tmux will not show names nothing: the paste meets that
    tmux next."""
    unsafe = screen.text_unsafe(text)
    if unsafe is not None:
        return unsafe
    lines = _box(server, pane_id)
    if lines is None or screen.box_mark(lines) is None:
        return None
    return screen.box_unsafe(lines)


def _composer(server: TmuxServer, pane_id: str, reader: _BoxReader = _CLAUDE_BOX) -> str | None:
    lines = _box(server, pane_id)
    return reader.composer(lines) if lines is not None else None


def in_the_box(server: TmuxServer, pane_id: str, *, agent: str | None) -> str | None:
    """What ``agent``'s input box on ``pane_id`` holds, or ``None`` where none is to be read."""
    return _composer(server, pane_id, _box_reader(agent))


def wakes_in_box(server: TmuxServer, pane_id: str, *, agent: str | None) -> tuple[str, ...]:
    """What ``agent``'s input box on ``pane_id`` holds where that is the fleet's wake line, once
    or several times over, and nothing else (``prompt_origin.is_wake``); else nothing (WK1). Two
    posts at the same moment each typed the line, and the two read as a person's draft, which
    held back every later wake. A letter more, a space between two of them or a paste chip is a
    person's. Blanks at a row's end, or two in a row, are not to be seen on a screen."""
    there = in_the_box(server, pane_id, agent=agent)
    return (there,) if there and prompt_origin.is_wake(there) else ()


# --- the draft guard (P0-W2, #276) ----------------------------------------------------------


def typing_lease(server: TmuxServer, pane_id: str) -> Path:
    """The file ``asq`` touches while someone types into ``pane_id`` on ``server``:
    ``$AISQUARE_HOME/run/typing/<socket>-<server>-<pane>``, its mtime the last key.

    ``<server>`` is a digest of the socket's real path (:meth:`TmuxServer.socket_path`), not
    its name alone: every fleet server is named ``asq`` and numbers its panes from ``%0``, so a
    key typed into ``%1`` on one held every write to ``%1`` on another ``asq`` at another path
    (review of #337). The same server asked by name or at its path is one lease."""
    try:
        where = str(server.socket_path().resolve())
    except TmuxUnavailable:
        where = server.socket  # no POSIX uid: no tmux server either
    digest = hashlib.sha256(where.encode()).hexdigest()[:12]
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{server.socket}-{digest}-{pane_id.lstrip('%')}")
    return paths.run_dir() / "typing" / name


def touch_typing_lease(server: TmuxServer, pane_id: str) -> None:
    """Say someone is typing into ``pane_id`` now (``asq``'s ``_forward``). Never raises: a home
    that cannot be written costs the lease, and the input box is still read."""
    path = typing_lease(server, pane_id)
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def human_typing(
    server: TmuxServer, pane_id: str, *, quiet: float, now: float | None = None
) -> bool:
    """Whether someone typed into ``pane_id`` in ``asq`` within the last ``quiet`` seconds."""
    try:
        touched = typing_lease(server, pane_id).stat().st_mtime
    except OSError:
        return False
    return (time.time() if now is None else now) - touched < quiet


DRAFT_REFUSED: Final = "a draft is in its input box"
""":func:`draft_guard`'s refusal for a box holding text that is not the caller's."""
TYPING_REFUSED: Final = "someone is typing in its pane"
""":func:`draft_guard`'s refusal while a person types into the pane in ``asq``."""
NOT_IN_BOX: Final = "its input box does not hold it"
""":func:`deliver_typed`'s refusal with ``may_paste=False`` where the box holds none of the
text's words: nothing was typed, and nothing pressed."""


def draft_guard(
    server: TmuxServer,
    pane_id: str,
    *,
    ours: str | tuple[str, ...] | None = None,
    quiet: float,
    chips: bool = True,
    claude_box: bool = True,
) -> str | None:
    """Why typing into ``pane_id`` now would land in a human's draft, or ``None`` to go ahead.

    Two signals, either one enough. Claude Code's input box holds text that is not ``ours``
    (one text, or each of several: :func:`deliver_typed`'s; :func:`screen.input_text`: the
    dim placeholder and suggestion are not a draft); and
    someone typed into the pane in ``asq`` within ``quiet`` seconds (:func:`human_typing`),
    which also covers a draft the box reader cannot see — a long one wrapped past the box,
    a binary that is not Claude Code. A human at ``tmux attach`` leaves no lease; the box
    reader covers them. A screen tmux will not show is no draft.

    The box is read only with ``claude_box``, where the pane runs Claude Code: its reader
    takes any mark between two rules for its box's, and read off Codex's screen it found
    Codex's composer (framed by rules since 0.174.0, its mark U+203A) and read its placeholder
    as a draft, so every tell to a Codex agent was refused (GS1, CI on 0.174.0). Any other
    agent's pane is asked the lease alone, as before GS1.

    Claude Code's chip for a long paste (:data:`_PASTE_CHIP`) is a draft here whatever
    ``ours`` holds: asked before anything is pasted, the chip cannot say whose paste it is, and
    the owner's own, unsent, was read as the text a delivery had pasted and was sent with
    its Enter (GS1, round 5).

    ``chips``: as :func:`holds` reads ``ours``.
    """
    if human_typing(server, pane_id, quiet=quiet):
        return TYPING_REFUSED
    if not claude_box:
        return None
    composer = _composer(server, pane_id)
    owned = (ours,) if isinstance(ours, str) else (ours or ())
    if composer and _PASTE_CHIP.match(composer):
        return DRAFT_REFUSED
    if composer and not any(holds(composer, one, chips=chips) for one in owned):
        return DRAFT_REFUSED
    return None


def prompted_since(store: ContextStore, session_id: str, since: datetime) -> Callable[[], bool]:
    """The acknowledgement of a tell or a nudge typed at ``since``: the session's
    ``UserPromptSubmit`` stamped ``prompted_at`` past it (``store.mark_prompted``). Asked of
    ``store``, the one connection the caller holds for the wait."""

    def acked() -> bool:
        session = store.get_session(session_id)
        return (
            session is not None
            and session.prompted_at is not None
            and (session.prompted_at >= since)
        )

    return acked


def _ack_within(
    seconds: float,
    acked: Callable[[], bool] | None,
    *,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
) -> bool:
    """Whether ``acked()`` says yes within ``seconds``; with no ``acked``, wait them out."""
    deadline = monotonic() + seconds
    while True:
        if acked is not None and acked():
            return True
        if monotonic() >= deadline:
            return False
        sleep(ACK_POLL)


# --- how one write into a pane ended (moved from services.fleet) ----------------------------


Typed = Literal["yes", "no", "unsent", "maybe"]
"""How a write into an agent's pane ended (:class:`PaneWrite`, :class:`TellResult`), and how a
spawn's prompt or a replacement's first line reached it (:func:`_type_prompt`): the word an
audit line says. ``yes``, all of it went through; ``no``, tmux refused it and typed
nothing; ``unsent``, it is at the agent's prompt but its Enter did not go through, so an
Enter sends it; ``maybe``, tmux did not answer in time, and it may still arrive. ``unsent``
was ``no``, and a caller retrying on ``no`` pasted a second copy beside the first, both
submitted by the next Enter (review of #259, round 12, 2/9). The receipts said it in a
vocabulary of their own, ``True``/``False``/``unsent``/``maybe``, translated from this one
by hand, which is how a tell had no word for ``unsent`` (9/9). Their JSON still says
``true`` and ``false`` (:func:`prompt_typed_json`); a ``False``, "NOT typed … Tell it what
to do", for the other two had the Tell go in beside the first copy (round 11, 2/13)."""


def prompt_typed_json(typed: Typed | None) -> bool | str | None:
    """A receipt's ``prompt_typed`` as the CLI's JSON and the remote's answer say it: ``true``,
    typed and sent; ``false``, not typed; ``unsent`` and ``maybe`` as their words."""
    return None if typed is None else {"yes": True, "no": False}.get(typed, typed)


@dataclass(frozen=True)
class TellResult:
    """How a message reached (or did not reach) an agent: ``typed`` as :class:`PaneWrite` says
    it, ``yes`` once its text and its Enter went through; ``unsent``, its text is at the
    agent's prompt and its Enter was refused; ``maybe``, tmux did not answer in time with one
    of them, which may still arrive. One field for them all, as on
    :class:`PaneWrite`: ``delivered`` and a ``maybe`` beside it could say "delivered, maybe"
    (review of #259, round 11, 13/13)."""

    typed: Typed
    how: str
    dialog: str | None = None
    """What came up on the pane's screen as the text went in, in the owner's words, where no
    Enter followed (:func:`type_then_enter`'s ``dialog``, TL1): ``typed`` is ``no``, and the
    text may sit unsent behind it."""

    @property
    def delivered(self) -> bool:
        """Whether the message went in and was sent: ``typed`` is ``yes``."""
        return self.typed == "yes"


@dataclass(frozen=True)
class PaneWrite:
    """How one write into an agent's pane ended (:func:`pane_write`): ``yes``, tmux typed it;
    ``no``, tmux refused it and typed nothing; ``unsent``, refused past the writes of its chain
    that went in (``went``), or past a part of it (``TmuxPartlyTyped``); ``maybe``, tmux did
    not answer in time (``TmuxTimedOut``), and a wedged server may still type it once it
    recovers, or the rest of a part it typed.

    Every write that types into an agent on someone's word asks it here: the remote's tell
    in each of its modes, its Escapes, ``send-keys`` and quick answers, and ``fleet tell``.
    A ``maybe`` is said by :meth:`late` and audited ``…=maybe``. It is never "nothing was
    typed", nor advice to type it again: a second paste is submitted beside the first, and
    a second Enter answers whatever prompt the first one's message brought up. Rounds 7 to
    9 of #259's review taught that to one call site at a time, each in words of its own,
    and the sites not reached yet took a timeout for a refusal (round 10, 8/9).
    """

    typed: Typed
    what: str
    error: TmuxError | None = None
    went: tuple[str, ...] = ()
    """The writes of a chain (:func:`pane_writes`) that went through before ``what``, which are
    in the pane whatever came of it: refused past them, it is ``unsent``."""

    def said(self, label: str, *, press: str, again: str = "send it again") -> str:
        """The sentence for an ``unsent`` or ``maybe`` write into ``label``'s pane: past a write
        that went in (``went``), what waits at its prompt, or its Enter on its way
        (:func:`pasted_unsent`, ``press``); otherwise what tmux may still type (:meth:`late`,
        ``again``). A ``no`` typed nothing, and its caller words it."""
        if self.went:
            return f"{label}: {pasted_unsent(self, label, press=press, put='typed').how}"
        return self.late(label, again=again)

    @property
    def audited(self) -> str:
        """The word its audit line ends on: ``failed`` for a ``no``, else ``delivered=…``."""
        return "failed" if self.typed == "no" else f"delivered={self.typed}"

    def late(self, label: str, *, then: str = "", again: str = "send it again") -> str:
        """``maybe``'s sentence: ``what`` may still reach ``label``'s pane (and ``then``), or a
        part of it did, and an ``unsent`` part's, so its live screen is read before anyone does
        ``again``."""
        error = self.error
        read = f"read its live screen before you {again}"
        if isinstance(error, TmuxPartlyTyped):
            typed = f"tmux typed {error.typed} of the {error.size} bytes of {self.what} into"
            if isinstance(error.cause, TmuxTimedOut):
                return (
                    f"{typed} {label}'s pane, then did not answer in time ({error.cause}): "
                    f"more of it may still arrive{then} — {read}"
                )
            return f"{typed} {label}'s pane, then refused the rest ({error.cause}){then} — {read}"
        return (
            f"tmux did not answer in time with {self.what} for {label}'s pane ({error}): "
            f"it may still arrive{then} — {read}"
        )


def pane_write(what: str, write: Callable[[], object]) -> PaneWrite:
    """``write()``, which types ``what`` into an agent's pane, and how it ended
    (:class:`PaneWrite`). ``TmuxError`` is every way a tmux call fails (``core.tmux._tmux``),
    ``TmuxTimedOut`` the one way that may still happen, and ``TmuxPartlyTyped`` a write of
    several calls that failed past its first: ``core.tmux`` says which of its calls timed out
    (review of #259, round 11, 7/13). Past a refusal no more of it can arrive: ``unsent``, not
    ``maybe``, which audited it ``delivered=maybe`` (round 12, 7/9)."""
    try:
        write()
    except TmuxPartlyTyped as exc:
        return PaneWrite("maybe" if isinstance(exc.cause, TmuxTimedOut) else "unsent", what, exc)
    except TmuxTimedOut as exc:
        return PaneWrite("maybe", what, exc)
    except TmuxError as exc:
        return PaneWrite("no", what, exc)
    return PaneWrite("yes", what)


def pane_writes(*writes: tuple[str, Callable[[], object]] | None) -> PaneWrite:
    """``writes`` in turn, each ``(what, write)`` as :func:`pane_write` takes it (``None``: none
    here), up to the first that did not go through: how that one ended, its ``what`` saying
    which it was and ``went`` the ones before it, in the pane; the last one's when all did.
    What comes after a write tmux refused or did not answer would land beside it, or ahead of
    what may still arrive. ``send-keys`` and a quick answer chained it by hand, the first
    beside a stand-in "nothing" write (review of #259, round 11, 12/13). And each worked out
    by hand what was in the pane before the write that failed, a quick answer not at all
    (round 12, 1/9 and 8/9): :meth:`PaneWrite.said` says it, :attr:`PaneWrite.audited`
    audits it."""
    wrote = PaneWrite("yes", "nothing")
    went: tuple[str, ...] = ()
    for what, write in filter(None, writes):
        wrote = pane_write(what, write)
        if wrote.typed != "yes":
            typed: Typed = "unsent" if went and wrote.typed == "no" else wrote.typed
            return replace(wrote, typed=typed, went=went)
        went = (*went, what)
    return wrote


def type_then_enter(
    server: TmuxServer,
    pane_id: str,
    text: str,
    label: str,
    *,
    press: str,
    agent: str | None,
    done: str = "typed into its pane at its prompt",
    what: str = "the text",
    gap: float = 0.0,
    sleep: Callable[[float], None] = time.sleep,
    origin: str | None = None,
    dialog: DialogRead,
) -> TellResult | PaneWrite:
    """Paste ``text`` (``what``) at the prompt in ``label``'s pane, then press Enter, ``gap``
    seconds later as a key of its own (``services.fleet._KEY_GAP``: Codex takes keys that
    arrive in one burst for a paste, Enter included): how every
    message is typed into an agent, by :func:`tell`, a spawn's prompt (:func:`_type_prompt`)
    and the remote's paste (``remote_actions.action_paste``).

    A paste that did not go through is answered as its :class:`PaneWrite`, its caller's to
    say: a tell files the text as a note, the remote refuses with a 409, a spawn notes it.
    Past the paste the text is at the prompt, and the answer is how the Enter ended:
    ``done``, or :func:`pasted_unsent` (``press``). The three wrote paste, Enter and
    :func:`pasted_unsent` out each in words of its own (review of #259, round 11, 12/13).

    ``origin`` leaves a marker for the text first, as :func:`deliver_typed` does, and ``agent``
    is the pane's: a line it takes as its own command raises :class:`TypedCommand` first.
    ``dialog`` (required: every caller has an agent to read the screen by) reads the screen
    right before the Enter, as :func:`deliver_typed` does (:func:`held_at_the_enter`): a dialog
    that came up as the text went in, and nothing is pressed, the answer ``no`` with
    :attr:`TellResult.dialog` naming it (the text may sit unsent behind it).
    """
    _refuse_a_command(agent, text)
    marker = prompt_origin.mark_origin(text, origin) if origin is not None else None
    pasted = pane_write(
        what, lambda: paste(server, pane_id, text, agent=agent, marked=origin is not None)
    )
    if pasted.typed != "yes":
        if pasted.typed == "no":
            prompt_origin.unmark_origin(marker)
        return pasted
    sleep(gap)
    held = held_at_the_enter(server, pane_id, dialog, text, what)
    if held is not None:
        showing, why = held
        return TellResult("no", why, dialog=showing)
    entered = pane_write("Enter", lambda: server.send_keys(pane_id, "Enter"))
    if entered.typed == "yes":
        return TellResult("yes", done)
    typed: Typed = "unsent" if entered.typed == "no" else entered.typed
    return pasted_unsent(replace(entered, typed=typed, went=(what,)), label, press=press)


def _refuse_a_command(agent: str | None, text: str) -> None:
    """:func:`paste`'s refusal, raised before a delivery leaves its marker or reads the pane."""
    refused = typed_command(agent, text)
    if refused is not None:
        raise TypedCommand(refused)


def pasted_unsent(entered: PaneWrite, label: str, *, press: str, put: str = "pasted") -> TellResult:
    """A message ``put`` at ``label``'s prompt (pasted, or typed as ``send-keys`` types it)
    whose Enter did not go through (``entered``): the text is there either way. Refused, it
    waits there unsent, and ``press`` says where an Enter sends it. Not answered in time, the
    Enter may still send it, so nothing invites a second one: that would answer whatever
    prompt the message brings up, "1. Yes" to a permission nobody saw (review of #259, round
    10, 3/9)."""
    if entered.typed == "maybe":
        how = entered.late(label, then=", and send it", again="press Enter")
        return TellResult("maybe", f"{put} it at its prompt, but {how}")
    return TellResult(
        "unsent",
        f"{put} it at its prompt, but tmux could not press Enter ({entered.error}) — {press} "
        "to send it",
    )
