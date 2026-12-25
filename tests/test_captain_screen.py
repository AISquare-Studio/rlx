"""One reader, two questions (13278): ``say`` asks "may I type text here?", ``press`` asks
"is there a prompt to answer, and with which key?" — and on every captured screen the two
answers agree about what is on the screen.

The captain asks them of the pane's OWN agent (``services.captain.screen``, by the placed
row's ``agent``): Claude Code's shapes (``core.agent_adapters.claude_screen``) for a Claude
Code row, Codex's own dialogs for a Codex row (``tests/fixtures/agent_screens/codex.json``,
measured on 0.162.1), and nothing for an agent this install does not know."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import claude_screen
from aisquare.models import FleetAgent
from aisquare.services.captain import screen
from tests import captain_screens as shots

MARK = shots.MARK
CODEX_SCREENS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "agent_screens" / "codex.json").read_text("utf-8")
)


def _row(agent: str | None) -> FleetAgent:
    """A placed row of ``agent``'s (``None``: one from before adapters, Claude Code's)."""
    return FleetAgent(
        id="agt_1", project_id="prj_1", label="coder-1", role="coder", pane_id="%1",
        cwd=Path("/w"), created_at=datetime(2026, 10, 23, tzinfo=UTC), agent=agent,
    )  # fmt: skip


CLAUDE = _row("claude-code")
CODEX = _row("codex")


def _codex(what: str) -> list[str]:
    """Codex's measured screen ``what`` (fixture 4b)."""
    shown = [*CODEX_SCREENS["dialogs"], *CODEX_SCREENS["not_dialogs"]]
    rows: list[str] = next(item["rows"] for item in shown if item["what"].startswith(what))
    return rows


@pytest.mark.parametrize(
    ("name", "lines", "prompt", "modal"),
    [
        ("a real idle pane", shots.REAL_IDLE, None, None),
        (
            "the real permission chooser",
            shots.REAL_CHOOSER,
            ("chooser", "1", "Escape"),
            "a numbered choice",
        ),
        ("the real trust dialog", shots.REAL_TRUST, ("trust", None, None), "the trust dialog"),
        ("a [y/N] line", shots.YES_NO, ("yn", "y", "n"), None),
        ("a chooser quoted above the box", shots.REAL_QUOTED, None, None),
        ("a box whose footer names Esc", shots.BOX_WITH_ESC_FOOTER, None, None),
        ("a highlighted list mid-turn, no footer", shots.MID_TURN_LIST, None, None),
        (
            "a chooser whose first option is No",
            shots.CHOOSER_NO_FIRST,
            ("chooser", "2", "Escape"),
            "a numbered choice",
        ),
        ("a working pane quoting dialog words", shots.WORKING_QUOTING, None, None),
        # CC1, the review of #924 (MINOR 1): 2.1.341's lower-case words, quoted, are no dialog.
        ("a working pane quoting 2.1.341's words", shots.WORKING_QUOTING_2_1_341, None, None),
        ("a reply quoting 2.1.341's words over the box", shots.REPLY_QUOTING_2_1_341, None, None),
        ("the trust sentence quoted mid-turn, no footer", shots.TRUST_QUOTED_MID_TURN, None, None),
        (
            "the rating survey above the box",
            shots.RATING_ABOVE_BOX,
            None,
            "the session-rating prompt",
        ),
        (
            "the rating survey above the effort row, live on 2.1.332",
            shots.REAL_SURVEY_2_1_332,
            None,
            "the session-rating prompt",
        ),
        (
            "an effort row above the box with no survey",
            ["  ✻ Baked for 2s", " " * 60 + "◉ xhigh · /effort", *shots.INPUT_BOX],
            None,
            None,
        ),
        # The tester of #19: the survey read above the effort row only, never the whole tail
        # above the box, nor a row skipped that is no effort row.
        (
            "a survey with a turn's line between it and the box",
            [*shots.RATING_ABOVE_BOX[:2], "✻ Baked for 2s · done", *shots.INPUT_BOX],
            None,
            None,
        ),
        (
            "a survey with a turn's line between it and the effort row",
            [
                *shots.RATING_ABOVE_BOX[:2],
                "⏺ done",
                " " * 60 + "◉ xhigh · /effort",
                *shots.INPUT_BOX,
            ],
            None,
            None,
        ),
        ("a model picker", shots.MODEL_PICKER, None, "a dialog waiting for Enter or Esc"),
        ("a real box drawn mid-turn, its top rule named", shots.REAL_WORKING, None, None),
        ("a real idle box after the first Stop, named", shots.REAL_IDLE_AFTER_STOP, None, None),
        ("an empty pane", [], None, None),
        ("a shell", ["$ ", "ready"], None, None),
    ],
)  # fmt: skip
def test_both_views_of_the_one_reader_agree_on_every_captured_screen(
    name: str,
    lines: list[str],
    prompt: tuple[str, str | None, str | None] | None,
    modal: str | None,
) -> None:
    for row in (CLAUDE, _row(None)):
        got = screen.prompt_showing(row, lines)
        shape = (got.shape, got.yes_key, got.no_key) if got is not None else None
        assert shape == prompt, f"{name}: prompt_showing"
        assert screen.modal_showing(row, lines) == modal, f"{name}: modal_showing"
    # The agreement: a prompt to ANSWER is never a screen say may type into, and the box drawn
    # is the same fact for both.
    if got is not None and got.shape != "yn":
        assert modal is not None, f"{name}: press sees a prompt that say would type over"
    if modal in ("a numbered choice", "the trust dialog"):
        assert got is not None, f"{name}: say refuses a prompt that press cannot answer"


