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

The 'Teach auto mode' screen is RECONSTRUCTED from Claude Code 2.1.335's own strings, not
captured (``tests/captain_screens.TEACH_AUTO_MODE``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core.agent_adapters import claude_screen, get_adapter
from aisquare.core.agent_adapters.types import screen_of
from aisquare.core.tmux import TmuxError
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import needs
from aisquare.services.captain import screen as pane_screen
from tests import captain_screens as shots
from tests import test_fleet_service as fleet_suite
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

TEACH = claude_screen.TEACH_AUTO_MODE_SAID
UNKNOWN = claude_screen.UNKNOWN_DIALOG_SAID

DIALOGS = {
    "teach-auto-mode": (shots.TEACH_AUTO_MODE, TEACH),
    "teach-auto-mode-60-columns": (shots.TEACH_AUTO_MODE_60, TEACH),
    "teach-auto-mode-with-a-footer": (shots.TEACH_AUTO_MODE_FOOTED, TEACH),
    "a-boxed-chooser": (shots.BOXED_CHOOSER, UNKNOWN),
}
"""Each RA9 screen, and what the reader names it."""

BUSY = {
    "a-turn-printing-a-boxed-chooser": shots.BUSY_BOXED_OUTPUT,
    "a-reply-quoting-the-form": shots.TEACH_AUTO_MODE_QUOTED,
    "a-banner-in-a-box": shots.BOXED_BANNER,
    "working-mid-turn": shots.REAL_WORKING,
    "a-list-mid-turn": shots.MID_TURN_LIST,
    "working-quoting-a-chooser": shots.WORKING_QUOTING,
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
    assert claude_screen.composer_text(lines) is None, "no box: nothing reads it as a draft"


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
    assert changed == {"RA9: teach": (None, TEACH), "RA9: boxed chooser": (None, UNKNOWN)}


# --- nothing types into it ---------------------------------------------------------------------

TYPED_INTO = ["teach-auto-mode", "teach-auto-mode-60-columns", "a-boxed-chooser"]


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


def _pickers() -> dict[str, list[str]]:
    """Every real capture of a Claude Code picker the suite holds (``fixtures/agent_screens``:
    ``/model``, ``/config``, ``/resume``, ``/permissions``, ``/hooks``, ``/memory``,
    ``/status``, ``/theme`` and ``/help``, 2.1.318 and 2.1.327, 50x12 to 120x40), by a short
    id: what the person opens with a slash command."""
    found: dict[str, list[str]] = {}
    for n, (what, rows) in enumerate(_captures().items(), start=1):
        command = re.search(r"'s (/\w+) ", what)
        if command or "picker" in what:
            found[f"{n:02d}-{command.group(1) if command else '/model'}"] = rows
    return found


PICKERS = _pickers()


def test_the_suite_holds_29_real_picker_captures_and_the_reader_names_each() -> None:
    """The premise of the two below (review of #774: 29 of 29 flipped): each picker is a
    dialog a typed line must not go into, and none is one Claude Code put up by itself."""
    assert len(PICKERS) == 29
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


def test_a_pane_quiet_since_before_its_stop_is_not_read(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester of #774, NIT 3: only a pane that drew something at or after its last hook's
    second is read for a dialog after a turn. One quiet since before its Stop shows what the
    turn left, which the hook told of: no capture, and the row reads ``waiting``. Here it is
    the form, drawn two seconds before the Stop, that the rule leaves unread."""
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    _drawn(tmux, agent, shots.TEACH_AUTO_MODE, at=-2)
    _board_session(agent, "waiting")
    _later(monkeypatch, QUIET)

    (status,) = fleet_service.list_agents(project)

    assert (status.state, needs.agent_need(status)) == ("waiting", None)
    assert tmux.captured.count(agent.pane_id) == 0, "not read"


def test_a_quiet_turn_s_tick_takes_one_capture_for_both_reads(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #774, NIT 4: a quiet ``working`` row is asked whether its box is idle (#123)
    and whether a dialog Claude Code put up holds it (RA9). One capture serves both on a
    tick, and the dialog read is not taken again while the pane prints nothing."""
    agent = _coder(project)
    _board_session(agent, "working")
    tmux.set_command(agent.pane_id, "claude")
    _drawn(tmux, agent, shots.TEACH_AUTO_MODE)
    _later(monkeypatch, timedelta(minutes=2))

    assert fleet_service.list_agents(project)[0].state == "attention"
    assert tmux.captured.count(agent.pane_id) == 1, "one capture for both reads"
    assert fleet_service.list_agents(project)[0].state == "attention"
    assert tmux.captured.count(agent.pane_id) == 2, "the idle read's; the dialog read held"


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
