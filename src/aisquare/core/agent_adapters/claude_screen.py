"""What Claude Code's pane SHOWS, read by structure: its input box, its dialogs, a prompt.

Claude Code's answer to ``AgentCapabilities.screen_prompt`` (:func:`prompt_showing`), moved
here from the captain's ``services.captain.screen`` so the captain asks the pane's own
agent: one reader for the two things that type into a pane (board 13278), ``brain.say``,
which must never type into a dialog (13227), and ``actions.press``, which answers one. Two
parsers of the same screen could disagree on one pane — ``say`` refusing while ``press``
answers, or the reverse — so both ask here, and one set of captured screens
(``tests/fixtures/agent_screens/claude-code.json``) is pinned through both.

The rule (the manager's, 13264, from runner2's real captures at 13265): a WAITING Claude
Code pane ends with its **input box** — a rule, the ``❯`` input line (a dim suggestion may
sit on it), a rule, then footer lines. A dialog **replaces** that box. So with the box drawn
nothing below the transcript is a dialog, whatever the conversation above it quotes — a
reply that reports a stuck prompt quotes chooser lines and footers, and that is the
captain's job — and with no box drawn, only the lines that replaced it are read. (One
exception, 2.1.358's: a question of its own right above the box, the box as ever under it,
which stands under a rule of its own as no reply does: :func:`question_above`.) A rule
with nothing after it opens nothing: Claude Code 2.1.318 leaves its box's top rule, which
carries the agent's ``--name``, on the pane's last row under a dialog drawn over the box
(every fleet window; measured, SMOKE R6 F2), so the lines read are those above it:

- a **numbered chooser**: options ``1.``, ``2.``… with exactly one highlighted by the mark,
  and a footer naming Esc or Enter on the last two lines, in any case (2.1.341 writes them
  lower case); *yes* is the digit of its first option that is a plain one-time Yes
  (:data:`ONE_CALL_YES`: ``1`` on the real permission chooser, never a blind ``1``), never
  one that answers more than this call (:data:`BEYOND_THIS_CALL`: a mode, this session,
  always, don't ask again), and with none there is no yes; *no* is Esc;
- the **trust dialog** (``Quick safety check …``, and 2.1.326's question about an
  ``--add-dir`` folder, ``Adding a new directory: …`` over ``Yes, add it``, or on a pane
  too short for it, cut off over ``Adding: <folder>`` under its footer): its own shape,
  no keys — trusting a folder is the owner's to answer;
- a ``[y/N]``-style **last line**: ``y`` and ``n``.

:func:`modal_showing` is ``say``'s view of the same screen: those shapes, named, plus three
that are not prompts to ANSWER but are still not places to TYPE text into — the
session-rating survey Claude Code draws in the one or two lines just above its box, any
other dialog by an Enter/Esc footer on the last line with no box drawn, and, with no box
drawn, a **panel** by the ``▔`` edge it draws where the box was (:data:`PANEL_EDGE`): every
picker a human opens at the idle prompt (``/config``, ``/resume``, ``/permissions``…), whose
footers 2.1.327 reworded and a short pane cuts off (R25).

Known limits of the input box's reading (GS1, measured on 2.1.352), rare sizes and spellings:

- in a pane of 9 rows or fewer the last of a text's three rows is out of the pane, so rlx cannot
  tell its own tell there (:func:`cut_box`): it stays in the box unsent, and holds the tells and
  stops after it until it is sent or cleared, or the agent stopped with ``--force``;
- so does a tell holding a control character Claude Code writes out (U+0001 as ``^A``);
- a tell refused at the owner's scrolled draft that ends in a dialog's rows (``\u276f 1. Yes``,
  ``2. No``, ``Esc to cancel``) names "a menu of choices rlx can't name", or, in a pane of 11 rows
  or fewer, "a numbered choice" or "a dialog waiting for Enter or Esc" with "close it with Esc"
  (and Esc twice clears a draft), not the draft: nothing is typed, and the stop, the pause and the
  captain's Enter give the draft's reason; the 9-row jam above names rlx's own tell "a menu of
  choices" the same way;
- a pane of 13 rows or fewer draws no mode row, so in a light theme Claude Code's own suggestion
  there reads as text rlx cannot tell, and is held;
- in such a pane, or a narrow one, a background agent's view may show no sign of one once
  something is typed in it: it reads as a draft, and is held, but for the captain's Enter;
- its history search (``ctrl+r``) and its model picker opened over a draft are dialogs by their
  own rows: a stop closes the window, and the draft under them goes with it.

This module imports nothing of aisquare but the adapters' types: ``brain`` and ``actions``
both import it.
"""  # noqa: RUF002

from __future__ import annotations

import re
from collections.abc import Sequence
from itertools import pairwise
from typing import NamedTuple

from aisquare.core.agent_adapters.types import AskedQuestion, PaneText, ScreenPrompt

PANE_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
"""Every escape a captured pane row can carry — CSI with any parameters (colon ones
included), OSC (hyperlinks, ended by BEL or by ST, which is ESC and ONE backslash) and the
bare two-byte sequences. T1's pattern, character for character (coderp's S1 on #219)."""

PROMPT_MARK = "\u276f"
"""Claude Code's prompt mark, U+276F: its input line and a chooser's highlighted option."""