def _with_footer(words: str) -> list[str]:
    """The real mid-turn capture with its footer's 'esc to interrupt' swapped for ``words``."""
    return [line.replace("esc to interrupt", words) for line in shots.REAL_WORKING]


def _without_spinner() -> list[str]:
    """The real mid-turn capture without its spinner line: only the footer says it."""
    return [line for line in shots.REAL_WORKING if "Sautéing…" not in line]


def test_the_box_is_found_on_both_real_captures_whose_top_rule_carries_the_name() -> None:
    """T2b (13383): the fleet launches every agent with --name, and Claude Code draws it in
    the box's TOP rule. A reader that took only bare rules found no box on any real pane,
    so say and send never typed."""
    for lines in (shots.REAL_WORKING, shots.REAL_IDLE_AFTER_STOP):
        rows = claude_screen.tail(lines)
        top = claude_screen.input_box_at(rows)
        assert top is not None and "screen-coder" in rows[top]
    assert claude_screen.RULE.match(shots.REAL_TOP_RULE)
    assert claude_screen.RULE.match(shots.TOP_RULE)


@pytest.mark.parametrize(
    "line",
    [
        f"{'─' * 20} two words ─",
        f"{'─' * 20} coder-1 {'─' * 20}",
        f"─── History 14/14 {'─' * 20}",
    ],
)
def test_a_rule_carries_any_words_between_its_ends(line: str) -> None:
    """GS1's review, round 4: ``/rename`` names a session in several words, and Up draws
    ``History 14/14`` in the top rule while it recalls a message (Claude Code 2.1.352). Read as
    no rule, each box was none. A rule carries any words between its ends."""
    assert claude_screen.RULE.match(line)


@pytest.mark.parametrize(
    "line", ["the verdict ─── is in", f"{'─' * 20} coder-1 ─ and more", "─── x ─"]
)
def test_a_rule_starts_and_ends_with_rule_characters(line: str) -> None:
    """The card's shape (T2b): 8 or more rule characters, starting and ending the line, any
    words between them; nothing else."""
    assert claude_screen.RULE.match(line) is None


