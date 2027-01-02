"""What an agent's pane SHOWS, as the pane's own agent reads it.

One reader for the things that type into a pane (board 13278): ``brain.say``, which must
never type into a dialog (13227), and ``actions.press`` and ``paste``, which answer one.
Two parsers of the same screen could disagree on one pane — ``say`` refusing while
``press`` answers, or the reverse — so both ask here.

Each question goes to the agent of the pane's OWN row, as its launch record places it
(``fleet.placed_row``: its agent the record's, never the store's column), through its
adapter's screen (``AgentAdapter.screen``, a ``types.AgentScreen``): ``screen_prompt`` (a
prompt at the bottom of the screen, and the keys that answer it), ``ready`` (a typed line
lands as a prompt there: its ``ready_on_screen``, else its default), ``drawn`` (its prompt
drawn, busy or not: ``prompt_on_screen``) and ``modal`` (what a typed line must not go into:
``modal_on_screen``). Claude Code's are ``core.agent_adapters.claude_screen``'s: its
input box, chooser, trust dialog and rating survey. Codex's are its own dialogs: its
folder trust, the owner's; its approval view, a chooser on ``1`` and Esc; its empty
composer. Read with another agent's shapes, a Codex pane at its folder-trust dialog
showed no prompt at all, and a paste's Enter there picked "Trust and continue".

An agent this install does not know, or one that reads none of these off its screen, shows
no prompt and is never ready: nothing is typed on its screen's word.

And one guard for every write of text and an Enter into an agent's pane (TL1):
:func:`typing_refused`, what is on the screen that the Enter would answer. It is the agent's
own ``modal``, and, wherever the agent's own prompt is not drawn, any menu of numbered or
highlighted choices it cannot name (:func:`menu_showing`). An Enter at a menu picks its
highlighted choice: at Claude Code's account prompt that was Exit Claude Code, which no reader
named until then. ``fleet tell``, the manager's nudge, a spawn's typed prompt, the quiet
compaction's line and the remote's typing modes all ask it right before the paste
(``delivery.deliver_typed``'s ``dialog``).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.agent_adapters.types import AgentScreen, PaneText, ScreenPrompt, screen_of
from aisquare.models import FleetAgent
from aisquare.services.delivery import holds, holds_whole

PANE_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
"""Every escape a captured pane row can carry — CSI with any parameters (colon ones
included), OSC (hyperlinks, ended by BEL or by ST, which is ESC and ONE backslash) and the
bare two-byte sequences. T1's pattern, character for character (coderp's S1 on #219)."""

POINTERS = "\u276f\u203a\u25b6\u27a4>"
"""The marks a terminal menu highlights its current choice with: U+276F (Claude Code's, and most
prompt libraries'), U+203A (Codex's), U+25B6, U+27A4 and a plain ``>``."""
NUMBERED_CHOICE = re.compile(r"^\s*(?:[" + POINTERS + r"]\s*)?(\d{1,2})[.)]\s+\S")
"""A numbered choice's row, highlighted by a mark or not: ``1. Exit Claude Code`` under the mark,
``2. Change login`` under none."""
POINTED_ROW = re.compile(r"^(\s*[" + POINTERS[:-1] + r"]\s*)(?=\S)")
"""A row a menu highlights by a mark (never a plain ``>``, a shell's prompt), and where its text
starts (the match's end)."""
CHOICE_ROWS = 4
"""How far under the one before it a numbered choice may sit: its row, and up to three rows of
description under that."""
TURN_RUNNING = re.compile(r"\([^()]*\besc to interrupt\b[^()]*\)(?:\s+\u00b7\s.*)?$", re.IGNORECASE)
"""A turn running, as an agent's status row says it under its transcript: ``esc to interrupt``
inside the row's closing parentheses, after its words and their time, then at most the
status's own `` · `` tail. Claude Code's spinner row (``✻ Thinking… (esc to interrupt)``),
Codex's status line (``• Working (7s • esc to interrupt) · Running hook``). Never the bare
words: a key hint names them too (``tab to amend · esc to interrupt``), and Codex wraps its
question view's hint so that they stand alone on a row in a pane 63 columns wide or narrower
(review of #940, round 3). A command an approval quotes, ``(9s • esc to interrupt)`` inside
backquotes, ends otherwise."""
INPUT_HINT_ROWS = 2
"""How many rows the dialog guard reads off the end of a screen, at most, past the footer the
agent's input reader knows, before it asks whether the input reads empty or holds the text just
pasted: a mode row (Codex's ``Plan mode``, its vim mode, ``IDE context``), its ``tab to queue
message``, its warnings beside them, 0.166.0's ``100% context left`` (:func:`_its_own_input`).
Dropping them only ever loses rows of a screen: what is left must still read empty, or hold
exactly that text."""
MENU_TAIL = 4
"""How many rows a menu's last choice may sit above the bottom of the screen: its footer and
key hints."""
MENU_SAID = "a menu of choices rlx can't name"
""":func:`typing_refused`'s words for a menu only :func:`menu_showing` reads."""


