"""A dialog that holds an agent before or outside a turn needs the person: each takes one row
on the board's needs-you lane that says the one thing to do, puts the needs-you mark (●) on its
card, and rings the bell once when it starts (0.10.3's RA8 and RA9, the needs-you audit's
B2-B3 (d) and (e)).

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
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len
from textual.pilot import Pilot

from aisquare.cli.ui import spawn as spawn_ui
from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.board_parts import LABEL_MIN, LANE_ROWS, LaneRow
from aisquare.cli.ui.sidebar import CardChips
from aisquare.core.agent_adapters import claude_screen
from aisquare.models import FleetAgentStatus, ProjectInfo, TeamSession
from aisquare.services import fleet as fleet_service
from aisquare.services import held_wakes, needs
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


def _unseen(project: ProjectInfo | None, label: str) -> tuple[str, str | None]:
    assert project is not None
    return fleet_service.unseen_detail(project, label, "Some Agent"), "unsent"


def _teach(_project: ProjectInfo | None, _label: str) -> tuple[str, str | None]:
    return fleet_service.unread_dialog_detail(claude_screen.TEACH_AUTO_MODE_SAID), None


def _unknown(_project: ProjectInfo | None, _label: str) -> tuple[str, str | None]:
    return fleet_service.unread_dialog_detail(claude_screen.UNKNOWN_DIALOG_SAID), None


def _held_by(why: str) -> Callable[[ProjectInfo | None, str], tuple[str, str | None]]:
    return lambda _project, _label: (f"{held_wakes.CANT_BE_WOKEN}: {why}", None)


HELD = {
    "folder-trust": _trust,
    "security-notes": _notes,
    "codex-dialog": _codex,
    "unsent": _unsent,
    "unseen": _unseen,
    "unknown-dialog": _unknown,
    "teach-auto-mode": _teach,
    "held-draft": _held_by(held_wakes.A_DRAFT),
    "held-survey": _held_by(claude_screen.RATING_SAID),
    "held-dialog": _held_by("a dialog waiting for Enter or Esc"),
    "held-unseen": _held_by(held_wakes.NO_ANSWER),
    "held-hour": _held_by(held_wakes.THE_HOUR),
}
"""Each dialog by its case id: the detail the fleet derives at it, and the row's first-message
state there (``FleetAgent.first_prompt``)."""

SAID = {
    "folder-trust": "{} asks for folder trust: open it to answer",
    "security-notes": "{} shows Security notes: open it to go on",
    "codex-dialog": "{} is at a dialog: open it to answer",
    "unsent": "{} missed its message: open it to resend",
    "unseen": "{} didn't load rlx's plugin: open it",
    "unknown-dialog": "{} is at a dialog rlx doesn't know: open it",
    "teach-auto-mode": "{} asks to teach auto mode: open it",
    "held-draft": "{} can't be woken, a draft is there: open it",
    "held-survey": "{} can't be woken, a survey is up: open it",
    "held-dialog": "{} can't be woken, a dialog is up: open it",
    "held-unseen": "{} can't be woken, it takes no text: open it",
    "held-hour": "{} can't be woken, no wakes left: open it",
}
"""What the lane's row says of each, the label in its place."""
SHORT = {
    "folder-trust": "{} asks for trust: open it",
    "security-notes": "{} has notes to read: open it",
    "codex-dialog": "{} is at a dialog: open it",
    "unsent": "{} missed a message: open it",
    "unseen": "{} isn't seen by rlx: open it",
    "unknown-dialog": "{} is at a dialog: open it",
    "teach-auto-mode": "{} is at a dialog: open it",
    "held-draft": "{} can't be woken: open it",
    "held-survey": "{} can't be woken: open it",
    "held-dialog": "{} can't be woken: open it",
    "held-unseen": "{} can't be woken: open it",
    "held-hour": "{} can't be woken: open it",
}
"""Each case's short form (``needs.short_said``), which the lane says where a name of
``LABEL_MIN`` cells leaves no room for the whole sentence (asq at 70-80 columns, #766)."""
LANES = {"100x30": 67, "80x24": 47, "70x24": 38, "60x24": 58}
"""The lane's width in cells at each size, as #766 measured it."""
SHORTENED = {
    100: set(),
    60: set(),
    80: {"folder-trust", "security-notes", "unsent", "unknown-dialog"}
    | {held for held in HELD if held.startswith("held-")},
    70: set(HELD),
}
"""The cases each size says in short, whatever the name: only those whose sentence cannot
fit beside a name of ``LABEL_MIN`` cells."""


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
    what holds it and the one thing to do, the ● on alpha's card, and one bell. The frames after
    it, the dialog still up, ring no more. Once it moves on (answered in its pane), the row and
    the ● go, and nothing rings; held again later, it rings once more."""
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
    assert lane == [] and "●" not in chips and bells == [], seen["before"]
    lane, chips, bells = seen["held"]
    assert lane == [f"1  ● {SAID[held].format('coder-1')}"], lane
    assert "●" in chips.split(), chips
    assert bells == ["rung"], "one bell for the one flip"
    assert seen["still"] == seen["held"], "the dialog stands: no second bell, no second row"
    lane, chips, bells = seen["moved on"]
    assert lane == [] and "●" not in chips and bells == ["rung"], seen["moved on"]
    assert seen["again"] == ["rung", "rung"], "a second flip rings once more"


def test_an_agent_first_seen_held_rings_once_and_one_held_when_asq_opens_rings_nothing(
    alpha: ProjectInfo, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RA9b (the tester of #774, NIT 5; ruled: it rings once, as any new need does). coder-1 is
    at its folder trust when asq opens: its row and the ●, and no bell (the person just opened
    asq). coder-2 is spawned since asq opened, and its first frame finds it at its folder trust:
    it got its row and the ● but rang nothing. Now it rings once, and the frames after it ring
    no more."""
    from aisquare.cli.ui.app import FleetApp

    bells: list[str] = []
    monkeypatch.setattr(FleetApp, "bell", lambda _app: bells.append("rung"))
    one = _row("coder-1", held="folder-trust", project=alpha)
    script["prj_alpha"] = [one]

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        panel = await _alphas_board(pilot)
        seen: dict[str, Any] = {"opened": (_lane(panel), list(bells))}
        two = _spawned_now(_row("coder-2", held="folder-trust", project=alpha))
        script["prj_alpha"] = [one, two]
        await _again(pilot, panel)
        seen["spawned"] = (_lane(panel), list(bells))
        await _again(pilot, panel)
        await _again(pilot, panel)
        seen["still"] = list(bells)
        return seen

    seen = drive(go)
    lane, bells_then = seen["opened"]
    assert lane == [f"1  ● {SAID['folder-trust'].format('coder-1')}"], lane
    assert bells_then == [], "asq's first frame rings nothing"
    lane, bells_then = seen["spawned"]
    assert any(SAID["folder-trust"].format("coder-2") in row for row in lane), lane
    assert bells_then == ["rung"], "coder-2, first seen held: one bell"
    assert seen["still"] == ["rung"], "once, not per frame"


