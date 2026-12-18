"""CC3 and TL2: Codex's own views are read alike at any size of the pane.

Two readers take Codex's screen at its word: the dialog guard before the Enter of a line rlx
pasted (``services.captain.screen.typing_refused``), and the captain's yes
(``agent_adapters.codex.screen_prompt``). A narrow or short pane wraps, clips and scrolls a
view's rows. ``tests/codex_views.py`` lays Codex's views out as Codex does; here they are swept
over the sizes of a pane.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import pytest

from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.types import screen_of
from aisquare.models import FleetAgent
from aisquare.services.captain.screen import typing_refused
from tests.codex_views import (
    PICKER_HINT,
    Option,
    confirm_view,
    list_view,
    question_view,
    wrap,
)

AGENT = FleetAgent(
    id="agt_reader",
    project_id="prj_reader",
    label="coder-1",
    role="coder",
    tmux_socket="asq",
    pane_id="%1",
    cwd=Path("nowhere"),
    spawned_by="user",
    created_at=datetime(2026, 12, 18, tzinfo=UTC),
    agent="codex",
)
RUN = "Would you like to run the following command?"
PROCEED = Option("Yes, proceed", "y")
TELL_CODEX = Option("No, and tell Codex what to do differently", "esc")
APPROVAL = [
    PROCEED,
    Option("Yes, and don't ask again for commands that start with `touch /work/a`", "p"),
    TELL_CODEX,
]
SWITCH = [
    Option("Switch to gpt-6-luna", description="Fast and affordable model for easier tasks."),
    Option("Keep current model"),
    Option(
        "Keep current model (never show again)",
        description="Hide future rate limit reminders about switching models",
    ),
]
IMPLEMENT = [
    Option("Yes, implement this plan", description="Switch to Default and start coding"),
    Option("Yes, clear context and implement", description="Fresh thread with this plan"),
    Option("No, stay in Plan mode", description="Continue planning with the model"),
]
COLOURS = [
    Option("Red (Recommended)", description="Warm and loud"),
    Option("Blue", description="Calm"),
    Option("None of the above", description="Optionally, add details in notes (tab)"),
]
ASKED = "Which colour should the button be?"
FREEFORM = [
    "Share details.",
    "Which of the colours that we talked about should the new button on the first page have, and "
    "why that one and not the one it has today?",
    "Before I change the release script: " + "which of its steps may I run on this machine? " * 8,
]
ABOVE = ["\u203a deploy the release", "", "\u2022 Running the deploy.", ""]
TYPED = "please rebase"
STATUS = "  local-fixture default \u00b7 /work/repo"
SAID_BEFORE = [f"\u203a {TYPED}", ""]
"""The same line sent a moment ago, the last message in the transcript over the view."""
LEFT_OVER = [
    ["\u203a Ask Codex to do anything", "", STATUS, ""],
    [f"\u203a {TYPED}", "", STATUS, ""],
    ["\u203a 7. push             \u2191", "  8. then tell me", "", STATUS, ""],
    ["\u203a 7. push             \u2191", "  8. then tell me", "\u2500" * 20, ""],
]
"""A composer drawn before, empty, holding the same line or a longer text scrolled, still over
the view."""
WIDTHS = [*range(20, 64), 80, 100, 120, 160]
SCREENS = Path(__file__).parent / "fixtures" / "agent_screens" / "codex.json"


# --- the port, held to Codex's own snapshots ----------------------------------------------------


@pytest.mark.parametrize(
    ("width", "height", "drawn"),
    [
        (
            40,
            10,
            [
                "",
                "  Would you like to run the following",
                "  command?",
                "",
                "  [\u2026 43 lines] ^a view all",
                "\u203a 1. Yes, proceed (y)",
                "  2. No, and tell Codex what to do",
                "     differently (esc)",
                "  Press enter to confirm or esc to",
                "  cancel",
            ],
        ),
        (
            40,
            7,
            [
                "",
                "  [\u2026 43 lines] ^a view all",
                "\u203a 1. Yes, proceed (y)",
                "  2. No, and tell Codex what to do",
                "     differently (esc)",
                "  Press enter to confirm or esc to",
                "  cancel",
            ],
        ),
    ],
    ids=["40x10", "40x7"],
)
def test_an_approval_is_laid_out_as_codexs_own_snapshot_has_it(
    width: int, height: int, drawn: list[str]
) -> None:
    """``clipped_exec_approval_opens_the_complete_command`` (``rust-v0.162.1`` to 0.177.4), the key
    in its ``view all`` aside: the request there, its reason of 21 sentences and its command of
    21 lines."""
    header = [
        "Environment: local",
        "",
        "Reason: " + "A reason requiring review." * 20 + "reason_suffix",
        "",
        "$ printf benign",
        *["printf benign"] * 19,
        "printf destructive_suffix",
    ]
    view = list_view(RUN, header, [PROCEED, TELL_CODEX], chosen=0, width=width, height=height)
    assert view == drawn


def test_whole_views_are_laid_out_as_the_recorded_screens_have_them() -> None:
    """Codex 0.162.1's and 0.167.0's, 120 columns wide (``fixtures/agent_screens/codex.json``)."""
    recorded = json.loads(SCREENS.read_text(encoding="utf-8"))["dialogs"]
    command = ["Environment: local", "", "Reason: the fixture asks", "", "$ touch /work/approved"]
    again = "Yes, and don't ask again for commands that start with `touch /work/approved`"
    offer = ["Switch to gpt-6-luna for lower credit usage?"]
    for view in (
        list_view(RUN, command, [PROCEED, Option(again, "p"), TELL_CODEX], chosen=0, width=120),
        list_view("Implement this plan?", [], IMPLEMENT, chosen=0, width=120, hint=PICKER_HINT),
        list_view(
            "Approaching rate limits", offer, SWITCH,
            chosen=0, width=120, hint=PICKER_HINT, subtitle=True,
        ),
    ):  # fmt: skip
        ends = [[row.rstrip() for row in screen["rows"]][-len(view) :] for screen in recorded]
        assert view in ends, view


def test_a_question_is_laid_out_as_codexs_own_snapshots_have_it() -> None:
    """``request_user_input_footer_wrap`` and ``request_user_input_options_notes_visible``."""
    options = [
        Option("Option 1", description="First choice."),
        Option("Option 2", description="Second choice."),
        Option("Option 3", description="Third choice."),
    ]
    assert question_view("Choose an option.", options, chosen=1, width=52, of=2) == [
        "",
        "  Question 1/2 (2 unanswered)",
        "  Choose an option.",
        "",
        "    1. Option 1  First choice.",
        "  \u203a 2. Option 2  Second choice.",
        "    3. Option 3  Third choice.",
        "",
        "  tab to add notes | enter to submit answer",
        "  \u2190/\u2192 to navigate questions | esc to interrupt",
        "",
    ]
    noted = question_view("Choose an option.", options, chosen=0, width=120, notes="")
    assert [row for row in noted if row][2:] == [
        "  \u203a 1. Option 1  First choice.",
        "    2. Option 2  Second choice.",
        "    3. Option 3  Third choice.",
        "  \u203a Add notes",
        "  tab or esc to clear notes | enter to submit answer",
    ]


# --- no Enter into a view, at any size (TL2) ----------------------------------------------------


def _views(width: int, height: int | None) -> Iterator[tuple[str, list[str]]]:
    """Each view of Codex's own that can open on a pane, each option of it chosen."""
    listed = partial(list_view, width=width, height=height)
    asked = partial(question_view, ASKED, COLOURS, width=width, height=height)
    for chosen in range(3):
        head = ["Reason: the fixture asks", "", "$ touch /work/approved"]
        yield "an approval", listed(RUN, head, APPROVAL, chosen=chosen)
        for hidden in (None, 24):  # 0.162.1's column, and the one later versions hide
            picker = partial(listed, chosen=chosen, hint=PICKER_HINT, hide_under=hidden)
            offer = ["Switch to gpt-6-luna for lower credit usage?"]
            yield "a switch", picker("Approaching rate limits", offer, SWITCH, subtitle=True)
            yield "a plan", picker("Implement this plan?", [], IMPLEMENT)
        yield "a question", asked(chosen=chosen)
        yield "one of two", asked(chosen=chosen, of=2)
        yield "the last of two", asked(chosen=chosen, at=2, of=2)
        for notes in ("", "keep the old one for a week, then remove it"):
            yield "its notes", asked(chosen=chosen, notes=notes)
    for question in FREEFORM:
        if height is None or height > len(wrap(question, width - 4)) + 3:
            freeform = question_view(question, [], chosen=0, width=width, height=height)
            yield "a freeform question", freeform
    for chosen in range(2):
        yield "unanswered", confirm_view(unanswered=2, chosen=chosen, width=width)