RULE = re.compile(
    r"^(?:(?=(?:[^─━]*[─━]){8})\s*[─━]++(?: .* [─━]+)?"
    r"|[─━]{3} [\u2191\u2193] \d+ more .*[─━])\s*$"
)
"""A horizontal rule: the two that frame the input line. A run of rule characters, eight of
them at least, and between its ends any words, each end a space away from them.

The TOP one carries words (measured on 2.1.352): the agent's name, as the fleet launches
every agent with --name (T2b, 13383: ``──… gs1probe ─``); whatever ``/rename`` named the
session, several words too (``──… two words ─``); ``─── History 65/65 ──…`` while Up recalls a
message, until it is edited. A box holding more rows than it shows is scrolled, and its rules
say so: ``─── ↑ 8 more ──`` on top while rows are hidden above, ``─── ↓ 8 more ──`` under it
while rows are hidden below (:data:`SCROLLED`; a hand-typed draft of 130 words at 40 columns).
Read as no rule, each was no box: a rule of one word alone read a renamed session's box and
a recalled message's as none, and rlx typed into them (GS1's review, round 4). So the words
are not read: the box is found by its shape (:func:`_rule_pairs`, :func:`_box_bounds`).
The possessive run keeps a long row that is no rule from being tried each way it splits.

A scrolled box's rule is one however few its dashes are, from the screen's first column: it
starts ``─── ↑ 6 more `` (or ``↓``) and ends in a dash, and a session name longer than the pane's
width less 20 takes the rest (``─── ↑ 4 more ─── a long name for this session t ─`` at 49
columns, ``─── ↑ 6 more  a long name for this session tha… ─`` with a longer one; measured on
2.1.352). Read as no rule, with the mark :data:`NAMED_TOP` asks for scrolled out of sight, its
box was none: rlx's own long tell stayed in it and held every tell and stop after it, and in a
pane of 12 rows or fewer a stop read the draft's last row (``and then press Esc to cancel``) as
a dialog and killed the window with the draft in it (GS1's review, round 8)."""
NAMED_TOP = re.compile(r"\S [─━]++\s*$")
"""The top rule of the input box with a name too long for :data:`RULE`: Claude Code gives the
name the room its dashes had, so a long one leaves few in front (``── reviewer bridge lifecycle
windows round five ─`` at 49 columns) and a longer one none, cut short (`` a name that is much
longer than the pane allo… ─``; measured on 2.1.352, GS1's review, round 5). Read as no rule, its
box was none at 33 columns with a label of 24 characters, at 30 with one of 23, at 49 with a name
of 39 and at 120 after a long ``/rename``; and a stop killed the window with the owner's draft in
it. So a row that ends in a word, a space and rule characters, whatever the name before them, is
taken as the top rule, searched, right above the box's first row, its mark in the first column,
over the box's whole bottom rule (:func:`_rule_pairs`)."""
SCROLLED = re.compile(r"[\u2191\u2193] \d+ more")
"""What a rule of a scrolled input box says (:data:`RULE`)."""
INPUT_LINE = re.compile(r"^\s*" + PROMPT_MARK)
SHELL_MARK = "!"
"""The mark Claude Code draws at the start of its input box in its shell mode, where
:data:`PROMPT_MARK` stands otherwise (measured on 2.1.352, GS1): a ``!`` typed into its empty
box turns that mode on, and so does a paste that starts with one, and an Enter there runs what
the box holds as a shell command. Backspace in its empty box turns it off. No other character
changes the mark: ``#``, ``&``, ``%``, ``$``, ``>``, ``*``, ``~``, ``/``, ``@``, ``:``, ``|`` and
``=`` typed alone stay text after the prompt, and vim mode keeps the prompt."""
_ANY_MARK = re.compile(r"^\s*([^\w\s])(?=[ \xa0]|$)")
"""What starts an input box's first row as a mark: one character that is no letter, digit or
space, then a space (Claude Code's no-break one) or nothing."""
NO_BOX_REFUSED = (
    "rlx cannot find Claude Code's input box on its screen, so it cannot tell where typed "
    "words would go"
)
"""Why nothing is typed into a Claude Code pane whose input box is not found
(:func:`box_unsafe`): a layout no reader here knows, so its words may land anywhere."""
SHELL_REFUSED = (
    'its input box is in Claude Code\'s shell mode ("!"), where typed words would run as a '
    "shell command"
)
"""Why nothing is typed into a Claude Code input box in its shell mode (:data:`SHELL_MARK`),
whatever it holds: a draft after the mark is the owner's, and an empty one would run rlx's
words as a command. fleet tell typed into an owner's ``!`` draft, and Claude Code ran the
two joined as one command (GS1)."""
MARK_REFUSED = (
    'its input box starts with "{}", not Claude Code\'s \u276f prompt, so rlx cannot tell what '
    "typed words would do there"
)
"""The same for a mark no reader here knows (:func:`box_unsafe`)."""
AGENT_VIEW_REFUSED = (
    "its pane shows one of its background agents (Message @…), where typed words would go to "
    "that agent instead"
)
"""Why nothing is typed into Claude Code's input box while a background agent's view is open
(:data:`AGENT_LIST`'s head drawn ``◯ main``): a tell went to the background agent, and said it
was typed into the agent's pane (GS1's review, round 5; rc did the same). The owner picks main in
the list under the box (Down, then Enter on ``main``) to go back."""
AGENTS_SCREEN_REFUSED = (
    "its pane shows Claude Code's agents screen (\u2190 for agents), where typed words would "
    "start a new session instead"
)
"""Why nothing is typed into the input box of Claude Code's agents screen, which the left arrow
on an empty box opens (``← for agents``, offered on its mode row): its box starts a new session
(``describe a task for a new session``, then ``enter to create``), and the session itself moved
to the background (measured on 2.1.352, GS1's review, round 7). Read as the session's own box,
its placeholder was Claude Code's hint and the box empty and idle: a tell was pasted there, and
its Enter pressed nine times (rc read the placeholder as a draft, and held). Signs, each read
on its own: :data:`AGENTS_FOOTER`, and :data:`NEW_SESSION` (:func:`_launcher`)."""
QUESTION_REFUSED = (
    "Claude Code asks a question right above its input box, where typed words and their Enter "
    "would answer it"
)
"""Why nothing is typed into the input box while a question of Claude Code's own stands right
above it (:func:`question_above`): the box is drawn, empty and at its prompt, and the keys go to
the question."""
HIDDEN_MARK_REFUSED = (
    "its input box holds more rows than it shows, and the mark that starts it is scrolled out "
    "of sight, so rlx cannot tell whether an Enter would run its text as a shell command"
)
"""The same for a box Claude Code scrolled with its first row out of sight (:data:`SCROLLED`):
its shell mode draws ``!`` on the first row it shows, its prompt draws no mark there (measured
on 2.1.352), and a mark not seen is none read. What it holds is typed text: Claude Code's own
suggestion and hints take one row."""
SHELL_TEXT_REFUSED = (
    'it starts with "!", which turns Claude Code\'s empty input box into its shell mode, where '
    "it would run as a shell command"
)
"""Why a text that starts with :data:`SHELL_MARK` is never typed into Claude Code's input box
(:func:`text_unsafe`): a paste that starts with one turns an empty box into its shell mode
(measured on 2.1.352, GS1), and its Enter runs it."""
OPTION = re.compile(r"^\s*(" + PROMPT_MARK + r"\s*)?(\d)[.)]\s+(\S.*)$")
CHOSEN = re.compile(r"^\s+" + PROMPT_MARK + r"\s*\d[.)]\s")
"""A dialog's highlighted option, its mark (:data:`PROMPT_MARK`) indented and a number after
it (a space, the mark, ``1. Yes``): never a row under Claude Code's input box
(:func:`_rule_pairs`)."""
MODAL_FOOTER = re.compile(r"\b(?:esc to (?:cancel|clear|exit)|enter to confirm)\b", re.IGNORECASE)
"""A dialog's footer: ``Esc to cancel``, ``Enter to confirm`` and, on 2.1.318's ``/config``
(``Type to filter · Enter/↓ to select · ↑ to tabs · Esc to clear``), ``Esc to clear``. And
``Esc to exit``: 2.1.326's question at its start about an ``--add-dir`` folder, once it
refused a key there (text typed into it, an Enter right after), says ``Esc to exit · To add
it, press ↓ to Yes, then Enter (your text is kept)``, which a narrow pane wraps (R19).

In any case: 2.1.341 wrote every dialog's key hints in lower case (its CHANGELOG: "Changed
key hints in dialogs to lower case, such as ``enter to confirm``"), so its folder-trust
dialog ends ``enter to confirm · esc to cancel``, its question about an ``--add-dir`` folder
``enter to confirm · esc to exit`` and its permission chooser ``tab to amend · esc to
cancel`` (CC1, CI run 48809590229), and the next case change reads as this one. Whole words
only, and read only where a dialog would be (the pane's last rows, under the last rule drawn,
with no input box drawn): a reply that says them sits above the box."""
ONE_CALL_YES = re.compile(r"yes\.?|yes, allow \w+ (?:from|to|in|into|on|at) \S.*", re.IGNORECASE)
"""The whole text of an option that is a plain one-time Yes: ``Yes``, or a Yes that names what
it allows for this one call (``Yes, allow reading from <folder>``). The only option the
captain's yes presses (the ruling on the review of #924, NIT 4), as a person's ``1`` approves
the one call. Any other Yes is the person's, one Claude Code has not drawn yet too: no yes
(``press yes`` refuses). Of 2.1.341's (its binary's strings), its ``Yes, and …`` adds a grant
to the call (``Yes, and always allow access to …``, ``Yes, and don't ask again for …``,
``Yes, and switch to auto mode``, ``Yes, and remember this directory``); its plan's ``Yes,
auto-accept edits``, ``Yes, manually approve edits`` and ``Yes, clear context`` set how the
session goes on; and its warning at a start in bypass permissions, ``Yes, I accept``, says
nothing of the mode it accepts."""
ONE_CALL_TARGET = re.compile(
    r"yes, allow \w+ (?:from|to|in|into|on|at) ((?:[/\\~]|\.\.?[/\\]|[a-z]:[/\\])\S*)",
    re.IGNORECASE,
)
"""The folder a one-call Yes names (``Yes, allow reading from <folder>``), group 1: the one
word right after ``from``, ``to``… when it reads as a path, from ``/``, ``~``, ``./``, ``../``,
``\\`` or a drive (``C:\\``). Its name is the person's, not the option's own words, so
:data:`BEYOND_THIS_CALL` does not read it (CC2, from the review of CC1): a folder called
``/tmp/always-on`` is a plain one-time Yes like any other. Nothing else is set aside: what a
narrow pane wraps onto the next row after the folder (``during this session``), a folder's
name past a space in it and a word that is no path (``everything``) are still read."""
BEYOND_THIS_CALL = re.compile(
    r"\b(?:auto|bypass|accept|mode|edits|always|again|remember|future|default|session"
    r"|conversation|permanently|everything)\b|\bthis project\b|\bfrom now on\b",
    re.IGNORECASE,
)
"""Words that say an option answers more than this one call, read in its own words: its whole
text, its rows a narrow pane wraps it onto joined (:func:`_option_text`), and the folder it
names set aside (:data:`ONE_CALL_TARGET`). So a one-call Yes that goes on past the edge (``Yes,
allow reading from <folder>`` over ``during this session``) is no yes: a mode (auto mode,
``auto-mode``, ``auto-accept``, bypass permissions, accept edits, plan mode, the mode names
2.1.341 gives, ``auto (no routine prompts; …)`` and ``BYPASS PERMISSIONS (no further
prompts)``), a grant that lasts (``for this session``, ``for the rest of the session``, ``this
conversation``, ``from this project``, ``always``, ``permanently``, ``from now on``, ``don't
ask again``, ``remember``, ``all future``, ``as my default``), or one as wide as ``Yes, allow
everything in /`` (the review of #924, NIT 3). Whole words. A folder's name past a space in
it, or broken onto the next row, is read as words: the person answers it, the safe way
round."""
API_KEY_QUESTION = re.compile(r"\bcustom API key\b|\buse this API key\b", re.IGNORECASE)
"""Claude Code's question at its start about an API key in its environment (``Detected a custom
API key in your environment`` over ``Do you want to use this API key?``, 2.1.341's strings),
read above its options. Its ``1. Yes`` is plain, and never the yes the captain approves with
all the same (``press yes``, ``approve_prompt``, ``unblock``; the ruling on the review of #924,
NIT 4): Claude Code remembers the answer, and the agent then bills to that key. Spending is the
owner's: no yes, a need that rings as before. A ``1`` the captain presses by name still goes:
it has full control of the agent's CLI (the owner's decision on #240, R1-F3)."""
CUT_OFF = ("…", "...")
"""How an option ends when the pane cut its words short: what follows is unread, so it is no
plain one-time Yes (the review of #924, NIT 3)."""
YES_NO = re.compile(r"[\[(]\s*[yY](?:es)?\s*/\s*[nN](?:o)?\s*[\])]\s*[:?]?\s*$")
TRUST = re.compile(r"Quick safety check|Yes, I trust this folder|Yes, add it\b")
"""A folder-trust question's words: the folder Claude Code starts in, and (2.1.326) an
``--add-dir`` folder no trust covers, at its start or added later."""
FOLDER_LINE = re.compile(r"^\s*Adding:(?: \S|\s*$)")
"""The row 2.1.326 draws under the footer of its question about an ``--add-dir`` folder
when the question is cut off: on a pane too short for even its compact layout, whose top
it pushes off the screen, title and all. It names the folder, wrapped onto the rows under
it, the last the question draws; measured from 40 rows down to 4, at which only the footer
and this are left (R19). ``Adding:`` alone where the folder starts a row of its own: one
with no space in it that fits on the next row but not on this one (brief 217)."""
TRUST_TITLE = re.compile(r"Quick safety check|Adding a new directory|" + FOLDER_LINE.pattern)
"""The row a :data:`TRUST` dialog's question is named by: its title, or the folder line of
one cut off (:data:`FOLDER_LINE`), ``Adding:`` alone too, with the row under it, where the
folder starts (review of #520). It names the question, never makes one: which screens are
the dialog is :data:`TRUST`'s and the folder line's."""
PANEL_EDGE = re.compile(r"^\s*▔{8,}(?: \S.*? ▔{1,8})?\s*$")
"""The top edge of a panel Claude Code draws in its input box's place: a run of ``▔``
(U+2594) across the pane, the effort label set in it on most (``▔▔▔ ◐ medium · /effort ▔``).
Measured on 2.1.318 and 2.1.327 (R25), at 50x22, 120x40 and down to 80x10: every picker opened
at the idle prompt draws it (``/config``, ``/resume``, ``/model``, ``/permissions``, ``/hooks``,
``/memory``, ``/status``, ``/theme``, ``/help``), and it stays on screen where the panel's footer
does not (2.1.327 cuts the footer, never the edge, on a short pane). 2.1.327 also reworded the
footers (``Esc to close``, ``Esc to go back``), so the edge, not a footer, is what is read. The
box's own rules are ``─``: no idle or working screen draws it, and it is read only with no box
drawn."""
TEACH_AUTO_MODE = re.compile(r"Teach auto mode about your environment\?")
"""The title of Claude Code's auto-mode setup, which it puts up by itself (2.1.335's
``auto-mode-setup``), in two steps (captured on 2.1.358, ``tests/captain_screens.py``). First a
question right above its input box, ``1. Yes``, ``2. Not now``, ``3. Don't show again``, Yes
marked (:func:`question_above`); then, on Yes, or by itself, a form in the box's place: not a
chooser, with ``How you use Claude here``, two toggles (``Also scan shell history``, on by
default, and ``Also scan your other repos``) and a ``Continue`` row. No hook tells the board of
either, and a typed line's Enter answers Yes to the one and lands on the other's ``Continue``,
which scans what the toggles say (#6420: the owner's answer is Esc, scan nothing). The form is
read with :data:`CONTINUE_ACTION` under it, never by its footer, which a short pane cuts off."""
TEACH_AUTO_MODE_ASKS = re.compile(
    TEACH_AUTO_MODE.pattern + r"|Auto mode works better when it knows your environment"
)
"""What its first step says, one row or more: its title, or, the title out of a short pane, the
sentence under it."""
TEACH_AUTO_MODE_WORDS = "Teach auto mode"
"""The words of its title that tmux itself is asked to find on the screen as the key is pressed
(``PlacedPane.press_if_still``): one row's, however narrow the pane."""
_CHOICE = rf"(?:{PROMPT_MARK} )?"
TEACH_AUTO_MODE_WHOLE = re.compile(
    TEACH_AUTO_MODE.pattern
    + rf" Auto mode .+ {_CHOICE}1\. Yes {_CHOICE}2\. Not now {_CHOICE}3\. Don.t show again"
    + r" .*\besc to cancel",
    re.IGNORECASE,
)
""":data:`TEACH_AUTO_MODE`'s first step, all its rows as one: title, sentence, its three answers
and its keys, and nothing after them (:func:`teach_auto_mode_stands`)."""
TEACH_AUTO_MODE_FORM = re.compile(
    TEACH_AUTO_MODE.pattern
    + rf" Claude Code reads .+ {_CHOICE}Also scan shell history .+ {_CHOICE}Continue"
    + r"(?: .*\besc to cancel)?",
    re.IGNORECASE,
)
"""Its form, read the same way. A short pane cuts its keys off."""
TITLE_ROWS = 4
"""How many rows :data:`TEACH_AUTO_MODE`'s title may wrap onto, in a pane 20 columns wide."""
COUNTDOWN = re.compile(r"(?<=automatically block this request) in \d+:\d\d\b")
"""What Claude Code counts down on a question of auto mode's (2.1.358: ``Claude Code will
automatically block this request in 1:59, to avoid holding up an unattended session``), which it
draws anew every second: no part of what the question asks (:func:`prompt_showing`)."""
RUN_ANYWAY = re.compile(r"^╭ (Run anyway\?.*)$")
RUN_ANYWAY_KEYS = re.compile(r"^╰ ctrl\+x y\b.*\bctrl\+x o\b")
"""The first and the last row of the panel :func:`run_anyway` reads."""
MARKED_CHOICE = re.compile(r"^\s+" + PROMPT_MARK + r"\s*(?=\S)")
"""The marked option of a list Claude Code asks with, numbered or not, up to where its words
start: the mark indented, as every row of a dialog of its own is (:func:`question_above`)."""
KEY_HINTS = re.compile(r"\b(?:enter|esc) to (?!interrupt\b)[a-z]", re.IGNORECASE)
"""The keys under such a list, whatever they are said to do (``enter to confirm · esc to
cancel``; 2.1.327 reworded some). A turn's own ``esc to interrupt`` is none."""
CONTINUE_ACTION = re.compile(r"^\s*(?:" + PROMPT_MARK + r"\s*)?Continue\s*$")
"""The ``Continue`` row of :data:`TEACH_AUTO_MODE`'s form, highlighted or not."""
TEACH_LINES = 24
"""How many non-blank rows at the bottom :data:`TEACH_AUTO_MODE`'s title is looked for in: its
form is about a dozen rows at 100 columns, and its paragraph wraps onto more on a narrow pane."""
MCP_SERVERS_QUESTION = re.compile(r"New MCP servers? found in \.mcp\.json")
"""The title of Claude Code's question at its start about the MCP servers a project's committed
``.mcp.json`` names (``New MCP server found in .mcp.json: github``, or ``New MCP servers found
in .mcp.json`` for several): each config dir and spelling of a project that has not answered
asks at its next session there (``claude_installs._project_servers``), and a spawn's worktree
is a new spelling. It holds the agent's start, and no hook tells of it (RA9b). RECONSTRUCTED:
no capture of it exists (``tests/captain_screens.MCP_SERVER_QUESTION``), so it is read by its
title alone, wherever its options and footer sit."""
FIRST_RUN_THEME = re.compile(r"Choose the text style")
"""The question of Claude Code's first-run theme choice (its onboarding), which ``/theme``'s
picker asks in the same words: told apart by :data:`FIRST_RUN` beside it."""
FIRST_RUN = re.compile(r"Let's get started|To change this later")
"""What only the first-run theme choice says beside :data:`FIRST_RUN_THEME` (``Let's get
started.``, ``To change this later, run /theme``): ``/theme``'s picker says neither (2.1.327,
50x22 and 120x40). RECONSTRUCTED: no capture of the first run exists
(``tests/captain_screens.FIRST_RUN_THEME_CHOICE``)."""
ACCOUNT_PROMPT = re.compile(
    r"\bbelongs to another account\b|^\s*(?:" + PROMPT_MARK + r"\s*)?(?:\d[.)]\s+)?"
    r"Exit Claude Code\s*$",
    re.IGNORECASE,
)
"""Claude Code's account prompt (2.1.339 on), read by its words: its title, ``This session
belongs to another account``, or its option ``Exit Claude Code``, highlighted, numbered or
neither. A resume under another login than the one that began the session stops there, its
``Started as`` and ``Logged in as`` over Exit Claude Code (the highlighted answer), Change login
and a copy under the new login (``ClaudeCode.account_move_env``, AW1). An Enter there picks
Exit Claude Code: a tell typed into it and its Enter ended the agent. Captured from a real
fleet pane on 2.1.34x (``tests/captain_screens.REAL_ACCOUNT_PROMPT``: its bottom rows, not
numbered, its footer ``enter to confirm · esc to exit``, where Esc exits too). Read by its words
alone, wherever its options and any footer sit, so a redraw that numbers them or moves the
footer is the same prompt, and only with no input box drawn, below the last rule
(:func:`account_prompt`)."""
BOX_TOP = re.compile(r"^\s*╭─.*╮\s*$")
BOX_BOTTOM = re.compile(r"^\s*╰─.*╯\s*$")
BOX_OPTION = re.compile(r"^\s*│\s*(" + PROMPT_MARK + r")?\s*(?=[^\s│])")
"""A row inside a box-drawn panel (``│``), whether the mark highlights it, and where its text
starts (the match's end)."""
RATING = re.compile(r"How is Claude doing this session")
EFFORT_ROW = re.compile(r"·\s*/effort\s*$")
"""The effort row Claude Code draws just above its box since 2.1.318 (``◉ xhigh · /effort``,
right-aligned): it sits between the session-rating survey and the box, so the survey is read
above it (a live capture of 2.1.332, ``tests/screens/real_survey_2_1_332.txt``)."""
WORKING = re.compile(r"esc to interrupt", re.IGNORECASE)
"""What a turn in progress shows at the box: in the footer, or on the spinner line."""
LIVE_SPINNER = re.compile(r"^\s*[·✢✳✶✻✽*]\s*\S[^…]*…")
"""A turn in progress just above the box: a spinner glyph, a verb, the ellipsis
('✻ Cogitating…'). A finished turn's line ('✻ Cooked for 5s · done') has none."""