@pytest.mark.parametrize(
    ("name", "lines", "idle"),
    [
        ("the real idle pane, its finished turn's line above the box", shots.REAL_IDLE, True),
        ("the real idle box after the first Stop", shots.REAL_IDLE_AFTER_STOP, True),
        ("the plain input box", shots.INPUT_BOX, True),
        ("the real box mid-turn: a live spinner above, esc to interrupt below",
         shots.REAL_WORKING, False),
        ("the live spinner alone says it", _with_footer("? for shortcuts"), False),
        ("the footer alone says it", _without_spinner(), False),
        ("a chooser: no box at all", shots.REAL_CHOOSER, False),
        ("a spinner and no box", shots.MID_TURN_LIST, False),
        ("an empty pane", [], False),
    ],
)  # fmt: skip
def test_an_idle_box_is_read_by_its_structure(name: str, lines: list[str], idle: bool) -> None:
    """13313: real Claude Code keeps its input box drawn DURING a turn. Idle means the box is
    drawn, no live spinner sits just above it, and its footer does not say 'esc to interrupt'.
    The finished turn's line ('✻ Cooked for 5s · done') is no spinner."""
    assert claude_screen.box_idle(lines) is idle, name
    assert screen.ready(CLAUDE, lines) is idle, f"{name}: the captain's reading of its row"


def test_the_box_is_read_with_a_wrapped_draft_and_a_dim_suggestion() -> None:
    long_draft = [
        shots.RULE,
        f"{MARK} a draft that wraps",
        "  onto a second line",
        shots.RULE,
        "  ⏸ manual mode on",
    ]
    assert claude_screen.input_box_at(long_draft) == 0
    with_suggestion = [shots.RULE, f'{MARK} \x1b[2mTry "what is up"\x1b[0m', shots.RULE]
    assert claude_screen.input_box_at(screen.strip_escapes(with_suggestion)) == 0
    assert claude_screen.input_box_at([shots.RULE, "not the mark", shots.RULE]) is None


def test_a_hyperlink_ended_by_st_strips_clean_as_t1_stripped_it() -> None:
    """coderp's S1 on #219: the shared pattern wanted ESC and TWO backslashes to end an OSC,
    so a hyperlink ended by ST (ESC and one backslash, what tmux passes through) leaked its
    target and broke the anchored option match on its line."""
    linked = f"\x1b]8;;https://example.com\x1b\\ {MARK} 1. Yes\x1b]8;;\x1b\\"
    assert screen.strip_escapes([linked]) == [f" {MARK} 1. Yes"]
    raw = ["Do you want to proceed?", linked, "   2. No", " Esc to cancel"]
    assert screen.modal_showing(CLAUDE, raw) == "a numbered choice"
    got = screen.prompt_showing(CLAUDE, raw)
    assert got is not None and (got.shape, got.yes_key) == ("chooser", "1")


def test_escapes_are_stripped_before_anything_is_read() -> None:
    raw = [
        "\x1b[1;32mDo you want to proceed?\x1b[0m",
        f"\x1b]8;;http://x\x07 {MARK} 1. Yes\x1b]8;;\x07",
        "   2. No",
        " Esc to cancel",
    ]
    got = screen.prompt_showing(CLAUDE, raw)
    assert got is not None and (got.shape, got.yes_key) == ("chooser", "1")
    assert screen.modal_showing(CLAUDE, raw) == "a numbered choice"


# --- Claude Code 2.1.341: its key hints lower case (CC1) -------------------------------------

CLAUDE_SCREENS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "agent_screens" / "claude-code.json").read_text("utf-8")
)
NEW_CASE: dict[str, dict[str, Any]] = {
    shown["what"]: shown
    for kind in ("dialogs", "not_dialogs")
    for shown in CLAUDE_SCREENS[kind]
    if shown["what"].startswith("Claude Code 2.1.341")
}
"""CI's captures of Claude Code 2.1.341 (run 48809590229), which wrote its dialogs' key hints
lower case: its folder-trust dialog (its top as 2.1.299's), its question about an
``--add-dir`` folder, its permission chooser by hand and in a fleet window, ``/config`` and
``/hooks``."""
KEY_HINT = re.compile(r"\b(?:esc|enter|tab) to\b", re.IGNORECASE)
"""A dialog's key hint row, for this module to rewrite in another case: the test's own words,
not the reader's."""


