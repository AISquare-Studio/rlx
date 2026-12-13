"""Codex's approval view: the captain's yes is only its plain one-time Yes (CC2).

From the review of CC1: Claude Code's reader takes only a chooser's plain one-time Yes, but
Codex's (``codex.screen_prompt``) took the first option that says Yes, with no one-call
check. Codex's approval view offers ``Yes, and don't ask again for commands that start with
`<prefix>` (p)``, a Yes that approves this call AND every later one that starts the same
(measured on 0.162.1 and 0.167.0: the approval views in
``tests/fixtures/agent_screens/codex.json``). Codex draws it second, so the first Yes was the
plain one by luck of the order, never by a rule: an order Codex changes, or a view with no
``Yes, proceed``, gave the captain's yes a grant that lasts.

The yes is Codex's own approve key, ``y`` (the manager's ruling on CC2's review): Codex binds
it to the one-time ``Yes, proceed`` (codex-rs tui/src/keymap.rs:2004 and
bottom_pane/approval_overlay.rs:875 at rust-v0.167.0), so it approves this call alone, where a
digit picks whatever option the view drew at that number. And only on a view read whole from
its title down.

The screens here are those recorded views, as captured and MADE UP from them: the same rows
with their options reordered, dropped, relabelled or wrapped, every other row as recorded.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.types import ScreenPrompt, screen_of
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services.captain import actions
from tests import test_captain_actions as suite
from tests.test_captain_actions import Clock, Fleet, Pane, ok, refused

projects = suite.projects
alpha = suite.alpha
fleet_rec = suite.fleet_rec
clock = suite.clock

SCREENS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "agent_screens" / "codex.json").read_text("utf-8")
)


def _recorded(what: str) -> list[str]:
    rows: list[str] = next(shown["rows"] for shown in SCREENS["dialogs"] if shown["what"] == what)
    return list(rows)


APPROVAL = _recorded("an approval view")
NARROW = _recorded("an approval view in a 60x8 pane, its second option chosen")
SPACED = _recorded("0.167.0: an approval view, its rows a blank row apart")
IDLE: list[str] = list(next(s["rows"] for s in SCREENS["not_dialogs"] if s.get("ready")))

PROCEED = "Yes, proceed (y)"
GRANT = "Yes, and don't ask again for commands that start with `sleep 12` (p)"
NO = "No, and tell Codex what to do differently (esc)"
CHOSEN = "\u203a "
TITLE = "Would you like to run the following command?"


def _options(rows: list[str], *labels: str) -> list[str]:
    """``rows`` (APPROVAL's shape) with its options replaced by ``labels``, numbered from 1, the
    first chosen: every other row as recorded."""
    first = next(at for at, row in enumerate(rows) if row.startswith(f"{CHOSEN}1. "))
    footer = len(rows) - 1
    drawn = [
        f"{CHOSEN if number == 1 else '  '}{number}. {label}"
        for number, label in enumerate(labels, start=1)
    ]
    return [*rows[:first], *drawn, rows[footer]]


def _narrow_grant_first() -> list[str]:
    """NARROW, its wrapped grant moved to 1 (chosen) and its ``Yes, proceed`` to 2."""
    words, footer = NARROW[:2], NARROW[-1]
    grant = [row.replace(CHOSEN + "2. ", CHOSEN + "1. ") for row in NARROW[3:5]]
    assert grant[0].startswith(CHOSEN + "1. Yes, and don't ask again"), "the premise: wrapped"
    assert grant[1].startswith("     `"), "the premise: its command on the row under it"
    return [*words, *grant, "  2. " + PROCEED, footer]


def _untitled() -> list[str]:
    """APPROVAL with its title off the top of the screen, as a short pane leaves it."""
    assert APPROVAL[2].strip() == TITLE, "the premise: the title's row"
    return APPROVAL[3:]


READ = screen_of(get_adapter("codex")).screen_prompt


def _read(rows: list[str]) -> ScreenPrompt:
    assert READ is not None
    prompt = READ(rows)
    assert prompt is not None and prompt.shape == "chooser"
    return prompt


@pytest.mark.parametrize(
    ("rows", "yes", "said"),
    [
        (APPROVAL, "y", PROCEED),
        (NARROW, "y", PROCEED),
        (SPACED, "y", PROCEED),
        (_options(APPROVAL, GRANT, PROCEED, NO), "y", GRANT),
        (_options(APPROVAL, GRANT, NO), None, GRANT),
        (_narrow_grant_first(), "y", None),
        (_options(APPROVAL, "Yes, proceed…", NO), None, "Yes, proceed…"),
        (_options(APPROVAL, "Yes", NO), None, "Yes"),
        (_options(APPROVAL, "Yes, proceed (o)", GRANT, NO), None, "Yes, proceed (o)"),
        (_options(APPROVAL, PROCEED, GRANT.replace("(p)", "(y)"), NO), None, PROCEED),
        (_untitled(), None, PROCEED),
    ],
    ids=[
        "0.162.1-as-recorded", "0.162.1-60x8-as-recorded", "0.167.0-as-recorded",
        "the-grant-first", "only-the-grant", "the-wrapped-grant-first", "cut-off",
        "no-key-drawn", "another-approve-key", "y-on-the-grant-too", "the-title-off-the-screen",
    ],
)  # fmt: skip
def test_codexs_yes_is_its_approve_key_for_a_plain_one_time_yes_never_a_grant(
    rows: list[str], yes: str | None, said: str | None
) -> None:
    """The recorded views' yes is Codex's approve key ``y``, the key ``1. Yes, proceed (y)``
    draws, never a digit: with the grant drawn first it is still ``y``, which Codex binds to
    the one-time Yes. With the grant the only Yes there is no yes, and the view is still a
    question asked of the person (its first Yes as drawn, ``yes_option``, fleet's
    ``_asked_of_the_person``). A grant a narrow pane wraps onto the next row is read whole. No
    yes where ``y`` is not shown to be the one-time Yes's key: a label cut off by an ellipsis,
    one that draws no key or another key (an approve key bound elsewhere), a ``(y)`` drawn on
    another option too, or the view's title off the screen."""
    prompt = _read(rows)
    assert (prompt.yes_key, prompt.no_key) == (yes, "Escape")
    if said is not None:
        assert prompt.yes_option == said
    else:
        assert prompt.yes_option is not None
        assert prompt.yes_option.startswith("Yes, and don't ask again for commands that start")
        assert prompt.yes_option.endswith("(p)"), "its wrapped row joined"


def _under_the_command(rows: list[str], row: str) -> list[str]:
    """``rows`` with ``row`` drawn under its ``$ …`` row, as the next line of the command (Codex
    draws a command one row per line, in the dialog's own indent), every other row as
    recorded."""
    at = next(at for at, shown in enumerate(rows) if shown.lstrip().startswith("$ "))
    return [*rows[: at + 1], row, *rows[at + 1 :]]


@pytest.mark.parametrize(
    "row",
    ["  2. Yes", "  2. Yes, proceed (y)", "    2. Yes"],
    ids=["yes", "yes-proceed", "yes-under-the-command-text"],
)
@pytest.mark.parametrize(
    "rows", [APPROVAL, SPACED], ids=["0.162.1-as-recorded", "0.167.0-as-recorded"]
)
def test_codexs_options_are_read_from_option_1_down_never_from_the_rows_above_it(
    rows: list[str], row: str
) -> None:
    """CC2's review: the rows above option 1 are the dialog's words (its command among them),
    never options. Codex's reader reads options only from option 1 down, so each recorded
    view, with a command line shaped like an option above its options, keeps its yes, Codex's
    approve key, and its first Yes as drawn is still ``Yes, proceed (y)``."""
    prompt = _read(_under_the_command(rows, row))
    assert (prompt.yes_key, prompt.yes_option) == ("y", PROCEED)


def _drawn(*options: str) -> list[str]:
    """APPROVAL with its option rows replaced by ``options``, as given (digit and highlight
    included), every other row as recorded."""
    first = next(at for at, row in enumerate(APPROVAL) if row.startswith(f"{CHOSEN}1. "))
    return [*APPROVAL[:first], *options, APPROVAL[-1]]


@pytest.mark.parametrize(
    "options",
    [
        [f"{CHOSEN}1. {PROCEED}", f"  3. {NO}"],
        [f"{CHOSEN}1. {PROCEED}", f"  2. {GRANT}", f"  2. {NO}"],
        [f"{CHOSEN}1. {PROCEED}", f"  2. {GRANT}", f"  4. {NO}"],
        [f"{CHOSEN}1. {PROCEED}", f"{CHOSEN}2. {GRANT}", f"  3. {NO}"],
    ],
    ids=["a-digit-missing", "a-digit-twice", "a-digit-skipped-at-the-end", "two-chosen"],
)
def test_only_a_whole_run_of_options_with_one_chosen_has_a_yes(options: list[str]) -> None:
    """CC2's review: as Claude Code's chooser must (``claude_screen.prompt_showing``), Codex's
    options are a chooser to answer only when their digits run 1..n with exactly one chosen.
    Anything else is not read as one: no yes, ``press yes`` refuses and the person answers."""
    prompt = _read(_drawn(*options))
    assert (prompt.yes_key, prompt.no_key) == (None, "Escape")


@pytest.mark.parametrize("fake", ["Yes", "Yes, proceed (y)"])
@pytest.mark.parametrize("chosen_on", [1, 2])
def test_a_view_with_more_than_one_first_option_or_chosen_row_under_its_title_has_no_yes(
    chosen_on: int, fake: str
) -> None:
    """CC2's second review: read from its title down, a whole approval view has exactly one
    ``1.`` row and one chosen row. A view with more, here among the rows of a wrapped option,
    is not read as one: there is no yes, and the person answers it."""
    first = next(at for at, row in enumerate(APPROVAL) if row.startswith(f"{CHOSEN}1. "))
    one = f"{CHOSEN if chosen_on == 1 else '  '}1. {PROCEED}"
    two = f"{CHOSEN if chosen_on == 2 else '  '}2. Yes, and don't ask again for commands"
    wrapped = ["     that start with `echo", "     1. note", f"     {CHOSEN}2. {fake}"]
    prompt = _read([*APPROVAL[:first], one, two, *wrapped, APPROVAL[-1]])
    assert prompt.yes_key is None


@pytest.fixture
def codex_pane(alpha: ProjectInfo, fleet_rec: Fleet) -> Pane:
    """coder-1 on Codex, asking (``attention``), at its empty prompt until a test draws a view."""
    row = suite._row(alpha, "coder-1", "coder", "%1").model_copy(update={"agent": "codex"})
    with store_session() as store:
        store.upsert_fleet_agent(row)
    shown = Pane(command="codex", screen=list(IDLE))
    fleet_rec.panes["%1"] = shown
    fleet_rec.states["coder-1"] = "attention"
    return shown


def test_the_captains_yes_refuses_a_codex_view_whose_only_yes_is_a_grant(
    codex_pane: Pane, clock: Clock
) -> None:
    """``press yes`` at a view whose only Yes is ``Yes, and don't ask again …`` sends nothing
    and says why in the owner's words (no command, R13): the grant is the owner's to choose."""
    codex_pane.screen = _options(APPROVAL, GRANT, NO)
    message = refused(lambda: actions.press("alpha", "coder-1", "yes"))
    assert message.startswith("refused: the prompt on coder-1 has no plain one-time Yes")
    assert actions.MORE_THAN_THIS_CALL in message
    # The view's own question is quoted as Codex draws it ("Reason: reach the aisquare board").
    said = message.replace(_read(codex_pane.screen).question, "")
    assert "rlx " not in said and "aisquare " not in said, "no command (R13)"
    assert codex_pane.keys == []


def test_the_captains_yes_presses_codexs_approve_key_even_with_the_grant_drawn_first(
    codex_pane: Pane, clock: Clock
) -> None:
    """The control: with the grant drawn first, ``press yes`` sends Codex's approve key ``y``
    (never a digit, which picks whatever option the view drew there), and the view read back
    gone is an answer."""
    codex_pane.screen = _options(APPROVAL, GRANT, PROCEED, NO)
    codex_pane.answers = {"y": list(IDLE)}
    result = ok(actions.press("alpha", "coder-1", "yes"))
    assert (result["sent"], result["answered"]) == ("y", True)
    assert codex_pane.keys == [("y",)]


#: Options Codex draws only on its other approval views, as drawn, their keys included
#: (approval_overlay.rs at rust-v0.167.0: a network host's exec_options, permissions_options,
#: elicitation_options; a form's accept from 0.174.0), and a label a narrow pane cut off.
OTHER_VIEWS = [
    "Yes, just this once (y)",
    "Yes, and allow this host for this conversation (a)",
    "Yes, and allow this host in the future (p)",
    "No, and block this host in the future (d)",
    "Yes, grant these permissions for this turn (y)",
    "Yes, grant for this turn with strict auto review (r)",
    "Yes, grant these permissions for this session (a)",
    "No, continue without permissions (d)",
    "Yes, provide the requested info (y)",
    "Accept without optional fields (y)",
    "No, but continue without it (d)",
    "Cancel this request (esc)",
    "No, and tell Codex what to do differ…",
]


@pytest.mark.parametrize("label", OTHER_VIEWS)
def test_a_view_showing_an_option_codex_draws_only_on_its_other_views_has_no_yes(
    label: str,
) -> None:
    """CC2's third review: Codex's approve key answers a run, send or edit view with its
    one-time ``Yes, proceed``, but a permissions, network or form view otherwise. So a view
    has a yes only when every option it shows is one Codex draws on a run, send or edit view;
    with any other, or a label cut off, there is no yes and the person answers it."""
    prompt = _read(_options(APPROVAL, PROCEED, label, NO))
    assert (prompt.yes_key, prompt.yes_option) == (None, PROCEED)


def test_a_permissions_views_options_under_a_run_views_rows_have_no_yes() -> None:
    """CC2's third review: a permissions view's options 2 to 4, its 4 chosen, under rows that
    read as a run view's title and first option, are not a run view's options: no yes."""
    prompt = _read(
        _drawn(
            f"  1. {PROCEED}",
            "  2. Yes, grant for this turn with strict auto review (r)",
            "  3. Yes, grant these permissions for this session (a)",
            f"{CHOSEN}4. No, continue without permissions (d)",
        )
    )
    assert prompt.yes_key is None


def _titled(title: str, *labels: str) -> list[str]:
    """APPROVAL with its title row replaced by ``title`` and its options by ``labels``."""
    rows = _options(APPROVAL, *labels)
    at = rows.index(f"  {TITLE}")
    return [*rows[:at], f"  {title}", *rows[at + 1 :]]


@pytest.mark.parametrize(
    "rows",
    [
        _options(
            APPROVAL,
            PROCEED,
            GRANT,
            "Yes, and don't ask again for this command in this session (a)",
            "No, continue without running it (d)",
            NO,
        ),
        _options(APPROVAL, PROCEED, "Yes, and allow these permissions for this session (a)", NO),
        _titled(
            "Would you like to make the following edits?",
            PROCEED,
            "Yes, and don't ask again for these files (a)",
            NO,
        ),
        _titled("Would you like to send input to the existing terminal?", PROCEED, NO),
        _titled("Would you like to send input to terminal 4?", PROCEED, NO),
    ],
    ids=["a-command-every-option", "a-command-more-permissions", "an-edit", "input", "input-4"],
)
def test_every_option_codex_draws_on_a_run_send_or_edit_view_keeps_its_yes(
    rows: list[str],
) -> None:
    """The control: a command's view with every option Codex draws on one, an edit's and a
    terminal input's, each read whole, keep their yes, Codex's approve key."""
    prompt = _read(rows)
    assert (prompt.yes_key, prompt.yes_option) == ("y", PROCEED)