@pytest.mark.parametrize("height", [None, 5, 6, 8, 10, 12, 16, 24])
def test_no_view_of_codexs_gets_an_enter_at_any_size_of_the_pane(height: int | None) -> None:
    """The text just pasted, its Enter next, and a view opened in between: refused, whatever sits
    above it, at every width and height swept here. Those are the ones that draw a row of the
    view with its chevron: from 5 rows for an approval, a picker and a question with options; for
    a freeform question, whose input Codex draws under all of its words, from their rows and 4
    more; and ``Submit with unanswered questions?``, which only the person's own key in a
    question opens, at its full height."""
    entered: Counter[tuple[str, int]] = Counter()
    for width in WIDTHS:
        for name, rows in _views(width, height):
            for above in ([], ABOVE, ABOVE[:2], SAID_BEFORE, *LEFT_OVER):
                if typing_refused(AGENT, [*above, *rows], TYPED) is None:
                    entered[name, width] += 1
                if typing_refused(AGENT, [*above, *rows]) is None:
                    entered[f"{name}, before the paste", width] += 1
    assert not entered, dict(entered)


@pytest.mark.parametrize("height", [None, 8, 12])
def test_a_tell_that_quotes_a_view_gets_no_enter_into_it(height: int | None) -> None:
    """The view's rows are then all in the text just pasted. Codex marks a text it shows in part;
    a view's options carry no such mark."""
    entered: Counter[tuple[str, int]] = Counter()
    for width in WIDTHS:
        for name, rows in _views(width, height):
            quoted = "\n".join(row for row in rows if row.strip())
            for text in (quoted, f"what is this?\n{quoted}", f"{quoted}\nanswer it"):
                if typing_refused(AGENT, [*ABOVE, *rows], text) is None:
                    entered[name, width] += 1
    assert not entered, dict(entered)


