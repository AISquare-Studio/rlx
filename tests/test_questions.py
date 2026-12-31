"""QM1: an agent's question goes to its manager first.

- Claude Code asks "Do you want to proceed?" with a countdown once auto mode blocked three calls
  in a row: the row reads as asking for as long as the question stands, and the question reads the
  same at every second.
- After a turn that ended on a blocked call it draws a panel over its input box, "Run anyway?",
  which no hook tells of.
- The agent's own manager is told of either, once, and the person hears of it where no manager can
  answer, or none did in time.

The screens are as they were recorded on Claude Code 2.1.358, with made-up commands.
"""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.cli import fleet as fleet_cli
from aisquare.core import claude_screen
from aisquare.core.config import AppConfig, FleetSettings
from aisquare.core.store import store_session
from aisquare.models import BOSSMAN, FleetAgent, FleetAgentStatus, ProjectInfo, TeamEvent
from aisquare.services import autostop, needs, questions, remote_needs
from aisquare.services import fleet as fleet_service
from aisquare.services import project as project_service
from tests import captain_screens as shots
from tests import test_delivery_guards as guards
from tests import test_fleet_service as fleet_suite
from tests import test_managers_fleet as managers_suite
from tests import test_teach_auto_mode as closing_suite
from tests.captain_screens import MARK
from tests.test_fleet_service import FakeTmux, _board_session
from tests.test_managers_fleet import Pair
from tests.test_teach_auto_mode import Panes

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
typed_first_lines = fleet_suite.typed_first_lines
claude_box = fleet_suite.claude_box
pair = managers_suite.pair
panes = closing_suite.panes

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


# --- the question as rlx reads it -------------------------------------------------------------

CODEX_MARK = "\u203a"
CODEX_ASKS = [
    "\u2022 Running make deploy",
    "",
    "  Would you like to run the following command?",
    "",
    "  Reason: put the build up",
    "",
    "  $ make deploy",
    "",
    f"{CODEX_MARK} 1. Yes, proceed (y)",
    "  2. Yes, and don't ask again for commands that start with `make deploy` (p)",
    "  3. No, and tell Codex what to do differently (esc)",
    "",
    "  Press enter to confirm or esc to cancel",
]


def _agent(kind: str = "claude-code") -> FleetAgent:
    return FleetAgent(
        id="a",
        project_id="p",
        label="coder-1",
        role="coder",
        cwd=Path("/srv"),
        window_id="@1",
        pane_id="%1",
        created_at=datetime.now(tz=UTC),
        agent=kind,
    )


def _read(rows: Sequence[str], kind: str = "claude-code") -> questions.Question:
    found = questions.read(_agent(kind), rows)
    assert found is not None
    return found


def test_a_question_is_known_by_all_it_shows_but_the_seconds_and_the_drawing() -> None:
    first = _read(_asks(left="1:59"))

    assert _read(_asks(left="0:07")).id == first.id, "another second"
    moved = [row.replace(f" {MARK} 1.", "   1.") for row in _asks(left="1:59")]
    moved = [row.replace("   3. No", f" {MARK} 3. No") for row in moved]
    assert _read(moved).id == first.id, "the mark at another answer"
    assert _read(_asks(left="1:59", width=60)).id == first.id, "a narrower window"
    assert _read(_asks()).id != first.id, "not auto mode's"
    assert _read(_asks("make deploy TO=live", left="1:59")).id != first.id


def test_a_long_command_is_read_from_its_first_row() -> None:
    """The reader of the options keeps the last rows alone: what a long command begins with was
    neither shown nor told apart."""
    long = [f" step {n} && \\" for n in range(30)]
    rows = _asks("make deploy")
    at = rows.index(INNER) + 1
    first, other = (
        [*rows[:at], *long, *rows[at:]],
        [*rows[:at], " rm -r build &&", *long, *rows[at:]],
    )

    assert _read(first).id != _read(other).id
    assert " rm -r build &&" in _read(other).rows
    assert _read(other).wants.startswith("Bash command: rm -r build && step 0")
    assert len(_read(other).wants) == questions.SHOWN