def _spawned_now(row: FleetAgentStatus) -> FleetAgentStatus:
    """``row``, its agent spawned now (``FleetAgent.created_at``): since asq opened."""
    born = row.agent.model_copy(update={"created_at": datetime.now(UTC)})
    return row.model_copy(update={"agent": born})


def test_a_row_held_before_asq_could_read_it_rings_nothing_once_read(
    alpha: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RA9b, the tester of #805 (MINOR 2; ruled: the first-seen bell is a spawn's). coder-1 has
    been at its folder trust since before asq opened, and asq's first read of alpha fails (tmux
    did not answer). The next frame reads it: its row and the ●, and no bell, for nothing new
    arrived; the person opened asq on it. At 676af214 that frame rang once."""
    from aisquare.cli.ui.app import FleetApp
    from tests.fleet_fakes import list_agents_as

    bells: list[str] = []
    monkeypatch.setattr(FleetApp, "bell", lambda _app: bells.append("rung"))
    one = _row("coder-1", held="folder-trust", project=alpha)
    failing = {"on": True}

    def listed(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        if project.id != "prj_alpha":
            return []
        if failing["on"]:
            raise TimeoutError("tmux did not answer in 5 s")
        return [one]

    list_agents_as(monkeypatch, listed)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        panel = await _alphas_board(pilot)
        snapshot = fleet_app(pilot).snapshot
        seen: dict[str, Any] = {"opened": (_lane(panel), list(bells))}
        seen["unread"] = snapshot is not None and "prj_alpha" in snapshot.notices
        failing["on"] = False
        await _again(pilot, panel)
        seen["read"] = (_lane(panel), list(bells))
        await _again(pilot, panel)
        seen["still"] = list(bells)
        return seen

    seen = drive(go)
    assert seen["opened"] == ([], []), "alpha unread: no row, no bell"
    assert seen["unread"], "the premise: alpha's first read failed"
    lane, bells_then = seen["read"]
    assert lane == [f"1  ● {SAID['folder-trust'].format('coder-1')}"], lane
    assert bells_then == [], "first seen held, not spawned since: no bell"
    assert seen["still"] == [], "nor after"


# --- the words, at 60 to 100 columns ------------------------------------------------------------


@pytest.mark.parametrize("group", [0, 1], ids=["first-rows", "the-rest"])
@pytest.mark.parametrize("name", ["coder-{}", "coder-plucky-ibex-mend-{}"], ids=["7", "24"])
@pytest.mark.parametrize(
    "size", [(100, 30), (80, 24), (70, 24), (60, 24)], ids=["100x30", "80x24", "70x24", "60x24"]
)
def test_the_rows_say_the_one_thing_to_do_and_fit_the_lane(
    alpha: ProjectInfo, script: Script, size: tuple[int, int], name: str, group: int
) -> None:
    """Every case on the lane, as many at once as it shows rows (``LANE_ROWS``), in the rows'
    order, as drawn: at 100 columns (67 cells) each row whole; at 60 (58 cells) each sentence
    whole, what holds the agent and the one thing to do. No row says what its key does: the
    lane's heading says it once (BF8).
    At 80 and 70 columns (asq's sidebar shown: 47 and 38 cells) the one thing to do stays
    whole too: where a name of ``LABEL_MIN`` cells leaves no room for the sentence, the row
    says its short form (:data:`SHORT`), and the name is cut in its middle to fit. With a
    name of ``LABEL_MAX`` characters (``coder-plucky-ibex-mend-1``) the same holds at every
    size: the name is cut in its middle, never what to do (the tester's MINOR 2 on #774)."""
    cases = sorted(HELD)[group * LANE_ROWS : (group + 1) * LANE_ROWS]
    assert cases, "a group with no case"
    labels = [name.format(n) for n in range(1, len(cases) + 1)]
    assert {len(label) for label in labels} <= {7, spawn_ui.LABEL_MAX}
    script["prj_alpha"] = [
        _row(label, held=held, project=alpha) for label, held in zip(labels, cases, strict=True)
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
        f"{n}  ● {SAID[held].format(label)}"
        for n, (label, held) in enumerate(zip(labels, cases, strict=True), start=1)
    ]
    if size[0] == 100 and name == "coder-{}":
        assert seen["drawn"] == whole, seen
    width = seen["cells"][0]
    assert width == LANES[f"{size[0]}x{size[1]}"], "the lane's width, as measured"
    assert len(seen["drawn"]) == len(whole), seen
    shortened = []
    for n, (drawn, held) in enumerate(zip(seen["drawn"], cases, strict=True), 1):
        label, lead = labels[n - 1], f"{n}  ● "
        said = SAID[held].format(label)
        words = said
        if cell_len(lead) + LABEL_MIN + cell_len(said.removeprefix(label)) > width:
            words = SHORT[held].format(label)
            shortened.append(held)
        rest = words.removeprefix(label)
        assert cell_len(drawn) <= width, (drawn, width)
        assert drawn.startswith(lead) and rest in drawn, f"the one thing to do, whole: {drawn}"
        shown_name, _, key = drawn.removeprefix(lead).partition(rest)
        if cell_len(lead) + cell_len(words) <= width:
            assert shown_name == label, drawn
            assert key == "", f"no key words on the row (BF8): {drawn}"
            continue
        head, _, tail = shown_name.partition("…")
        assert tail and label.startswith(head) and label.endswith(tail), shown_name
        assert key == "" and cell_len(drawn) == width, "the name cut by just what the row needs"
    assert shortened == [held for held in cases if held in SHORTENED[size[0]]], shortened


def test_each_dialog_has_a_short_form_ending_at_its_action_that_fits_70_columns() -> None:
    """``needs.short_said`` for RA8 and RA9's words: what happened, said shorter where its
    words are long, then the action, so each fits the lane at 70 columns (38 cells) with the
    name at ``LABEL_MIN`` cells, as #766's kinds do; what it is for is left out."""
    for held in sorted(HELD):
        said = SAID[held].format("coder-1")
        short = needs.short_said(said)
        assert short == SHORT[held].format("coder-1"), (held, short)
        assert short.endswith(needs.ACTION), short
        assert cell_len("1  ● ") + LABEL_MIN + cell_len(short.removeprefix("coder-1")) <= 38


@pytest.mark.parametrize("held", sorted(HELD))
def test_the_words_name_no_command_and_fit_for_a_label_of_ten(held: str) -> None:
    """R13: the row says what to do in plain words, never a command (the detail it is read
    from names ``rlx fleet tell …`` on the command line). Whole at 60 columns for a label of up
    to 10 characters (53 cells after the row's number and the ●), and whole at 100 for
    ``coder-1``."""
    project = ProjectInfo(id="prj_alpha", root=Path("/w"))
    for label in ("coder-1", "reviewer-1"):
        row = _row(label, held=held, project=project)
        assert needs.agent_need(row) == needs.WAITING
        said = needs.agent_said(row, needs.WAITING)
        assert said == SAID[held].format(label), said
        assert "`" not in said and "fleet" not in said and "restart" not in said, said
        lead = cell_len("1  ● ")
        assert cell_len(said) <= LANES["60x24"] - lead, (label, cell_len(said))
        if label == "coder-1":
            assert lead + cell_len(said) <= LANES["100x30"], said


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
    same row, with no key words (BF8), and the pick shows the row's words where asq selects
    the agent."""
    from tests.test_the_bell_says_what_needs_you import _board_w

    script["prj_alpha"] = [_row("coder-1", held="unsent", project=alpha)]
    lane, detail = _board_w(alpha)
    said = SAID["unsent"].format("coder-1")
    assert lane == [f"1  ● {said}"], lane
    assert detail.splitlines()[0] == f"● {said}", detail
    # RA9b (the tester of #774, NIT 6): board -w has no left pane; the pick says so, and
    # where the agent's pane does open, with no command (R13).
    assert detail.splitlines()[1] == (
        "This board can't open coder-1's pane: in rlx, click coder-1 to answer it there."
    ), detail
    assert "left pane" not in detail, detail


OTHER_NEEDS: dict[str, dict[str, Any]] = {
    needs.FAILED: {"turn_failed": "overloaded_error: Overloaded"},
    needs.HANDOVER: {"state": "limited", "handover_failed": True},
    needs.NOT_RESTARTED: {"state": "exited", "not_restarted": True},
    needs.LOST: {"state": "lost"},
    needs.CRASHED: {"state": "exited", "exit_status": 1},
    needs.MANAGER_DOWN: {"state": "lost", "role": "manager"},
}
"""A row's every other need, as the fleet flags it on the row (``fleet._with_session_failures``;
RA4's ``lost`` and ``crashed`` by its state and exit status, ``manager_down`` a manager's lost
row with none seated): ``exit_status`` and ``role`` are the agent's."""


def _needing(kind: str) -> FleetAgentStatus:
    """``coder-1``'s working row (:func:`_row`), flagged with ``kind`` (:data:`OTHER_NEEDS`)."""
    update = dict(OTHER_NEEDS[kind])
    row: FleetAgentStatus = _row("coder-1")
    own: dict[str, Any] = {k: update.pop(k) for k in ("exit_status", "role") if k in update}
    return row.model_copy(update={**update, "agent": row.agent.model_copy(update=own)})


@pytest.mark.parametrize("kind", sorted(OTHER_NEEDS))
def test_board_w_s_pick_of_any_other_agent_need_names_no_left_pane(
    kind: str, alpha: ProjectInfo, script: Script
) -> None:
    """RA9b, the tester of #805 (NIT 3): in ``board -w``, the pick of a failed turn, a failed
    hand-over, an agent not restarted, lost or crashed, or the manager down said "In rlx, its
    row in the left pane opens it.", on a board with no left pane, as the waiting pick did
    (above). It says what this board can't do and where it is done instead, with no command
    (R13)."""
    from tests.test_the_bell_says_what_needs_you import _board_w

    script["prj_alpha"] = [_needing(kind)]
    (need,) = needs.agent_needs(script["prj_alpha"])
    assert need.kind == kind, "the premise"
    lane, detail = _board_w(alpha)
    assert len(lane) == 1 and lane[0].endswith(need.said), lane
    assert "This board can't open coder-1: in rlx, click coder-1 to open it there." in (
        detail.splitlines()
    ), detail
    assert "left pane" not in detail, detail


def test_the_lane_reads_the_same_rows_the_sidebar_counts(
    alpha: ProjectInfo, script: Script
) -> None:
    """One model (RA1, RA2): the lane's rows are the needs the sidebar's ● marks, each held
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
        f"1  ● {SAID['folder-trust'].format('coder-1')}",
        f"2  ● {SAID['unknown-dialog'].format('coder-3')}",
    ], seen["lane"]
    assert "●" in seen["chips"].split(), seen["chips"]
    rows: list[FleetAgentStatus] = script["prj_alpha"]
    assert [need.subject for need in needs.agent_needs(rows)] == ["coder-1", "coder-3"]
