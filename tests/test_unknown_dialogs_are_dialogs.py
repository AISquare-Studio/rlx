"""A Claude Code dialog the screen reader did not know is read as a dialog: nothing types into
it, and it needs the person (0.10.3's RA9; #6420).

#6420: a reviewer sat at Claude Code's "Teach auto mode about your environment?", its scan of
the shell history on. The screen reader knew no such dialog (no footer it reads, no input box
drawn), so its screen read as no dialog at all: ``fleet tell``, the manager's nudge and the
quiet compaction would type into it, and an Enter there is its ``Continue``, which starts the
scan. The owner's standing choice there is Esc; rlx must not press anything itself.

Now ``claude_screen.modal_showing`` (``AgentScreen.modal``, which every typer asks) names the
form by its title and its ``Continue`` row, never its footer's words, and any chooser drawn in a
box at the bottom of the pane, one row highlighted. Busy output is no dialog: a turn printing
the same box, its input box drawn under it, a reply quoting the form, a banner.

And the fleet reads an agent held at such a dialog ``attention`` (``fleet._derive``'s
``dialog_box``, before its first hook ``fleet._start_dialog``): a need, with its lane row
(``tests/test_dialogs_need_you.py``).

Claude Code 2.1.358 asks first, in a short question right ABOVE its input box, the box empty and
as ever under it: Yes opens the form. The box was found, the pane read as at its prompt, and a
tell's Enter answered Yes; the tell was lost (2026-12-30). The question is the same dialog now,
and so is any other drawn there: a rule in the screen's first column, its rows indented, one of
its options marked, its keys right on the box. A reply that shows one is under its bullet.

Both screens are real captures of 2.1.358 (``tests/captain_screens.TEACH_AUTO_MODE_ASKED``,
``TEACH_AUTO_MODE``), and what is narrower is wrapped by hand.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core.agent_adapters import claude_screen, get_adapter
from aisquare.core.agent_adapters.types import screen_of
from aisquare.core.store import SqliteStore, store_session
from aisquare.core.tmux import TmuxError
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks, needs, teach_auto_mode
from aisquare.services.captain import screen as pane_screen
from tests import captain_screens as shots
from tests import test_fleet_service as fleet_suite
from tests.captain_screens import MARK
from tests.test_delivery_guards import _deferred, _waiting
from tests.test_fleet_service import (
    FakeTmux,
    _board_session,
    _coder,
    _events,
)

# The fleet suite's fixtures, bound here so pytest finds them for this module's tests.
tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project


@pytest.fixture(autouse=True)
def _the_persons_to_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """How a question reads that is left to the person: rlx's own closing of Claude Code's
    auto-mode one, which reads as no need meanwhile, is switched off here
    (``tests/test_teach_auto_mode.py`` has it)."""
    monkeypatch.setattr(teach_auto_mode, "closing_is_on", lambda: False)


TEACH = claude_screen.TEACH_AUTO_MODE_SAID
UNKNOWN = claude_screen.UNKNOWN_DIALOG_SAID

DIALOGS = {
    "teach-auto-mode": (shots.TEACH_AUTO_MODE, TEACH),
    "teach-auto-mode-60-columns": (shots.TEACH_AUTO_MODE_60, TEACH),
    "teach-auto-mode-30-columns": (shots.TEACH_AUTO_MODE_30, TEACH),
    "teach-auto-mode-without-its-footer": (shots.TEACH_AUTO_MODE_FOOTLESS, TEACH),
    "teach-auto-mode-asked-first": (shots.TEACH_AUTO_MODE_ASKED, TEACH),
    "teach-auto-mode-asked-first-40-columns": (shots.teach_question(40), TEACH),
    "a-boxed-chooser": (shots.BOXED_CHOOSER, UNKNOWN),
    "a-question-in-other-words-over-the-box": (shots.QUESTION_IN_OTHER_WORDS, UNKNOWN),
}
"""Each RA9 screen, and what the reader names it."""

BUSY = {
    "a-turn-printing-a-boxed-chooser": shots.BUSY_BOXED_OUTPUT,
    "a-reply-quoting-the-form": shots.TEACH_AUTO_MODE_QUOTED,
    "a-reply-showing-the-question": shots.QUESTION_SHOWN_IN_A_REPLY,
    "a-message-showing-the-question": shots.QUESTION_IN_THE_PERSONS_MESSAGE,
    "a-reply-showing-the-question-in-a-short-pane": shots.REPLY_FILLING_A_SHORT_PANE,
    "a-reply-showing-the-question-over-the-effort-row": shots.REPLY_UNDER_THE_EFFORT_ROW,
    "a-reply-showing-the-question-over-a-notice": shots.REPLY_OVER_A_NOTICE,
    "one-marked-row-over-the-box": shots.ONE_MARKED_ROW_UNDER_A_RULE,
    "a-list-without-keys-over-the-box": shots.A_LIST_WITHOUT_KEYS_UNDER_A_RULE,
    "a-chooser-quoted-over-the-box": shots.REAL_QUOTED,
    "a-banner-in-a-box": shots.BOXED_BANNER,
    "working-mid-turn": shots.REAL_WORKING,
    "a-list-mid-turn": shots.MID_TURN_LIST,
    "working-quoting-a-chooser": shots.WORKING_QUOTING,
    "working-quoting-2-1-341s-lower-case-words": shots.WORKING_QUOTING_2_1_341,
    "a-reply-quoting-2-1-341s-lower-case-words-over-the-box": shots.REPLY_QUOTING_2_1_341,
    "idle": shots.REAL_IDLE,
}
"""Screens that are no dialog, however much they look like one."""

TYPED = "please rebase"


def _claude() -> FleetAgent:
    return FleetAgent(
        id="agt_reader", project_id="prj_alpha", label="coder-1", role="coder", pane_id="%1",
        cwd=Path("/w"), agent="claude-code", created_at=datetime.now(UTC),
    )  # fmt: skip


# --- the reader ----------------------------------------------------------------------------------


@pytest.mark.parametrize("dialog", sorted(DIALOGS))
def test_teach_auto_mode_and_an_unknown_boxed_chooser_read_as_dialogs(dialog: str) -> None:
    """``AgentScreen.modal`` names each, as the captain's reader and every typer ask it, and
    none reads as a prompt ready for a typed line. Its ``Continue`` row and its title are what
    is read, so the form reads with or without a footer, wrapped at 60 columns, ``Continue``
    highlighted or not."""
    lines, named = DIALOGS[dialog]
    read = screen_of(get_adapter("claude-code"))
    assert read.modal(lines) == named
    assert pane_screen.modal_showing(_claude(), lines) == named
    assert not pane_screen.ready(_claude(), lines)
    assert not claude_screen.composer_text(lines), "no box or an empty one: no draft is read"


@pytest.mark.parametrize("busy", sorted(BUSY))
def test_busy_output_is_no_dialog_where_its_dialog_is_one(busy: str) -> None:
    """No false needs: a screen that only shows output is read as no dialog, beside the dialog
    it looks like, which is (a turn printing the very box the unknown chooser draws, a reply
    quoting the form's title and its ``Continue``)."""
    read = screen_of(get_adapter("claude-code"))
    assert read.modal(BUSY[busy]) is None, busy
    assert read.modal(shots.BOXED_CHOOSER) == UNKNOWN
    assert read.modal(shots.TEACH_AUTO_MODE) == TEACH


SCREENS = Path(__file__).parent / "fixtures" / "agent_screens" / "claude-code.json"
INPUT_BOXES = Path(__file__).parent / "screens" / "claude_input_box_2_1_352.json"


def _captures() -> dict[str, list[str]]:
    shown = json.loads(SCREENS.read_text(encoding="utf-8"))
    return {
        f"{kind}: {s['what']}": s["rows"]
        for kind in ("dialogs", "not_dialogs")
        for s in shown[kind]
    }


def test_the_two_new_shapes_add_their_dialogs_and_take_no_real_capture_for_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every real Claude Code screen the suite holds (``fixtures/agent_screens``: its dialogs,
    its idle and working screens, 2.1.318 to 2.1.332) reads exactly as it does with neither new
    shape known, while the two RA9 screens read as dialogs only with them."""
    screens = {
        **_captures(),
        "RA9: teach": shots.TEACH_AUTO_MODE,
        "RA9: boxed chooser": shots.BOXED_CHOOSER,
    }
    assert len(screens) >= 40
    known = {what: claude_screen.modal_showing(rows) for what, rows in screens.items()}
    monkeypatch.setattr(claude_screen, "teach_auto_mode", lambda _lines: False)
    monkeypatch.setattr(claude_screen, "boxed_chooser", lambda _rows: False)
    unknown = {what: claude_screen.modal_showing(rows) for what, rows in screens.items()}
    changed = {
        what: (unknown[what], known[what]) for what in screens if known[what] != unknown[what]
    }
    a_panel = "a dialog waiting for Enter or Esc"
    assert changed == {"RA9: teach": (a_panel, TEACH), "RA9: boxed chooser": (None, UNKNOWN)}


# --- a question right above the input box --------------------------------------------------------

WIDTHS = (200, 120, 100, 80, 60, 49, 40, 33, 30, 24, 20)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_question_before_the_form_is_the_same_dialog_at_every_width(width: int) -> None:
    """Whichever option is marked: named as the form is, up by itself, no place for a typed line
    or for our own text's Enter, and nothing the captain's *yes* could answer. Closed (Esc), the
    same box is the agent's prompt again, though the question stands in the transcript."""
    agent, transcript = _claude(), ["● Done.", ""]
    for chosen in (1, 2, 3):
        lines = [*transcript, *shots.teach_question(width, chosen=chosen)]
        assert claude_screen.input_box_at(claude_screen.tail(lines)) is not None, "the premise"
        assert pane_screen.unhooked_dialog(agent, lines) == TEACH
        assert pane_screen.typing_refused(agent, lines) == TEACH
        assert pane_screen.typing_refused(agent, lines, typed=TYPED) == TEACH
        assert not pane_screen.ready(agent, lines)
        assert pane_screen.prompt_showing(agent, lines) is None
        assert pane_screen.input_unsafe(agent, lines) == claude_screen.QUESTION_REFUSED
    asked = shots.teach_question(width)
    closed = [*transcript, *asked[-4:]]
    assert pane_screen.ready(agent, closed) and pane_screen.typing_refused(agent, closed) is None
    assert pane_screen.input_unsafe(agent, closed) is None


@pytest.mark.parametrize("width", [120, 40])
def test_the_question_is_one_in_a_pane_too_short_for_all_of_it(width: int) -> None:
    """Its title, its rule and its first rows out of the pane, down to its marked option: still
    a dialog, and by its title or the row under it the one it is. Its keys stand on the box's
    own rule, where a reply never does."""
    whole = shots.teach_question(width)
    marked = next(at for at, row in enumerate(whole) if row.startswith(f"  {MARK}"))
    named = {top: claude_screen.modal_showing(whole[top:]) for top in range(marked + 1)}
    assert set(named.values()) <= {TEACH, UNKNOWN} and named[0] == named[1] == TEACH, named
    assert all(not claude_screen.box_idle(whole[top:]) for top in named)
    said = next(at for at, row in enumerate(whole) if row.startswith("  Auto mode works better"))
    assert named[said] == TEACH, "its title out of sight, the sentence under it names it"


def test_the_question_over_a_draft_of_many_rows_is_a_dialog() -> None:
    """The box under it grows with the person's draft, past the rows the strict reader takes."""
    agent, asked = _claude(), shots.teach_question(typed="one")
    lines = ["● Done.", "", *asked[:-2], *(f"  line {row}" for row in range(2, 15)), *asked[-2:]]
    assert claude_screen.input_box_at(claude_screen.tail(lines)) is None, "the premise: a tall box"
    assert pane_screen.typing_refused(agent, lines) == TEACH
    assert pane_screen.input_unsafe(agent, lines) == claude_screen.QUESTION_REFUSED
    assert pane_screen.input_held(agent, lines) == pane_screen.DRAFT_HELD


def test_no_real_screen_of_claude_code_is_a_question_over_its_box() -> None:
    """Every capture the suite holds, 2.1.282 to 2.1.352, its styles kept or not."""
    held = json.loads(INPUT_BOXES.read_text(encoding="utf-8"))["captures"]
    assert len(held) > 200
    for what, rows in {**_captures(), **held}.items():
        assert claude_screen.question_above(rows) is None, what
    assert claude_screen.question_above(shots.TEACH_AUTO_MODE_ASKED) is not None


@pytest.mark.parametrize("name", ["asked", "form"])
def test_a_stop_at_it_presses_no_key_and_kills_the_window(
    name: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """A stop's ``/exit`` and its Enter would answer it: the window is killed with no key
    pressed, as at any dialog, and the receipt says what showed."""
    lines = {"asked": shots.TEACH_AUTO_MODE_ASKED, "form": shots.TEACH_AUTO_MODE}[name]
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = list(lines)

    receipt = fleet_service.stop(project, agent.label)

    where = {"asked": "over its input box", "form": "not its input box"}[name]
    assert receipt.killed is not None and f"its screen shows {TEACH}, {where}" in receipt.killed
    assert tmux.typed == [] and agent.pane_id in tmux.killed


@pytest.mark.parametrize("verb", ["pause_agent", "restart"])
def test_a_pause_or_a_restart_at_the_question_presses_no_key(
    verb: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Every way an agent is stopped to be brought back, a switch and a hand-over among them,
    goes through the same exit."""
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = list(shots.TEACH_AUTO_MODE_ASKED)

    getattr(fleet_service, verb)(project, agent.label)

    assert tmux.typed == [] and agent.pane_id in tmux.killed


def test_a_stop_at_the_question_over_a_draft_loses_no_draft(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Words the person had typed when it came up: nothing typed, nothing killed."""
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = shots.teach_question(typed="my unsent words")

    for verb in (fleet_service.stop, fleet_service.pause_agent, fleet_service.restart):
        with pytest.raises(fleet_service.ExitHeld, match="has unsent text in its input box"):
            verb(project, agent.label)

    assert tmux.typed == [] and tmux.killed == []


def test_a_move_before_the_limit_reads_the_question_as_no_prompt_taken(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """``hooks._pane_shows``: neither at its prompt, to be moved, nor at a turn it began."""
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    shown = {}
    for what, lines in {
        "asked": shots.TEACH_AUTO_MODE_ASKED,
        "idle": shots.REAL_IDLE,
        "at work": shots.REAL_WORKING,
    }.items():
        tmux.screens[agent.pane_id] = list(lines)
        shown[what] = hooks._pane_shows(agent)
    assert shown == {"asked": "unknown", "idle": "idle", "at work": "busy"}


# --- nothing types into it ---------------------------------------------------------------------

TYPED_INTO = sorted(DIALOGS)


@pytest.mark.parametrize("dialog", TYPED_INTO)
def test_a_tell_to_an_agent_at_it_types_nothing_and_says_what_is_open(
    dialog: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """R6 F5's guard, now for these too: its hooks say ``waiting``, and the tell is a board
    note whose words say what is open; nothing is pasted, and no Enter is sent for its
    ``Continue`` to take."""
    lines, named = DIALOGS[dialog]
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = lines

    result = fleet_service.tell(project, "coder-1", TYPED)

    assert not result.delivered and result.typed == "no", result
    assert tmux.typed == [], "nothing pasted, no Enter"
    assert f"its pane shows {named}" in result.how, result.how
    assert _events(project, "note") == [TYPED], "kept as a board note"


@pytest.mark.parametrize("dialog", TYPED_INTO)
def test_a_tell_to_an_agent_the_fleet_reads_held_there_types_nothing(
    dialog: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same agent once the fleet reads it held at the dialog (its pane drew it after the
    hook, and has been quiet since): ``attention``, which no tell types into either."""
    lines, _named = DIALOGS[dialog]
    agent = _held(tmux, project, lines)
    _later(monkeypatch, QUIET)
    assert fleet_service.status_of(agent).state == "attention"

    result = fleet_service.tell(project, "coder-1", TYPED)

    assert not result.delivered and result.typed == "no", result
    assert tmux.typed == [], "nothing pasted, no Enter"


@pytest.mark.parametrize("dialog", TYPED_INTO)
def test_the_nudge_never_types_into_it_and_waits(
    dialog: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """R25's guard, for these too: the manager's hooks say waiting, its screen shows the
    dialog. Nothing is pasted, no key is sent, and the nudge waits for it to close."""
    manager = _waiting(tmux, project)
    tmux.screens[manager.pane_id] = DIALOGS[dialog][0]

    assert fleet_service.nudge_manager(project.id, reason="task_done") is False

    assert tmux.typed == [], "nothing pasted, no Enter"
    assert _deferred(manager) is not None, "the nudge waits for the dialog to close"


@pytest.mark.parametrize("dialog", TYPED_INTO)
def test_the_quiet_compaction_refuses_it(
    dialog: str, tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """P1 WS-4's ``/compact`` asks the same reader first: the dialog is its refusal."""
    lines, named = DIALOGS[dialog]
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = lines

    assert fleet_service.quiet_prompt_refusal(agent) == f"{named} is showing"


# --- it needs the person -----------------------------------------------------------------------

_REAL_NOW = fleet_service._now
QUIET = timedelta(seconds=30)
"""How long a held pane has printed nothing when the fleet reads it, past ``ACTIVITY_WINDOW``."""


def _later(monkeypatch: pytest.MonkeyPatch, by: timedelta) -> None:
    """The fleet reads ``by`` after now (``fleet._now``, every listing's time): its rows'
    hooks and their panes' output that much older, with no wait."""
    monkeypatch.setattr(fleet_service, "_now", lambda: _REAL_NOW() + by)


def _drawn(tmux: FakeTmux, agent: FleetAgent, lines: Sequence[str], *, at: int = 0) -> None:
    """``agent``'s pane draws ``lines``, ``at`` seconds on from now."""
    tmux.screens[agent.pane_id] = list(lines)
    tmux.printed(agent.pane_id, ago=timedelta(seconds=-at))


def _held(tmux: FakeTmux, project: ProjectInfo, lines: Sequence[str]) -> FleetAgent:
    """An agent starts, its turn ends (its Stop: ``waiting``), and its pane then draws
    ``lines``."""
    agent = _coder(project)
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    _drawn(tmux, agent, lines)
    return agent


ROW_SAID = {
    TEACH: "coder-1 asks to teach auto mode: open it",
    UNKNOWN: "coder-1 is at a dialog rlx doesn't know: open it",
}
"""What the lane's row says of ``coder-1`` held at each: "rlx doesn't know" only for the
chooser the reader knows by its box alone (review of #774, NIT 3)."""


@pytest.mark.parametrize("dialog", sorted(DIALOGS))
def test_an_agent_held_at_it_after_a_turn_is_a_need_with_its_row(
    dialog: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its hooks say ``waiting``, and its pane drew the dialog after the last one and has been
    quiet since: the listing reads it ``attention``, a need of the one model the lane, the
    sidebar and both bells read, with its row's words. Answered in its pane (Esc), the pane
    prints its idle box: it reads ``waiting`` again, and needs nobody."""
    lines, named = DIALOGS[dialog]
    agent = _held(tmux, project, lines)
    _later(monkeypatch, QUIET)

    (status,) = fleet_service.list_agents(project)

    assert (status.state, status.detail) == ("attention", fleet_service.unread_dialog_detail(named))
    assert needs.agent_need(status) == needs.WAITING
    said = needs.agent_said(status, needs.WAITING)
    assert said == ROW_SAID[named], said
    _drawn(tmux, agent, shots.REAL_IDLE, at=10)
    (status,) = fleet_service.list_agents(project)
    assert (status.state, needs.agent_need(status)) == ("waiting", None)


def test_an_agent_held_at_it_mid_turn_is_a_need(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its hooks say ``working`` (no Stop came), its pane quiet past ``[fleet]
    busy_quiet_seconds`` and its box not idle: held at the form, it reads ``attention``."""
    agent = _coder(project)
    _board_session(agent, "working")
    tmux.set_command(agent.pane_id, "claude")
    _drawn(tmux, agent, shots.TEACH_AUTO_MODE)
    _later(monkeypatch, timedelta(minutes=2))

    (status,) = fleet_service.list_agents(project)

    assert (status.state, status.detail) == ("attention", fleet_service.unread_dialog_detail(TEACH))


@pytest.mark.parametrize("state", ["waiting", "working"])
@pytest.mark.parametrize("dialog", sorted(DIALOGS))
def test_an_agent_held_at_it_stays_a_need_however_long_nobody_comes(
    dialog: str,
    state: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seen live: 30 minutes after its last hook an agent at the form read ``waiting`` again,
    its row and its bell gone, the form still up. No hook comes while it stands there, so its
    screen is what says so, for as long as it does; answered, it reads ``waiting``."""
    lines, named = DIALOGS[dialog]
    agent = _coder(project)
    _board_session(agent, state)
    tmux.set_command(agent.pane_id, "claude")
    _drawn(tmux, agent, lines)
    for later in (timedelta(minutes=29), timedelta(minutes=31), timedelta(hours=9)):
        _later(monkeypatch, later)
        (status,) = fleet_service.list_agents(project)
        said = (status.state, status.detail)
        assert said == ("attention", fleet_service.unread_dialog_detail(named)), later
        assert needs.agent_need(status) == needs.WAITING
    assert tmux.captured.count(agent.pane_id) == 1, "one look while the pane is unchanged"

    _drawn(tmux, agent, shots.REAL_IDLE, at=10)
    (status,) = fleet_service.list_agents(project)
    assert (status.state, needs.agent_need(status)) == ("waiting", None)


@pytest.mark.parametrize("state", ["waiting", "working"])
@pytest.mark.parametrize("after", [timedelta(minutes=2), timedelta(minutes=31)])
def test_a_hook_that_comes_while_it_stands_there_does_not_end_the_need(
    after: timedelta,
    state: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tool of a background agent's ends, say: the row is written again, later than anything
    the pane drew, and the form is up as before."""
    agent = _held(tmux, project, shots.TEACH_AUTO_MODE)
    _drawn(tmux, agent, shots.TEACH_AUTO_MODE, at=-90)
    _board_session(agent, state)
    _later(monkeypatch, after)

    (status,) = fleet_service.list_agents(project)

    assert (status.state, needs.agent_need(status)) == ("attention", needs.WAITING)


def test_it_is_a_need_past_an_old_notice_too(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A permission prompt closed with Esc fires no hook, so the row says ``attention`` still when
    the form comes up, and half an hour on that notice no longer holds: the form does."""
    agent = _held(tmux, project, shots.TEACH_AUTO_MODE)
    _board_session(agent, "attention")
    _drawn(tmux, agent, shots.TEACH_AUTO_MODE, at=10)
    _later(monkeypatch, timedelta(minutes=31))

    (status,) = fleet_service.list_agents(project)

    assert (status.state, status.detail) == ("attention", fleet_service.unread_dialog_detail(TEACH))


@pytest.mark.parametrize("state", ["waiting", "working"])
def test_a_repaint_of_the_dialog_does_not_end_the_need_or_ring_again(
    state: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person opens the agent, its window takes their size, and Claude Code draws the form
    again: output a second ago, which reads as work anywhere else. A pane last read at a dialog
    is looked at again at once, so the need holds and one bell rings; and once it is answered,
    that is read at once too."""
    agent = _coder(project)
    _board_session(agent, state)
    tmux.set_command(agent.pane_id, "claude")
    _drawn(tmux, agent, shots.TEACH_AUTO_MODE_ASKED)
    _later(monkeypatch, QUIET * 10)
    (held,) = fleet_service.list_agents(project)
    assert held.state == "attention"

    _drawn(tmux, agent, shots.teach_question(60), at=299)
    (again,) = fleet_service.list_agents(project)
    assert (again.state, again.detail) == (held.state, held.detail)
    assert not needs.rings(needs.frame([held]), needs.frame([again])), "no second bell"

    _drawn(tmux, agent, shots.REAL_IDLE, at=300)
    looked = tmux.captured.count(agent.pane_id)
    (answered,) = fleet_service.list_agents(project)
    assert (answered.state, needs.agent_need(answered)) == (state, None)
    assert tmux.captured.count(agent.pane_id) == looked + 1

    _drawn(tmux, agent, shots.TEACH_AUTO_MODE, at=301)
    (moving,) = fleet_service.list_agents(project)
    assert (moving.state, tmux.captured.count(agent.pane_id)) == (state, looked + 1), (
        "a pane that moves and was at no dialog is looked at once it is quiet, as before"
    )


def test_a_tick_that_could_not_read_the_output_times_reads_no_dialog(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pane's output time is read fail-open (``fleet._activity_times``: a refused or
    timed-out ``list-panes`` gives none). Without it "quiet" is unknown and the screen may hold
    a dialog long gone, so on such a tick the row reads as its hooks say, with no need, as
    ``fleet._prompt_held`` holds no prompt (review of #752 at b5cc800f)."""
    agent = _coder(project)
    _board_session(agent, "working")
    tmux.set_command(agent.pane_id, "claude")
    _drawn(tmux, agent, shots.TEACH_AUTO_MODE)
    _later(monkeypatch, timedelta(minutes=2))
    assert fleet_service.list_agents(project)[0].state == "attention", "the premise"
    real_run = tmux.run

    def run(*args: str, stdin: bytes | None = None) -> str:
        if list(args) == ["list-panes", "-a", "-F", fleet_service._ACTIVITY_FORMAT]:
            raise TmuxError("timed out after 30 s")
        return real_run(*args, stdin=stdin)

    monkeypatch.setattr(tmux, "run", run)

    (unread,) = fleet_service.list_agents(project)

    assert (unread.state, needs.agent_need(unread)) == ("working", None)


def test_an_agent_held_at_it_before_its_first_hook_is_a_need(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """No hook has spoken for the row since it began (its start is held at the form): read off
    its screen as the folder-trust question is (``fleet._start_dialog``)."""
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = list(shots.TEACH_AUTO_MODE)

    (status,) = fleet_service.list_agents(project)

    assert (status.state, status.detail) == ("attention", fleet_service.unread_dialog_detail(TEACH))
    assert needs.agent_need(status) == needs.WAITING


@pytest.mark.parametrize("busy", sorted(BUSY))
def test_busy_output_is_no_need_where_the_dialog_is_one(
    busy: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No false needs: an agent whose quiet pane shows only output reads as its hooks say,
    beside one held at the boxed chooser, which needs the person."""
    agent = _held(tmux, project, BUSY[busy])
    other = _held(tmux, project, shots.BOXED_CHOOSER)
    _later(monkeypatch, QUIET)

    statuses = {status.agent.id: status for status in fleet_service.list_agents(project)}

    assert (statuses[agent.id].state, needs.agent_need(statuses[agent.id])) == ("waiting", None)
    assert needs.agent_need(statuses[other.id]) == needs.WAITING


def test_a_pane_still_printing_is_not_read_and_one_read_holds_until_it_prints_again(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read costs one capture per change of the pane: none while the pane is still
    printing after the hook (it is drawing, or working), one once it is quiet, none again
    while it prints nothing, and one more after it prints."""
    agent = _held(tmux, project, shots.TEACH_AUTO_MODE)

    _later(monkeypatch, timedelta(seconds=2))
    assert fleet_service.list_agents(project)[0].state == "waiting"
    assert tmux.captured.count(agent.pane_id) == 0, "still printing: not read"
    _later(monkeypatch, QUIET)
    assert fleet_service.list_agents(project)[0].state == "attention"
    assert fleet_service.list_agents(project)[0].state == "attention"
    assert tmux.captured.count(agent.pane_id) == 1, "one read while the pane is unchanged"
    _drawn(tmux, agent, shots.TEACH_AUTO_MODE_60, at=10)
    assert fleet_service.list_agents(project)[0].state == "attention"
    assert tmux.captured.count(agent.pane_id) == 2, "read again once it printed"


@pytest.mark.parametrize("side", ["width", "height"])
def test_a_resized_pane_s_dialog_is_read_again_though_it_printed_nothing(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    side: str,
) -> None:
    """A resize lays the screen out anew and is no output: tmux's activity time does not move
    (``test_a_real_tmux_says_both_in_one_listing``). A dialog cut off by a small pane, and so
    read as none, is seen once the pane is larger, whichever side grew (#104)."""
    agent = _held(tmux, project, ["?", ""])
    _later(monkeypatch, QUIET)
    assert [fleet_service.list_agents(project)[0].state for _ in range(2)] == ["waiting"] * 2
    assert tmux.captured.count(agent.pane_id) == 1, "the premise: read once, as no dialog"

    printed, facts = tmux.output_at[agent.pane_id], tmux.facts[agent.pane_id]
    tmux.screens[agent.pane_id] = list(shots.TEACH_AUTO_MODE)
    grown = {side: getattr(facts, side) + 20}
    tmux.facts[agent.pane_id] = replace(facts, **grown)

    assert [fleet_service.list_agents(project)[0].state for _ in range(2)] == ["attention"] * 2
    assert tmux.output_at[agent.pane_id] == printed, "it printed nothing"
    assert tmux.captured.count(agent.pane_id) == 2, "one look at each size"


def _pickers() -> dict[str, list[str]]:
    """Every real capture of a Claude Code picker the suite holds (``fixtures/agent_screens``:
    ``/model``, ``/config``, ``/resume``, ``/permissions``, ``/hooks``, ``/memory``,
    ``/status``, ``/theme`` and ``/help``, 2.1.318 and 2.1.327, 50x12 to 120x40; and CI's
    ``/config`` and ``/hooks`` of 2.1.341, whose key hints are lower case, CC1), by a short
    id: what the person opens with a slash command."""
    found: dict[str, list[str]] = {}
    for n, (what, rows) in enumerate(_captures().items(), start=1):
        command = re.search(r"'s (/\w+) ", what)
        if command or "picker" in what:
            found[f"{n:02d}-{command.group(1) if command else '/model'}"] = rows
    return found


PICKERS = _pickers()


def test_the_suite_holds_31_real_picker_captures_and_the_reader_names_each() -> None:
    """The premise of the two below (review of #774: 29 of 29 flipped; 2.1.341's two since,
    CC1): each picker is a dialog a typed line must not go into, and none is one Claude Code
    put up by itself."""
    assert len(PICKERS) == 31
    for rows in PICKERS.values():
        assert claude_screen.modal_showing(rows) is not None
        assert claude_screen.raised_dialog(rows) is None


def test_only_the_two_new_shapes_are_dialogs_claude_code_put_up_by_itself() -> None:
    """``claude_screen.raised_dialog``, the fleet's read (``AgentScreen.unhooked_dialog``):
    the auto-mode setup and a chooser known only by its box, and no real capture at all, its
    permission chooser, trust dialog, rating survey and pickers included."""
    for name, (rows, said) in DIALOGS.items():
        assert claude_screen.raised_dialog(rows) == said, name
    for name, rows in _captures().items():
        assert claude_screen.raised_dialog(rows) is None, name


@pytest.mark.parametrize("state", ["waiting", "working"], ids=["after-a-turn", "mid-turn"])
@pytest.mark.parametrize("picker", list(PICKERS))
def test_a_picker_the_person_opened_is_no_need_and_rings_no_bell(
    picker: str,
    state: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of #774 (MAJOR): after a turn (its Stop: ``waiting``), or while a turn's hooks
    say ``working``, the person opens a picker in the agent's pane, and it sits there quiet.
    The person is at it, and nothing failed: the row reads as its hooks say, with no need and
    no bell, as at rc. Only a dialog Claude Code put up by itself is one."""
    agent = _coder(project)
    _board_session(agent, state)
    tmux.set_command(agent.pane_id, "claude")
    (before,) = fleet_service.list_agents(project)
    _drawn(tmux, agent, PICKERS[picker])
    _later(monkeypatch, timedelta(minutes=2))

    (status,) = fleet_service.list_agents(project)

    assert (status.state, needs.agent_need(status)) == (state, None), status.detail
    assert not needs.rings(needs.frame([before]), needs.frame([status])), "no bell"


def _asks_with_a_yes(rows: Sequence[str]) -> bool:
    """A chooser with a Yes among its options, as the fleet reads one (``_asked_of_the_person``):
    the yes the captain may press, or (CC1) a first Yes that says more than this one call."""
    asked = claude_screen.prompt_showing(rows)
    if asked is None or asked.shape != "chooser":
        return False
    return asked.yes_key is not None or asked.yes_option is not None


PERMISSION_CHOOSERS = {what: rows for what, rows in _captures().items() if _asks_with_a_yes(rows)}
"""Every real capture of a chooser with a Yes among its options: Claude Code's permission
chooser, which its ``Notification`` tells of only where its hooks run."""

A_YES_WORDED_ANEW = [
    " Run git push origin HEAD?",
    f" {shots.MARK} 1. No, and tell Claude what to do differently",
    "   2. Yes, and don't ask again for git push commands in this folder",
    " Esc to cancel",
]
"""A chooser whose one Yes says more than "Yes": a Yes is read by its first word, so no wording
of it the suite has not seen yet turns a question into no need (the manager on #7996). It is
none the captain presses (CC1): it is the person's, a need all the same."""
A_YES_WORDED_ANEW_UNDER_AN_EDGE = [shots.A_YES_CHOOSER_UNDER_AN_EDGE[0], *A_YES_WORDED_ANEW]
"""Made up (CC1): :data:`A_YES_WORDED_ANEW` under a panel's edge, as
``shots.A_YES_CHOOSER_UNDER_AN_EDGE`` is drawn (#7998). No yes the captain may press, and a
question all the same, read by its first Yes as drawn (``ScreenPrompt.yes_option``): never a
picker the person opened."""

MCP = claude_screen.MCP_SERVERS_SAID
THEME = claude_screen.FIRST_RUN_THEME_SAID

START_QUESTIONS = {
    "mcp-one-server": (shots.MCP_SERVER_QUESTION, MCP),
    "mcp-several-servers": (shots.MCP_SERVERS_QUESTION, MCP),
    "mcp-in-2-1-326-s-layout": (shots.MCP_SERVER_QUESTION_2_1_326, MCP),
    "first-run-theme": (shots.FIRST_RUN_THEME_CHOICE, THEME),
    "first-run-theme-in-2-1-327-s-layout": (shots.FIRST_RUN_THEME_CHOICE_2_1_327, THEME),
    "first-run-theme-under-an-edge": (shots.FIRST_RUN_THEME_UNDER_AN_EDGE, THEME),
}
"""Claude Code's own questions at its start (RA9b, the tester of #805, MAJOR 1), and what the
reader names each by its words: the ``.mcp.json`` servers question and the first-run theme
choice. Each screen is a RECONSTRUCTION, not a capture: no capture of either exists
(``tests/captain_screens.py`` says whose each is)."""

STRAY_EDGE = "▔" * 100
"""A row of the transcript that looks like a panel's top edge: 8 or more ``▔``."""
STRAY_TITLE = "  Select model"
"""A row of the transcript reading the model picker's title alone."""
REPLIED = ["● Done. The tests pass.", "✻ Cooked for 5s"]
"""The transcript's last reply and its turn's status line, under the stray row."""
RULE_LESS = {
    "the boxed chooser": shots.BOXED_CHOOSER,
    "a chooser in the permission chooser's shape": shots.AN_UNKNOWN_CHOOSER_IN_THE_PERMISSION_SHAPE,
    "a dialog in the trust dialog's shape": shots.AN_UNKNOWN_DIALOG_IN_THE_TRUST_SHAPE,
}
"""Dialogs rlx does not know, drawn with no rule on screen, as five real ones are (the
permission chooser, the trust dialog, the cut-off question, the ``[y/N]`` line, the No-first
chooser). Each is a need alone (:data:`ASKED_BEFORE_ANY_HOOK`)."""
UNDER_A_STRAY_ROW = {
    "the boxed chooser under a stray edge": [STRAY_EDGE, *REPLIED, *shots.BOXED_CHOOSER],
    "the boxed chooser under 'Select model'": [STRAY_TITLE, *REPLIED, *shots.BOXED_CHOOSER],
    "the boxed chooser under a transcript rule, then a stray edge": [
        shots.REAL_RULE,
        STRAY_EDGE,
        *REPLIED,
        *shots.BOXED_CHOOSER,
    ],
    **{
        f"{what} under {stray}": [row, *REPLIED, *RULE_LESS[what]]
        for what in list(RULE_LESS)[1:]
        for stray, row in (("a stray edge", STRAY_EDGE), ("'Select model'", STRAY_TITLE))
    },
    "a chooser in the permission chooser's shape under a reply quoting an edge": [
        "● A panel's top edge looks like this:",
        STRAY_EDGE,
        *REPLIED,
        *shots.AN_UNKNOWN_CHOOSER_IN_THE_PERMISSION_SHAPE,
    ],
}
"""RA9c (the tester of #805, seq 8337, MINOR 1): the seven MADE-UP screens of a rule-less
dialog rlx does not know under a transcript holding a stray edge or a lone ``Select model``
row. RA9b read the edge and the title below the last rule, and with no rule on screen that is
every row: each read as a picker, and no need before the first hook. And an eighth, the edge
quoted inside a reply, a reply above it as well as under it: only the LAST transcript row
leaves it out."""
UNDER_ITS_OWN_RULE = {
    "the unknown dialog under a transcript rule, a stray edge and a reply": [
        shots.REAL_RULE,
        STRAY_EDGE,
        *REPLIED,
        *shots.A_DIALOG_NOBODY_KNOWS,
    ],
    "the unknown dialog right under a stray edge, a reply and a transcript rule": [
        shots.REAL_RULE,
        *REPLIED,
        STRAY_EDGE,
        *shots.A_DIALOG_NOBODY_KNOWS,
    ],
}
"""RA9c (the tester of #805, seq 8337, NIT 3): MADE-UP screens of
:data:`shots.A_DIALOG_NOBODY_KNOWS` under its own rule, a transcript rule (a reply's markdown
``---``) higher up and a stray edge between the two. The edge is under the FIRST rule and
above the LAST: no picker. In the second, no reply stands between the edge and the dialog, so
only the last rule tells it apart."""
ONE_TRANSCRIPT_ROW = {
    "a turn's status line": "✻ Cogitated for 1s · done 7:17 PM",
    "a tool's result": "  ⎿  $ touch asked.txt",
    "a live spinner drawn with ✽": "✽ Sautéing… (running UserPromptSubmit hook · 0s)",
    "a live spinner drawn with ·": "· Cogitating…",
    "a live spinner drawn with *": "* Cogitating…",
}
"""Each kind of transcript row but a reply's bullet (``claude_screen.TRANSCRIPT_ROW``). The first
three are captured rows (``fixtures/agent_screens/claude-code.json``); the last two are made up.
A ``·`` or a ``*`` first on a row is the transcript's only as a live spinner."""
UNDER_ONE_TRANSCRIPT_ROW = {
    f"a chooser in the permission chooser's shape under a stray edge and only {what}": [
        STRAY_EDGE,
        row,
        *shots.AN_UNKNOWN_CHOOSER_IN_THE_PERMISSION_SHAPE,
    ]
    for what, row in ONE_TRANSCRIPT_ROW.items()
}
"""RA9c's check (seq 8441, NITs 2 and 3): MADE-UP screens with one transcript row, and no reply,
between a stray edge and a rule-less dialog rlx does not know. Each screen above has a reply's
bullet under its stray row, so nothing told whether the other kinds were read; and ``✽``, a
spinner glyph, was not."""
MODEL_PICKER_AT_50 = (
    "dialogs: Claude Code 2.1.327's /model picker in a fleet window at 50x22 (R25): its numbered"
    " models under the edge"
)
FOOTER_AT_50 = ["  ←/→ to adjust · s to use this session only ·", "  Enter to save · Esc to cancel"]
FOOTER_AT_44 = ["  ←/→ to adjust · s to use this session only", "  · Enter to save · Esc to cancel"]
"""2.1.327's ``/model`` footer as its 50-column capture wraps it, and as a 44-column pane does
(MADE UP, RA9c's check, seq 8441): wrap-ansi's rule, which Ink uses, breaks there just before a
`` · ``, and the next row starts with it."""


ASKED_BEFORE_ANY_HOOK = {
    **PERMISSION_CHOOSERS,
    "a chooser whose one Yes is 'Yes, and don't ask again'": A_YES_WORDED_ANEW,
    "the 'Teach auto mode' dialog": shots.TEACH_AUTO_MODE,
    "a chooser rlx knows by its box": shots.BOXED_CHOOSER,
    "the folder-trust question": shots.REAL_TRUST,
    **{f"(reconstructed) {what}": rows for what, (rows, _said) in START_QUESTIONS.items()},
    "(reconstructed) the Bypass Permissions warning": shots.BYPASS_WARNING,
    "(reconstructed) the API key question, its mark on No": shots.API_KEY_QUESTION,
    "(reconstructed) 'Yes, allow all edits during this session'": shots.ALLOW_ALL_EDITS,
    "(made up) a dialog rlx knows nothing of": shots.A_DIALOG_NOBODY_KNOWS,
    "(made up) a chooser with a Yes under a panel's edge": shots.A_YES_CHOOSER_UNDER_AN_EDGE,
    "(made up) a chooser whose one Yes says more, under a panel's edge": (
        A_YES_WORDED_ANEW_UNDER_AN_EDGE
    ),
    "(made up) a dialog rlx knows nothing of under a stray edge": (
        shots.A_DIALOG_NOBODY_KNOWS_UNDER_A_STRAY_EDGE
    ),
    **{f"(made up) {what}, with no rule": rows for what, rows in RULE_LESS.items()},
    **{f"(made up) {what}": rows for what, rows in UNDER_A_STRAY_ROW.items()},
    **{f"(made up) {what}": rows for what, rows in UNDER_ITS_OWN_RULE.items()},
    **{f"(made up) {what}": rows for what, rows in UNDER_ONE_TRANSCRIPT_ROW.items()},
    "(made up) a dialog rlx knows nothing of under a 'Select model' row": (
        shots.A_DIALOG_NOBODY_KNOWS_UNDER_A_MODEL_TITLE
    ),
}
"""What still needs the person before an agent's first hook (``fleet._start_dialog``): any
dialog its screen names but a picker the person opened (RA9b). A question Claude Code asks (its
7 permission choosers, and one whose Yes is worded anew), the RA9 dialogs it puts up by itself,
its folder-trust question, its questions at its start (:data:`START_QUESTIONS`), and a dialog
rlx knows nothing of: unknown defaults to a need. The screens marked so are RECONSTRUCTED (the
tester of #805's) or made up, not captured."""


def test_the_choosers_with_a_yes_are_its_seven_permission_choosers_and_no_picker() -> None:
    """The premise of the two below (RA9b): the captures that ask with a Yes are the suite's
    seven permission choosers (2.1.341's two since, CC1), and no picker asks so (``/model``'s
    models say no Yes; the rest are no chooser at all)."""
    assert len(PERMISSION_CHOOSERS) == 7, list(PERMISSION_CHOOSERS)
    for what in PERMISSION_CHOOSERS:
        assert "permission chooser" in what or "first option is No" in what, what
    for picker, rows in PICKERS.items():
        assert not _asks_with_a_yes(rows), picker
    assert _asks_with_a_yes(A_YES_WORDED_ANEW), "a Yes worded anew is still one"
    for rows in (A_YES_WORDED_ANEW, A_YES_WORDED_ANEW_UNDER_AN_EDGE):
        asked = claude_screen.prompt_showing(rows)
        assert asked is not None and asked.yes_key is None, "none the captain presses (CC1)"
        assert _asks_with_a_yes(rows)


def test_a_picker_is_told_by_its_panel_edge_or_one_of_the_two_shapes_with_none() -> None:
    """RA9b (MAJOR 1, ruled on #8169): before an agent's first hook, any dialog the reader names
    is a need but a picker the person opened (``claude_screen.picker_opened``). 29 of the 31
    real picker captures show the panel's edge; the other two are 2.1.318's ``/config``
    scrolled past it and the model picker's ``Select a model``. Every capture is a picker for
    it exactly when it is one of the 31, and none is a question at Claude Code's start."""
    edged = [
        what
        for what, rows in PICKERS.items()
        if any(claude_screen.PANEL_EDGE.match(row) for row in claude_screen.strip_escapes(rows))
    ]
    assert len(edged) == 29, edged
    edgeless = {what: PICKERS[what] for what in PICKERS if what not in edged}
    assert any(rows == shots.MODEL_PICKER for rows in edgeless.values()), edgeless
    assert any("↑ to tabs" in rows[-1] for rows in edgeless.values()), edgeless
    pickers = list(PICKERS.values())
    for what, rows in _captures().items():
        assert claude_screen.picker_opened(rows) == (rows in pickers), what
        assert claude_screen.start_question(rows) is None, what


STRAY_ROWS = {
    "a stray edge": ("▔" * 60, shots.A_DIALOG_NOBODY_KNOWS_UNDER_A_STRAY_EDGE),
    "a 'Select model' row": ("Select model", shots.A_DIALOG_NOBODY_KNOWS_UNDER_A_MODEL_TITLE),
}
"""The tester of #805's fold (MINOR 1): a row that tells a picker, and the MADE-UP screen that
holds it in the transcript above :data:`shots.A_DIALOG_NOBODY_KNOWS`."""


@pytest.mark.parametrize("above", list(STRAY_ROWS))
def test_an_edge_or_a_model_title_in_the_transcript_makes_no_picker(above: str) -> None:
    """The tester of #805's fold (MINOR 1): ``claude_screen.picker_opened`` read the panel's
    edge and the model picker's title on every row of the pane, so a dialog rlx does not know
    under a transcript holding either read as a picker: no need before the first hook, held for
    good. It reads them only below the last rule, as ``start_question`` reads its words: the
    dialog under the transcript is no picker, while the same row below the dialog's rule, where
    a panel draws it, still tells one."""
    row, rows = STRAY_ROWS[above]
    assert claude_screen.modal_showing(rows) is not None, "a dialog the reader names"
    assert not claude_screen.picker_opened(rows)
    rule, *dialog = shots.A_DIALOG_NOBODY_KNOWS
    assert claude_screen.RULE.match(rule), "the premise: the dialog starts on a rule"
    assert claude_screen.picker_opened([rule, row, *dialog]), "below the rule, a picker's row"


@pytest.mark.parametrize(
    "screen", [*UNDER_A_STRAY_ROW, *UNDER_ITS_OWN_RULE, *UNDER_ONE_TRANSCRIPT_ROW]
)
def test_a_dialog_under_a_stray_edge_or_title_in_the_transcript_is_no_picker(screen: str) -> None:
    """RA9c (the tester of #805, seq 8337): a dialog rlx does not know, under the transcript's
    last reply with a stray edge or a lone ``Select model`` row above it, is a dialog the reader
    names and no picker. MINOR 1: drawn with no rule, as the permission chooser and the trust
    dialog are, it was read as one, the stray row being "below the last rule" when no rule is on
    screen; a reply under the row says it was the transcript's. NIT 3: under its own rule, the
    stray edge is under a transcript rule higher up, and only the LAST rule leaves it out. And
    (RA9c's check, seq 8441) a turn's status line, a tool's result or a live spinner under the
    row says so as well as a reply does."""
    rows = {**UNDER_A_STRAY_ROW, **UNDER_ITS_OWN_RULE, **UNDER_ONE_TRANSCRIPT_ROW}[screen]
    assert claude_screen.modal_showing(rows) is not None, "a dialog the reader names"
    assert not claude_screen.picker_opened(rows)


def test_every_real_picker_stays_one_under_a_stray_row_and_over_a_rule_left_under_it() -> None:
    """RA9c: each of the 31 real picker captures is still a picker under a transcript holding a
    stray edge or a lone ``Select model`` row and a reply (a picker's panel holds no transcript
    row, so the reply is above it). NIT 2 (the tester of #805, seq 8337): and over a rule left on
    its last row, as 2.1.318 leaves the top rule of the box a dialog was drawn over (its
    permission chooser's captures end on one): ``picker_opened`` sets that rule aside before it
    looks for the last one, or nothing would be below it, and each picker would be a need before
    the first hook."""
    for what, rows in PICKERS.items():
        for row in (STRAY_EDGE, STRAY_TITLE):
            assert claude_screen.picker_opened([row, *REPLIED, *rows]), (what, row)
        assert claude_screen.picker_opened([*rows, shots.REAL_RULE]), what


def _wrapped_before_a_dot(rows: Sequence[str]) -> list[list[str]]:
    """Each way a narrow pane can wrap one row of a picker just before one of its `` · ``, the
    rest of the row then starting ``· `` at the row's own indent (wrap-ansi's rule, which Ink
    uses, breaks at a space). Its edge is drawn to the pane's width and never wraps. A wrap that
    takes the tabs' footer off the last row is left out: RA9b reads that footer on the last row
    only (2.1.318's ``/config`` scrolled past its edge), with a ``·`` first on a row or not."""
    wrapped = []
    for at, row in enumerate(rows):
        if claude_screen.PANEL_EDGE.match(row):
            continue
        indent = row[: len(row) - len(row.lstrip())]
        for dot in re.finditer(" · ", row):
            rest = row[dot.start() + 1 :]
            if claude_screen.TABS_FOOTER.search(row) and not claude_screen.TABS_FOOTER.search(rest):
                continue
            wrapped.append([*rows[:at], row[: dot.start()], indent + rest, *rows[at + 1 :]])
    return wrapped


def test_every_real_picker_stays_one_with_a_row_wrapped_before_one_of_its_dots() -> None:
    """RA9c's check (seq 8441, MINOR 1): Claude Code joins a picker footer's keys, and a model's
    words, with `` · ``, and a narrow pane wraps the row, at some widths just before one: the
    next row starts ``· Enter to save``. RA9c first read a ``·`` first on a row as a turn's
    status line, the transcript's, and the panel's edge above it as the transcript's too: 13 of
    the 29 real pickers, re-wrapped at the widths that do so, read no picker, a need before the
    first hook, where RA9b read them right. A ``·`` is the transcript's only as a live spinner,
    so each real picker stays one, any one of its rows wrapped before any one of its dots: 66
    wraps of 26 pickers (the other five have no dot off their edge; 2.1.341's ``/config`` and
    ``/hooks`` added five, CC1)."""
    wrapped = {what: _wrapped_before_a_dot(rows) for what, rows in PICKERS.items()}
    assert (sum(map(len, wrapped.values())), sum(map(bool, wrapped.values()))) == (66, 26)
    for what, screens in wrapped.items():
        for rows in screens:
            assert claude_screen.picker_opened(rows), (what, rows)


@pytest.mark.parametrize("question", sorted(START_QUESTIONS))
def test_claude_code_s_questions_at_its_start_are_named_by_their_words(question: str) -> None:
    """RA9b (MAJOR 1, ruled on #8169): the ``.mcp.json`` servers question and the first-run theme
    choice are read by their words (RECONSTRUCTED screens), as the auto-mode setup is: dialogs
    Claude Code puts up by itself, which nothing types into, never a picker, under a panel's
    edge or not. ``/theme``'s picker asks the theme choice's question too, and is none: it says
    neither ``Let's get started`` nor ``To change this later``."""
    lines, named = START_QUESTIONS[question]
    assert claude_screen.modal_showing(lines) == named
    assert claude_screen.raised_dialog(lines) == named
    assert not claude_screen.picker_opened(lines)
    assert not pane_screen.ready(_claude(), lines)
    themes = [rows for what, rows in _captures().items() if "/theme picker" in what]
    assert len(themes) == 2 and all(claude_screen.picker_opened(rows) for rows in themes)
    assert all(claude_screen.start_question(rows) is None for rows in themes)


@pytest.mark.parametrize("when", ["before-its-first-hook", "after-its-stop"])
@pytest.mark.parametrize("question", sorted(START_QUESTIONS))
def test_an_agent_held_at_a_question_at_its_start_is_a_need_that_names_it(
    question: str,
    when: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RA9b (the tester of #805, MAJOR 1). A spawn in a repository that commits a
    ``.mcp.json`` sits at its servers question (a spawn's worktree is a new spelling of the
    project, which asks again), and a first run at its theme choice. At 676af214, before the
    first hook, neither read as a need: no Yes among its options, so no row, no ● and no bell,
    for good. It reads ``attention``, naming it. If Claude Code asks it after a hook (its Stop
    or its SessionStart said ``waiting``), it is read so as well."""
    lines, named = START_QUESTIONS[question]
    if when == "after-its-stop":
        _held(tmux, project, lines)
        _later(monkeypatch, QUIET)
    else:
        agent = _coder(project)
        tmux.set_command(agent.pane_id, "claude")
        tmux.screens[agent.pane_id] = list(lines)

    (status,) = fleet_service.list_agents(project)

    assert (status.state, status.detail) == ("attention", fleet_service.unread_dialog_detail(named))
    assert needs.agent_need(status) == needs.WAITING
    assert needs.agent_said(status, needs.WAITING) == "coder-1 is at a dialog: open it to answer"


@pytest.mark.parametrize("picker", list(PICKERS))
def test_a_picker_opened_before_the_first_hook_is_no_need_and_rings_no_bell(
    picker: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RA9b (the tester of #774, NIT 2): no hook has spoken for the row since it began (its
    hooks are not running), and the person opens a picker in its pane. ``fleet._start_dialog``
    read any dialog the screen names, so ``/hooks`` there was "at a dialog: open it to answer",
    a need that rang. The person is at it, and nothing needs them: the row reads as it did
    before they opened it, and nothing rings."""
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = list(shots.REAL_IDLE)
    (before,) = fleet_service.list_agents(project)
    read = tmux.captured.count(agent.pane_id)
    _drawn(tmux, agent, PICKERS[picker])
    _later(monkeypatch, timedelta(minutes=2))

    (status,) = fleet_service.list_agents(project)

    assert (status.state, needs.agent_need(status)) == (before.state, None), status.detail
    assert tmux.captured.count(agent.pane_id) > read, "read before its first hook, as ever"
    assert not needs.rings(needs.frame([before]), needs.frame([status])), "no bell"


def test_a_picker_over_a_rule_left_under_it_before_the_first_hook_is_no_need(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RA9c (the tester of #805, seq 8337, NIT 2): a real ``/hooks`` picker over a rule left on
    its last row (CONSTRUCTED from the real capture: 2.1.318 leaves the top rule of the box a
    dialog was drawn over), opened before the agent's first hook, reads as the picker it is: no
    need and no bell, as the picker alone does. Taking that rule for the last one would leave
    nothing below it, and the picker would be a need that rings."""
    hooks = next(rows for what, rows in PICKERS.items() if what.endswith("/hooks"))
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = list(shots.REAL_IDLE)
    (before,) = fleet_service.list_agents(project)
    _drawn(tmux, agent, [*hooks, shots.REAL_RULE])
    _later(monkeypatch, timedelta(minutes=2))

    (status,) = fleet_service.list_agents(project)

    assert claude_screen.modal_showing([*hooks, shots.REAL_RULE]) is not None, "the premise"
    assert (status.state, needs.agent_need(status)) == (before.state, None), status.detail
    assert not needs.rings(needs.frame([before]), needs.frame([status])), "no bell"


def test_a_model_picker_its_footer_wrapped_before_a_dot_before_the_first_hook_is_no_need(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RA9c's check (seq 8441, MINOR 1): the real ``/model`` picker of 2.1.327, its footer
    wrapped as a 44-column pane wraps it (MADE UP from its 50-column capture: the second row
    starts ``· Enter to save``), opened before the agent's first hook, reads as the picker it
    is: no need and no bell. RA9c first read that row as a turn's status line and the panel's
    edge above it as the transcript's, and the picker was a need that rang."""
    rows = _captures()[MODEL_PICKER_AT_50]
    assert rows[-2:] == FOOTER_AT_50, "the premise: the capture's footer, wrapped at 50"
    wrapped = [*rows[:-2], *FOOTER_AT_44]
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = list(shots.REAL_IDLE)
    (before,) = fleet_service.list_agents(project)
    _drawn(tmux, agent, wrapped)
    _later(monkeypatch, timedelta(minutes=2))

    (status,) = fleet_service.list_agents(project)

    assert claude_screen.modal_showing(wrapped) is not None, "the premise"
    assert (status.state, needs.agent_need(status)) == (before.state, None), status.detail
    assert not needs.rings(needs.frame([before]), needs.frame([status])), "no bell"


@pytest.mark.parametrize("asking", list(ASKED_BEFORE_ANY_HOOK))
def test_a_question_before_the_first_hook_is_still_a_need_that_rings(
    asking: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other way: before any hook, a question Claude Code asks (its permission chooser, in
    an agent whose hooks never run, which no ``Notification`` tells of), a dialog it puts up by
    itself and its folder-trust question still read ``attention``: a need, which rings once. So
    does every other dialog its screen names that is no picker (RA9b, MAJOR 1 of #8169): its
    questions at its start, its warnings, and one rlx knows nothing of, which defaults to a
    need. At 676af214 the ones with no Yes among their options read no need."""
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = list(shots.REAL_IDLE)
    (before,) = fleet_service.list_agents(project)
    _drawn(tmux, agent, ASKED_BEFORE_ANY_HOOK[asking])
    _later(monkeypatch, timedelta(minutes=2))

    (status,) = fleet_service.list_agents(project)

    assert (status.state, needs.agent_need(status)) == ("attention", needs.WAITING), status.detail
    assert needs.rings(needs.frame([before]), needs.frame([status])), "one bell"


@pytest.mark.parametrize(
    "lines", [shots.BOXED_TABLE, shots.BOXED_SHELL_LOG], ids=["a-rounded-table", "a-shell-log"]
)
def test_a_boxed_table_or_log_with_one_marked_row_is_no_chooser(lines: Sequence[str]) -> None:
    """Review of #774, NIT 5: no input box drawn, and a box at the bottom of the pane with one
    row led by the mark. A chooser's other options start where its highlighted one's text
    does; a table's columns are split by ``│``, and a shell log's lines start under its
    prompt's mark. Neither is a dialog, so neither is a need."""
    assert claude_screen.input_box_at(claude_screen.tail(lines)) is None, "the premise"
    assert not claude_screen.boxed_chooser(claude_screen.tail(lines))
    assert claude_screen.modal_showing(lines) is None
    assert claude_screen.boxed_chooser(claude_screen.tail(shots.BOXED_CHOOSER)), "still one"


def test_a_pane_quiet_since_before_its_stop_is_read_once(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester of #774, NIT 3, asked that such a pane be left unread: what it shows, the hook
    told of. It is not so of a form no hook tells of, and any later hook of an agent held at one
    made its pane "quiet since before" that hook, the need gone with the form still up. So the
    screen decides, one capture for as long as the pane draws nothing."""
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    _drawn(tmux, agent, shots.TEACH_AUTO_MODE, at=-2)
    _board_session(agent, "waiting")
    _later(monkeypatch, QUIET)

    for _ in range(3):
        (status,) = fleet_service.list_agents(project)
        assert (status.state, needs.agent_need(status)) == ("attention", needs.WAITING)
    assert tmux.captured.count(agent.pane_id) == 1, "read once"


def test_a_dialog_drawn_in_its_hook_s_own_second_is_read(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RA9b: tmux keeps a pane's output time in whole seconds and the hook stamps microseconds,
    so a form drawn right after the hook can carry an earlier time than it. Read, a need."""
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    _board_session(agent, "waiting")
    assert agent.session_id is not None
    hooked = datetime.now(UTC).replace(microsecond=999_999)
    with store_session() as store:
        assert isinstance(store, SqliteStore)
        store._conn.execute(
            "UPDATE team_session SET last_seen_at = ? WHERE id = ?",
            (hooked.isoformat(), agent.session_id),
        )
        store._conn.commit()
    tmux.screens[agent.pane_id] = list(shots.TEACH_AUTO_MODE)
    tmux.output_at[agent.pane_id] = hooked.replace(microsecond=0)  # its second, before it
    _later(monkeypatch, QUIET)

    (status,) = fleet_service.list_agents(project)

    assert status.session is not None and status.session.last_seen_at == hooked, "the premise"
    assert (status.state, status.detail) == ("attention", fleet_service.unread_dialog_detail(TEACH))
    assert needs.agent_need(status) == needs.WAITING


def test_a_quiet_turn_s_tick_takes_one_capture_for_both_reads(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #774, NIT 4: a quiet ``working`` row is asked whether its box is idle (#123)
    and whether a dialog Claude Code put up holds it (RA9). One capture serves both on a
    tick, and neither read is taken again while the pane prints nothing (#104)."""
    agent = _coder(project)
    _board_session(agent, "working")
    tmux.set_command(agent.pane_id, "claude")
    _drawn(tmux, agent, shots.TEACH_AUTO_MODE)
    _later(monkeypatch, timedelta(minutes=2))

    assert fleet_service.list_agents(project)[0].state == "attention"
    assert tmux.captured.count(agent.pane_id) == 1, "one capture for both reads"
    assert fleet_service.list_agents(project)[0].state == "attention"
    assert tmux.captured.count(agent.pane_id) == 1, "and neither again: nothing was printed"


def test_the_session_rating_survey_over_a_ready_box_is_no_need(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rating survey sits over a box still ready for a typed line: the agent is at its
    prompt, and nothing holds it."""
    agent = _held(tmux, project, shots.RATING_ABOVE_BOX)
    _later(monkeypatch, QUIET)
    assert claude_screen.modal_showing(shots.RATING_ABOVE_BOX) is not None, "the premise"

    (status,) = fleet_service.list_agents(project)

    assert (status.state, needs.agent_need(status)) == ("waiting", None)
    assert agent.pane_id in tmux.captured, "read, and found ready"