def test_every_screen_2_1_341_drew_where_the_native_suite_failed_is_pinned() -> None:
    whats = " | ".join(sorted(NEW_CASE))
    for words in ("folder-trust", "--add-dir", "chooser started by hand", "chooser in a fleet"):
        assert words in whats, words
    assert "/config" in whats and "/hooks" in whats
    assert len(NEW_CASE) == 6


@pytest.mark.parametrize("what", sorted(NEW_CASE))
def test_claude_code_2_1_341s_lower_case_dialogs_are_read_as_its_older_ones_were(
    what: str,
) -> None:
    """CC1: read case-sensitively, 2.1.341's folder-trust dialog, its question about an
    ``--add-dir`` folder and its permission chooser were no prompt, so a typed line could land
    in them. Each reads as before now, the chooser's yes its ``1. Yes``; a picker is a dialog,
    never ready."""
    shown = NEW_CASE[what]
    rows: list[str] = shown["rows"]
    got = screen.prompt_showing(CLAUDE, rows)
    read = (got.shape, got.yes_key, got.no_key) if got is not None else None
    assert read == (tuple(shown["prompt"]) if "prompt" in shown else None), what
    assert screen.modal_showing(CLAUDE, rows) == shown["modal"], what
    assert not screen.ready(CLAUDE, rows) and not screen.drawn(CLAUDE, rows), what
    if got is not None and got.shape == "chooser":
        assert got.question == "Do you want to proceed?"


HINTED = {
    shown["what"]: shown["rows"]
    for shown in CLAUDE_SCREENS["dialogs"]
    if any(KEY_HINT.search(row) for row in shown["rows"])
}
"""Each captured dialog with a key hint row: all but the ``[y/N]`` line."""


@pytest.mark.parametrize("case", [str.lower, str.upper, str.title], ids=["lower", "upper", "title"])
@pytest.mark.parametrize("what", sorted(HINTED))
def test_every_captured_dialog_reads_the_same_whatever_the_case_of_its_key_hints(
    what: str, case: Any
) -> None:
    """CC1: "Prefer matching that does not break on the next case change." Each captured
    dialog, 2.1.282's to 2.1.341's, its key hint rows rewritten in another case, reads as the
    capture does: the same prompt, keys and question, the same name for what it is."""
    assert len(HINTED) == len(CLAUDE_SCREENS["dialogs"]) - 1, "all but the [y/N] line"
    rows = HINTED[what]
    recased = [case(row) if KEY_HINT.search(row) else row for row in rows]
    before, after = claude_screen.prompt_showing(rows), claude_screen.prompt_showing(recased)
    assert before is not None and after is not None, what
    assert (after.shape, after.yes_key, after.no_key, after.question) == (
        before.shape,
        before.yes_key,
        before.no_key,
        before.question,
    ), what
    assert claude_screen.modal_showing(recased) == claude_screen.modal_showing(rows), what


def _chooser(*options: str) -> list[str]:
    """2.1.341's permission chooser started by hand, its options ``options``."""
    rows: list[str] = next(
        shown["rows"] for what, shown in NEW_CASE.items() if "chooser started by hand" in what
    )
    asked = rows.index(" Do you want to proceed?")
    return [*rows[: asked + 1], *options, "", " tab to amend · esc to cancel"]


AUTO = "Yes, and switch to auto mode · auto mode handles these prompts for you"
ALWAYS = "Yes, and always allow access to /var/tmp/asq-native/w from this project"
READ = "Yes, allow reading from /var/tmp/asq-native/notes/"