BACKGROUND_WORK = re.compile(
    r"(?<![\w-])\d+ (?:shells?|monitors?|background agents?|MCP tasks?"
    r"|(?:background|cloud) dynamic workflows?|Artifact comment monitors?)(?![\w-])"
)
"""What Claude Code's footer counts of the work its session runs in the background, which a
stop would kill (AS1): ``1 shell`` (a Bash run in the background, a ``fleet gate`` pytest under
it), ``2 monitors``, ``1 background agent``, ``1 MCP task``, a dynamic workflow. The words are
the installed 2.1.340's own (its strings: ``1 shell``, ``1 monitor``, ``1 background agent``,
``1 MCP task``, ``1 background dynamic workflow``, ``1 cloud dynamic workflow``, ``1 Artifact
comment monitor``, each with its plural), and a shell's was seen on a live footer by the owner.
Read under the input box alone (:func:`background_tasks`): the transcript above it says ``Ran 1
shell command`` of work that ended."""

AGENT_LIST = re.compile(
    r"^(?:\s*|" + PROMPT_MARK + r" )([\u23fa\u25ef]) main(?:\s+\u2191 (\d+) more)?\s*$"
)
"""The head of the list of background agents Claude Code 2.1.352 draws under its input box,
past its mode row: ``⏺ main`` (the session itself), then one row per agent, ``◯ general-purpose
<its description> <how long>``, with no count said anywhere (measured with two and three, GS1's
review, round 3). Each row after it is one background agent (:func:`background_tasks`).

Down from the box selects the list: the selected row is drawn with :data:`PROMPT_MARK` where
its indent stood (the mark, then ``⏺ main``; a row lower, the mark, then ``◯ general-purpose
…``), and the mode row gives way to the list's own keys (``↑/↓ to select``). Unread, the
selected head counted no agent, and an agent whose two agents ran read as idle (round 4's
review).

Enter on an agent's row opens that agent's view: the head is drawn ``◯ main`` then, the agent
shown ``⏺``, and the input box is that agent's (``Message @general-purpose…``, its name in the
top rule; measured, GS1's review, round 5). Read as ``⏺ main`` alone, the running agents counted
none there, and an agent kept busy by them read as idle (:func:`background_tasks`); what is
typed there goes to the background agent (:data:`AGENT_VIEW_REFUSED`). Esc in that view
interrupts the agent shown, not the view.

A list longer than the pane leaves room for is scrolled: its head then carries how many agents
sit above the rows shown (``⏺ main      ↑ 4 more``, nine agents at 24 rows, the ninth picked;
measured, GS1's review, round 6), and they are counted too. A pane of 13 rows or fewer draws no
list at all (:data:`WAITING_AGENTS`, :data:`VIEW_PLACEHOLDER`, :data:`VIEW_FOOTER`)."""

TO_MANAGE = re.compile(r"\u00b7\s*\u2193 to manage\s*$")
"""What the mode row under Claude Code 2.1.352's input box ends with while the session has
background work (``⏵⏵ accept edits on (shift+tab to cycle) · ↓ to manage``), counted there for a
shell or a monitor (``· 1 shell · ↓ to manage``) and nowhere for its agents: said with no count,
it has at least one agent running (:func:`background_tasks`; drawn in no capture without
background work)."""

WAITING_AGENTS = re.compile(r"\bWaiting for (\d+) background agents? to finish\b")
"""The row Claude Code 2.1.352 draws just above its input box while the session's own turn is
over and its background agents still run (``✻ Waiting for 9 background agents to finish``). It
is there in a pane too short for the agent list (13 rows or fewer) and over a list the pane cuts
short, where the rows under the box count fewer agents than run (GS1's review, round 6):
:func:`background_tasks` counts the larger of the two."""

VIEW_PLACEHOLDER = re.compile(r"^\S\s*Message @.+…\s*$")
"""The placeholder Claude Code 2.1.352 draws in its empty input box while one of its background
agents' views is open (``Message @general-purpose…``, its own text, not typed). It is the sign
of that view in a pane too short to draw the agent list, where the list's head is not on the
screen (13 rows or fewer; measured, GS1's review, round 6). Read by its shape alone, the box's
one row, whatever its colour: in a light theme with no hint in sight it cannot be told from
typed text, and there it read as text rlx cannot tell. An owner's draft of exactly that shape
reads as the view too, and is held the same way. The agent's type name may hold spaces (``Message
@Code Reviewer…``), and one too long for the box Claude Code cuts with an ellipsis of its own
before the placeholder's (``Message @security-and-code-r……``): plugin agents' names often are
either (GS1's review, round 7, measured at 13 rows)."""

VIEW_FOOTER = re.compile(r"(?:^|\u00b7)\s*esc to stop\s*(?:\u00b7|$)")
"""What the mode row under Claude Code 2.1.352's input box says while one of its background
agents' views is open and that agent runs (``⏵⏵ accept edits on (shift+tab to cycle) · esc to
stop``: Esc stops the agent shown); the session's own turn says ``esc to interrupt`` there.
The one sign of that view left in a pane too short for the agent list once the owner has typed
in its box, the placeholder gone (13 rows; measured, GS1's review, round 6); never drawn under
the session's own box in any capture."""

AGENTS_FOOTER = re.compile(
    r"(?:^|\u00b7)\s*enter to (?:return|create|(?:r|re|ret|retu|retur|c|cr|cre|crea|creat)\u2026)"
)
"""What the mode row under the box of Claude Code 2.1.352's agents screen says (``⏵⏵ auto mode ·
enter to return · space to reply · …``, ``· enter to create · …`` once typed into), whole down to
36 columns in auto mode and cut short under that (``enter to ret…`` at 30; measured): never under
the session's own box, whose mode row says ``(shift+tab to cycle)``, or ``enter to view`` with
its agent list selected (:data:`AGENTS_SCREEN_REFUSED`). In manual mode the row names no mode and
starts with them (``enter to create · esc twice to clear``; GS1's review, round 8: unread there,
the captain's Enter was pressed on the owner's words). A longer mode's name (``accept edits``)
may cut it before ``enter to``'s next letter, and then it says nothing (:data:`BARE_RULE`)."""

NEW_SESSION = "describe a task for a new session"
"""The placeholder alone in the box of Claude Code 2.1.352's agents screen, its own text, read
whatever its colour, as :data:`VIEW_PLACEHOLDER` is, over as many rows as the box wraps it to
(two at 30 columns; measured), with the whitespace out: an owner's draft of exactly those words
reads as the agents screen too, and is held the same way."""

BARE_RULE = re.compile(r"^[─━]+\s*$")
"""A top rule that says nothing. With a plain space after the box's mark it is the agents
screen's, whatever sits under it: Claude Code draws a no-break space there in the session's own
box (every real capture with text in it, 2.1.309 to 2.1.353), and the fleet launches every agent
with ``--name``, which that box's top rule says. The one sign left under the owner's words where
the mode row gives way or is cut: ``/`` or ``@`` opens a list over the box and leaves no row under
it, ``Too short. Describe the task`` takes its place after an Enter, and so does ``! for shell
mode`` after a ``!``; and at 30 columns ``accept edits`` leaves ``enter to …`` (GS1's review, round
8: read as a draft, and the captain's Enter was pressed). Both, not the space alone, so a Claude
Code that draws a plain one in a named session's box is still typed into."""

SEARCH_ROW = re.compile(r"^\s*\u2315(?:\s|$)")
"""The last row of Claude Code 2.1.352's transcript view (``ctrl+o``) while ``/`` searches it, under
the transcript's rule: ``⌕ Search transcript…`` then, past 49 columns, ``esc to cancel`` (``1 of
1 · enter to keep · esc to cancel`` once typed). Its keys read as a dialog waiting for Enter or
Esc (``modal_showing``), but it is a view of the transcript with the owner's draft in the box
behind it: a stop killed the window and the draft, and the captain's Enter was pressed (GS1's
review, round 7; :func:`dialog_doubted`)."""

TAIL_LINES = 14
"""How many non-blank lines at the bottom are read: the box takes about five, a dialog about
the same, and the transcript above them is never searched."""
FOOTER_LINES = 3
"""How many footer lines sat under the input box in the captures the box's bounds were first
measured on (the mode line, a hint). No longer a bound (GS1's review, round 3): Claude Code
2.1.352 lists background agents one a row under its mode row (``⏺ main``, then each agent: two
make four rows), and a custom status line can take any number of rows. The box's bottom rule is
the last rule on the screen instead (:func:`_box_bounds`)."""
BOX_BODY_LINES = 8
"""How tall the input box may be: a long draft wraps onto more input lines."""
SPINNER_LINES = 2
"""How far above the box a turn's spinner line may sit."""


Prompt = ScreenPrompt
"""A prompt showing at the bottom of a pane, and the keys that answer it: ``chooser`` (Claude
Code's numbered menu), ``yn`` (a ``[y/N]`` line) or ``trust``, never ``dialog``."""


SUSPENDED_WHOLE = re.compile(r"ClaudeCodeissuspended\.Run`?fg`?tobringitback(?:·[a-z+_]{1,40})?")
"""The line Claude Code prints as it gives up the terminal for ctrl+z (2.1.340), its whitespace
taken out: its words, and at most its one lower-case hint after a ``·`` (2.1.340's names its
undo key). Matched whole, so nothing printed after it on its row or the rows it wraps into (a
dialog's footer, a tool's output) is part of it."""
SUSPENDED_ROWS = 6
"""The rows that line may wrap into, as tmux shows a pane: about 76 cells, so six at a pane
13 wide. Each frame's rows are as tmux drew them (``capture-pane -N``, not joined)."""


def suspended_showing(lines: Sequence[str]) -> bool:
    """Whether Claude Code's screen says it is suspended and waits to be continued
    (``AgentScreen.suspended_on_screen``, CZ1): its line (:data:`SUSPENDED_WHOLE`) starting
    its row and ending the screen, the last thing on it. Claude Code back from it draws its box
    below (inline, the line stays above).

    Only there, never anywhere on screen: the line merely QUOTED (a grep's hit, a file read,
    this repository's own tests on screen) sits in a transcript, indented under a tool's
    result, with a permission dialog, a picker or the input box drawn below it, and the pane
    must not then take that dialog's Enter for a Resume (review of #914). Wrapped on a narrow
    pane it is its rows from one starting at the row's start to the last, whitespace aside,
    since a wrap can fall on a space the row's own trailing blanks lose.

    Measured on 2.1.340 in a scratch tmux, as a fleet pane runs it (the pane's first
    process): given ctrl+z it leaves its alternate screen and raw mode, prints the line, and
    signals itself ``SIGTSTP``, which the kernel discards for a process whose group has no
    parent in its session, as a pane's first process has none. So ``ps`` shows it sleeping,
    not stopped, and it reads no prompt until a ``SIGCONT``; the screen is how it is told."""
    rows = strip_escapes(lines)
    last = len(rows) - 1
    for start in range(last, max(last - SUSPENDED_ROWS, -1), -1):
        row = rows[start]
        if not row.strip():
            return False  # a blank row: the line, wrapped, has none
        if row[0].isspace():
            continue  # a wrapped row's tail can start anywhere; the line's own start cannot
        if SUSPENDED_WHOLE.fullmatch(re.sub(r"\s", "", "".join(rows[start:]))):
            return True
    return False


def strip_escapes(lines: Sequence[str]) -> list[str]:
    """The rows as the owner sees them: escapes gone, blank tail dropped."""
    rows = [PANE_ESCAPES.sub("", line).rstrip() for line in lines]
    while rows and not rows[-1].strip():
        rows.pop()
    return rows


def tail(lines: Sequence[str]) -> list[str]:
    """The last :data:`TAIL_LINES` non-blank rows, escapes stripped; from a little above the
    input box where it sits higher, under more rows than they leave room for (:func:`_box_bounds`:
    a long list of background agents under it, a tall status line), so its readers find it with
    the rows they read just above it, a spinner's, the rating prompt's (GS1's review, round 3).
    Cut at :data:`TAIL_LINES`, a box under ten rows read as none."""
    rows = [row for row in strip_escapes(lines) if row.strip()]
    if len(rows) <= TAIL_LINES:
        return rows
    bounds = _box_bounds(rows)
    if bounds is None or bounds[0] >= len(rows) - TAIL_LINES:
        return rows[-TAIL_LINES:]
    return rows[max(0, bounds[0] - SPINNER_LINES - 2) :]


def input_box_at(rows: Sequence[str]) -> int | None:
    """Where Claude Code's input box starts in ``rows``, or ``None`` when none is drawn.

    A rule, one to :data:`BOX_BODY_LINES` input lines the first of which carries the
    mark, a rule, then any number of footer rows, none of them a rule (:func:`_box_bounds`).
    """
    bounds = _box_bounds(rows)
    return bounds[0] if bounds is not None else None