@pytest.mark.parametrize(
    ("rows", "kind", "wants", "no"),
    [
        (_asks(), "claude-code", "Bash command: make deploy", "Escape"),
        (_asks(left="1:10"), "claude-code", "Bash command: make deploy", "Escape"),
        (
            _panel(),
            "claude-code",
            "Run anyway? Auto mode blocked it: Undermining Oversight Claude says: Put the build up "
            "make deploy",
            None,
        ),
        (CODEX_ASKS, "codex", "$ make deploy", "Escape"),
    ],
    ids=["a permission", "auto mode's", "the panel", "Codex's"],
)
def test_what_the_agent_wants_is_said_in_a_line(
    rows: list[str], kind: str, wants: str, no: str | None
) -> None:
    question = _read(rows, kind)

    assert (question.wants, question.no) == (wants, no)
    assert any("make deploy" in row for row in question.rows)


@pytest.mark.parametrize(
    "rows",
    [
        shots.REAL_TRUST,
        shots.MODEL_PICKER,
        shots.TEACH_AUTO_MODE,
        shots.TEACH_AUTO_MODE_ASKED,
        shots.A_DIALOG_NOBODY_KNOWS,
        shots.REAL_IDLE,
        shots.REAL_WORKING,
        [],
    ],
    ids=["trust", "a picker", "the form", "teach", "unknown", "idle", "at work", "nothing"],
)
def test_what_only_a_person_answers_is_no_question_here(rows: list[str]) -> None:
    assert questions.read(_agent(), rows) is None


@pytest.mark.parametrize("kind", ["opencode", "kimi", "one-rlx-does-not-know"])
def test_another_agents_screen_is_not_read(kind: str) -> None:
    assert questions.read(_agent(kind), _asks()) is None


def test_a_secret_in_a_command_is_masked_everywhere() -> None:
    key = "ghp_" + "a1B2" * 9
    question = _read(_asks(f"GITHUB_TOKEN={key} make deploy"))

    assert key not in question.wants and not any(key in row for row in question.rows)
    assert "make deploy" in question.wants


# --- who is told ------------------------------------------------------------------------------


class Asking:
    """Two managers, `manager` with `coder-1` and `docs` with `coder-2`, and what a look does."""

    def __init__(self, pair: Pair, panes: Panes, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pair, self.panes, self.monkeypatch = pair, panes, monkeypatch
        self.project = pair.project

    def asks(
        self, label: str = "coder-1", rows: Sequence[str] | None = None, *, hook: bool = True
    ) -> FleetAgent:
        """``label`` stands at a question, which its hook tells of."""
        row = self.pair.now()[label]
        if hook:
            _board_session(row, "attention")
        self.panes.draw(row.pane_id, _asks() if rows is None else rows, ago=10)
        return row

    def look(self) -> int:
        self.monkeypatch.setattr(questions, "_next_look", 0.0)
        return questions.look()

    def status(self, label: str = "coder-1", *, later: float = 0) -> FleetAgentStatus:
        """``label``'s row as a listing has it, ``later`` minutes from now."""
        with self.monkeypatch.context() as patched:
            if later:
                now = datetime.now(tz=UTC) + timedelta(minutes=later)
                patched.setattr(fleet_service, "_now", lambda: now)
            rows = fleet_service.list_agents(self.project)
        return next(status for status in rows if status.agent.label == label)

    def need(self, label: str = "coder-1", *, later: float = 0) -> str | None:
        return needs.agent_need(self.status(label, later=later))

    def told(self) -> list[TeamEvent]:
        with store_session() as store:
            found = store.recent_events(self.project.id, limit=200)
        return [event for event in found if "asks in its window" in event.text]


@pytest.fixture
def asking(pair: Pair, panes: Panes, monkeypatch: pytest.MonkeyPatch) -> Asking:
    monkeypatch.setattr(questions, "_no_panel", {})
    return Asking(pair, panes, monkeypatch)


def test_its_own_manager_is_told_once_and_woken(asking: Asking) -> None:
    asking.asks()

    assert asking.look() == 1
    (told,) = asking.told()
    with store_session() as store:
        project = store.get_project(asking.project.id)
    assert project is not None
    assert told.text == (
        f"coder-1 asks in its window: Bash command: make deploy (question {_read(_asks()).id}). "
        f"Read it whole: `{project_service.fleet_command('dismiss', project, 'coder-1')}`"
    )
    assert told.kind == "note" and told.to_role == "manager" and told.manager == "manager"
    assert asking.pair.nudged() == ["manager"], "and docs, whose agent it is not, is left alone"
    assert asking.look() == 0
    asking.asks(rows=_asks("make deploy TO=live"))
    assert asking.look() == 1, "the next question is another"


def test_meanwhile_nothing_calls_the_person_and_every_list_says_who_is_asked(
    asking: Asking,
) -> None:
    row = asking.asks()
    before = asking.status()
    asking.look()
    status = asking.status()

    for shown in (before, status):
        assert (shown.state, shown.detail) == ("waiting", "asks its manager")
        assert needs.agent_need(shown) is None
    assert "asks its manager" in fleet_cli._agent_line(status)
    assert "NEEDS YOU" not in fleet_cli._agent_line(status)
    assert status.session is not None
    assert needs.session_state(status.session.state, status) == "waiting"
    assert _phone(asking, status) == []
    assert fleet_service.status_of(row).state == "attention", "a tell still finds it at a question"


def _phone(asking: Asking, status: FleetAgentStatus) -> list[str]:
    """The kinds of the cards that Remote makes of ``status``."""
    cards = remote_needs.needs_from_agent(
        status,
        project=asking.project,
        events=[],
        tail=None,
        now=datetime.now(tz=UTC),
        manager_live=True,
    )
    return [card.kind for card in cards]


def _stopped(asking: Asking) -> None:
    fleet_service.stop(asking.project, "manager", force=True)


def _paused(asking: Asking) -> None:
    fleet_service.pause_agent(asking.project, "manager")


def _at_its_limit(asking: Asking) -> None:
    with store_session() as store:
        store.mark_limited(
            asking.pair.manager.session_id or "", datetime.now(tz=UTC) + timedelta(hours=2)
        )


def _at_a_question(asking: Asking) -> None:
    asking.asks("manager")


def _pane_gone(asking: Asking) -> None:
    asking.panes.tmux.vanish(asking.pair.manager.pane_id)


def _a_persons(asking: Asking) -> None:
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE fleet_agent SET spawned_by = 'user' WHERE id = ?", (asking.pair.coder.id,)
        )
        store._conn.commit()  # type: ignore[attr-defined]