@pytest.mark.parametrize(
    ("options", "yes"),
    [
        ([f" {MARK} 1. Yes", f"   2. {ALWAYS}", f"   3. {AUTO}", "   4. No"], "1"),
        ([f" {MARK} 1. {AUTO}", "   2. Yes", "   3. No"], "2"),
        (
            [
                f" {MARK} 1. Yes, and switch to auto",
                "      mode · auto mode handles these prompts for you",
                "   2. Yes",
                "   3. No",
            ],
            "2",
        ),
        (
            [
                f" {MARK} 1. Yes, and switch to",
                "      auto mode · auto mode handles these prompts for you",
                "   2. Yes",
                "   3. No",
            ],
            "2",
        ),
        ([f" {MARK} 1. {READ}", "      during this session", "   2. Yes", "   3. No"], "2"),
        ([f" {MARK} 1. {READ}", "   2. No"], "1"),
        ([f" {MARK} 1. {AUTO}", "   2. No"], None),
        (
            [
                f" {MARK} 1. Yes, and use auto mode",
                "   2. Yes, auto-accept edits",
                "   3. Yes, manually approve edits",
                "   4. No, keep planning",
            ],
            None,
        ),
        (
            [
                f" {MARK} 1. Yes, and switch to auto (no routine prompts; a reviewer model"
                " screens actions)",
                "   2. Yes, and switch to BYPASS PERMISSIONS (no further prompts)",
                "   3. Yes",
                "   4. No",
            ],
            "3",
        ),
        (
            [
                f" {MARK} 1. Yes, and switch to accept edits (auto-approve file edits and common"
                " file commands) for this session (shift+tab)",
                "   2. No",
            ],
            None,
        ),
        (
            [
                f" {MARK} 1. Yes, allow all edits during this session (shift+tab)",
                "   2. No, and tell Claude what to do differently (esc)",
            ],
            None,
        ),
        ([f" {MARK} 1. {ALWAYS}", "   2. Yes", "   3. No"], "2"),
        ([f" {MARK} 1. Yes, and don't ask again for git push commands in /w", "   2. No"], None),
        ([f" {MARK} 1. Yes, clear context and auto-accept edits", "   2. No"], None),
        ([f" {MARK} 1. Yes, clear context", "   2. No"], None),
        ([f" {MARK} 1. Yes, allow everything in /", "   2. No"], None),
        ([f" {MARK} 1. {READ[:-8]}…", "   2. Yes", "   3. No"], "2"),
        ([f" {MARK} 1. {READ[:-8]}...", "   2. No"], None),
    ],
    ids=[
        "2-1-341-as-drawn", "auto-mode-first", "auto-mode-wrapped-after-auto",
        "auto-mode-wrapped-before-auto", "a-one-call-yes-wrapped-onto-this-session",
        "a-one-call-yes-with-its-target", "only-auto-mode", "a-plans-choices",
        "auto-and-bypass-by-their-mode-names", "accept-edits", "allow-all-edits",
        "always-allow-first", "dont-ask-again", "clear-context", "clear-context-alone",
        "allow-everything",
        "a-one-call-yes-cut-off-by-an-ellipsis", "a-one-call-yes-cut-off-by-three-dots",
    ],
)  # fmt: skip
def test_the_captains_yes_is_only_ever_a_plain_one_time_yes(
    options: list[str], yes: str | None
) -> None:
    """CC1, and the ruling on the review of #924 (NIT 4): the captain's ``press yes`` sends the
    digit of the chooser's first plain one-time Yes, ``Yes`` or a Yes that names what it allows
    for this one call (``Yes, allow reading from <folder>``), read by its whole text, the rows
    a narrow pane wraps it onto joined, never by its number. Never one that changes the
    session's mode or lasts past this call: auto mode, bypass permissions, accept edits, a
    plan's choices of how the session goes on, ``always allow``, ``don't ask again``. With none
    there is no yes (``press yes`` refuses) and the chooser is the person's. 2.1.341 draws
    ``3. Yes, and switch to auto mode`` over ``4. No``; a wrap before or after ``auto`` reads
    the same, and a one-call Yes wrapped onto ``during this session`` is no yes: only the
    joined rows say so (MINOR 2)."""
    got = screen.prompt_showing(CLAUDE, _chooser(*options))
    assert got is not None and got.shape == "chooser"
    assert (got.yes_key, got.no_key) == (yes, "Escape")