def _boxed(rows: Sequence[str]) -> bool:
    """Whether Claude Code's input box stands on this screen at any height, at its prompt, in its
    shell mode or scrolled with its mark out of sight (:func:`input_box_at`, :func:`_tall_box`):
    then nothing in it is a dialog. A draft scrolled in a pane of 12 or 13 rows, which draw no
    mode row under the box, read as a dialog by its last rows: ended by a quoted menu and ``Esc
    to cancel``, it was a numbered choice, and the captain's Enter went into it (GS1, round 9)."""
    if input_box_at(tail(rows)) is not None:
        return True
    tall = _tall_box(rows)
    return tall is not None and tall[1] in (PROMPT_MARK, SHELL_MARK, "")


def box_drawn(rows: Sequence[str]) -> bool:
    """Whether Claude Code's input box is drawn, a turn running at it or not
    (``AgentCapabilities.prompt_on_screen``)."""
    return input_box_at(rows) is not None


def box_idle(lines: Sequence[str]) -> bool:
    """Whether Claude Code's input box is drawn AND idle (13313): ready for text.

    Real Claude Code keeps its box drawn DURING a turn, so the box alone is not enough.
    Idle means no live spinner sits just above it and nothing at the box says 'esc to
    interrupt'. A fresh claude draws its idle box before its first Stop hook, so the
    fleet still reads it working: this is the screen's word for that window. A background
    agent's view open is not idle either (:func:`agent_view`): its box is that agent's, and the
    session stays at work until someone goes back to main, as rc read it (GS1's review, round 5).
    Nor is one under a question of Claude Code's own (:func:`question_above`).
    """
    if question_above(lines) is not None:
        return False
    rows = tail(lines)
    bounds = _box_bounds(rows)
    if bounds is None:
        return False
    top, bottom = bounds
    if _viewing(lines, rows, bounds) or _launcher(rows, bounds):
        return False
    above = rows[max(0, top - SPINNER_LINES) : top]
    if any(WORKING.search(row) for row in (*above, *rows[bottom + 1 :])):
        return False
    return not any(LIVE_SPINNER.match(row) for row in above)


def _at_margin(row: str) -> bool:
    """Whether ``row`` starts in the screen's first column, as Claude Code draws its input box's
    rules and the mark that starts it, in every capture of it."""
    return bool(row) and not row[0].isspace()


def _rule_pairs(rows: Sequence[str]) -> list[tuple[int, int]]:
    """The pairs of rules among ``rows`` that may frame Claude Code's input box, top and bottom,
    the lowest first: two rules in the screen's first column (:func:`_at_margin`) with none
    between them there. One indented between them is a row of the box (a typed draft wraps
    indented). A top rule whose name left it too few dashes to read as one (:data:`NAMED_TOP`)
    is taken right above a row that starts with a mark in the first column: the box's first;
    one only, the lowest, and only under every rule in the first column but the last, as the
    top of the lowest pair. A row of the transcript that ends in a space and a dash, over a
    message already sent (``❯`` in the first column), read as another pair over the box: under
    a shell draft, the box reader passed over the real box for it, and the captain's Enter,
    which would run the draft, was not refused (round 6's review).

    Claude Code draws its box's rules there, and indents every row it draws under the box by
    two columns, a custom status line's included: a status line that printed a rule (``──…``,
    then ``my branch: main``) put the last rule on the screen under the box, read as no box,
    and one that printed a box of its own (a rule, ``❯ not a box``, a rule) was read for the
    real one (GS1's review, round 4; measured on 2.1.352). Its dialogs' rules start there too,
    but every row it draws inside one is indented (``Do you want to proceed?``, `` ❯ 1. Yes``),
    so the mark the box reader asks for in the first column under the top rule is never a
    dialog's. It draws a dialog in the box's place, the box gone (a permission prompt, a
    question, the ``/model`` picker, measured): no pair with a dialog's highlighted option
    (:data:`CHOSEN`) under its bottom rule is the box's, however box-like its rows. One between
    its rules is a row of a draft that quotes a menu (``why does it ask this``, then
    ``❯ 1. Yes``) where the box's first row starts with its prompt's mark or its shell mode's in
    the first column: read as a dialog's, that box was none, and a stop killed the window with
    the draft in it (GS1's review, round 5). It is one under a scrolled top rule too
    (:data:`SCROLLED`), the mark out of sight: only the input box's rule says ``↑ 4 more``, and a
    long tell that ended by quoting a menu read as that menu, and stayed in the box (round 8).
    Under any other first row (a menu drawn under a rule, ``● Done.`` over its options) it is a
    dialog's, as before.

    A screen with no rule in its first column at all, as drawn by hand, gives its last two
    rules alone, wherever they start, and none with a highlighted option anywhere under the top
    one: there nothing in the first column tells a box from a menu (round 4's rule)."""  # noqa: RUF002
    end = len(rows)
    while end and not rows[end - 1].strip():
        end -= 1
    rules = [at for at in range(end) if RULE.match(rows[at])]
    chosen = max((at for at in range(end) if CHOSEN.match(rows[at])), default=-1)
    if not any(_at_margin(rows[at]) for at in rules):
        last = rules[-2:] if len(rules) > 1 and rules[-2] > chosen else []
        return [(last[0], last[1])] if last else []
    edges = [at for at in rules if _at_margin(rows[at])]
    floor = edges[-2] if len(edges) > 1 else -1
    named = [
        at
        for at in range(floor + 1, end - 1)
        if NAMED_TOP.search(rows[at]) and _at_margin(rows[at + 1]) and _ANY_MARK.match(rows[at + 1])
    ]
    margin = sorted({*edges, *named[-1:]})
    return [
        (above, below)
        for above, below in pairwise(margin)
        if below > chosen
        and (
            above > chosen
            or rows[above + 1][:1] in (PROMPT_MARK, SHELL_MARK)
            or SCROLLED.search(rows[above])
        )
    ][::-1]


def _box_bounds(rows: Sequence[str], first: re.Pattern[str] = INPUT_LINE) -> tuple[int, int] | None:
    """The input box's two rules, top and bottom, or ``None`` (see :func:`input_box_at`): the
    lowest pair of rules that frames one (:func:`_rule_pairs`), at most :data:`BOX_BODY_LINES`
    rows apart, whose first input row ``first`` matches, the prompt mark's unless given, in the
    screen's first column where the rules are.

    Whatever sits under the box is looked past: the mode row, a custom status line of any
    height above it, rules and all, the background agents Claude Code lists one a row
    (``⏺ main``, then each agent), the shortcuts panel ``?`` opens. A bound of three rows under
    the box read two background agents' list, or a status line of three rows, as no box (GS1's
    review, round 3), and the last rule on the screen taken for the box's bottom one read a
    status line's rule the same way (round 4). A screen with no pair framing a box (a dialog
    of its own, which draws none) has none: nothing is typed into what is read as none."""
    for above, below in _rule_pairs(rows):
        body = rows[above + 1 : below]
        if not body or len(body) > BOX_BODY_LINES or not first.match(body[0]):
            continue
        if _at_margin(rows[above]) and not _at_margin(body[0]):
            continue
        return above, below
    return None


def under_the_box(lines: Sequence[str]) -> list[str]:
    """The rows under Claude Code's input box, escapes stripped: its mode row, and a status
    line's. Empty with no box drawn."""
    rows = tail(lines)
    bounds = _box_bounds(rows)
    return rows[bounds[1] + 1 :] if bounds is not None else []


def background_tasks(lines: Sequence[str]) -> list[str] | None:
    """What Claude Code's footer counts of its background work (:data:`BACKGROUND_WORK`), as it
    says it (``["1 shell"]``); ``[]`` for none; ``None`` when no input box is drawn, under
    which the footer would be: then it cannot be told, and a caller that stops the agent on
    "none" keeps it (AS1's fail-closed rule). The background agents 2.1.352 lists one a row
    under :data:`AGENT_LIST`, which it counts nowhere, are counted here, ``2 background agents``:
    every row after the list's head, whatever it says, and those its head says sit above the
    rows shown; or, where more, the agents the row over the box waits for
    (:data:`WAITING_AGENTS`: a pane too short for the list, or one that cuts it short). In a
    background agent's view that row is not drawn, and the pane may cut the list short, to its
    head alone at 14 rows, or draw none at 13 or fewer: the agents in sight are counted there,
    and at least the one whose view is open, though it may have finished (kept, as AS1 keeps
    what it cannot tell). At least one, too, where the list's head alone is drawn, or the mode
    row says there is work to manage and counts none (:data:`TO_MANAGE`; GS1's review, round 6:
    at 14 rows or fewer, running agents counted none and the session read as idle)."""
    rows = tail(lines)
    bounds = _box_bounds(rows)
    if bounds is None:
        return None
    top, bottom = bounds
    footer = rows[bottom + 1 :]
    found = [hit.group(0) for row in footer for hit in BACKGROUND_WORK.finditer(row)]
    head = next((at for at, row in enumerate(footer) if AGENT_LIST.match(row)), None)
    listed = len(footer) - head - 1 if head is not None else 0
    above = AGENT_LIST.match(footer[head]) if head is not None else None
    listed += int(above.group(2)) if above is not None and above.group(2) else 0
    waiting = (WAITING_AGENTS.search(row) for row in rows[max(0, top - SPINNER_LINES) : top])
    listed = max([listed, *(int(hit.group(1)) for hit in waiting if hit is not None)])
    manage = not found and any(TO_MANAGE.search(row) for row in footer[:FOOTER_LINES])
    if not listed and (head is not None or manage or _viewing(lines, rows, bounds)):
        listed = 1
    if listed:
        found.append(f"{listed} background agent{'s' if listed > 1 else ''}")
    return found


def agent_view(lines: Sequence[str]) -> bool:
    """Whether one of Claude Code's background agents is shown in its pane (``lines`` as
    captured), its input box that agent's: the head of the agent list under the box drawn
    ``◯ main`` (:data:`AGENT_LIST`), or, in a pane too short for the list, the view's own
    placeholder alone in the box (:data:`VIEW_PLACEHOLDER`) or Esc said to stop the agent
    shown (:data:`VIEW_FOOTER`)."""
    rows = tail(lines)
    bounds = _box_bounds(rows)
    return bounds is not None and _viewing(lines, rows, bounds)


def _viewing(lines: Sequence[str], rows: Sequence[str], bounds: tuple[int, int]) -> bool:
    """Whether a background agent's view is open on this screen (``lines`` as captured,
    ``rows`` their :func:`tail`, ``bounds`` its input box there): the agent list under the box
    with its head drawn ``◯ main`` (:data:`AGENT_LIST`), or, where the pane is too short for the
    list, a box of one row holding the view's own placeholder (:data:`VIEW_PLACEHOLDER`) or the
    mode row under it saying Esc stops the agent shown (:data:`VIEW_FOOTER`)."""
    top, bottom = bounds
    footer = rows[bottom + 1 :]
    heads = (AGENT_LIST.match(row) for row in footer)
    if any(head is not None and head.group(1) == "\u25ef" for head in heads):
        return True
    if any(VIEW_FOOTER.search(row) for row in footer[:FOOTER_LINES]):
        return True
    return bottom == top + 2 and bool(VIEW_PLACEHOLDER.match(rows[top + 1]))


def agents_screen(lines: Sequence[str]) -> bool:
    """Whether Claude Code's agents screen is shown in its pane (``lines`` as captured), its
    input box one that starts a new session (:data:`AGENTS_SCREEN_REFUSED`)."""
    rows = tail(lines)
    bounds = _box_bounds(rows)
    return bounds is not None and _launcher(rows, bounds)


def _launcher(rows: Sequence[str], bounds: tuple[int, int]) -> bool:
    """Whether the box between ``bounds`` in ``rows`` (escapes stripped) is the agents screen's:
    its placeholder alone in it (:data:`NEW_SESSION`), or its mode row saying so
    (:data:`AGENTS_FOOTER`), as it does under the owner's text too; or, where it does not, its
    top rule with no name over a mark and a plain space (:data:`BARE_RULE`)."""
    top, bottom = bounds
    body = "".join(rows[top + 1 : bottom])[1:]
    if "".join(body.split()) == "".join(NEW_SESSION.split()):
        return True
    if rows[top + 1][1:2] == " " and BARE_RULE.match(rows[top]):
        return True
    return any(AGENTS_FOOTER.search(row) for row in rows[bottom + 1 :][:FOOTER_LINES])


def dialog_doubted(lines: Sequence[str]) -> bool:
    """Whether what reads as a dialog on this screen (``lines`` as captured;
    ``modal_showing``) may be no dialog, but the owner's draft or a view of Claude Code's own
    (``AgentScreen.doubted_on_screen``, GS1's review, round 7): a stop kills no window there and
    the captain presses no Enter. The transcript's search row under its rule (:data:`SEARCH_ROW`);
    or the input box cut short by a pane of 11 rows or fewer, its top rule over a row with a mark
    in the first column (or a top rule scrolled, ``↑ 1 more``; never ``↓``, a bottom one) and no
    rule in the first column under it, where the draft's own words (``Enter to confirm, or Esc
    to cancel``, a numbered list) read as a dialog's, and a stop killed the window with the
    draft in it."""
    rows = [row for row in strip_escapes(lines) if row.strip()]
    if len(rows) > 1 and SEARCH_ROW.match(rows[-1]) and RULE.match(rows[-2]):
        return True
    return _cut_top(rows) is not None


def _cut_top(rows: Sequence[str]) -> int | None:
    """Where the top rule of an input box cut short by the pane stands among ``rows`` (escapes
    stripped, none blank), or ``None``: a rule in the first column over a row with a mark in
    the first column, or one scrolled (``\u2191 1 more``), and no rule in the first column under
    it, the box's bottom one out of the pane (:func:`dialog_doubted`, :func:`cut_box`)."""
    edges = [at for at, row in enumerate(rows) if RULE.match(row) and _at_margin(row)]
    tops = [
        at
        for at in range(len(rows) - 1)
        if ((RULE.match(rows[at]) and _at_margin(rows[at])) or NAMED_TOP.search(rows[at]))
        and _at_margin(rows[at + 1])
        and _ANY_MARK.match(rows[at + 1])
    ]
    up = [at for at in edges if (hit := SCROLLED.search(rows[at])) and hit[0][0] == "\u2191"]
    top = max([*tops, *up], default=None)
    return top if top is not None and not any(at > top for at in edges) else None