def strip_escapes(lines: Sequence[str]) -> list[str]:
    """The rows as the owner sees them: escapes gone, blank tail dropped."""
    rows = [PANE_ESCAPES.sub("", line).rstrip() for line in lines]
    while rows and not rows[-1].strip():
        rows.pop()
    return rows


def plain(agent: FleetAgent, lines: Sequence[str]) -> list[str]:
    """``agent``'s rows (``lines``, as captured) as plain text, what it suggests in its own empty
    input left out (``AgentScreen.plain``); :func:`strip_escapes` for one this install does not
    know."""
    screen = _screen(agent)
    return strip_escapes(lines) if screen is None else screen.plain(lines)


def _screen(agent: FleetAgent) -> AgentScreen | None:
    """How ``agent``'s own agent reads its screen (``AgentAdapter.screen``, its defaults where
    it declares none); ``None`` for one this install does not know."""
    adapter = recorded_adapter(agent.agent)
    return screen_of(adapter) if adapter is not None else None


def reads_prompts(agent: FleetAgent) -> bool:
    """Whether ``agent``'s screen is read for a prompt (``AgentScreen.screen_prompt``): where
    it is not, nothing can tell its folder-trust dialog from its prompt."""
    screen = _screen(agent)
    return screen is not None and screen.screen_prompt is not None


def prompt_showing(agent: FleetAgent, lines: Sequence[str]) -> ScreenPrompt | None:
    """The prompt at the bottom of ``agent``'s pane (``lines``, as captured), read by its own
    agent, or ``None``: none, or one its reader doubts (``AgentScreen.doubted_on_screen``,
    :func:`dialog_named`). The owner's numbered draft in a box cut short by the pane read as a
    numbered choice, and the captain's Enter and paste went in as at one (GS1's review, round
    7)."""
    screen = _screen(agent)
    read = screen.screen_prompt if screen is not None else None
    if read is None or screen is None:
        return None
    if screen.doubted_on_screen is not None and screen.doubted_on_screen(lines):
        return None
    return read(screen.plain(lines))


def pane_as_text(agent: FleetAgent, lines: Sequence[str]) -> PaneText:
    """``agent``'s pane (``lines``, as captured) as text for one who cannot see its styles, one
    row per row (``AgentScreen.shown_on_screen``, GS1): Claude Code's suggested next prompt
    and its hints written out as what they are, never as words after its prompt that read as
    typed and unsent, or why they could not be told; any other agent's rows, and one this
    install does not know, with their escapes stripped."""
    screen = _screen(agent)
    read = screen.shown_on_screen if screen is not None else None
    if read is not None:
        return read(lines)
    return PaneText([PANE_ESCAPES.sub("", line).rstrip() for line in lines])


def input_unsafe(agent: FleetAgent, lines: Sequence[str]) -> str | None:
    """Why no text may be typed into ``agent``'s own input on its pane (``lines``, as
    captured), in plain words, or ``None`` (``AgentScreen.unsafe_on_screen``, GS1): Claude
    Code's box in its shell mode, where typed words run as a shell command, a mark no reader
    here knows, or no box found. Any other agent's, and one this install does not know, reads
    none: their own readiness is what they are typed by."""
    screen = _screen(agent)
    read = screen.unsafe_on_screen if screen is not None else None
    return read(lines) if read is not None else None