def _set_to(minutes: float) -> Callable[[Asking], None]:
    def do(asking: Asking) -> None:
        config = AppConfig(fleet=FleetSettings(manager_answers_minutes=minutes))
        asking.monkeypatch.setattr(questions, "load_config", lambda: config)

    return do


PERSONS = {
    "no manager runs": _stopped,
    "its manager is paused": _paused,
    "its manager is at its limit": _at_its_limit,
    "its manager is at a question itself": _at_a_question,
    "its manager's window is gone": _pane_gone,
    "a person started it": _a_persons,
    "switched off": _set_to(0),
}


@pytest.mark.parametrize("case", list(PERSONS))
def test_the_person_is_called_at_once_where_no_manager_can_answer(
    case: str, asking: Asking
) -> None:
    PERSONS[case](asking)
    asking.asks()

    status = asking.status()
    assert (status.state, status.detail) == ("attention", None)
    assert needs.agent_need(status) == needs.WAITING
    told = asking.look()
    assert told == 0 or case == "its manager is at a question itself", "Bossman is not here either"
    assert asking.told() == []
    assert asking.need() == needs.WAITING
    assert _phone(asking, asking.status()) != []


def test_the_person_is_called_once_the_ten_minutes_are_over(asking: Asking) -> None:
    asking.asks()
    asking.look()

    assert asking.need(later=9.8) is None
    assert asking.need(later=10.1) == needs.WAITING


def test_the_minutes_are_the_settings(asking: Asking) -> None:
    _set_to(3)(asking)
    asking.asks()
    asking.look()

    assert asking.need(later=2.9) is None and asking.need(later=3.1) == needs.WAITING


@pytest.mark.parametrize("rows", [shots.A_DIALOG_NOBODY_KNOWS, []], ids=["unknown", "blank"])
def test_a_question_that_rlx_cannot_read_is_the_persons_within_the_minute(
    rows: list[str], asking: Asking
) -> None:
    asking.asks(rows=rows)

    assert asking.look() == 0 and asking.told() == []
    assert asking.need(later=1) == needs.WAITING


def test_nobody_looks_so_the_person_is_called_within_the_minute(asking: Asking) -> None:
    asking.asks()

    assert asking.need(later=0.5) is None
    assert asking.need(later=1) == needs.WAITING