def cut_box(lines: Sequence[str]) -> tuple[str, str] | None:
    """The mark and the text in sight of an input box whose bottom rule the pane cuts off
    (``lines`` as captured), or ``None``: a pane of 11 rows or fewer holding three rows of text
    or more (measured on 2.1.352: 160 characters at 80x11 and 80x10, 240 at 120x11; GS1's
    review, round 8). Its first row starts with Claude Code's prompt mark or its shell mode's in
    the first column, or with none (``""``) under a scrolled top rule, and every row after it is
    indented, down to the pane's last. Never read as an input box by :func:`input_text` or
    :func:`box_mark`: how much of its text the pane hides is not known, so what is in it is the
    owner's, and held, but for rlx's own text right after its paste
    (``services.delivery.cut_with``)."""
    shown = [index for index, line in enumerate(lines) if PANE_ESCAPES.sub("", line).strip()]
    rows = [PANE_ESCAPES.sub("", lines[index].rstrip()) for index in shown]
    top = _cut_top(rows)
    body = rows[top + 1 :] if top is not None else []
    if top is None or not body or not all(row[:1].isspace() for row in body[1:]):
        return None
    mark = body[0][0] if _at_margin(body[0]) else ""
    if mark not in (PROMPT_MARK, SHELL_MARK, "") or (not mark and not SCROLLED.search(rows[top])):
        return None
    return mark, _typed_in(lines, _Box(shown[top + 1 :], []))


def question_above(lines: Sequence[str]) -> list[str] | None:
    """The rows of a question Claude Code asks right above its input box (``lines`` as captured),
    the box drawn as ever under it, or ``None``. Every other dialog of its own takes the box's
    place; this one (2.1.358's first step of :data:`TEACH_AUTO_MODE`) left a pane that read as an
    agent at its empty prompt: a tell was typed, and its Enter answered Yes.

    It is read by its place and its shape, whatever it asks: a rule or a panel's edge in the
    screen's first column, then indented rows alone down to the box's own rule, a list among
    them with one option marked and at least one more, and the keys under it
    (:data:`KEY_HINTS`), which a narrow pane wraps. The transcript has no such rule: a reply, and
    what it quotes, stands under its bullet and a message under its mark, both in the first
    column, and every row after them is indented, a rule they quote too.

    In a pane too short for its rule nothing in the first column may be in sight, and a long
    reply looks so as well. There its keys must stand right on the box's rule. Between the
    transcript and the box Claude Code draws a blank row, or a notice set to the right (``◉ xhigh
    · /effort``), so a row that has blank ones above it and none under it is not the
    transcript's; rows handed over with their blank ones dropped say nothing of that, and are
    read as none."""
    tall = _tall_box(lines)
    box = _strict_box(lines) or (tall[0] if tall is not None else None)
    if box is None:
        return None
    rows = [PANE_ESCAPES.sub("", line).rstrip() for line in lines[: box.rows[0]]]
    while rows and not rows[-1]:
        rows.pop()
    above = rows[:-1]  # the last is the box's own top rule
    edge = next((at for at in range(len(above) - 1, -1, -1) if _at_margin(above[at])), None)
    asked = above[edge + 1 :] if edge is not None else above
    if edge is not None:
        if not (RULE.match(above[edge]) or PANEL_EDGE.match(above[edge])):
            return None
    elif not _on_the_box(asked):
        return None
    return asked if _asks(asked) else None


def _on_the_box(above: Sequence[str]) -> bool:
    """Whether a list's keys stand right on the input box's rule, no blank row between, all of
    their rows set alike (a notice set to the right under a reply is not), and a blank row is in
    sight over them, so blank rows are there to be seen (:func:`question_above`)."""
    first = next((at for at in range(len(above) - 1, -1, -1) if not above[at]), None)
    last = above[first + 1 :] if first is not None else []
    alike = len({len(row) - len(row.lstrip()) for row in last}) == 1
    return alike and KEY_HINTS.search(" ".join(row.strip() for row in last)) is not None


def _asks(above: Sequence[str]) -> bool:
    """Whether ``above`` ends on a list to choose from: one option marked, another whose words
    start where the marked one's do, and the keys under them (:func:`question_above`)."""
    rows = [row for row in above if row]
    marked = [(at, hit) for at, hit in enumerate(map(MARKED_CHOICE.match, rows)) if hit]
    if len(marked) != 1:
        return False
    at, hit = marked[0]
    start = hit.span()[1]  # not `.end()`: a remote module's method of that name
    others = [
        other
        for other, row in enumerate(rows)
        if row[:start].isspace() and row[start : start + 1].strip()
    ]
    keys = rows[max([at, *others]) + 1 :]
    return bool(others) and KEY_HINTS.search(" ".join(row.strip() for row in keys)) is not None


def composer_text(lines: Sequence[str]) -> str | None:
    """What sits in Claude Code's input box, as typed, or ``None`` when no box is drawn.

    Read BEFORE escapes are stripped: Claude Code draws its own words in an empty box dim
    (SGR 2), a placeholder in a fresh session (``Try "edit <filepath> to..."``) and a
    suggestion after a turn (``check the board again``), measured on 2.1.309 (P0-W0). Read
    after the strip, they were drafts. With its prompt suggestions on (2.1.318, its default
    where its rollout flag is), a fresh session's placeholder starts with the cursor on its
    first letter, one reverse-video cell, then the dim rest (``\x1b[7mT\x1b[0;2mry "edit…``):
    that cell is the placeholder's too (#92's P1). Its own text is dropped, then the mark and
    the no-break space Claude Code puts after it, and the box's lines are joined with a space:
    a long draft wraps there, and a line break typed into it reads the same. ``""`` is an
    empty box (P0-W1a's delivery reads it; W2's draft guard will).

    Measured in every theme 2.1.352 offers (GS1, :func:`_read_box`): what it draws there
    itself, its suggested next prompt, a fresh session's placeholder, the queued-message hint
    during a turn and a command's argument hint, is dim in the dark themes and in its hint
    colour in the light ones, and typing dismisses a suggestion. A dim run is its own anywhere;
    a run in its hint colour only where its own text stands at rest, the cursor on the box's
    first cell and nothing else after it: a custom theme may give a typed command that colour.
    Rows captured with their escapes stripped cannot tell the two apart, and Claude Code's own
    text read so is a draft: nothing types over it.

    A box in Claude Code's shell mode (:data:`SHELL_MARK` where the prompt mark stands) holds a
    draft, its mark and all, whatever follows it (``"!"`` alone included): the owner typed the
    mark, and an Enter there runs the box as a shell command (GS1).
    """
    box = _strict_box(lines) or _shell_box(lines)
    return _typed_in(lines, box) if box is not None else None


class _Box(NamedTuple):
    """Where Claude Code's input box sits in a capture's ``lines``: its input rows, the mark's
    first, and the footer rows under its bottom rule."""

    rows: list[int]
    footer: list[int]


def _strict_box(lines: Sequence[str]) -> _Box | None:
    """The box :func:`composer_text` reads (:func:`_box_bounds`, among the rows that are not
    blank: its search starts at the last rule and goes no further up than the box's height, so
    the transcript above it is never read, however many rows sit under it), or ``None``."""
    kept = [index for index, line in enumerate(lines) if PANE_ESCAPES.sub("", line).strip()]
    bounds = _box_bounds([PANE_ESCAPES.sub("", lines[index].rstrip()) for index in kept])
    if bounds is None:
        return None
    top, bottom = bounds
    return _Box(kept[top + 1 : bottom], kept[bottom + 1 :])


def _marked_box(lines: Sequence[str]) -> tuple[_Box, str] | None:
    """A box of the input box's shape among the rows that are not blank (:func:`_box_bounds`),
    its first input row starting with any mark (:data:`_ANY_MARK`), and that mark; or ``None``.
    Never read as Claude Code's own on its shape alone: Codex draws its composer between two
    rules too, its mark U+203A."""
    kept = [index for index, line in enumerate(lines) if PANE_ESCAPES.sub("", line).strip()]
    rows = [PANE_ESCAPES.sub("", lines[index].rstrip()) for index in kept]
    bounds = _box_bounds(rows, _ANY_MARK)
    if bounds is None:
        return None
    top, bottom = bounds
    found = _ANY_MARK.match(rows[top + 1])  # what _box_bounds matched it by
    mark = found.group(1) if found is not None else ""
    return _Box(kept[top + 1 : bottom], kept[bottom + 1 :]), mark


def _shell_box(lines: Sequence[str]) -> _Box | None:
    """Claude Code's input box in its shell mode (:data:`SHELL_MARK`), or ``None``."""
    marked = _marked_box(lines)
    return marked[0] if marked is not None and marked[1] == SHELL_MARK else None


def box_mark(lines: Sequence[str]) -> str | None:
    """The mark that starts Claude Code's input box on this screen (``lines`` as captured):
    :data:`PROMPT_MARK` for its prompt, at whatever height a long text grew the box to,
    :data:`SHELL_MARK` in its shell mode, or another a later Claude Code may draw, at any height;
    ``""`` for a box it scrolled with its mark out of sight (:func:`_tall_box`); ``None`` where no
    box is found."""
    if _strict_box(lines) is not None:
        return PROMPT_MARK
    marked = _marked_box(lines) or _tall_box(lines)
    return marked[1] if marked is not None else None


def box_unsafe(lines: Sequence[str]) -> str | None:
    """Why no text may be typed into Claude Code's input box on this screen (``lines`` as
    captured), in plain words, or ``None`` for its prompt (``AgentScreen.unsafe_on_screen``,
    GS1): its shell mode (:data:`SHELL_REFUSED`), a mark no reader here knows
    (:data:`MARK_REFUSED`) or none in sight (:data:`HIDDEN_MARK_REFUSED`), no box found
    (:data:`NO_BOX_REFUSED`), or a question of Claude Code's own right above it
    (:data:`QUESTION_REFUSED`). A box at its prompt with a
    draft in it is not this reader's to refuse: the draft guard reads it.

    fleet tell typed into an owner's ``!`` draft, and Claude Code ran the draft and the tell
    joined as one shell command (GS1's tester, measured on 2.1.352): the box read as none, and
    no box read as no draft. A background agent's view open (:data:`AGENT_VIEW_REFUSED`) is no
    place for them either: its box is that agent's. Asked of a pane known to run Claude Code
    alone: another agent's screen has no box of Claude Code's, and would read as none."""
    mark = box_mark(lines)
    if mark == PROMPT_MARK:
        if question_above(lines) is not None:
            return QUESTION_REFUSED
        if agent_view(lines):
            return AGENT_VIEW_REFUSED
        return AGENTS_SCREEN_REFUSED if agents_screen(lines) else None
    if mark is None:
        return NO_BOX_REFUSED
    if not mark:
        return HIDDEN_MARK_REFUSED
    return SHELL_REFUSED if mark == SHELL_MARK else MARK_REFUSED.format(mark)


def text_unsafe(text: str) -> str | None:
    """Why ``text`` may never be typed into Claude Code's input box, or ``None``: one that
    starts with :data:`SHELL_MARK` turns an empty box into its shell mode as it is pasted
    (:data:`SHELL_TEXT_REFUSED`), and its Enter runs it as a shell command (GS1). One space
    before it keeps the prompt, measured; so does a character with no width, on 2.1.358, which
    is refused all the same: Claude Code drops it (``prompt_origin.as_kept``)."""
    from aisquare.core.prompt_origin import as_kept  # lazy: it reads the adapters itself

    return SHELL_TEXT_REFUSED if as_kept(text).startswith(SHELL_MARK) else None


def _tall_box(lines: Sequence[str]) -> tuple[_Box, str] | None:
    """A box of any height, as :func:`input_text` finds one, and the mark that starts it, or
    ``None``: the lowest pair of rules that frames one (:func:`_rule_pairs`), its first input
    row starting with a mark (:data:`_ANY_MARK`) in the screen's first column, and every row
    after it indented, as Claude Code draws a wrapped input line. A box it
    scrolled (:data:`SCROLLED`) may show no mark: its prompt draws none on the first row it
    shows, its first row out of sight (measured on 2.1.352). Then the mark is ``""``.

    A shell-mode draft taller than :data:`BOX_BODY_LINES` read as no box, and rlx's stop and
    the captain's Enter ran it as a shell command (GS1's review, round 4): the tall reader took
    the prompt's mark alone."""
    shown = [index for index, line in enumerate(lines) if PANE_ESCAPES.sub("", line).strip()]
    rows = [PANE_ESCAPES.sub("", lines[index].rstrip()) for index in shown]
    for above, below in _rule_pairs(rows):
        body = rows[above + 1 : below]
        if not body or not all(row[:1].isspace() for row in body[1:]):
            continue
        found = _ANY_MARK.match(body[0]) if _at_margin(body[0]) else None
        if found is not None:
            mark = found.group(1)
        elif SCROLLED.search(rows[above]) and not _at_margin(body[0]):
            mark = ""
        else:
            continue
        return _Box(shown[above + 1 : below], shown[below + 1 :]), mark
    return None


def _typed_in(lines: Sequence[str], box: _Box) -> str:
    """What was typed into ``box``: its rows less Claude Code's own text, the mark dropped, the
    rows joined with a space and every run of blanks one."""
    body = [part.typed for part in _read_box(lines, box)[0]]
    if body:
        body[0] = INPUT_LINE.sub("", body[0], count=1)
    return " ".join(" ".join(row.replace("\xa0", " ").split()) for row in body).strip()