FOOTERS = [
    [STATUS],
    [STATUS, "  Plan mode (\u21e7tab to cycle)"],
    ["  gpt-6.3-astra high \u00b7 ~/project \u00b7 Context 20% used"],
    ["                 100% context left"],
]
"""What Codex draws under its composer, by its version and its mode."""


def _composer(
    text: str, width: int, shown: int | None, *, rules: bool, footer: Sequence[str] = (STATUS,)
) -> list[str]:
    """Codex's composer holding ``text`` in a pane ``width`` wide over ``footer``, its last
    ``shown`` rows with Codex's mark on the first of them where there are more
    (``chat_composer.rs``)."""
    rows = [row for line in text.split("\n") for row in wrap(line, width - 4)]
    if shown is not None and len(rows) > shown:
        rows = rows[-shown:]
        rows[0] = rows[0].ljust(width - 3) + "\u2191"
    edge = ["\u2500" * width] if rules else [""]
    drawn = [f"\u203a {rows[0]}", *(f"  {row}".rstrip() for row in rows[1:])]
    return [*ABOVE, *edge, *drawn, *edge, *footer]


OURS = {
    "one option": "1. fix the bug",
    "a short list": "1. rebase on rc\n2. run the gates\n3. push",
    "a long list": "\n".join(f"{n}. step {n} of it, with some words after" for n in range(1, 16)),
    "a list after words": "please:\n" + "\n".join(f"{n}. step {n}" for n in range(1, 16)),
    "a quoted option": "what does this ask?\n\u203a 1. Yes, proceed (y)\n  2. No",
    "a quoted prompt": "coder-2 is stuck on the rebase:\n"
    + "\n".join(f"  conflict {n}: src/aisquare/services/file_{n}.py" for n in range(1, 14))
    + "\nIts prompt was:\n\u203a rebase on rc and run the gates\nTake the rc side of all.",
    "two quoted screens": "two agents wait:\n"
    + "\n".join(
        f"\u203a run the gates of part {n}\n\n\u2022 Waiting for a slot.\n\n{STATUS}"
        for n in range(1, 7)
    )
    + "\nWhich one goes first?",
}


@pytest.mark.parametrize("what", sorted(OURS))
def test_our_own_text_with_a_views_shape_in_codexs_composer_is_still_sent(what: str) -> None:
    """The control: a list numbered from 1 has a view's very shape, and one scrolled shows a
    ``7. `` on its first row; a message that quotes a Codex prompt has an indented chevron. Whole,
    or marked as Codex marks a text it shows in part, it is the text just pasted. (A status row
    the text quotes is read as Codex's own where Codex draws none under it.)"""
    text = OURS[what]
    footers = FOOTERS[:-1] if STATUS in text else FOOTERS
    held = [
        (width, shown, rules, footer)
        for width in WIDTHS
        for shown in (None, 8, 12)
        for rules in (False, True)
        for footer in footers
        if typing_refused(AGENT, _composer(text, width, shown, rules=rules, footer=footer), text)
        is not None
    ]
    assert not held, (len(held), held[:8])


# --- the captain's yes answers the view it names (CC3) -------------------------------------------