def test_the_managers_own_question_goes_to_bossman(asking: Asking) -> None:
    asking.asks("manager")
    assert asking.need("manager") == needs.WAITING, "nobody but the person, as before"
    assert asking.look() == 0

    asking.pair.start(BOSSMAN)
    asking.pair.read_all()
    asking.asks("manager")

    assert asking.look() == 1
    (told,) = asking.told()
    assert told.to_role == BOSSMAN and told.text.startswith("manager asks in its window: ")
    assert asking.pair.nudged() == [BOSSMAN]
    status = asking.status("manager")
    assert (status.state, status.detail) == ("waiting", "asks Bossman")
    assert asking.need("manager", later=11) == needs.WAITING


def test_bossmans_own_question_is_the_persons(asking: Asking) -> None:
    asking.pair.start(BOSSMAN)
    asking.asks(BOSSMAN)

    assert asking.need(BOSSMAN) == needs.WAITING
    assert asking.look() == 0 and asking.told() == []


# --- the panel, of which no hook tells ----------------------------------------------------------


def test_the_panel_is_found_told_and_the_persons_when_nobody_answers(asking: Asking) -> None:
    asking.asks(rows=_panel(), hook=False)
    assert asking.status().detail is None

    assert asking.look() == 1
    (told,) = asking.told()
    assert "Run anyway? Auto mode blocked it" in told.text and "make deploy" in told.text
    assert asking.status().detail == "asks its manager" and asking.need() is None
    late = asking.status(later=11)
    assert (late.state, late.detail) == ("attention", questions.RUN_ANYWAY)
    assert needs.waiting_said(late) == "coder-1 asks to run what was blocked: open it to answer"
    assert _phone(asking, late) != []


def test_the_panel_is_over_with_the_next_message(asking: Asking) -> None:
    row = asking.asks(rows=_panel(), hook=False)
    asking.look()
    with store_session() as store:
        store.mark_prompted(row.session_id or "", datetime.now(tz=UTC))

    assert asking.status().detail is None and asking.need(later=11) is None
    asking.panes.draw(row.pane_id, guards._box(), ago=10)
    asking.look()
    with store_session() as store:
        assert questions.marks(store) == {}


def test_a_waiting_agents_window_is_read_once_for_each_change(asking: Asking) -> None:
    pane = asking.pair.coder.pane_id
    asking.look()
    looks = asking.panes.tmux.captured.count(pane)
    asking.look()

    assert asking.panes.tmux.captured.count(pane) == looks
    asking.panes.draw(pane, _panel(), ago=8)
    assert asking.look() == 1


# --- one that is gone -----------------------------------------------------------------------------


def test_an_esc_in_the_window_ends_it_for_the_board_too(asking: Asking) -> None:
    """No hook tells of it: the row went on asking until the agent's next turn."""
    row = asking.asks()
    asking.look()
    asking.panes.draw(row.pane_id, guards._box(), ago=10)

    assert asking.look() == 0
    status = asking.status()
    assert (status.state, status.detail) == ("waiting", None)
    assert status.session is not None and status.session.state == "waiting"
    with store_session() as store:
        assert questions.marks(store) == {}


def test_a_window_that_was_just_drawn_is_not_taken_for_at_rest(asking: Asking) -> None:
    """The hook of the next question comes before it is drawn."""
    row = asking.asks()
    asking.panes.draw(row.pane_id, guards._box(), ago=1)
    asking.look()

    with store_session() as store:
        session = store.get_session(row.session_id or "")
    assert session is not None and session.state == "attention"


def test_two_that_look_at_once_tell_once(asking: Asking) -> None:
    row = asking.asks()
    place = fleet_service.resolve_place(row)
    assert isinstance(place, fleet_service.Placed)
    with store_session() as store:
        session = store.get_session(row.session_id or "")
    assert session is not None
    both = [questions._look_at_one(place, session, None, None) for _ in range(2)]

    assert both == [True, False] and len(asking.told()) == 1


def test_an_agent_that_ended_leaves_no_mark(asking: Asking) -> None:
    asking.asks()
    asking.look()
    fleet_service.stop(asking.project, "coder-1", force=True)
    asking.look()

    with store_session() as store:
        assert questions.marks(store) == {}


def test_an_agent_that_asks_its_manager_is_not_stopped_as_finished(asking: Asking) -> None:
    row = asking.asks()
    asking.look()

    assert autostop.pane_refusal(row, _asks()) is not None
    assert autostop.pane_refusal(row, guards._box()) is None