def input_held(
    agent: FleetAgent,
    lines: Sequence[str],
    *,
    draft: bool = True,
    no_box: bool = False,
    unnamed_no_box: bool = False,
) -> str | None:
    """What ``agent``'s own input on its pane (``lines``, as captured) holds that a keystroke, an
    Enter or an exit command would join or run, in plain words, or ``None`` (GS1's review, round
    3): Claude Code's box in its shell mode, under a mark no reader here knows or one scrolled
    out of sight, at any height (:func:`input_unsafe`), or, with ``draft``, text in its box
    (``AgentScreen.input_on_screen``: its own suggestion and hints are no text): :data:`UNSURE_HELD`
    where the reader could not tell that text from Claude Code's own (``PaneText.unread``: no hint
    under the box to learn its hint colour from, in a light theme, or text in that colour read
    as typed), :data:`DRAFT_HELD` where it could. No box found (``NO_BOX_REFUSED``) is
    none of these unless ``no_box`` asks for it: a dialog of its own draws none, and what reads
    dialogs reads it (:func:`typing_refused`). With ``unnamed_no_box`` it is held where no
    dialog the agent's own reader names stands there either (:func:`modal_showing`: its
    choosers, pickers, trust dialog, account prompt): there rlx cannot read where an exit
    command or an Enter would go (a draft under a top row it does not know, the transcript view
    ``ctrl+o`` opens; GS1's review, round 5). What only :func:`typing_refused`'s later guesses
    name counts for nothing here, the menu guess (:data:`MENU_SAID`, two numbered rows near the
    bottom) and a ``[y/N]`` line: a numbered list in the transcript view, the owner's numbered
    message, the owner's draft in an external editor all read as a menu, and a stop killed the
    window with the draft in it (round 6's review). Its stop and the
    captain's Enter ask so: a plain stop never kills a window it cannot read. Remote's send-keys
    with ``dialog_guard`` and its prompt ask with ``no_box``. A question of its own right above
    the box (``QUESTION_REFUSED``) is one of the dialogs, named and held as they are; but its box
    is drawn, and a draft there is held as any draft is.

    Asked only of an agent whose screen says where typed words go
    (``AgentScreen.unsafe_on_screen``, Claude Code's), whose box reader tells a draft from a
    dialog. Codex's composer reader reads its own dialogs' highlighted option (U+203A) as text in
    its composer, so a Codex screen reads none here and is left to its dialog readers: its stop
    presses its dismiss key or kills, as measured (``fleet._exit_withheld``). One this install
    does not know reads none either."""
    from aisquare.core.claude_screen import NO_BOX_REFUSED, QUESTION_REFUSED

    screen = _screen(agent)
    if screen is None or screen.unsafe_on_screen is None:
        return None
    unsafe = screen.unsafe_on_screen(lines)
    if unsafe is not None and (no_box or unsafe not in (NO_BOX_REFUSED, QUESTION_REFUSED)):
        return unsafe
    if unsafe is not None and unnamed_no_box and dialog_named(agent, lines) is None:
        return unsafe
    read = screen.input_on_screen if unsafe in (None, QUESTION_REFUSED) else None
    if not draft or read is None or not (read(lines) or "").strip():
        return None
    shown = screen.shown_on_screen
    return UNSURE_HELD if shown is not None and shown(lines).unread is not None else DRAFT_HELD


def text_unsafe(agent: FleetAgent, text: str) -> str | None:
    """Why ``text`` is never typed into ``agent``'s own input, in plain words, or ``None``:
    one that starts with ``!`` turns Claude Code's empty input box into its shell mode as it is
    pasted, and its Enter runs it as a shell command (``claude_screen.text_unsafe``, GS1).
    Asked of an agent whose screen says where typed words go (``AgentScreen.unsafe_on_screen``,
    Claude Code's); any other reads none."""
    screen = _screen(agent)
    if screen is None or screen.unsafe_on_screen is None:
        return None
    from aisquare.core.claude_screen import text_unsafe as starts_shell_mode

    return starts_shell_mode(text)


DRAFT_HELD = "it has unsent text in its input box"
"""What :func:`input_held` says of a draft in the agent's input box."""
UNSURE_HELD = "rlx cannot tell whether the text in its input box was typed"
"""What :func:`input_held` says of text in the agent's input box that may be Claude Code's own
suggestion or hint, not typed: in a light theme it draws its own text in its hint colour, and
learns nothing of that colour where no hint of its own shows under the box (a pane cut short,
the shortcuts panel open, ``ctrl+c again to exit``, the background-agent list selected; GS1's
review, round 4). Read as a draft: nothing types over it."""
DRAFTS = frozenset({DRAFT_HELD, UNSURE_HELD})
"""What :func:`input_held` says of text in the agent's input box, typed or perhaps not."""