SUGGESTED = "Claude Code suggests: {}, not typed"
"""How one who cannot see styles is shown what Claude Code draws in an empty input box at rest,
its suggested next prompt or a fresh session's placeholder (:func:`shown_rows`): in words, so
it is never read as text someone typed and did not send (GS1). The text is in double quotes,
or in single quotes when it holds a double one and no single one (a placeholder's
``Try "…"``)."""
HINTED = "Claude Code's hint: {}, not typed"
"""The same for its text anywhere else in the box: after typed text (a command's argument
hint, ``<optional custom summarization instructions>`` after ``/compact``), or in an empty box
during a turn (``Press up to edit queued messages``). Typing dismisses a suggestion, and none
is drawn while a turn runs."""
NO_BOX_SAID = (
    "rlx found no input box to read on this screen, so text after a \u276f may be Claude "
    "Code's own suggestion or hint, not typed"
)
"""Said with the rows when :func:`shown_rows` finds no input box: its own text is then shown as
it stands."""
NO_HINT_SAID = (
    "rlx found no hint under the input box to learn Claude Code's hint colour from, so "
    "coloured text in the box may be its own suggestion or hint, not typed"
)
"""Said when the box holds coloured text and its footer shows none of the hints its colour is
read from (:data:`FOOTER_HINT`): in a light theme that text may be Claude Code's own."""
HINT_TYPED_SAID = (
    "text in the input box is in Claude Code's hint colour where its own suggestion does not "
    "stand, so rlx reads it as typed: it may be Claude Code's hint"
)
"""Said when text in the hint colour was read as typed (:func:`_read_box`): a command's
argument hint after typed text, in a theme that draws it in a colour, or a typed command in a
theme whose command colour is its hint colour."""


def shown_rows(lines: Sequence[str]) -> PaneText:
    """The rows as one who cannot see their styles must read them
    (``AgentScreen.shown_on_screen``, GS1): every escape stripped, as ``capture-pane -p``
    gives them, and in the input box what Claude Code draws there itself written out as what
    it is, after whatever was typed: ``❯ (Claude Code suggests: "push it", not typed)`` for an
    empty box at rest (:data:`SUGGESTED`: its mark drawn plain, as in every theme between
    turns, and :func:`box_idle`), :data:`HINTED` anywhere else. One row per row of
    ``lines``, each stripped of trailing blanks; with them, why its own text could not be told
    from typed text, when it could not (:data:`NO_BOX_SAID`, :data:`NO_HINT_SAID`,
    :data:`HINT_TYPED_SAID`).

    Stripped of its escapes, the suggestion read as text in the box. Agents reading another
    agent's pane so took it for the owner's words, unsent: they held off typing, logged it as
    the owner's decision, called it tampering, and told the owner to press Enter on it, where
    an Enter alone sends nothing (2.1.352, GS1). Text anywhere else on the screen (the
    transcript, the footer) stays as it is."""  # noqa: RUF002
    rows = [PANE_ESCAPES.sub("", line).rstrip() for line in lines]
    tall = _tall_box(lines)
    box = _strict_box(lines) or _shell_box(lines) or (tall[0] if tall is not None else None)
    if box is None:
        return PaneText(rows, NO_BOX_SAID)
    split, hints = _read_box(lines, box)
    typed = INPUT_LINE.sub("", " ".join(part.typed for part in split), count=1).strip()
    at_rest = bool(split) and split[0].at_rest and box_idle(lines)
    said_as = SUGGESTED if not typed and at_rest else HINTED
    for index, part in zip(box.rows, split, strict=True):
        said = " ".join(part.drawn.replace("\xa0", " ").split())
        if said:
            quote = "'" if '"' in said and "'" not in said else '"'
            rows[index] = f"{part.typed.rstrip()} ({said_as.format(quote + said + quote)})"
    if hints is None and any(part.coloured for part in split):
        return PaneText(rows, NO_HINT_SAID)
    if any(part.hint_coloured for part in split):
        return PaneText(rows, HINT_TYPED_SAID)
    return PaneText(rows)


def input_text(lines: Sequence[str]) -> str | None:
    """What sits in Claude Code's input box however tall it has grown, as typed
    (``AgentScreen.input_on_screen``, TL1: the dialog guard asks whether it holds the text just
    pasted), or ``None`` when no box is drawn: :func:`composer_text`,
    and past it a box taller than :data:`BOX_BODY_LINES` or than :data:`TAIL_LINES` leaves room
    for, read over the whole screen (:func:`_tall_box`). A long message rlx pasted grows the box
    past both (a 400-character line at 50 columns takes nine rows), and read as no box its rows,
    the mark's and the ones it wraps onto, had the shape of a highlighted menu: rlx's own text
    read as "a menu of choices rlx can't name", and its Enter was held back (review of #940,
    round 2).

    Read strictly past those bounds (:func:`_tall_box`): two rules in the screen's first column,
    the mark there starting the row under the top one, as in every capture of the box, and every
    row between them under it indented, as Claude Code draws a wrapped input line; any mark, the
    shell mode's ``!`` too, its text read with it. A dialog's chosen option has its mark
    indented (a space before it, in every capture of one), and what :func:`modal_showing`, asked
    first, names."""
    found = composer_text(lines)
    if found is not None:
        return found
    tall = _tall_box(lines)
    return _typed_in(lines, tall[0]) if tall is not None else None


_SGR = re.compile(r"\x1b\[([0-9;:]*)m")

FOOTER_HINT = re.compile(
    r"shift\+tab|\? for short|esc to inter|for agents|to manage|manual mode on|^ \u00b7 $"
)
"""Claude Code's own hints on its mode row (:data:`MODE_ROW`), which it draws in the colour it
draws its own text in the box (:func:`_hint_colours`): ``(shift+tab to cycle)``, ``? for
shortcuts`` in the default mode, ``esc to interrupt`` during a turn, ``← for agents`` at rest,
``↓ to manage`` past a background shell's count, ``⏸ manual mode on`` itself, and a `` · ``
drawn alone between the row's parts, all of it in that colour (another mode's name and a
background shell's count are in colours of their own), each read by its start: a narrow pane
cuts them (36 columns: ``? for shortc…``, ``esc to interr…``, and the mode line's dropped). A
light theme's footer with a background shell running (``⏵⏵ auto mode on · 1 shell``, text in
the box), or a custom status line in manual mode, showed none of the first four (GS1's review,
round 2; measured on 2.1.352). Asked only of the mode row: a custom status line's own text,
on a row of its own, teaches nothing."""
MODE_ROW = re.compile(r"^\s*(?:\u23f5\u23f5|\u23f8)")
"""Claude Code's own row under its input box: its permission mode, ``⏵⏵`` or ``⏸`` first
(``⏵⏵ auto mode on``, ``⏸ manual mode on``, ``⏸ plan mode on``), in every capture of 2.1.352.
Hints are read off it alone: a custom status line's own words (``ready for agents``) are no
hint of Claude Code's, whatever colour they are in."""

_MARK = re.compile(r"\s*[" + PROMPT_MARK + SHELL_MARK + "][ \xa0]?")
"""The mark that starts the box's first row, the prompt's or the shell mode's, with its indent
and the space after it."""

_COLOUR_ARGS = {"5": 2, "2": 4}
"""How many parameters after ``38``, ``48`` or ``58`` (a colour) belong to it, by the kind that
follows: ``5;<index>`` and ``2;<r>;<g>;<b>``, as tmux writes a 256-colour and an RGB colour.
Read as attributes of their own, the ``2`` of an RGB colour (and any channel of value 2) was
dim, and typed text drawn in one read as no draft at all (GS1)."""

_BASIC_COLOURS = frozenset(str(code) for code in (*range(30, 38), *range(90, 98)))
"""The 16 colours' foreground codes: a light-ansi theme's hint is ``90``."""


class _Run(NamedTuple):
    """Text a row draws in one style: dim (SGR 2), reverse video (SGR 7, the cursor's cell) and
    its foreground colour as tmux writes it (``38;5;240``, ``38;2;95;95;95``, ``90``; ``None``
    for the default)."""

    text: str
    dim: bool
    reverse: bool
    colour: str | None


class _Split(NamedTuple):
    """One input row of the box: what was typed (the mark included, on the first), what Claude
    Code drew there itself, whether the typed part holds coloured text and text in a hint
    colour, and whether the mark is drawn plain, as at rest (grey or dim during a turn, in
    every theme)."""

    typed: str
    drawn: str
    coloured: bool
    hint_coloured: bool = False
    at_rest: bool = True


def _runs(row: str) -> list[_Run]:
    """``row``'s text in runs of one style each (:class:`_Run`), every escape removed."""
    runs: list[_Run] = []
    dim = reverse = False
    colour: str | None = None
    position = 0
    for match in _SGR.finditer(row):
        text = PANE_ESCAPES.sub("", row[position : match.start()])
        if text:
            runs.append(_Run(text, dim, reverse, colour))
        dim, reverse, colour = _styled(match.group(1), dim, reverse, colour)
        position = match.span()[1]  # not `.end()`: a remote module's method of that name
    text = PANE_ESCAPES.sub("", row[position:])
    if text:
        runs.append(_Run(text, dim, reverse, colour))
    return runs


def _styled(
    params: str, dim: bool, reverse: bool, colour: str | None
) -> tuple[bool, bool, str | None]:
    """The style after one SGR's ``params`` (its ``;``-separated groups, a group's ``:``
    sub-parameters its own), given the style before it: 2 and 22 set and clear dim, 7 and 27
    reverse, ``38`` and the 16 colours' codes set the foreground and 39 clears it, 0 (or an
    empty group) clears all three, and a colour's own parameters are skipped
    (:data:`_COLOUR_ARGS`)."""
    groups = params.split(";")
    index = 0
    while index < len(groups):
        parts = groups[index].split(":")
        code = parts[0] or "0"
        index += 1
        if code in ("38", "48", "58"):
            if len(parts) > 1:
                args = parts[1:]
            else:
                width = _COLOUR_ARGS.get(groups[index], 0) if index < len(groups) else 0
                args = groups[index : index + width]
                index += width
            if code == "38":
                colour = _colour_spelled(args)
        elif code in _BASIC_COLOURS:
            colour = code
        elif code == "39":
            colour = None
        elif code == "2":
            dim = True
        elif code == "22":
            dim = False
        elif code == "7":
            reverse = True
        elif code == "27":
            reverse = False
        elif code == "0":
            dim, reverse, colour = False, False, None
    return dim, reverse, colour


def _colour_spelled(args: Sequence[str]) -> str | None:
    """A ``38`` colour's parameters as one spelling, ``38;5;<n>`` or ``38;2;<r>;<g>;<b>``: tmux
    writes the semicolon form, and the colon one (with its colour space id or without) reads
    the same. ``None``, the default, for one cut short."""
    if args[:1] == ["5"] and len(args) >= 2:
        return f"38;5;{args[1]}"
    if args[:1] == ["2"] and len(args) >= 4:
        return "38;2;" + ";".join(args[-3:])
    return None


def _hint_colours(footer: Sequence[str]) -> frozenset[str] | None:
    """The colours Claude Code draws its own hints in on this screen, read off its mode row
    under its box (:data:`MODE_ROW`, :data:`FOOTER_HINT`): the colour it draws its own text in
    the box in, in a
    light theme (GS1). Only a hint drawn without SGR 2 gives its colour: one drawn dim (dark-ansi
    draws it dim and white) is read as dim already, and its colour may be a typed one's. Empty
    when every hint is dim or in the default colour; ``None`` when the footer shows none."""
    mode_rows = [row for row in footer if MODE_ROW.match(PANE_ESCAPES.sub("", row))]
    hints = [run for row in mode_rows for run in _runs(row) if FOOTER_HINT.search(run.text)]
    if not hints:
        return None
    return frozenset(run.colour for run in hints if run.colour is not None and not run.dim)


KEYWORDS = frozenset({"ultrathink", "ultracode"})
"""Words Claude Code draws in a colour of their own as they are typed, wherever the cursor is
(measured on 2.1.352: ``ultrathink`` a letter a colour, ``ultracode`` one colour, which a custom
theme may make its hint colour). Never read as Claude Code's own text (:func:`_read_box`): typed
at Home in such a theme, ``ultracode`` read as its suggestion (GS1's review, round 3)."""


