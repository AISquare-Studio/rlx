"""Captured screens every pane reader is pinned on — ONE set, through both readers (13278).

The real ones are runner2's captures from a REAL Claude Code 2.1.282 (board 13265, PR #224):
on its permission chooser and on the trust dialog the letter y does nothing; the digit 1
(Yes), Enter with Yes highlighted and the arrows do. ``services.captain.screen`` reads them
for ``brain.say`` (may text be typed here?) and for ``actions.press`` (is there a prompt to
answer, and with which key?), and ``tests/test_captain_screen.py`` asserts the two views
agree on every screen here.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

MARK = "\u276f"
REAL_RULE = "─" * 100
"""The input box's BOTTOM rule: bare."""
REAL_TOP_RULE = f"{'─' * 105} screen-coder ─"
"""Its TOP rule carries the agent's name (T2b): the fleet launches every agent with --name,
the captain included, and Claude Code 2.1.282 draws it there — runner2's real captures."""
RULE = "─" * 60
TOP_RULE = f"{'─' * 50} captain ─"
"""The captain's own top rule, so every say and send test meets the real shape."""

INPUT_BOX = [TOP_RULE, f"{MARK} ", RULE, "  ⏵⏵ accept edits on (shift+tab to cycle)"]
"""How a waiting Claude Code pane ends: the input line between two rules, the mode footer."""


def _capture(name: str) -> list[str]:
    """A real capture, verbatim: ``tmux capture-pane -p -J`` (with ``-e`` where its note says)."""
    return (Path(__file__).parent / "screens" / name).read_text(encoding="utf-8").split("\n")


REAL_WORKING = _capture("real_working_mid_turn.txt")
"""runner2's capture (13381): Claude Code 2.1.282 one second into a turn. The box is drawn
DURING the turn — a live spinner two lines above it, 'esc to interrupt' in its footer."""
REAL_IDLE_AFTER_STOP = _capture("real_idle_after_first_stop.txt")
"""runner2's capture (13381): the same agent after its first Stop — the turn's closing line
('✻ Baked for 2s · done'), the box, '? for shortcuts'. The fleet read it waiting."""

REAL_IDLE = [
    "● Created probe2.txt in the working directory containing the word again.",
    "✻ Cooked for 5s · done 10:17 AM",
    REAL_TOP_RULE,
    f"{MARK} ",
    REAL_RULE,
    "  ⏸ manual mode on · ? for shortcuts · ← for agents",
]
REAL_ACCOUNT_PROMPT = [
    "  Started as    another account",
    "  Logged in as  person@example.com (Example)",
    f"  {MARK} Exit Claude Code",
    "    Change login",
    "    Copy to person@example.com (Example) and continue",
    "  enter to confirm · esc to exit",
]
"""Claude Code's account prompt (2.1.34x), captured from a real fleet pane: a session resumed on
another account's slot. Only its bottom rows were captured, and the address is a placeholder.
Exit Claude Code is highlighted, so an Enter there ends the agent; its Esc exits as well (TL1).
"""