def reads_background(agent: FleetAgent) -> bool:
    """Whether ``agent``'s screen counts its background work (``AgentScreen.background_on_screen``,
    AS1): where it does not, its process tree alone says what runs."""
    screen = _screen(agent)
    return screen is not None and screen.background_on_screen is not None


def background_showing(agent: FleetAgent, lines: Sequence[str]) -> list[str] | None:
    """What ``agent``'s pane (``lines``, as captured) counts running in the background, each as
    it says it, ``[]`` for none; ``None`` where it cannot be read, or is not read at all
    (:func:`reads_background`)."""
    screen = _screen(agent)
    read = screen.background_on_screen if screen is not None else None
    return read(strip_escapes(lines)) if read is not None else None


def ready(agent: FleetAgent, lines: Sequence[str]) -> bool:
    """Whether ``agent``'s pane shows its prompt drawn with no turn running at it, so a typed
    line lands as a prompt (``AgentScreen.ready``)."""
    screen = _screen(agent)
    return screen is not None and screen.ready(screen.plain(lines))


def drawn(agent: FleetAgent, lines: Sequence[str]) -> bool:
    """Whether ``agent``'s pane shows its prompt drawn, a turn running at it or not
    (``AgentScreen.drawn``)."""
    screen = _screen(agent)
    return screen is not None and screen.drawn(screen.plain(lines))


def modal_showing(agent: FleetAgent, lines: Sequence[str]) -> str | None:
    """What ``agent``'s pane shows that text must not be typed into, in the owner's words
    (``AgentScreen.modal``), or ``None``."""
    screen = _screen(agent)
    return screen.modal(screen.plain(lines)) if screen is not None else None


def reads_unhooked_dialogs(agent: FleetAgent) -> bool:
    """Whether ``agent``'s screen is read for a dialog it put up by itself, which no hook tells
    of (``AgentScreen.unhooked_dialog``)."""
    screen = _screen(agent)
    return screen is not None and screen.unhooked_dialog is not None


def unhooked_dialog(agent: FleetAgent, lines: Sequence[str]) -> str | None:
    """What a dialog ``agent`` put up by itself, which no hook tells of, asks, in the owner's
    words (``AgentScreen.unhooked_dialog``), or ``None``."""
    screen = _screen(agent)
    read = screen.unhooked_dialog if screen is not None else None
    return read(strip_escapes(lines)) if read is not None else None


def only_the_owner_answers(agent: FleetAgent, lines: Sequence[str]) -> bool:
    """Whether ``agent``'s pane shows a question its program put up by itself whose answer the
    captain never gives, whatever the key: Claude Code's auto-mode setup, whose Yes has it read
    the owner's sessions and shell history, and any question it draws right above its input box
    (``claude_screen.question_above``), of which rlx knows no more than that it is one."""
    from aisquare.core.claude_screen import QUESTION_REFUSED, TEACH_AUTO_MODE_SAID

    return (
        input_unsafe(agent, lines) == QUESTION_REFUSED
        or unhooked_dialog(agent, lines) == TEACH_AUTO_MODE_SAID
    )


def picker_showing(agent: FleetAgent, lines: Sequence[str]) -> bool:
    """Whether ``agent``'s pane shows a picker the person opened and is at, which asks nothing of
    them (``AgentScreen.picker_on_screen``); ``False`` for an agent that reads none."""
    screen = _screen(agent)
    read = screen.picker_on_screen if screen is not None else None
    return read is not None and read(strip_escapes(lines))


def dialog_named(agent: FleetAgent, lines: Sequence[str]) -> str | None:
    """The dialog ``agent``'s own reader names on its screen (``lines``, as captured;
    :func:`modal_showing`), where a stop may kill its window and the captain's Enter answer it,
    or ``None``: none named, or one its reader doubts (``AgentScreen.doubted_on_screen``: Claude
    Code's transcript search, whose keys read as a dialog's, and its input box cut short by the
    pane, a draft's own words read as one; GS1's review, round 7). A stop killed the window and
    the owner's draft there, and the captain's Enter was pressed."""
    named = modal_showing(agent, lines)
    screen = _screen(agent)
    doubted = screen.doubted_on_screen if screen is not None else None
    if named is not None and doubted is not None and doubted(lines):
        return None
    return named