@pytest.mark.parametrize(
    "words",
    [
        "auto mode", "auto-mode", "auto-approve", "auto-accept edits", "auto-approve file edits",
        "auto (no routine prompts; a reviewer model screens actions)",
        "BYPASS PERMISSIONS (no further prompts)", "I accept", "accept edits",
        "allow all edits", "manually approve edits", "plan mode", "for this session",
        "during this session", "from this project", "always allow", "don't ask again",
        "remember this directory", "all future MCP servers", "as my default permission mode",
        "for the rest of the session", "for this conversation", "permanently", "from now on",
        "everything",
    ],
)  # fmt: skip
def test_every_way_a_yes_says_more_than_this_call_is_read_as_more(words: str) -> None:
    """The words :data:`claude_screen.BEYOND_THIS_CALL` reads, each after a one-call Yes, so
    only those words can make it no yes: Claude Code 2.1.341's own (its options and its mode
    names), and ``auto`` hyphenated (the review of #924, NIT 3): ``auto-approve`` alone, its
    second word none of them, is read by ``auto`` only."""
    text = f"{READ} {words}"
    assert claude_screen.ONE_CALL_YES.fullmatch(text), "the premise: a one-call Yes's form"
    assert claude_screen.BEYOND_THIS_CALL.search(text), words
    assert not claude_screen.BEYOND_THIS_CALL.search(READ), "the one-call Yes alone"


@pytest.mark.parametrize(
    ("text", "plain"),
    [
        ("Yes", True), ("yes", True), (READ, True),
        ("Yes, I accept", False), ("Yes, and allow access to /w/", False),
        ("Yes, and remember this directory", False), ("Yes, clear context", False),
        ("Yes, for this session", False), ("Yes, always read this server", False),
        ("Yes, buy usage credits", False), ("Yes, enter plan mode", False),
        ("Yes, allow external imports", False), ("No", False),
    ],
)  # fmt: skip
def test_a_one_call_yes_is_yes_or_a_yes_that_names_what_it_allows(text: str, plain: bool) -> None:
    """:data:`claude_screen.ONE_CALL_YES`, the whole of an option's text: ``Yes``, or ``Yes,
    allow <doing> <from, to, in…> <what>``. Every other Yes 2.1.341 draws reads as more than the
    call, a Yes it has never drawn too: the person answers it."""
    assert bool(claude_screen.ONE_CALL_YES.fullmatch(text)) is plain