REAL_CHOOSER = [
    f"{MARK} Create a file named probe2.txt in this folder containing the word again",
    "",
    " Do you want to create probe2.txt?",
    f" {MARK} 1. Yes",
    "   2. Yes, and switch to accept edits (auto-approve file edits and common file commands)"
    " for this session (shift+tab)",
    "   3. No",
    "",
    " Esc to cancel · Tab to amend",
]
REAL_TRUST = [
    " Quick safety check: Is this a project you created or one you trust? (Like your own"
    " code, a well-known open source",
    f" {MARK} No, exit",
    "   Yes, I trust this folder",
    "",
    " Enter to confirm · Esc to cancel",
]
YES_NO = ["Installing 3 packages.", "Proceed? [y/N] "]
REAL_QUOTED = [
    "● coder-2 is stuck at this prompt:",
    "  Do you want to create probe2.txt?",
    f"  {MARK} 1. Yes",
    "    2. No",
    "  Esc to cancel · Tab to amend",
    REAL_TOP_RULE,
    f"{MARK} ",
    REAL_RULE,
    "  ⏸ manual mode on · ? for shortcuts",
]
BOX_WITH_ESC_FOOTER = [
    *REAL_QUOTED[:5],
    REAL_TOP_RULE,
    f"{MARK} ",
    REAL_RULE,
    "  ⏸ manual mode on · Esc to cancel a draft",
]
MID_TURN_LIST = [
    "Here are the options:",
    f" {MARK} 1. Yes",
    "   2. No",
    "✻ Thinking… (esc to interrupt)",
]
CHOOSER_NO_FIRST = [" Allow this?", f" {MARK} 1. No", "   2. Yes", " Esc to cancel"]
REAL_SURVEY_2_1_332 = _capture("real_survey_2_1_332.txt")
"""A live capture (#19, 2026-11-25): Claude Code 2.1.332 in a 120x40 pane of a tmux server of
its own (``default-terminal tmux-256color``, the fleet's), started in an empty folder with
``CLAUDE_FORCE_DISPLAY_SURVEY=1`` (its own switch for the survey) and no prompt sent;
``tmux capture-pane -p -e -J``, escapes kept as the fleet's frames keep them, the pane's rows 8
to 40 verbatim (the rows above, which named the scratch folder and the account's plan, are left
out). The survey, then the effort row ``◉ xhigh · /effort``, then the box, its fresh placeholder
dim (``Try "fix typecheck errors"``, an empty box): on 2.1.318 and 2.1.327 too, and the reader
read only the two rows above the box, so it named no survey there."""
RATING_ABOVE_BOX = [
    "How is Claude doing this session? (optional)",
    "1: Bad  2: Fine  3: Good  0: Dismiss",
    *INPUT_BOX,
]
MODEL_PICKER = ["Select a model", "Enter to confirm · Esc to cancel"]
TRUST_QUOTED_MID_TURN = [
    "The owner must choose Yes, I trust this folder in the captain's own window.",
    "✻ Thinking… (esc to interrupt)",
]
WORKING_QUOTING = [f"Reading coder-1's pane: {MARK} 1. Yes / Esc to cancel", "· Thinking…"]
WORKING_QUOTING_2_1_341 = [
    f"Reading coder-1's pane: {MARK} 1. Yes / tab to amend · esc to cancel",
    "· Thinking…",
]
""":data:`WORKING_QUOTING` as 2.1.341 writes the key hint, lower case (CC1): its reader reads
the words in any case, and a working pane that quotes them is no dialog still."""
REPLY_QUOTING_2_1_341 = [
    "● The branch is ready: press enter to confirm the merge · esc to cancel",
    *REAL_IDLE[1:],
]
"""MADE UP from :data:`REAL_IDLE`: a reply that says 2.1.341's lower-case key hints in a
sentence, over the real idle box (the review of #924, MINOR 1). No 2.1.341 idle box was
captured, each of its screens having a dialog or a picker in the box's place; CI's native legs
read its idle box as this one. The words sit above the box, so they are the reply's: ready, no
prompt and no dialog, and a ``tell`` types into it."""


def pane(*transcript: str, box: bool = True) -> list[str]:
    """A pane: the conversation, then (unless a dialog replaced it) the input box."""
    return [*transcript, *(INPUT_BOX if box else [])]


TEACH_AUTO_MODE = [
    "● Read 4 files; the review starts with the diff.",
    "",
    "✻ Churned for 49s · done 7:27 AM",
    "▔" * 120,
    "  Teach auto mode about your environment?",
    "",
    "  Claude Code reads this project, your recent Claude sessions, and optionally your shell"
    " history and other",
    "  repositories. Claude analyzes this data and customizes auto mode to make better decisions.",
    "",
    "    How you use Claude here     Mixed",
    f"  {MARK} Also scan shell history     on",
    "    Also scan your other repos  off",
    "",
    "    Continue",
    "",
    "  ↑/↓ to navigate · space to toggle · esc to cancel",
]
"""Claude Code's auto-mode setup, its form, captured from a fleet pane (2.1.358, 120 columns;
the reply over it replaced): what #6420's reviewer was held at, its shell-history scan on. It
draws the form in its input box's place, under a panel's edge. The person gets to it by the
Yes of :data:`TEACH_AUTO_MODE_ASKED`, or it comes by itself."""
TEACH_AUTO_MODE_60 = [
    "▔" * 60,
    "  Teach auto mode about your environment?",
    "",
    "  Claude Code reads this project, your recent Claude",
    "  sessions, and optionally your shell history and other",
    "  repositories. Claude analyzes this data and customizes",
    "  auto mode to make better decisions.",
    "",
    "    How you use Claude here     Mixed",
    "    Also scan shell history     on",
    "    Also scan your other repos  off",
    "",
    f"  {MARK} Continue",
    "",
    "  ↑/↓ to navigate · space to toggle · esc to cancel",
]
""":data:`TEACH_AUTO_MODE` as a 60-column pane wraps it (not captured), ``Continue`` highlighted
as it is once the arrows reach it."""
TEACH_AUTO_MODE_30 = [
    "▔" * 30,
    "  Teach auto mode about your",
    "  environment?",
    "",
    "  Claude Code reads this",
    "  project, your recent Claude",
    "  sessions, and optionally",
    "  your shell history and other",
    "  repositories. Claude",
    "  analyzes this data and",
    "  customizes auto mode to make",
    "  better decisions.",
    "",
    "    How you use Claude here",
    f"  {MARK} Also scan shell history",
    "    Also scan your other repos",
    "",
    "    Continue",
    "",
    "  ↑/↓ to navigate · space to",
    "  toggle · esc to cancel",
]
"""The same at 30 columns (not captured), its title on two rows."""
TEACH_AUTO_MODE_FOOTLESS = TEACH_AUTO_MODE[:-2]
""":data:`TEACH_AUTO_MODE` with its key hints out of the pane (2.1.327 cuts a panel's footer on a
short one)."""


