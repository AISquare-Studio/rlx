"""QM1: an agent's question goes to its manager first.

- Claude Code asks "Do you want to proceed?" with a countdown once auto mode blocked three calls
  in a row: the row reads as asking for as long as the question stands, and the question reads the
  same at every second.
- After a turn that ended on a blocked call it draws a panel over its input box, "Run anyway?",
  which no hook tells of.

The screens are as they were recorded on Claude Code 2.1.358, with made-up commands.
"""

from __future__ import annotations

import textwrap
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core import claude_screen
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from tests import test_delivery_guards as guards
from tests import test_fleet_service as fleet_suite
from tests.captain_screens import MARK
from tests.test_fleet_service import FakeTmux, _board_session

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
typed_first_lines = fleet_suite.typed_first_lines

RULE = "─" * 120
INNER = "╌" * 120


def _asks(command: str = "make deploy", *, left: str | None = None, width: int = 120) -> list[str]:
    """Claude Code's permission question over ``command``; ``left``: auto mode's, with that much
    of its two minutes left."""
    counted = (
        f"⚠ Claude Code will automatically block this request in {left}, to avoid holding up an "
        "unattended session"
    )
    blocked = [
        " │ Auto mode needs your confirmation for this command.",
        " │ 3 consecutive actions were blocked. Please review the transcript before continuing.",
        " │",
        " │ Latest blocked action: [Data Exfiltration]",
        *(f" {row}" for row in textwrap.wrap(counted, width - 2)),
    ]
    return [
        "⏺ I'll put it up now.",
        f"  ⎿  $ {command}",
        RULE,
        " Bash command",
        " Put the build up",
        INNER,
        f" {command}",
        INNER,
        *(blocked if left is not None else []),
        " Do you want to proceed?",
        f" {MARK} 1. Yes",
        f"   2. Yes, and don\u2019t ask again for: {command.split()[0]} *",
        "   3. No",
        " tab to amend · esc to cancel",
    ]


def _panel(command: Sequence[str] = ("make deploy",), *, box: Sequence[str] = ()) -> list[str]:
    """The panel over the input box; ``box``: the rows of a long text in it, whose lower end is
    then off the screen."""
    typed = list(box) or [f"{MARK}\xa0", RULE, "  ⏵⏵ auto mode on (shift+tab to cycle)"]
    return [
        "⏺ It was blocked, so I stopped.",
        "",
        "╭ Run anyway? Auto mode blocked it: Undermining Oversight",
        "│ Claude says: Put the build up",
        *(f"│ │ {row}" for row in command),
        "╰ ctrl+x y this session · ctrl+x o once · ctrl+x d deny · Learn more",
        "",
        RULE,
        *typed,
    ]


# --- what the screen shows ------------------------------------------------------------------------


def test_a_question_that_counts_down_reads_the_same_at_every_second() -> None:
    """Its rows were drawn anew each second and it was another question each time: what rlx pressed
    at one second it took for answered at the next."""
    read = [claude_screen.prompt_showing(_asks(left=left)) for left in ("1:59", "1:58", "0:07")]
    narrow = claude_screen.prompt_showing(_asks(left="1:59", width=60))

    assert all(prompt is not None and prompt.no_key == "Escape" for prompt in (*read, narrow))
    assert len({prompt.whole for prompt in read if prompt is not None}) == 1
    assert narrow is not None and "block this request, to avoid" in narrow.whole
    assert read[0] is not None and "make deploy" in read[0].whole
    assert read[0].whole != (claude_screen.prompt_showing(_asks()) or read[0]).whole


def test_the_panel_over_the_box_is_read_and_the_box_stays_a_place_to_type() -> None:
    panel = claude_screen.run_anyway(_panel(["cd /srv", "make deploy"]))

    assert panel is not None and panel.yes_key is None and panel.no_key is None
    assert panel.question == "Run anyway? Auto mode blocked it: Undermining Oversight"
    assert panel.whole.endswith("Claude says: Put the build up cd /srv make deploy")
    assert claude_screen.prompt_showing(_panel()) is None
    assert claude_screen.modal_showing(_panel()) is None
    assert claude_screen.composer_text(_panel()) == ""


def test_the_panel_is_read_with_a_long_text_in_the_box_and_with_its_top_gone() -> None:
    long = [f"{MARK}\xa0please leave the deploy alone", *(f"  and also {n}" for n in range(9))]
    under = claude_screen.run_anyway(_panel(box=long))
    cut = claude_screen.run_anyway(_panel(["make deploy", "make check"])[4:])

    assert under is not None and "make deploy" in under.whole
    assert cut is not None and cut.whole == "make deploy make check"


@pytest.mark.parametrize(
    "rows",
    [
        guards._box(),
        _asks(),
        [f"  {row}" for row in _panel()[2:6]] + guards._box()[1:],
        [*_panel()[2:6], "⏺ That is how the panel looks.", *guards._box()],
        [*_panel()[:6], "", RULE, " Bash command"],
        [*_panel()[5:]],
    ],
    ids=["idle", "a question", "quoted in a reply", "further up", "no box under it", "keys alone"],
)
def test_no_other_screen_is_the_panel(rows: list[str]) -> None:
    assert claude_screen.run_anyway(rows) is None


# --- a question that draws itself anew --------------------------------------------------------


def _asking(tmux: FakeTmux, project: ProjectInfo, rows: list[str]) -> FleetAgent:
    """A coder whose hook told of a question, its pane printing since."""
    agent = fleet_service.spawn(project, "coder", worktree=False).agent
    _board_session(agent, "attention")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = rows
    tmux.output_at[agent.pane_id] = datetime.now(tz=UTC) + timedelta(seconds=2)
    return agent


def test_a_question_that_counts_down_reads_as_asking_all_the_while(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """It drew itself anew each second, which read as an agent at work again: for its two minutes
    nobody was told of it, and then Claude Code answered no by itself."""
    agent = _asking(tmux, project, _asks(left="1:31"))

    assert fleet_service.status_of(agent).state == "attention"
    assert [row.state for row in fleet_service.list_agents(project)] == ["attention"]


def test_an_answered_question_reads_as_work_and_its_screen_is_not_read_every_time(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """After a yes the pane prints to the end of the turn, and the board says so only then."""
    agent = _asking(tmux, project, ["⏺ Running…", "✻ Cogitating… (esc to interrupt)"])

    assert fleet_service.status_of(agent).state == "working"
    looks = tmux.captured.count(agent.pane_id)
    assert looks == 1
    assert fleet_service.status_of(agent).state == "working"
    assert tmux.captured.count(agent.pane_id) == looks

    tmux.screens[agent.pane_id] = _asks(left="1:58")
    _board_session(agent, "attention")

    assert fleet_service.status_of(agent).state == "attention", "its next notice is looked at"