def typing_refused(agent: FleetAgent, lines: Sequence[str], typed: str | None = None) -> str | None:
    """What ``agent``'s pane (``lines``, as captured) shows that a typed line and its Enter must
    not go into, in the owner's words, or ``None`` (TL1): every write of text and an Enter asks
    it right before its paste, and the one door again right before its Enter, with ``typed``,
    the text it just pasted.

    The agent's own ``modal`` first (:func:`modal_showing`: Claude Code's choosers, trust
    dialog, pickers, account prompt, its questions at its start): named, it is refused
    whatever else the screen shows. Then its prompt drawn (``AgentScreen.drawn``) is no dialog,
    nor its input read empty (``AgentScreen.input_on_screen``: Codex's placeholder under a
    footer :meth:`drawn` does not know, ``--no-alt-screen``'s). Then, given ``typed``, its own
    input holding that text and nothing else (``holds``: Claude Code's box at any height,
    Codex's composer, either one's chip for a long paste) is no dialog: the text just pasted,
    where it went (review of #940, round 2, where a box or composer holding it read as "a
    menu"). Nothing else counts as the agent's input: a composer's shape alone took some of
    Codex's own dialogs for one, its key hint wrapped in a narrow pane or never drawn, and the
    Enter went into them (round 3). Before a paste (no ``typed``), a draft there counts for
    nothing: it is no place to type.
    Then the prompt its own reader names
    (:func:`prompt_showing`: a ``[y/N]`` line, which Claude Code's ``modal`` leaves to it), a view
    the agent draws in place of its input (``AgentScreen.view_on_screen``: Codex's, at any size of
    the pane), and any menu it cannot name (:func:`menu_showing`), for an agent this install does
    not know as well: an Enter there picks the highlighted choice, or the default answer, for the
    person.
    With its prompt drawn, what sits above it is its transcript, which may quote a menu, and
    nothing below a drawn prompt is a dialog. A blank screen shows nothing to answer.
    """
    screen = _screen(agent)
    rows = strip_escapes(lines) if screen is None else screen.plain(lines)
    if screen is not None:
        said = screen.modal(rows)
        if said is not None:
            return said
        if screen.drawn(rows):
            return None
        if _its_own_input(screen, lines, typed):
            return None
        asked = screen.screen_prompt(rows) if screen.screen_prompt is not None else None
        if asked is not None:
            return asked.question or "a question"
        if screen.view_on_screen is not None and screen.view_on_screen(rows):
            return MENU_SAID
    return MENU_SAID if menu_showing(rows) else None


def _its_own_input(screen: AgentScreen, lines: Sequence[str], typed: str | None) -> bool:
    """Whether the agent's input, as ``screen`` reads it off ``lines``
    (``AgentScreen.input_on_screen``), is its own and no dialog: read empty, or, given ``typed``,
    holding that text and nothing else (``delivery.holds``).
    Read as captured, or with up to :data:`INPUT_HINT_ROWS` rows off the end: rows an agent
    draws under its input past the footer its reader knows. Codex draws a second row under a
    draft in some modes (``Plan mode (⇧tab to cycle)``, its vim mode, ``IDE context``, ``tab to
    queue message`` while a turn runs), and 0.166.0 a right-aligned ``100% context left`` in
    place of its status row; read with them, our own text was held back (review of #940, round
    4; CI's real 0.164.0 and 0.166.0 right after a ``/clear``, round 5).

    On a screen with a view's shape (``AgentScreen.view_on_screen``), only an input holding the
    whole text is ours: a part of it is as well what the view shows (a tell may quote one), and
    Codex marks a text it shows in part, which is then no view's shape. It marks none under
    ``--no-alt-screen``, where a text taller than the pane fills it from its first row
    (:func:`_fills_the_pane`): a part is ours there, as no view starts at its chosen option.
    Nor is it ours once the rows off the end had the view's own mark among them.

    ``AgentScreen.paste_chip``: the agent's own chip for a long paste where it draws one of
    its own (Kimi Code's), read as the whole paste beside Claude Code's and Codex's, which
    ``holds`` reads by itself."""
    read = screen.input_on_screen
    if read is None:
        return False
    viewed = screen.view_on_screen
    in_view = viewed is not None and viewed(strip_escapes(lines))
    chip = screen.paste_chip
    for drop in range(INPUT_HINT_ROWS + 1):
        kept = _without_last(lines, drop)
        if in_view and viewed is not None and not viewed(strip_escapes(kept)):
            return False
        held = read(kept)
        if held == "":
            return True
        if typed is None or held is None:
            continue
        if holds_whole(held, typed):
            return True
        if holds(held, typed) and (not in_view or _fills_the_pane(screen, kept, held)):
            return True
        if chip is not None and holds(held, typed, chip=chip):
            return True  # the agent's own chip for a long paste (Kimi Code's `[paste #1 …]`)
    return False