def teach_question(width: int = 120, *, chosen: int = 1, typed: str = "") -> list[str]:
    """The question Claude Code 2.1.358 puts up before :data:`TEACH_AUTO_MODE`, right above its
    input box, the box as ever under it (its Yes marked, or the ``chosen`` one; ``typed`` in the
    box). At 120 columns it is a real capture (:data:`TEACH_AUTO_MODE_ASKED`); narrower, its
    rows are wrapped here as Ink wraps them, between words, each under its own first one."""

    def rows(text: str, indent: int) -> list[str]:
        return textwrap.wrap(
            text, width, initial_indent=" " * indent, subsequent_indent=" " * indent
        )

    def option(number: int, text: str) -> list[str]:
        first, *more = rows(f"{number}. {text}", 4)
        lead = f"  {MARK} " if number == chosen else "    "
        return [lead + first[4:], *(f"   {row}" for row in more)]

    name = " coder-1 ─"
    return [
        "─" * width,
        *rows("Teach auto mode about your environment?", 2),
        "",
        *rows("Auto mode works better when it knows your environment. Takes about a minute.", 2),
        "",
        *option(1, "Yes"),
        *option(2, "Not now"),
        *option(3, "Don't show again"),
        "",
        *rows("enter to confirm · esc to cancel", 2),
        "─" * (width - len(name)) + name,
        f"{MARK}\xa0{typed}",
        "─" * width,
        "  ⏵⏵ auto mode on · 2 shells · ↓ to manage"[:width],
    ]