@pytest.mark.parametrize(
    ("options", "yes"),
    [
        ([f" {MARK} 1. Yes, allow reading from /tmp/always-on", "   2. No"], "1"),
        ([f" {MARK} 1. Yes, allow reading from /tmp/always-on/", "   2. No"], "1"),
        ([f" {MARK} 1. Yes, allow reading from ~/auto-mode-notes/", "   2. No"], "1"),
        ([f" {MARK} 1. Yes, allow reading from ./this-session/", "   2. No"], "1"),
        ([f" {MARK} 1. Yes, allow reading from ../remember/", "   2. No"], "1"),
        ([f" {MARK} 1. Yes, allow writing to /srv/default/edits/", "   2. No"], "1"),
        ([f" {MARK} 1. Yes, allow reading from C:\\Users\\me\\session-logs\\", "   2. No"], "1"),
        ([f" {MARK} 1. Yes, allow reading from /var/tmp/everything", "   2. No"], "1"),
        (
            [f" {MARK} 1. Yes, allow reading from /tmp/always-on", "      during this session",
             "   2. Yes", "   3. No"],
            "2",
        ),
        ([f" {MARK} 1. Yes, allow reading from /tmp/my always folder/", "   2. No"], None),
        ([f" {MARK} 1. Yes, allow reading from /tmp/x/", "      always-on/", "   2. No"], None),
        ([f" {MARK} 1. Yes, allow reading from everything", "   2. No"], None),
        ([f" {MARK} 1. Yes, allow everything in /tmp/notes/", "   2. No"], None),
        ([f" {MARK} 1. Yes, allow reading from /tmp/always-o…", "   2. No"], None),
    ],
    ids=[
        "always", "always-with-its-slash", "auto-mode-under-home", "session-relative",
        "remember-a-level-up", "default-and-edits", "a-windows-folder", "everything",
        "the-folder-then-during-this-session", "a-space-in-the-folder-then-always",
        "a-folder-broken-onto-the-next-row", "a-word-that-is-no-path",
        "everything-before-the-folder", "the-folder-cut-off",
    ],
)  # fmt: skip
def test_a_folder_named_with_a_word_that_says_more_is_still_a_plain_one_time_yes(
    options: list[str], yes: str | None
) -> None:
    """CC2, from the review of CC1: :data:`claude_screen.BEYOND_THIS_CALL` was read in the
    option's whole text, the folder it names too, so ``Yes, allow reading from /tmp/always-on``
    was no yes and ``press yes`` refused a one-time read. The folder is the person's name for
    it, not the option's words: it is set aside (:data:`claude_screen.ONE_CALL_TARGET`), on
    every platform's path. The option's own words are still read: what a narrow pane wraps
    after the folder (``during this session``), a word that is no path, the words before the
    folder, and a folder's name past a space in it or broken onto the next row (the safe way
    round: the person answers it). A folder cut off by an ellipsis is unread, so no yes."""
    got = screen.prompt_showing(CLAUDE, _chooser(*options))
    assert got is not None and got.shape == "chooser"
    assert (got.yes_key, got.no_key) == (yes, "Escape")


CAPTURED_CHOOSERS = {
    "(made up) a chooser with a Yes under a panel's edge": (shots.A_YES_CHOOSER_UNDER_AN_EDGE, "1"),
    "(reconstructed) the API key question": (shots.API_KEY_QUESTION, None),
    "(reconstructed) 'Yes, allow all edits during this session'": (shots.ALLOW_ALL_EDITS, None),
    "(reconstructed) the Bypass Permissions warning, 'Yes, I accept'": (shots.BYPASS_WARNING, None),
    **{
        shown["what"]: (shown["rows"], shown["prompt"][1])
        for shown in CLAUDE_SCREENS["dialogs"]
        if shown.get("prompt", [None])[0] == "chooser"
    },
}
"""Every chooser the suite holds (``fixtures/agent_screens``, and the captain's shots), and its
yes under the plain one-time Yes: each real capture's as before (the real permission chooser,
2.1.318's three and 2.1.341's two, all ``1. Yes``; the No-first chooser's ``2. Yes``). Three
reconstructed ones lose theirs: an edit's ``Yes, allow all edits during this session``, the
warning at a start in bypass permissions, whose ``Yes, I accept`` was the yes before, and the
API key question's plain ``1. Yes`` (the review of #924, NIT 4: remembered, and the agent
bills to that key)."""


@pytest.mark.parametrize("what", sorted(CAPTURED_CHOOSERS))
def test_every_captured_chooser_keeps_its_yes_and_only_a_broader_one_loses_it(what: str) -> None:
    """The ruling on the review of #924 (NIT 4) over every chooser the suite holds: today's
    answers are unchanged on each real capture (its fixture's yes, ``1. Yes``), and a chooser
    whose only Yes says more is still a chooser, its yes none."""
    rows, yes = CAPTURED_CHOOSERS[what]
    got = screen.prompt_showing(CLAUDE, rows)
    assert got is not None and got.shape == "chooser", what
    assert got.yes_key == yes, what
    assert screen.modal_showing(CLAUDE, rows) == "a numbered choice", what


