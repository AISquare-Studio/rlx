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
        "the verdict ─── is in",
        f"{'─' * 20} two words ─",
        f"{'─' * 20} coder-1 ─ and more",
        f"{'─' * 20} coder-1 {'─' * 20}",
        "─── x ─",
    ],
)
def test_a_rule_carries_one_name_and_a_short_close_nothing_else(line: str) -> None:
    """The card's shape (T2b): 8 or more rule characters, then optionally one space, the name,
    one space and a short closing run — nothing else on the line."""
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


@pytest.mark.parametrize(
    ("options", "yes"),
    [
        ([f" {MARK} 1. Yes", f"   2. {AUTO}", "   3. No"], "1"),
        ([f" {MARK} 1. {AUTO}", "   2. Yes", "   3. No"], "2"),
        (
            [
                f" {MARK} 1. Yes, and switch to auto",
                "      mode · auto mode handles these prompts for you",
                "   2. Yes, and always allow access to /w from this project",
                "   3. No",
            ],
            "2",
        ),
        ([f" {MARK} 1. {AUTO}", "   2. No"], None),
        (
            [f" {MARK} 1. Yes, and use auto mode", "   2. Yes, manually approve edits", "   3. No"],
            "2",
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
            "1",
        ),
    ],
    ids=[
        "2-1-341-as-drawn", "auto-mode-first", "auto-mode-wrapped", "only-auto-mode",
        "a-plans-auto-mode", "auto-and-bypass-by-their-mode-names", "accept-edits-as-before",
    ],
)  # fmt: skip
def test_the_captains_yes_never_switches_the_session_to_auto_mode(
    options: list[str], yes: str | None
) -> None:
    """CC1: the captain's ``press yes`` sends the chooser's yes, the digit of its first option
    that says Yes, read by its text and never by its number. 2.1.341's chooser draws ``3. Yes,
    and switch to auto mode`` over ``4. No``: should it come first, the yes is the next plain
    Yes, wrapped onto two rows or not, and with none, there is no yes to press (``press``
    refuses). Nor bypass permissions. Accept edits, which still asks, reads as it did."""
    got = screen.prompt_showing(CLAUDE, _chooser(*options))
    assert got is not None and got.shape == "chooser"
    assert (got.yes_key, got.no_key) == (yes, "Escape")


# --- a Codex row: Codex's own reading of its pane (fixture 4b, 0.162.1) ----------------------


@pytest.mark.parametrize(
    ("what", "prompt"),
    [
        ("folder trust", ("trust", None, None)),
        ("an approval view", ("chooser", "1", "Escape")),
        ("an approval view in a 60x8 pane", ("chooser", "1", "Escape")),
        ("the hook review", ("dialog", None, None)),
        ("Switch to gpt-6-luna", ("dialog", None, None)),
        ("Implement this plan?", ("dialog", None, None)),
        ("a question view", ("dialog", None, None)),
    ],
)
def test_a_codex_rows_dialogs_are_read_by_codex_with_their_own_keys(
    what: str, prompt: tuple[str, str | None, str | None]
) -> None:
    """Its folder trust is the owner's (no keys), its approval view a chooser on ``1`` and Esc,
    every other dialog of its own the owner's. Claude Code's reader saw none of them: the
    highlight is U+203A and the footers are Codex's, so a paste's Enter at its trust dialog
    picked "1. Trust and continue"."""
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