def _read_box(lines: Sequence[str], box: _Box) -> tuple[list[_Split], frozenset[str] | None]:
    """The box's input rows as what was typed and what Claude Code drew there itself
    (:class:`_Split`, one per row), and its hint colours (:func:`_hint_colours`).

    Measured on 2.1.352 in each of its themes, dark, light, their daltonized and ansi ones and
    auto, at 256 colours and in truecolour (GS1): its own text (a suggested next prompt, a
    fresh session's placeholder, the queued-message hint, a command's argument hint) is dim
    (SGR 2) in the dark themes, and in the light ones in its hint colour, with no SGR 2
    (``38;5;240``, ``38;2;95;95;95``, ``90``). Typed text is in the default colour, or in the
    colour of a command (``/compact``) while the cursor is at its end.

    So a dim run is Claude Code's wherever it stands: a theme sets colours, never dim. A colour
    never makes a run Claude Code's on its own: a custom theme may make its hint colour a
    command's, and a typed ``/compact`` read as its suggestion, and rlx typed into it (GS1's
    review, round 2). A run in a hint colour is Claude Code's only where its own text stands
    at rest, as in every capture of it: the cursor on the box's first cell, one reverse-video
    cell in the default colour, and every run after it in the box dim or in a hint colour; and,
    where any of them is in a hint colour and not dim, none of them a keyword Claude Code
    colours as it is typed (:data:`KEYWORDS`), anywhere in them, the blanks out: ``ultracode``
    typed and at Home in a theme whose hint colour is its colour (round 3), and ``ultracode
    ultracode``, which read as one word that is none when the blank run between them was left
    out (round 5's review), as a keyword a row's end splits would. A word is no keyword for being
    one word: a one-word suggestion, ``commit`` in the light theme's hint colour, is Claude
    Code's (round 4).
    Anywhere else a run in a hint colour is typed (``hint_coloured``, and
    :data:`HINT_TYPED_SAID` says so), and so is anything uncertain: read as a draft, nothing
    types over it.

    The first row's mark is split off first (:func:`_mark_split`): during a turn it is drawn in
    the hint colour (dim in dark-ansi). The cursor is one reverse-video cell, often with a
    colour change before its letter (``\x1b[7m\x1b[39mP\x1b[0;2mress up…``). Its letter is on
    the side of the run right after it: on the box's first cell, the first letter of a
    suggestion or a typed one; after typed text, before a dim run, the first letter of a
    command's completion (``/com``, the cursor on ``p``, ``act`` dim) or of the rest of a word
    from its shell mode's history, Claude Code's (round 3's review: read as typed, ``/comp`` was a
    draft that was not); before typed text, a typed letter. A run after it in a hint colour is
    Claude Code's only at rest, where the cursor is the first cell."""
    hints = _hint_colours([lines[index] for index in box.footer])
    known = hints or frozenset()
    rows: list[tuple[str, bool, list[_Run]]] = []
    for at, index in enumerate(box.rows):
        runs = _runs(lines[index].rstrip())
        mark, plain = "", True
        if at == 0:
            mark, plain, runs = _mark_split(runs)
        rows.append((mark, plain, runs))
    solid = [run for _, _, runs in rows for run in runs if run.text.strip()]
    cursor = solid[0] if solid else None
    at_rest = (
        cursor is not None
        and cursor.reverse
        and len(cursor.text) == 1
        and cursor.colour is None
        and not cursor.dim
        and len(solid) > 1
        and all(not run.reverse and (run.dim or run.colour in known) for run in solid[1:])
    )
    if at_rest and not all(run.dim for run in solid[1:]):
        squashed = "".join("".join(run.text for run in runs) for _, _, runs in rows)
        squashed = "".join(squashed.split()).lower()
        at_rest = not any(keyword in squashed for keyword in KEYWORDS)
    split: list[_Split] = []
    for mark, plain, runs in rows:
        own = [run.dim or (at_rest and run.colour in known) for run in runs]
        for at, run in enumerate(runs[:-1]):
            if run.reverse and len(run.text) == 1:
                own[at] = own[at + 1]
        typed = [run for run, drawn in zip(runs, own, strict=True) if not drawn]
        split.append(
            _Split(
                mark + "".join(run.text for run in typed),
                "".join(run.text for run, drawn in zip(runs, own, strict=True) if drawn),
                any(run.colour is not None for run in typed if run.text.strip()),
                any(run.colour in known for run in typed if run.text.strip()),
                plain,
            )
        )
    return split, hints


def _mark_split(runs: Sequence[_Run]) -> tuple[str, bool, list[_Run]]:
    """The mark that starts the box's first row (:data:`_MARK`), in whatever style it is drawn,
    whether it is drawn plain (no SGR 2, the default colour: at rest), and the runs after it;
    ``("", True, runs)`` for a row that does not start with it."""
    found = _MARK.match("".join(run.text for run in runs))
    if found is None:
        return "", True, list(runs)
    left = found.end()
    plain = True
    rest: list[_Run] = []
    for run in runs:
        if left >= len(run.text):
            left -= len(run.text)
            plain = plain and not (PROMPT_MARK in run.text and (run.dim or run.colour))
        elif left:
            plain = plain and not (PROMPT_MARK in run.text[:left] and (run.dim or run.colour))
            rest.append(run._replace(text=run.text[left:]))
            left = 0
        else:
            rest.append(run)
    return found.group(0), plain, rest


def dialog_region(rows: Sequence[str]) -> list[str]:
    """The lines a dialog would occupy: what follows the last rule that has something after
    it (or all of ``rows``). A rule on the last rows opens nothing: the top rule of the box a
    dialog was drawn over, left there by Claude Code 2.1.318 (the module's docstring)."""
    shown = [row for row in rows if row.strip()]
    while shown and RULE.match(shown[-1]):
        shown.pop()
    rules = [index for index, row in enumerate(shown) if RULE.match(row)]
    return shown[rules[-1] + 1 :] if rules else shown


def _own_words(text: str) -> str:
    """An option's ``text`` with the folder it names left out (:data:`ONE_CALL_TARGET`): the
    words that say what it answers."""
    named = ONE_CALL_TARGET.match(text)
    return text if named is None else text[: named.start(1)] + text[named.end(1) :]


def _one_call_yes(text: str) -> bool:
    """Whether an option's whole ``text`` is a plain one-time Yes (:data:`ONE_CALL_YES`) whose
    own words say nothing more (:data:`BEYOND_THIS_CALL`, :func:`_own_words`), and none cut
    short (:data:`CUT_OFF`)."""
    text = text.strip()
    return (
        bool(ONE_CALL_YES.fullmatch(text))
        and not BEYOND_THIS_CALL.search(_own_words(text))
        and not text.endswith(CUT_OFF)
    )


def _yes_option(region: Sequence[str]) -> str | None:
    """The first of ``region``'s options that says Yes, numbered (``1. Yes, …``) or not, the
    highlight dropped (``ScreenPrompt.yes_option``)."""
    for row in region:
        match = OPTION.match(row)
        text = match.group(3).strip() if match else row.replace(PROMPT_MARK, " ").strip()
        if text.lower().startswith("yes"):
            return text
    return None


def _option_text(region: Sequence[str], at: int, match: re.Match[str]) -> str:
    """The whole text of the option ``match`` reads on ``region[at]``: its row's, and the rows
    under it a narrow pane wraps it onto, each indented to where its text starts (2.1.318 at
    72 columns: ``3. Yes, and switch to auto mode · auto mode handles these prompts for`` over
    ``you``), up to the next option or the footer, joined with a space."""
    start = match.span(3)[0]  # not `.start()`: a command's function of that name
    text = [match.group(3).strip()]
    for row in region[at + 1 :]:
        if OPTION.match(row) or MODAL_FOOTER.search(row) or not row[:start].isspace():
            break
        text.append(row.strip())
    return " ".join(text)


def _folder_line_at(region: Sequence[str]) -> int | None:
    """Where ``region`` ends on the folder line of a cut-off trust dialog
    (:data:`FOLDER_LINE`): the last row that names the folder under the footer, whose rows
    a narrow pane wraps."""
    footers = [at for at, row in enumerate(region) if MODAL_FOOTER.search(row)]
    lines = [
        at
        for at, row in enumerate(region)
        if footers and footers[0] < at and FOLDER_LINE.match(row)
    ]
    return lines[-1] if lines else None


def prompt_showing(lines: Sequence[str]) -> ScreenPrompt | None:
    """The prompt at the bottom of a pane, read by its structure, or ``None`` (T1b's question)."""
    rows = tail(lines)
    if not rows or _boxed(lines):
        return None
    region = dialog_region(rows)
    if not region:
        return None
    whole = COUNTDOWN.sub("", " ".join(" ".join(region).replace(PROMPT_MARK, " ").split()))
    cut = _folder_line_at(region)
    footer = any(MODAL_FOOTER.search(row) for row in region[-2:])
    if cut is not None or (footer and any(TRUST.search(row) for row in region)):
        titled = next((at for at, row in enumerate(region) if TRUST_TITLE.search(row)), None)
        question = region[titled].strip() if titled is not None else ""
        if titled is not None and question == "Adding:" and titled + 1 < len(region):
            question = f"{question} {region[titled + 1].strip()}"  # the folder, on its own row
        return ScreenPrompt(
            "trust", question or "the trust dialog", None, None, whole, _yes_option(region)
        )
    numbered = [(index, match) for index, match in enumerate(map(OPTION.match, region)) if match]
    if footer and len(numbered) >= 2:
        digits = [match.group(2) for _, match in numbered]
        highlighted = [match for _, match in numbered if match.group(1)]
        if digits == [str(n) for n in range(1, len(digits) + 1)] and len(highlighted) == 1:
            first = numbered[0][0]
            question = next(
                (row.strip() for row in reversed(region[:first]) if row.strip()),
                "a numbered choice",
            )
            options = [(m.group(2), _option_text(region, at, m)) for at, m in numbered]
            yes = next((digit for digit, text in options if _one_call_yes(text)), None)
            if any(API_KEY_QUESTION.search(row) for row in region[:first]):
                yes = None  # the owner's: it is remembered, and bills the agent to the key
            # Its first option that says Yes, as drawn, a plain one or not: what makes it a
            # question asked of the person (fleet's ``_asked_of_the_person``, #7996).
            said = next((text for _, text in options if text.lower().startswith("yes")), None)
            return ScreenPrompt("chooser", question, yes, "Escape", whole, said)
    if YES_NO.search(region[-1]):
        return ScreenPrompt("yn", region[-1].strip(), "y", "n", whole)
    return None


def run_anyway(lines: Sequence[str]) -> ScreenPrompt | None:
    """Claude Code's panel "Run anyway? Auto mode blocked it: …" right above its input box, or
    ``None`` (2.1.358). It stands there once a turn has ended on a call that auto mode blocked,
    until someone answers it, however long that takes, and no hook tells of it.

    It is no dialog (:func:`modal_showing`): the box under it takes text as ever, and a message
    sent there is its least answer, as the agent goes on with that and the blocked call does not
    run. So it has no key for a no, and none for a yes, which is the person's. The panel's rows
    start in the screen's first column, where a reply, and what it quotes, never does; its first
    may have left a short screen, its last stands right above the box's own rule. The box's lower
    end is not asked for: a long message pushes it off the screen."""
    rows = [row.rstrip() for row in strip_escapes(lines)]
    keys = next(
        (at for at in range(len(rows) - 1, -1, -1) if RUN_ANYWAY_KEYS.match(rows[at])), None
    )
    if keys is None:
        return None
    under = [row for row in rows[keys + 1 :] if row.strip()][:2]
    if len(under) < 2 or not RULE.match(under[0]) or not under[1].startswith(PROMPT_MARK):
        return None
    top = keys
    while top > 0 and rows[top - 1].startswith("│"):
        top -= 1
    if top == keys:
        return None
    titled = RUN_ANYWAY.match(rows[top - 1]) if top > 0 else None
    shown = [*([titled.group(1)] if titled is not None else []), *rows[top:keys]]
    whole = " ".join(" ".join(row.replace("│", " ") for row in shown).split())
    return ScreenPrompt("dialog", titled.group(1) if titled else "Run anyway?", None, None, whole)


_INNER_RULE = re.compile(r"\s*╌{8,}\s*")
"""The line above and below a permission question's command."""
_DRAWN = re.compile(r"[\s╌─━▔│]*")
"""A row that holds nothing but the drawing."""


def question_asked(lines: Sequence[str]) -> AskedQuestion | None:
    """The question on a pane's screen that a no answers (:class:`AskedQuestion`, QM1): a permission
    chooser, or the panel "Run anyway?" (:func:`run_anyway`), whose no is the next message.

    The chooser is found as ever, by its last rows (:func:`prompt_showing`), and then read from the
    last rule down: those rows alone lose the beginning of a long command."""
    panel = run_anyway(lines)
    if panel is not None:
        rows = (panel.question, panel.whole.removeprefix(panel.question).strip())
        return AskedQuestion(rows, panel.whole, panel.whole, None)
    prompt = prompt_showing(lines)
    if prompt is None or prompt.shape != "chooser" or prompt.no_key is None:
        return None
    if picker_opened(lines):
        return None
    region = [row.rstrip() for row in dialog_region(lines)]
    shown = tuple(row for row in region if not _DRAWN.fullmatch(row))
    said = " ".join(" ".join(shown).replace(PROMPT_MARK, " ").split())
    around = [at for at, row in enumerate(region) if _INNER_RULE.fullmatch(row)]
    wants = prompt.question
    if len(around) >= 2:
        title = next((row for row in region[: around[0]] if row.strip()), "")
        wants = " ".join([f"{title}:", *region[around[0] + 1 : around[1]]])
    return AskedQuestion(shown, " ".join(wants.split()), COUNTDOWN.sub("", said), prompt.no_key)


