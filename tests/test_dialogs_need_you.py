"""A dialog that holds an agent before or outside a turn needs the person: each takes one row
on the board's needs-you lane that says the one thing to do, counts in the 🔔, and rings the
bell once when it starts (0.10.3's RA8 and RA9, the needs-you audit's B2-B3 (d) and (e)).

The owner's relax principle (#6683, #7005): the bell and the lane flag only when rlx itself
failed and a person has to act. Before its first hook, an agent can stop at Claude Code's
folder-trust question, at its first-run Security notes, or at a Codex dialog of its own; a
spawn's first message can be left untaken (``unsent``); and Claude Code can put up a dialog
its screen reader does not know (its "Teach auto mode about your environment?", #6420). rlx
cannot answer any of them, and never presses a key in one. The fleet already read each as
``attention`` with a detail (``fleet._with_trust_prompts``, ``fleet._with_first_prompts``;
RA9's in ``fleet._derive``), and the lane said "waits for you in its pane" of every one. Now
the needs model words each (``needs.waiting_said``), in plain words and no command (R13), and
the lane draws them.

Driven in the real shell over scripted fleet rows, whose details are the fleet's own
(``fleet.trust_prompt_detail``, ``fleet.unsent_detail``…), as the bell's suite drives it
(``tests/test_the_bell_says_what_needs_you.py``). That the fleet reads RA9's dialog off a real
screen, and that nothing types into it, is ``tests/test_unknown_dialogs_are_dialogs.py``.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len
from textual.pilot import Pilot

from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.board_parts import LANE_ROWS, LaneRow
from aisquare.cli.ui.sidebar import CardChips
from aisquare.core.agent_adapters import claude_screen
from aisquare.models import FleetAgentStatus, ProjectInfo, TeamSession
from aisquare.services import fleet as fleet_service
from aisquare.services import needs
from tests.test_the_bell_says_what_needs_you import _alpha_board, _alphas_board
from tests.test_ui_shell import (
    Script,
    card_for,
    composited_text,
    drive,
    fleet_app,
    refreshed,
    seed,
    settle,
    shown,
    status,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script


@pytest.fixture
def now() -> datetime:
    """This test's time, read as it starts, never this file's import (task #21): a suite can
    run long after it collected the file, and the board reads the real clock."""
    return datetime.now(UTC).replace(microsecond=0)


def test_this_file_keeps_no_time_of_its_own_import() -> None:
    """Every case takes its time from :func:`now`: a time held from the import goes stale as a
    long suite runs."""
    held = [
        name for name, value in vars(sys.modules[__name__]).items() if isinstance(value, datetime)
    ]
    assert held == []


@pytest.fixture
def alpha(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, now: datetime) -> ProjectInfo:
    """Alpha beside beta. Alpha's board holds five coders' sessions, each ``waiting`` as a
    start stores it; which of them the fleet reads held at a dialog is each test's script."""
    project, _beta = seed(tmp_path, ("prj_alpha", "alpha", None), ("prj_beta", "beta", None))
    sessions = [
        TeamSession(
            id=f"ses_coder-{n}",
            project_id=project.id,
            role="coder",
            label=f"coder-{n}",
            state="waiting",
            started_at=now - timedelta(minutes=10),
            last_seen_at=now - timedelta(minutes=1),
        )
        for n in range(1, 6)
    ]
    _alpha_board(monkeypatch, sessions, [], [])
    return project


# --- each dialog, as the fleet derives it ------------------------------------------------------


def _row(label: str, *, held: str | None = None, project: ProjectInfo | None = None) -> Any:
    """``label``'s fleet row: ``working`` (``held`` ``None``), or ``attention`` held at the
    dialog :data:`HELD` names ``held``, with the detail and first-message state the fleet
    gives it there."""
    minute = int(label.rsplit("-", 1)[1])
    row = status("prj_alpha", label, "coder", "working", minute=minute)
    agent = row.agent.model_copy(update={"session_id": f"ses_{label}"})
    if held is None:
        return row.model_copy(update={"agent": agent})
    detail, first_prompt = HELD[held](project, label)
    agent = agent.model_copy(update={"first_prompt": first_prompt})
    return row.model_copy(update={"agent": agent, "state": "attention", "detail": detail})


def _trust(_project: ProjectInfo | None, _label: str) -> tuple[str, str | None]:
    return fleet_service.trust_prompt_detail(Path("/w")), "pending"


def _notes(_project: ProjectInfo | None, _label: str) -> tuple[str, str | None]:
    return fleet_service.SECURITY_NOTES_DETAIL, "pending"


def _codex(_project: ProjectInfo | None, _label: str) -> tuple[str, str | None]:
    words = "Hooks need review 8 hooks are new or changed."
    return f"{fleet_service.AT_A_DIALOG}: {words}", None


def _unsent(project: ProjectInfo | None, label: str) -> tuple[str, str | None]:
    assert project is not None
    return fleet_service.unsent_detail(project, label), "unsent"


def _teach(_project: ProjectInfo | None, _label: str) -> tuple[str, str | None]:
    return fleet_service.unread_dialog_detail(claude_screen.TEACH_AUTO_MODE_SAID), None


def _unknown(_project: ProjectInfo | None, _label: str) -> tuple[str, str | None]:
    return fleet_service.unread_dialog_detail(claude_screen.UNKNOWN_DIALOG_SAID), None


HELD = {
    "folder-trust": _trust,
    "security-notes": _notes,
    "codex-dialog": _codex,
    "unsent": _unsent,
    "unknown-dialog": _unknown,
    "teach-auto-mode": _teach,
}
"""Each dialog by its case id: the detail the fleet derives at it, and the row's first-message
state there (``FleetAgent.first_prompt``)."""

SAID = {
    "folder-trust": "{} asks for folder trust: open it to answer",
    "security-notes": "{} shows Security notes: open it to go on",
    "codex-dialog": "{} is at a dialog: open it to answer",
    "unsent": "{} missed its message: open it to resend",
    "unknown-dialog": "{} is at a dialog rlx doesn't know: open it",
    "teach-auto-mode": "{} asks to teach auto mode: open it",
}
"""What the lane's row says of each, the label in its place."""


def _lane(panel: BoardPanel) -> list[str]:
    return [shown(row) for row in panel.query(LaneRow) if row.display]


def _chips(pilot: Pilot[None]) -> str:
    return shown(card_for(fleet_app(pilot), "prj_alpha").query_one(CardChips))


async def _again(pilot: Pilot[None], panel: BoardPanel) -> None:
    """One more frame, as the two-second timer reads it, and the board's tick after it."""
    app = fleet_app(pilot)
    await refreshed(app)
    panel.refresh_data()
    await settle(app)


@pytest.mark.parametrize("held", sorted(HELD))
def test_a_dialog_before_or_outside_a_turn_takes_one_lane_row_and_rings_once_per_flip(
    alpha: ProjectInfo, script: Script, held: str
) -> None:
    """``coder-1`` is working; then the fleet reads it held at the dialog: one lane row, saying
    what holds it and the one thing to do, a 🔔 on alpha's card, and one bell. The frames after
    it, the dialog still up, ring no more. Once it moves on (answered in its pane), the row and
    the 🔔 go, and nothing rings; held again later, it rings once more."""
    script["prj_alpha"] = [_row("coder-1")]

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        bells: list[str] = []
        app.bell = lambda: bells.append("rung")  # type: ignore[method-assign]
        panel = await _alphas_board(pilot)
        seen: dict[str, Any] = {"before": (_lane(panel), _chips(pilot), list(bells))}
        script["prj_alpha"] = [_row("coder-1", held=held, project=alpha)]
        await _again(pilot, panel)
        seen["held"] = (_lane(panel), _chips(pilot), list(bells))
        await _again(pilot, panel)
        await _again(pilot, panel)
        seen["still"] = (_lane(panel), _chips(pilot), list(bells))
        script["prj_alpha"] = [_row("coder-1")]
        await _again(pilot, panel)
        seen["moved on"] = (_lane(panel), _chips(pilot), list(bells))
        script["prj_alpha"] = [_row("coder-1", held=held, project=alpha)]
        await _again(pilot, panel)
        seen["again"] = list(bells)
        return seen

    seen = drive(go)
    lane, chips, bells = seen["before"]
    assert lane == [] and "🔔" not in chips and bells == [], seen["before"]
    lane, chips, bells = seen["held"]
    assert lane == [f"1  🔔 {SAID[held].format('coder-1')}   selects it"], lane
    assert "🔔1" in chips.split(), chips
    assert bells == ["rung"], "one bell for the one flip"
    assert seen["still"] == seen["held"], "the dialog stands: no second bell, no second row"
    lane, chips, bells = seen["moved on"]
    assert lane == [] and "🔔" not in chips and bells == ["rung"], seen["moved on"]
    assert seen["again"] == ["rung", "rung"], "a second flip rings once more"


# --- the words, at 60 and 100 columns ------------------------------------------------------------


@pytest.mark.parametrize("group", [0, 1], ids=["first-rows", "the-rest"])
@pytest.mark.parametrize("size", [(100, 30), (60, 24)], ids=["100x30", "60x24"])
def test_the_rows_say_the_one_thing_to_do_and_fit_the_lane(
    alpha: ProjectInfo, script: Script, size: tuple[int, int], group: int
) -> None:
    """Every case on the lane, as many at once as it shows rows (``LANE_ROWS``), in the rows'
    order, as drawn: at 100 columns (67 cells)
    each row whole, its key's words too; at 60 (58 cells) each sentence whole, what holds the
    agent and the one thing to do, and only the key's dim words may be cut, or left out (as
    #766's fit does, where no word of them fits)."""
    cases = sorted(HELD)[group * LANE_ROWS : (group + 1) * LANE_ROWS]
    assert cases, "a group with no case"
    script["prj_alpha"] = [
        _row(f"coder-{n}", held=held, project=alpha) for n, held in enumerate(cases, start=1)
    ]

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        rows = [row for row in panel.query(LaneRow) if row.display]
        return {
            "drawn": [composited_text(app, row).rstrip() for row in rows],
            "cells": [row.region.width for row in rows],
        }

    seen = drive(go, size=size)
    whole = [
        f"{n}  🔔 {SAID[held].format(f'coder-{n}')}   selects it"
        for n, held in enumerate(cases, start=1)
    ]
    if size[0] == 100:
        assert seen["drawn"] == whole, seen
        return
    width = seen["cells"][0]
    assert width == 58, "the lane at 60 columns, as measured"
    assert len(seen["drawn"]) == len(whole), seen
    for drawn, row in zip(seen["drawn"], whole, strict=True):
        sentence = row.split("   ")[0]
        assert cell_len(drawn) <= width, (drawn, width)
        assert drawn.startswith(sentence), "what holds it and what to do, whole"
        key = drawn.removeprefix(sentence)
        assert key in (row.removeprefix(sentence), "") or key.endswith("…"), drawn


@pytest.mark.parametrize("held", sorted(HELD))
def test_the_words_name_no_command_and_fit_for_a_label_of_ten(held: str) -> None:
    """R13: the row says what to do in plain words, never a command (the detail it is read
    from names ``rlx fleet tell …`` on the command line). Whole at 60 columns for a label of up
    to 10 characters (52 cells after the row's number and glyph), and whole with its key at 100
    for ``coder-1``."""
    project = ProjectInfo(id="prj_alpha", root=Path("/w"))
    for label in ("coder-1", "reviewer-1"):
        row = _row(label, held=held, project=project)
        assert needs.agent_need(row) == needs.WAITING
        said = needs.agent_said(row, needs.WAITING)
        assert said == SAID[held].format(label), said
        assert "`" not in said and "fleet" not in said and "restart" not in said, said
        assert cell_len(said) <= 52, (label, cell_len(said))
        if label == "coder-1":
            assert 6 + cell_len(said) + cell_len("   selects it") <= 67, said


@pytest.mark.parametrize(
    ("asking", "said"),
    [
        (claude_screen.TEACH_AUTO_MODE_SAID, "coder-1 asks to teach auto mode: open it"),
        (claude_screen.UNKNOWN_DIALOG_SAID, "coder-1 is at a dialog rlx doesn't know: open it"),
        ("a numbered choice", "coder-1 is at a dialog: open it to answer"),
        ("a dialog waiting for Enter or Esc", "coder-1 is at a dialog: open it to answer"),
    ],
    ids=["teach-auto-mode", "a-boxed-chooser", "a-numbered-choice", "an-enter-or-esc-dialog"],
)
def test_rlx_says_it_doesn_t_know_only_the_dialog_it_reads_by_its_box(
    asking: str, said: str
) -> None:
    """Review of #774, NIT 3: a dialog no hook reported is said by what the screen reader read.
    Claude Code's auto-mode setup says what it asks; a dialog the reader names before the first
    hook (``fleet._start_dialog``) is said as a Codex dialog is; only the chooser it reads by
    its box alone is one "rlx doesn't know"."""
    project = ProjectInfo(id="prj_alpha", root=Path("/w"))
    row = _row("coder-1", held="unknown-dialog", project=project)
    status = row.model_copy(update={"detail": fleet_service.unread_dialog_detail(asking)})
    assert needs.agent_said(status, needs.WAITING) == said


def test_a_first_message_left_behind_the_security_notes_says_the_notes(
    alpha: ProjectInfo,
) -> None:
    """An ``unsent`` first message waiting behind Claude Code's first-run Security notes
    (``fleet._with_first_prompts``): their one key is what unblocks it, so the row says the
    notes, not the message. An agent at a permission prompt keeps the words it had."""
    row = _row("coder-1", held="unsent", project=alpha)
    behind = row.model_copy(update={"detail": fleet_service.SECURITY_NOTES_DETAIL})
    assert needs.waiting_said(behind) == SAID["security-notes"].format("coder-1")
    asked = _row("coder-1").model_copy(update={"state": "attention"})
    assert needs.waiting_said(asked) == "coder-1 waits for you in its pane"


def test_board_w_draws_the_row_and_its_pick_says_what_to_do(
    alpha: ProjectInfo, script: Script
) -> None:
    """``board -w`` hosts the same panel (``standalone``), its fleet rows read by its app: the
    same row, its key "shows it", and the pick shows the row's words where asq selects the
    agent."""
    from tests.test_the_bell_says_what_needs_you import _board_w

    script["prj_alpha"] = [_row("coder-1", held="unsent", project=alpha)]
    lane, detail = _board_w(alpha)
    said = SAID["unsent"].format("coder-1")
    assert lane == [f"1  🔔 {said}   shows it"], lane
    assert detail.splitlines()[0] == f"🔔 {said}", detail


def test_the_lane_reads_the_same_rows_the_sidebar_counts(
    alpha: ProjectInfo, script: Script
) -> None:
    """One model (RA1, RA2): the lane's rows are the needs the sidebar's 🔔 counts, each held
    agent once, whatever holds it."""
    script["prj_alpha"] = [
        _row("coder-1", held="folder-trust", project=alpha),
        _row("coder-2"),
        _row("coder-3", held="unknown-dialog", project=alpha),
    ]

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        panel = await _alphas_board(pilot)
        return {"lane": _lane(panel), "chips": _chips(pilot)}

    seen = drive(go)
    assert [row.split("   ")[0] for row in seen["lane"]] == [
        f"1  🔔 {SAID['folder-trust'].format('coder-1')}",
        f"2  🔔 {SAID['unknown-dialog'].format('coder-3')}",
    ], seen["lane"]
    assert "🔔2" in seen["chips"].split(), seen["chips"]
    rows: list[FleetAgentStatus] = script["prj_alpha"]
    assert [need.subject for need in needs.agent_needs(rows)] == ["coder-1", "coder-3"]