TEACH_AUTO_MODE_ASKED = [
    "● Those ten are between other agents, none for me.",
    "",
    "─" * 120,
    "  Teach auto mode about your environment?",
    "",
    "  Auto mode works better when it knows your environment. Takes about a minute.",
    "",
    f"  {MARK} 1. Yes",
    "    2. Not now",
    "    3. Don't show again",
    "",
    "  enter to confirm · esc to cancel",
    f"{'─' * 110} coder-1 ─",
    f"{MARK}\xa0",
    "─" * 120,
    "  ⏵⏵ auto mode on · 2 shells · ↓ to manage",
]
"""Captured from a fleet pane (2.1.358, 120 columns; the reply over it, the agent's name and the
mode row's pull request replaced): the question that comes before the form. Its input box is
drawn under it, empty, so the pane read as an agent at its prompt; a tell's Enter answered Yes,
and the tell was lost."""
QUESTION_IN_OTHER_WORDS = [
    "● Done.",
    "",
    "▔" * 80,
    "  Use the new look?",
    "",
    f"  {MARK} Try it",
    "    Keep the old one",
    "",
    "  enter to select · esc to dismiss",
    *INPUT_BOX,
]
"""MADE UP: another question over a live input box, its options not numbered, its keys in other
words, under a panel's edge."""
QUESTION_SHOWN_IN_A_REPLY = [
    "● coder-2 stands at this, and its box is under it:",
    "",
    *(f"  {row}" for row in TEACH_AUTO_MODE_ASKED[2:12]),
    "",
    *INPUT_BOX,
]
"""A reply that shows the whole question, its rule too, as Claude Code draws a reply: under its
bullet, every row after it indented, and a blank row between it and the box."""
QUESTION_IN_THE_PERSONS_MESSAGE = [
    f"{MARK} what is this:",
    *(f"  {row}" for row in TEACH_AUTO_MODE_ASKED[2:12]),
    "",
    "  see above",
    "",
    *INPUT_BOX,
]
"""The same in a message the person sent, which stands in the transcript under the mark."""
REPLY_FILLING_A_SHORT_PANE = QUESTION_SHOWN_IN_A_REPLY[5:]
""":data:`QUESTION_SHOWN_IN_A_REPLY` in a pane too short for its bullet: nothing of the
transcript's first column is in sight."""
REPLY_UNDER_THE_EFFORT_ROW = [
    *QUESTION_SHOWN_IN_A_REPLY[5 : -len(INPUT_BOX) - 1],
    f"{'◉ xhigh · /effort':>60}",
    *INPUT_BOX,
]
"""The same with Claude Code's effort row in the blank row's place, as it draws it."""
ONE_MARKED_ROW_UNDER_A_RULE = [
    "● Done.",
    "",
    "─" * 60,
    f"  {MARK} run the tests next",
    "",
    "  esc to clear",
    *INPUT_BOX,
]
"""MADE UP: one marked row with a key under it, right above the box: nothing to choose between."""
A_LIST_WITHOUT_KEYS_UNDER_A_RULE = [
    "● Done.",
    "",
    "─" * 60,
    f"  {MARK} main",
    "    coder-2",
    "",
    *INPUT_BOX,
]
"""MADE UP: a list right above the box that names no key: nothing asks for an answer."""
REPLY_OVER_A_NOTICE = [
    *QUESTION_SHOWN_IN_A_REPLY[5 : -len(INPUT_BOX)],
    f"{'◉ xhigh · /effort':>60}",
    *INPUT_BOX,
]
"""The same with the blank row and then the notice (MADE UP: no capture has both)."""
TEACH_AUTO_MODE_QUOTED = pane(
    "● reviewer-final is held at Claude Code's 'Teach auto mode about your environment?' form.",
    "  Its rows: How you use Claude here, Also scan shell history, Also scan your other repos,",
    "  Continue",
)
"""A reply that names the form and its ``Continue`` row, above the drawn box: the transcript,
never a dialog."""
BOXED_CHOOSER = [
    "● Working on it.",
    "",
    "╭──────────────────────────────────────────────────╮",
    "│ Resume where you left off?                       │",
    "│                                                  │",
    f"│ {MARK} Resume the last session                       │",
    "│   Start a new one                                │",
    "╰──────────────────────────────────────────────────╯",
]
"""A dialog in a shape the reader knows nothing of (RA9): a chooser drawn in a box at the bottom
of the pane, in the input box's place, one row highlighted, with no footer. Made up, as the
unknown dialog of a future Claude Code would be."""
BOXED_BANNER = [
    "╭──────────────────────────────────────────────────╮",
    "│ ✻ Welcome to Claude Code!                        │",
    "│                                                  │",
    "│   /help for help, /status for your current setup │",
    "╰──────────────────────────────────────────────────╯",
]
"""A box with no row highlighted in it, alone on the pane (a banner, a tool's panel): no
chooser, however it is framed."""
BOXED_TABLE = [
    "╭─────────────────┬──────────────────╮",
    f"│ {MARK} coder-1       │ waiting          │",
    "│   coder-2       │ working          │",
    "╰─────────────────┴──────────────────╯",
]
"""A rounded table at the bottom of a pane with no input box drawn, one of its rows led by the
mark (review of #774, NIT 5): its columns are split by ``│``, so it is no chooser. Made up."""
BOXED_SHELL_LOG = [
    "╭──────────────────────────────────────╮",
    f"│ {MARK} ls                                 │",
    "│ README.md  pyproject.toml  src       │",
    "│ tests                                │",
    "╰──────────────────────────────────────╯",
]
"""A shell's log in a panel at the bottom of a pane with no input box drawn, its one command led
by the shell's prompt, the same mark (review of #774, NIT 5): its other lines start under the
mark, not under the command, so it is no chooser. Made up."""
BUSY_BOXED_OUTPUT = pane(
    "╭──────────────────────────────────────────────────╮",
    f"│ {MARK} 1. Resume the last session                    │",
    "│   2. Start a new one                             │",
    "╰──────────────────────────────────────────────────╯",
    "✻ Thinking… (esc to interrupt)",
)
"""A turn printing a boxed chooser into its transcript, its box drawn and its spinner live:
busy output, never a dialog (RA9: no false needs)."""
MCP_SERVER_QUESTION = [
    " New MCP server found in .mcp.json: github",
    "",
    " MCP servers may execute code or access system resources. All tool calls require approval.",
    " Learn more in the MCP documentation.",
    "",
    f" {MARK} 1. Use this and all future MCP servers in this project",
    "   2. Use this MCP server",
    "   3. Continue without using this MCP server",
    "",
    " Enter to confirm · Esc to reject",
]
"""RECONSTRUCTED, not captured (RA9b; the tester of #805 and the manager's ruling on #8169: no
capture of it exists): Claude Code's question at its start about the one server a project's
committed ``.mcp.json`` names, which each spelling of the project asks at its next session
(``claude_installs._project_servers``). Its options and footer are the tester's reconstruction;
the reader keys on its title alone (``claude_screen.MCP_SERVERS_QUESTION``)."""
MCP_SERVERS_QUESTION = [
    " New MCP servers found in .mcp.json",
    " Select any you wish to enable.",
    "",
    f" {MARK} [ ] github",
    "   [ ] linear",
    "",
    " Space to select · Enter to confirm · Esc to reject all",
]
""":data:`MCP_SERVER_QUESTION` (RECONSTRUCTED) for several servers: a list to tick, no numbers."""
MCP_SERVER_QUESTION_2_1_326 = [
    "─" * 120,
    " New MCP server found in .mcp.json: github",
    "",
    " MCP servers may execute code or access system resources. All tool calls require approval."
    " Learn more in the MCP",
    " documentation.",
    "",
    f" {MARK} Use this and all future MCP servers in this project",
    "   Use this MCP server",
    "   Continue without using this MCP server",
    "",
    " Enter to confirm · Esc to cancel",
]
""":data:`MCP_SERVER_QUESTION` (RECONSTRUCTED) in the layout of 2.1.326's real ``--add-dir``
question (``fixtures/agent_screens``): under a rule, its options unnumbered."""
FIRST_RUN_THEME_CHOICE = [
    " Welcome to Claude Code",
    " Let's get started.",
    " Choose the text style that looks best with your terminal",
    " To change this later, run /theme",
    "",
    f" {MARK} 1. Dark mode ✔",
    "   2. Light mode",
    "   3. Dark mode (colorblind-friendly)",
    "",
    " Enter to confirm · Esc to cancel",
]
"""RECONSTRUCTED, not captured (RA9b; the tester of #805: no capture of a first run exists):
Claude Code's first-run theme choice, its onboarding's first question, numbered."""
FIRST_RUN_THEME_CHOICE_2_1_327 = [
    " Welcome to Claude Code v2.1.327",
    "",
    " Let's get started.",
    "",
    " Choose the text style that looks best with your terminal",
    " To change this later, run /theme",
    "",
    "     Auto (match terminal)",
    f" {MARK} ✔ Dark mode",
    "     Light mode",
    "     Dark mode (colorblind-friendly)",
    "     Light mode (colorblind-friendly)",
    "",
    " Enter to select · Esc to cancel",
]
""":data:`FIRST_RUN_THEME_CHOICE` (RECONSTRUCTED) in the layout of 2.1.327's real ``/theme``
picker, with no panel edge."""
FIRST_RUN_THEME_UNDER_AN_EDGE = [
    "▔" * 100,
    "  Theme",
    "",
    "  Let's get started.",
    "",
    "  Choose the text style that looks best with your terminal",
    "  To change this later, run /theme",
    "",
    "      Auto (match terminal)",
    f"  {MARK} ✔ Dark mode",
    "      Light mode",
    "",
    "  Enter to select · Esc to cancel",
]
""":data:`FIRST_RUN_THEME_CHOICE` (RECONSTRUCTED) drawn under a panel's edge, as ``/theme`` is:
made up, as a later Claude Code might draw it. Its words, not its edge, say what it is."""
BYPASS_WARNING = [
    " WARNING: Claude Code running in Bypass Permissions mode",
    "",
    " In Bypass Permissions mode, Claude Code will not ask for your approval before running"
    " potentially dangerous commands.",
    "",
    f" {MARK} 1. No, exit",
    "   2. Yes, I accept",
    "",
    " Enter to confirm · Esc to cancel",
]
"""RECONSTRUCTED, not captured (the tester of #805): Claude Code's warning at a start in Bypass
Permissions mode, its mark on ``No, exit``."""
API_KEY_QUESTION = [
    " Detected a custom API key in your environment",
    " ANTHROPIC_API_KEY: sk-ant-...abcd",
    " Do you want to use this API key?",
    "",
    "   1. Yes",
    f" {MARK} 2. No (recommended)",
    "",
    " Enter to confirm · Esc to cancel",
]
"""RECONSTRUCTED, not captured (the tester of #805): Claude Code's question at its start about an
API key in its environment, its mark on ``No (recommended)``."""
ALLOW_ALL_EDITS = [
    " Edit file",
    " Do you want to make this edit to notes.md?",
    f" {MARK} 1. Yes, allow all edits during this session (shift+tab)",
    "   2. No, and tell Claude what to do differently (esc)",
    "",
    " Enter to confirm · Esc to cancel",
]
"""RECONSTRUCTED, not captured (the tester of #805): the permission chooser for an edit, its Yes
worded ``Yes, allow all edits during this session``."""
A_DIALOG_NOBODY_KNOWS = [
    "─" * 100,
    " Claude Code has a new way to sign in.",
    "",
    f" {MARK} Show me",
    "   Later",
    "",
    " Enter to confirm · Esc to cancel",
]
"""Made up (RA9b): a dialog rlx knows nothing of, as a later Claude Code's would be, with no Yes,
no panel edge and no words the reader knows: it defaults to a need before the first hook."""
A_DIALOG_NOBODY_KNOWS_UNDER_A_STRAY_EDGE = [
    "● The panel's top edge, as a picker draws it:",
    "",
    "▔" * 60,
    "",
    *A_DIALOG_NOBODY_KNOWS,
]
"""Made up (the tester of #805's fold, MINOR 1): :data:`A_DIALOG_NOBODY_KNOWS` under a
transcript holding a stray panel edge. The edge is above the dialog's rule, in the transcript:
no picker, so a need before the first hook."""
A_DIALOG_NOBODY_KNOWS_UNDER_A_MODEL_TITLE = [
    "● The /model picker opens on its title, a row of its own:",
    "",
    "Select model",
    "",
    *A_DIALOG_NOBODY_KNOWS,
]
"""Made up (the tester of #805's fold, MINOR 1): :data:`A_DIALOG_NOBODY_KNOWS` under a
transcript row reading ``Select model`` alone, above the dialog's rule: no picker, a need."""
AN_UNKNOWN_CHOOSER_IN_THE_PERMISSION_SHAPE = [
    f"{MARK} tidy the repo",
    " Do you want to frobnicate the widget?",
    f" {MARK} 1. Frobnicate it",
    "   2. Leave it",
    " Esc to cancel · Tab to amend",
]
"""Made up (RA9c; the tester of #805, seq 8337): a dialog rlx does not know, drawn as the real
permission chooser is, with no rule on screen (numbered options, its footer), but with no Yes
among its options: a numbered choice, a need before the first hook."""
AN_UNKNOWN_DIALOG_IN_THE_TRUST_SHAPE = [
    " Quick check: shall rlx frobnicate this folder before it starts?",
    f" {MARK} Not now",
    "   Frobnicate it",
    " Enter to confirm · Esc to cancel",
]
"""Made up (RA9c; the tester of #805, seq 8337): a dialog rlx does not know, drawn as the real
trust dialog is, with no rule on screen, its options unnumbered and no Yes among them: a dialog
waiting for Enter or Esc, a need before the first hook."""
A_YES_CHOOSER_UNDER_AN_EDGE = [
    "▔" * 100,
    " Bash command",
    "   git push origin HEAD",
    " Do you want to proceed?",
    f" {MARK} 1. Yes",
    "   2. No, and tell Claude what to do differently (esc)",
    "",
    " Esc to cancel",
]
"""Made up (RA9b): a permission chooser drawn under a panel's edge, as a picker is. A chooser
with a Yes asks the person, wherever it is drawn (#7998)."""