def modal_showing(lines: Sequence[str]) -> str | None:
    """What the pane shows that text must not be typed into, in the owner's words (``say``).

    :func:`prompt_showing`'s shapes, named — plus the session-rating survey in the one or
    two lines just above a drawn box, and any other dialog by an Enter/Esc footer on the
    last line with no box drawn, or by a panel's edge anywhere on the screen with no box
    drawn (:data:`PANEL_EDGE`: the edge sits above the :data:`TAIL_LINES` read for the rest,
    up to 36 rows above the bottom of a 120x40 pane). A ``[y/N]`` line is a prompt to answer,
    not a dialog: the captain's own pane is Claude Code, which never shows one, and ``say``
    types text.

    A question of Claude Code's own right above the box (:func:`question_above`) first: the
    box under it is drawn as ever, and is no place to type until it is answered.

    And, with no box drawn, two that no footer is read for (RA9): Claude Code's auto-mode
    setup, by its title and its ``Continue`` row (:data:`TEACH_AUTO_MODE`), and any chooser
    drawn in a box (``╭``…``╰``) at the bottom of the pane, one of its rows highlighted by
    the mark (:func:`boxed_chooser`): a dialog rlx does not know is still no place to type.
    And Claude Code's own questions at its start, by their words (:func:`start_question`,
    RA9b): the ``.mcp.json`` servers question and the first-run theme choice. And its account
    prompt, by its words (:func:`account_prompt`, TL1), named before a chooser it may also read
    as: its highlighted answer is Exit Claude Code, so it is no chooser to close with Esc.
    """
    rows = tail(lines)
    if not rows:
        return None
    over_the_box = question_above(lines)
    if over_the_box is not None:
        words = " ".join(" ".join(over_the_box).split())
        return TEACH_AUTO_MODE_SAID if TEACH_AUTO_MODE_ASKS.search(words) else UNKNOWN_DIALOG_SAID
    box = input_box_at(rows)
    if box is not None:
        # The one or two lines above the box, past the effort row 2.1.318 on draws there.
        top = box
        while top > 0 and EFFORT_ROW.search(rows[top - 1]):
            top -= 1
        above = "\n".join(rows[max(0, top - 2) : top])
        return RATING_SAID if RATING.search(above) else None
    if _boxed(lines):
        return None
    if teach_auto_mode(lines):
        return TEACH_AUTO_MODE_SAID
    asked = start_question(lines)
    if asked is not None:
        return asked
    if account_prompt(lines):
        return ACCOUNT_PROMPT_SAID
    prompt = prompt_showing(rows)
    if prompt is not None:
        if prompt.shape == "trust":
            return "the trust dialog"
        if prompt.shape == "chooser":
            return "a numbered choice"
        return None
    region = dialog_region(rows)
    if region and RATING.search("\n".join(region)):
        return RATING_SAID
    if region and MODAL_FOOTER.search(region[-1]):
        return "a dialog waiting for Enter or Esc"
    if any(PANEL_EDGE.match(row) for row in strip_escapes(lines)):
        return "a dialog waiting for Enter or Esc"
    if boxed_chooser(rows):
        return UNKNOWN_DIALOG_SAID
    return None


RATING_SAID = "the session-rating prompt"
""":func:`modal_showing`'s words for Claude Code's session survey (:data:`RATING`)."""
RATING_DISMISS_KEY = "0"
"""What closes that one unanswered, as it says itself (``0: Dismiss``)."""
TEACH_AUTO_MODE_SAID = "the 'Teach auto mode' dialog"
""":func:`modal_showing`'s words for :data:`TEACH_AUTO_MODE`, both its steps."""
UNKNOWN_DIALOG_SAID = "a dialog rlx doesn't know"
""":func:`modal_showing`'s words for a chooser it reads only by its box (:func:`boxed_chooser`),
or by its place right above the input box (:func:`question_above`)."""
MCP_SERVERS_SAID = "the question about the servers in .mcp.json"
""":func:`modal_showing`'s words for :data:`MCP_SERVERS_QUESTION`."""
FIRST_RUN_THEME_SAID = "the first-run theme choice"
""":func:`modal_showing`'s words for the first-run theme choice (:data:`FIRST_RUN_THEME`)."""
ACCOUNT_PROMPT_SAID = "Claude Code's account prompt"
""":func:`modal_showing`'s words for :data:`ACCOUNT_PROMPT`. Not one of :data:`RAISED_ITSELF`:
it holds a resumed session, not one at work, and AW1's variable turns it off in every fleet
window."""
RAISED_ITSELF = frozenset(
    {TEACH_AUTO_MODE_SAID, UNKNOWN_DIALOG_SAID, MCP_SERVERS_SAID, FIRST_RUN_THEME_SAID}
)
"""The dialogs :func:`modal_showing` names that Claude Code puts up by itself, which no hook
tells of (RA9): its auto-mode setup, a chooser rlx knows only by its box or its place, and its
questions at its start (RA9b: the ``.mcp.json`` servers, the first-run theme)."""


def raised_dialog(lines: Sequence[str]) -> str | None:
    """:func:`modal_showing`'s words for a dialog Claude Code put up by itself, no hook telling
    of it (:data:`RAISED_ITSELF`), or ``None``. Not its pickers: ``/model``'s numbered models,
    and ``/config``, ``/resume``, ``/permissions``, ``/hooks``, ``/memory``, ``/status``,
    ``/theme`` and ``/help`` with their Enter/Esc footers. The person opened those, and is
    there; :func:`modal_showing` names them, as a line must not go into them, but nothing
    needs the person (review of #774). Its permission chooser has its ``Notification``."""
    asking = modal_showing(lines)
    return asking if asking in RAISED_ITSELF else None


def start_question(lines: Sequence[str]) -> str | None:
    """:func:`modal_showing`'s words for one of Claude Code's own questions at its start, read
    by its words (RA9b), or ``None``: the ``.mcp.json`` servers question
    (:data:`MCP_SERVERS_QUESTION`) and the first-run theme choice (:data:`FIRST_RUN_THEME` with
    :data:`FIRST_RUN`). Read below the last rule or panel edge, so the transcript above a
    picker, which may quote anything, is never read for one. Asked only with no input box
    drawn (:func:`modal_showing`): a reply quoting the words sits above the box."""
    rows = [row for row in strip_escapes(lines) if row.strip()]
    while rows and (RULE.match(rows[-1]) or PANEL_EDGE.match(rows[-1])):
        rows.pop()
    edges = [at for at, row in enumerate(rows) if RULE.match(row) or PANEL_EDGE.match(row)]
    shown = "\n".join(rows[edges[-1] + 1 :] if edges else rows)
    if MCP_SERVERS_QUESTION.search(shown):
        return MCP_SERVERS_SAID
    if FIRST_RUN_THEME.search(shown) and FIRST_RUN.search(shown):
        return FIRST_RUN_THEME_SAID
    return None


def account_prompt(lines: Sequence[str]) -> bool:
    """Whether the pane shows Claude Code's account prompt (:data:`ACCOUNT_PROMPT`): its title or
    its Exit Claude Code option, read below the last rule or panel edge with no input box drawn,
    as :func:`start_question` reads. The transcript above a box may quote either, and is never
    read for it."""
    rows = [row for row in strip_escapes(lines) if row.strip()]
    if _boxed(rows):
        return False
    while rows and (RULE.match(rows[-1]) or PANEL_EDGE.match(rows[-1])):
        rows.pop()
    edges = [at for at, row in enumerate(rows) if RULE.match(row) or PANEL_EDGE.match(row)]
    shown = rows[edges[-1] + 1 :] if edges else rows
    return any(ACCOUNT_PROMPT.search(row) for row in shown[-TAIL_LINES:])


MODEL_PICKER_TITLE = re.compile(r"^\s*Select (?:a )?model\s*$")
"""The title of Claude Code's model picker (``/model``'s ``Select model``; the suite's own
``Select a model``), a row of its own."""
TABS_FOOTER = re.compile(r"↑ to (?:switch )?tabs\b", re.IGNORECASE)
"""The footer of Claude Code's tabbed settings panel (``/config``, ``/status``): ``↑ to tabs``
(2.1.318), ``↑ to switch tabs`` (2.1.327 to 2.1.341), in any case, as :data:`MODAL_FOOTER`."""
TRANSCRIPT_ROW = re.compile(r"^\s*(?:[●⏺✻✳✶✢✽]\s|⎿)|" + LIVE_SPINNER.pattern)
"""A row of the transcript, never of a picker's panel: a reply's bullet (``● Done.``), a turn's
status line (``✻ Cogitated for 1s · done``), a tool's result (``⎿``) or a turn's live spinner
(:data:`LIVE_SPINNER`, ``✽ Sautéing…``). A ``·`` or a ``*`` first on a row counts only in the
spinner's shape, its ellipsis and all: Claude Code joins a picker footer's keys with `` · ``,
and a narrow pane wraps the footer, so a picker's own row can start ``· Enter to save · Esc to
cancel`` (RA9c's check, seq 8441). A panel's edge or the model picker's title with one of
these under it was the transcript's, and the panel is not on screen (:func:`picker_opened`,
RA9c)."""


def picker_opened(lines: Sequence[str]) -> bool:
    """Whether the pane shows one of Claude Code's pickers, which the person opens with a slash
    command and is at (``/model``, ``/config``, ``/resume``, ``/permissions``, ``/hooks``,
    ``/memory``, ``/status``, ``/theme``, ``/help``): a panel under its edge
    (:data:`PANEL_EDGE`, which 27 of the suite's 29 picker captures show), or one of the two it
    holds with no edge on screen, by their words: 2.1.318's ``/config`` scrolled past its edge
    (its tabs' footer, :data:`TABS_FOOTER`) and the model picker's title
    (:data:`MODEL_PICKER_TITLE`). Before an agent's first hook, any other dialog
    :func:`modal_showing` names needs the person, an unknown one included (RA9b): one held for
    good with no row and no bell is worse than one bell for an odd picker. A question of its own
    (:func:`start_question`) is never one, under an edge or not.

    The edge and the title count only below the last rule (:data:`RULE`), as
    :func:`start_question` reads, and only with no transcript row (:data:`TRANSCRIPT_ROW`)
    under them. The transcript above a dialog may hold either row (a quoted edge, a line reading
    ``Select model``), and a dialog rlx does not know under it was read as a picker, and no
    need: under its own rule (the tester of #805's fold, MINOR 1), and, drawn with no rule as
    the permission chooser and the trust dialog are, under the transcript's last reply (RA9c).
    A picker's panel holds no transcript row, so each real one reads as before, a stray row
    above it or not. A rule left on the last rows is set aside first, as
    :func:`dialog_region` does: the top rule of the box a picker was drawn over (2.1.318)."""
    if start_question(lines) is not None:
        return False
    rows = [row for row in strip_escapes(lines) if row.strip()]
    if _boxed(rows):
        return False
    region = dialog_region(tail(rows))
    shown = list(rows)
    while shown and RULE.match(shown[-1]):
        shown.pop()
    rules = [at for at, row in enumerate(shown) if RULE.match(row)]
    below = shown[rules[-1] + 1 :] if rules else shown
    said = [at for at, row in enumerate(below) if TRANSCRIPT_ROW.match(row)]
    since = below[said[-1] + 1 :] if said else below
    return (
        any(PANEL_EDGE.match(row) for row in since)
        or any(MODEL_PICKER_TITLE.match(row) for row in since)
        or bool(region and TABS_FOOTER.search(region[-1]))
    )


def teach_auto_mode(lines: Sequence[str]) -> bool:
    """Whether the pane shows Claude Code's auto-mode setup (:data:`TEACH_AUTO_MODE`): its
    title in the last :data:`TEACH_LINES` non-blank rows, wrapped or not, and its ``Continue``
    row under it. Asked only with no input box drawn (:func:`modal_showing`): a reply that names
    the dialog sits above the box, and is the transcript."""
    rows = [row for row in strip_escapes(lines) if row.strip()][-TEACH_LINES:]
    titled = next(
        (
            at
            for at in range(len(rows))
            if TEACH_AUTO_MODE.search(" ".join(row.strip() for row in rows[at : at + TITLE_ROWS]))
        ),
        None,
    )
    return titled is not None and any(CONTINUE_ACTION.match(row) for row in rows[titled + 1 :])


def teach_auto_mode_stands(lines: Sequence[str]) -> bool:
    """Whether :data:`TEACH_AUTO_MODE` is what the pane asks now, whole and where Claude Code draws
    it, so that Esc closes it and nothing else (``services.teach_auto_mode``). ``lines`` as
    captured, with their escapes.

    Stricter than :func:`teach_auto_mode` and :func:`modal_showing`, which say where a line must
    not be typed and may be wrong on the safe side: a permission prompt for a command that quotes
    the form reads as the form there, and an Esc would refuse the permission. Here the form
    stands under a panel's edge in the screen's first column, every row below it indented, its
    words from its title to its keys and none after them; the question stands right above an input
    box that holds nothing (:func:`question_above`), its words likewise. In other words, or cut
    off at the top, it is not this one, and is the person's."""
    asked = question_above(lines)
    if asked is not None:
        whole = TEACH_AUTO_MODE_WHOLE.fullmatch(" ".join(" ".join(asked).split()))
        return whole is not None and composer_text(lines) == ""
    if _boxed(lines):
        return False
    rows = [row.rstrip() for row in strip_escapes(lines)]
    edge = next((at for at in range(len(rows) - 1, -1, -1) if _at_margin(rows[at])), None)
    if edge is None or not PANEL_EDGE.match(rows[edge]):
        return False
    form = " ".join(" ".join(rows[edge + 1 :]).split())
    return TEACH_AUTO_MODE_FORM.fullmatch(form) is not None


def boxed_chooser(rows: Sequence[str]) -> bool:
    """Whether ``rows`` (:func:`tail`'s) end on a panel drawn in a box, ``╭`` to ``╰`` (a
    footer may sit under it), whose rows are a chooser: one highlighted by the mark, and at
    least one more option whose text starts where the highlighted one's does. A box with no
    mark in it (a banner, a tool's output) is no chooser, nor is a table (a ``│`` between its
    columns) or a log whose lines start under the mark, not under its text (a shell prompt
    drawn with the same mark; review of #774, NIT 5). Asked only with no input box drawn
    (:func:`modal_showing`)."""
    bottom = next(
        (
            at
            for at in range(len(rows) - 1, max(-1, len(rows) - 4), -1)
            if BOX_BOTTOM.match(rows[at])
        ),
        None,
    )
    if bottom is None:
        return False
    top = next((at for at in range(bottom - 1, -1, -1) if BOX_TOP.match(rows[at])), None)
    if top is None:
        return False
    inside = rows[top + 1 : bottom]
    if any("│" in row.strip()[1:-1] for row in inside):
        return False
    options = [match for match in map(BOX_OPTION.match, inside) if match is not None]
    highlighted = [match for match in options if match.group(1)]
    if len(highlighted) != 1:
        return False
    starts = highlighted[0].span()[1]  # not `.end()`: a remote module's method of that name
    return any(match.span()[1] == starts for match in options if not match.group(1))