ONCE = Option("Yes, just this once", "y")
HOST = Option("Yes, and allow this host for this conversation", "a")
LATER = Option("Yes, and allow this host in the future", "p")
CONTINUE = Option("No, continue without running it", "d")
NETWORK = 'Do you want to approve network access to "{}"?'
OTHERS = {
    "a network host": (NETWORK.format("example.com"), [ONCE, HOST, TELL_CODEX]),
    "a network host, four options": (
        NETWORK.format("example.com"),
        [ONCE, HOST, LATER, TELL_CODEX],
    ),
    "a short host": (NETWORK.format("x.io"), [ONCE, CONTINUE, TELL_CODEX]),
    "a long host": (NETWORK.format("a.rather.long.host.example.com"), [ONCE, HOST, TELL_CODEX]),
    "permissions": (
        "Would you like to grant these permissions?",
        [
            Option("Yes, grant these permissions for this turn", "y"),
            Option("Yes, grant these permissions for this session", "a"),
            Option("No, continue without permissions", "d"),
        ],
    ),
    "a form, 0.162.1": (
        "docs needs your approval.",
        [
            Option("Yes, provide the requested info", "y"),
            Option("No, but continue without it", "d"),
            Option("Cancel this request", "esc"),
        ],
    ),
    "a form, 0.174.0": (
        "Codex cannot display this form from docs.",
        [Option("Accept without optional fields", "y"), Option("Cancel this request", "esc")],
    ),
}
"""Codex's approval views that are no run, send or edit view (``approval_overlay.rs``)."""
FILES = Option("Yes, and don't ask again for these files", "a")


def _quoted(options: list[Option], height: int | None = None) -> list[str]:
    """A command's view as words that quote it have it: its rows, no highlight, no key hint."""
    long = ["$ true"] * 9 if height is not None else []
    rows = list_view(RUN, long, options, chosen=0, width=120, height=height)
    return [row.strip(" \u203a") for row in rows[:-1] if row.strip()]


HEADERS = [
    ["Reason: the fixture asks"],
    ["Reason: note", *_quoted([PROCEED, CONTINUE])],
    ["Reason: note", *_quoted([PROCEED, FILES, CONTINUE])],
    ["Reason: note", *_quoted([PROCEED, CONTINUE], height=8)],
]
"""A request's own words, which Codex draws under the view's title and which may quote a view."""


@pytest.mark.parametrize("view", sorted(OTHERS))
def test_no_other_approval_view_has_a_yes_at_any_size_of_the_pane(view: str) -> None:
    read = screen_of(get_adapter("codex")).screen_prompt
    assert read is not None
    title, options = OTHERS[view]
    yes: Counter[tuple[int, int | None]] = Counter()
    for width in [*range(30, 60), 80, 120]:
        for height in (None, 7, 8, 9, 10, 11, 12, 13, 14, 16, 18, 20, 24):
            for header in HEADERS:
                for chosen in range(len(options)):
                    rows = list_view(
                        title, [*header, ""], options, chosen=chosen, width=width, height=height
                    )
                    for above in (ABOVE, ["\u2022 It asked:", *_quoted([PROCEED]), ""]):
                        prompt = read([*above, *rows])
                        if prompt is not None and prompt.yes_key is not None:
                            yes[width, height] += 1
    assert not yes, dict(yes)


@pytest.mark.parametrize(
    ("title", "options"),
    [
        (RUN, APPROVAL),
        (RUN, [PROCEED, TELL_CODEX]),
        (
            "Would you like to make the following edits?",
            [PROCEED, Option("Yes, and don't ask again for these files", "a"), TELL_CODEX],
        ),
        ("Would you like to send input to terminal 4?", [PROCEED, TELL_CODEX]),
    ],
    ids=["a command", "a command, two options", "an edit", "input"],
)
def test_a_run_send_or_edit_view_keeps_its_yes_whole_or_its_header_cut(
    title: str, options: list[Option]
) -> None:
    """The control: each read whole, and with its header cut under its title, has Codex's approve
    key for its yes."""
    read = screen_of(get_adapter("codex")).screen_prompt
    assert read is not None
    header = ["Environment: local", "", "Reason: " + "a long reason to read. " * 12, "", "$ true"]
    cut = 0
    for width in (60, 80, 100, 120, 160):
        for height in (None, 16, 12):
            rows = list_view(title, header, options, chosen=0, width=width, height=height)
            cut += any("lines]" in row for row in rows)
            for above in (
                ABOVE,
                ["\u2022 The next command needs your approval.", ""],
                [f"\u2022 It asked: {NETWORK.format('x.io')}", ""],
            ):
                prompt = read([*above, *rows])
                assert prompt is not None and prompt.yes_key == "y", (width, height, rows)
    assert cut, "the premise: some headers are cut"
    named = [*header[:-1], f"$ grep -r '{NETWORK.format('x.io')}' ."]
    prompt = read([*ABOVE, *list_view(title, named, options, chosen=0, width=120)])
    assert prompt is not None and prompt.yes_key == "y", "the words of a network view, in its own"