def test_the_api_key_question_has_no_yes_for_the_captain_and_still_asks() -> None:
    """The review of #924, NIT 4: Claude Code's question about an API key in its environment
    (2.1.341's words: ``Detected a custom API key in your environment``, ``Do you want to use
    this API key?``) offers a plain ``1. Yes``, and it is never the yes the captain approves
    with: Claude Code remembers it, and the agent then bills to that key. No yes; its Yes as
    drawn still makes it a question asked of the person, a need that rings."""
    got = claude_screen.prompt_showing(shots.API_KEY_QUESTION)
    assert got is not None and got.shape == "chooser"
    assert (got.yes_key, got.yes_option) == (None, "Yes")
    unasked = claude_screen.prompt_showing(
        [r.replace("API key", "key") for r in shots.API_KEY_QUESTION]
    )
    assert unasked is not None and unasked.yes_key == "1", "read by the question's words"


# --- a Codex row: Codex's own reading of its pane (fixture 4b, 0.162.1) ----------------------


@pytest.mark.parametrize(
    ("what", "prompt"),
    [
        ("folder trust", ("trust", None, None)),
        ("an approval view", ("chooser", "y", "Escape")),
        ("an approval view in a 60x8 pane", ("chooser", "y", "Escape")),
        ("the hook review", ("dialog", None, None)),
        ("Switch to gpt-6-luna", ("dialog", None, None)),
        ("Implement this plan?", ("dialog", None, None)),
        ("a question view", ("dialog", None, None)),
    ],
)
def test_a_codex_rows_dialogs_are_read_by_codex_with_their_own_keys(
    what: str, prompt: tuple[str, str | None, str | None]
) -> None:
    """Its folder trust is the owner's (no keys), its approval view a chooser on Codex's
    approve key ``y`` (CC2) and Esc, every other dialog of its own the owner's. Claude Code's
    reader saw none of them: the highlight is U+203A and the footers are Codex's, so a paste's
    Enter at its trust dialog picked "1. Trust and continue"."""
    rows = _codex(what)
    got = screen.prompt_showing(CODEX, rows)
    assert got is not None and (got.shape, got.yes_key, got.no_key) == prompt
    assert screen.modal_showing(CODEX, rows) and not screen.ready(CODEX, rows)
    assert claude_screen.prompt_showing(rows) is None, "the defect: Claude Code's shapes"


@pytest.mark.parametrize(
    ("what", "ready"),
    [
        ("its empty prompt after a turn", True),
        ("its empty prompt after one Esc", True),
        ("a turn running", False),
        ("a draft", False),
        ("its transcript after a second Esc", False),
    ],
)
def test_a_codex_row_is_ready_at_its_empty_composer_alone(what: str, ready: bool) -> None:
    rows = _codex(what)
    assert screen.prompt_showing(CODEX, rows) is None
    assert screen.modal_showing(CODEX, rows) is None
    assert screen.ready(CODEX, rows) is ready


def test_a_codex_pane_is_read_with_its_escapes_stripped_first() -> None:
    """The captain's capture keeps SGR escapes; Codex's readers take plain rows."""
    raw = [f"\x1b[1m{row}\x1b[0m" if row.strip() else row for row in _codex("folder trust")]
    got = screen.prompt_showing(CODEX, raw)
    assert got is not None and got.shape == "trust"


def test_a_row_of_an_agent_this_install_does_not_know_shows_nothing_and_is_never_ready() -> None:
    unknown = _row("not-an-agent")
    for rows in (shots.REAL_TRUST, _codex("folder trust"), shots.REAL_IDLE):
        assert screen.prompt_showing(unknown, rows) is None
        assert screen.modal_showing(unknown, rows) is None
        assert not screen.ready(unknown, rows)
    assert not screen.reads_prompts(unknown)
    assert screen.reads_prompts(CLAUDE) and screen.reads_prompts(CODEX)