def _fills_the_pane(screen: AgentScreen, lines: Sequence[str], held: str) -> bool:
    """Whether the input ``screen`` reads as ``held`` off ``lines`` starts on the first row drawn
    there, others under it: without that row it reads otherwise, or none is read. (The one row of
    a pane one row tall can be a view's chosen option.)"""
    read = screen.input_on_screen
    drawn = [at for at, row in enumerate(strip_escapes(lines)) if row.strip()]
    return read is not None and len(drawn) > 1 and read(lines[drawn[0] + 1 :]) != held


def _without_last(lines: Sequence[str], rows: int) -> list[str]:
    """``lines`` with its last ``rows`` non-blank rows off the end, and the blank rows after
    each."""
    kept = list(lines)
    for _ in range(rows):
        while kept and not PANE_ESCAPES.sub("", kept[-1]).strip():
            kept.pop()
        if kept:
            kept.pop()
    return kept


def menu_showing(rows: Sequence[str]) -> bool:
    """Whether ``rows`` (escapes stripped) end on a menu of choices, whatever draws it, its last
    choice (or that choice's description) within :data:`MENU_TAIL` rows of the bottom, under
    which only a footer or key hints sit. Read without any footer's words: Claude Code's account
    prompt is known by none (:func:`_pointed_menu`).

    - Numbered (:func:`_numbered_menu`): two or more choices numbered in order, each at most
      :data:`CHOICE_ROWS` rows under the one before (a choice's description between them),
      from ``1``, or from wherever the screen shows them with one of them highlighted (a menu
      scrolled past its first choice).
    - Highlighted (:func:`_pointed_menu`): one row under a mark (:data:`POINTED_ROW`) and
      another choice whose words start where its words do, described or not. A choice's words
      start with a letter or a digit, so a transcript's rows under a bullet or a tool result's
      elbow are none.

    The whole screen is read, so a tall menu's first choice is not cut off."""
    shown = [row for row in rows if row.strip()]
    return _numbered_menu(shown) or _pointed_menu(shown)


def _numbered_menu(shown: Sequence[str]) -> bool:
    numbered = [
        (at, int(match.group(1)), POINTED_ROW.match(row) is not None)
        for at, row in enumerate(shown)
        if (match := NUMBERED_CHOICE.match(row)) is not None
    ]
    if not numbered or _under_it(shown, numbered[-1][0]):
        return False
    run = [numbered[-1]]
    for choice in reversed(numbered[:-1]):
        at, number, _ = run[-1]
        if run[-1][1] == 1:
            break
        if choice[1] != number - 1 or at - choice[0] > CHOICE_ROWS:
            break
        run.append(choice)
    if len(run) < 2:
        return False
    return run[-1][1] == 1 or any(pointed for _, _, pointed in run)


def _pointed_menu(shown: Sequence[str]) -> bool:
    pointed = [(at, match) for at, row in enumerate(shown) if (match := POINTED_ROW.match(row))]
    if len(pointed) != 1:
        return False
    at, match = pointed[0]
    column = match.span()[1]  # where its words start (not `.end()`: a remote module's name)

    def indent(row: str) -> int:
        return len(row) - len(row.lstrip())

    def choice(row: str) -> bool:
        return indent(row) == column and row.lstrip()[:1].isalnum() and not POINTED_ROW.match(row)

    def described(row: str) -> bool:  # a choice's description, under it and further in
        return indent(row) > column and not POINTED_ROW.match(row)

    siblings = 0
    first = at
    while first > 0 and (choice(shown[first - 1]) or described(shown[first - 1])):
        first -= 1
        siblings += choice(shown[first])
    last = at
    while last + 1 < len(shown) and (choice(shown[last + 1]) or described(shown[last + 1])):
        last += 1
        siblings += choice(shown[last])
    return siblings > 0 and not _under_it(shown, last)


def _under_it(shown: Sequence[str], last: int) -> bool:
    """Whether what sits under a menu's last row (at ``last``) makes it none: more than
    :data:`MENU_TAIL` rows, or a turn running there (:data:`TURN_RUNNING`): a list in a reply,
    with the agent still at work under it (Claude Code's spinner, Codex's status line)."""
    under = shown[last + 1 :]
    return len(under) > MENU_TAIL or any(TURN_RUNNING.search(row) for row in under)
