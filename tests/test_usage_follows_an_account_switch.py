"""Each turn's usage counts under the account it ran on, after an agent moves to another (AW2).

An agent moved to another account (``fleet switch``, the usage-limit hand-over, a restart onto
another account) resumes its session: the same id, appending to the transcript in the folder of
the account it began on. The usage figures filed a session under the account whose folder holds
its transcript, so every turn after the move counted under the account it had left. Every
process of a session is a fleet row with its account and its start, so each turn is counted
under the one that was running when it ended (``core.session_runs``), whichever wrote it down,
the Stop hook or the sweep.

The fleet rows here are written as the fleet writes them, but for
:func:`test_a_real_fleet_switch_splits_the_session_it_resumes`, where ``fleet switch`` writes
its own.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.views.usage_stats import MOVED_NOTE, accounts_table
from aisquare.core import claude_accounts as core
from aisquare.core.session_runs import SessionRun, SessionRuns
from aisquare.core.store import FLEET_HELD, store_session
from aisquare.models import (
    ClientReason,
    FleetAgent,
    LaunchSpec,
    ProjectInfo,
    UsageAccountRow,
    UsageStats,
)
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks as hooks_service
from aisquare.services import metrics as metrics_service
from aisquare.services import usage_stats
from tests.projects import add_project
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _two_slots_with_usage,
    _with_transcript,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.usage_stats_support import (
    IST,
    NOW,
    Machine,
    pin_hook_clock,
    project_folder,
    prompt,
    request,
    tokens,
    write,
)

SESSION = "11111111-2222-3333-4444-555555555555"
OTHER = "99999999-2222-3333-4444-555555555555"


def _at(hour: int, minute: int = 0) -> datetime:
    """``hour:minute`` IST on the stats clock's day."""
    return NOW.replace(hour=hour, minute=minute)


def _turn(at: datetime, name: str, cwd: Path, cache_read: int) -> list[dict[str, object]]:
    """One turn that ended at ``at``: a prompt and the request that answered it."""
    return [
        prompt(at - timedelta(seconds=5), cwd=cwd),
        request(at, f"msg_{name}", cwd=cwd, cache_read=cache_read),
    ]


def _ran(
    slot: int | None,
    since: datetime,
    *,
    session: str | None = SESSION,
    agent: str = "claude-code",
    took_over: str | None = None,
) -> str:
    """A fleet row: one process of ``session`` on account ``slot`` from ``since``, the one
    before it ended, as a move ends it. Its id."""
    row = f"agt_{session}_{slot}_{since:%H%M}"
    with store_session() as store:
        before = store.fleet_agent_for_session(session or "")
        if before is not None:
            store.end_fleet_agent(before.id, ended_by="stopped")
        store.upsert_fleet_agent(
            FleetAgent(
                id=row,
                project_id="prj_x",
                label=f"coder-{(session or '')[:1]}",
                role="coder",
                agent=agent,
                pane_id="%1",
                session_id=session,
                cwd=Path("/work"),
                account_slot=slot,
                launch_spec=LaunchSpec(binary="claude", took_over=took_over),
                created_at=since.astimezone(UTC),
            )
        )
    return row


def _stats() -> UsageStats:
    return usage_stats.stats("7d", now=NOW, tz=IST)


def _by_slot(stats: UsageStats | None = None) -> dict[int | None, tuple[int, int]]:
    """Slot → ``(turns, tokens)``, as the Accounts block and ``metrics stats`` show them."""
    rows: list[UsageAccountRow] = (stats or _stats()).accounts.rows
    return {row.slot: (row.turns, row.tokens.total) for row in rows}


def _read(how: str, machine: Machine, transcript: Path, at: datetime) -> None:
    """What was written by ``at`` is recorded: by a sweep, or by the turn's own Stop hook."""
    if how == "sweep":
        usage_stats.sweep(now=at, tz=IST)
        return
    with pytest.MonkeyPatch.context() as patch:
        pin_hook_clock(patch, at)
        hooks_service.turn_stopped(
            machine.root / "repos" / "alpha", session_id=SESSION, transcript_path=str(transcript)
        )


# --- moved once, moved twice ------------------------------------------------------------


@pytest.mark.parametrize("how", ["sweep", "stop hook"])
def test_a_session_moved_once_counts_each_turn_where_it_ran(machine: Machine, how: str) -> None:
    alpha = machine.repo("alpha")
    add_project(alpha)
    machine.account(3, "pro")
    machine.account(2, "max")
    _ran(2, _at(8))
    transcript = machine.session(2, alpha, SESSION, *_turn(_at(8, 10), "a1", alpha, 1_000))
    _read(how, machine, transcript, _at(8, 10))
    write(transcript, *_turn(_at(8, 20), "a2", alpha, 2_000))
    _read(how, machine, transcript, _at(8, 20))

    _ran(3, _at(9))
    write(transcript, *_turn(_at(9, 10), "b1", alpha, 40_000))
    _read(how, machine, transcript, _at(9, 10))

    stats = _stats()
    assert _by_slot(stats) == {
        2: (2, tokens(cache_read=1_000) + tokens(cache_read=2_000)),
        3: (1, tokens(cache_read=40_000)),
    }
    assert stats.sessions == 1 and [row.sessions for row in stats.accounts.rows] == [1, 1]
    assert stats.accounts.active == 2


@pytest.mark.parametrize("third", [4, 2], ids=["on to a third", "back to the first"])
@pytest.mark.parametrize("in_one_sweep", [True, False], ids=["swept once", "swept each time"])
def test_a_session_moved_twice_splits_in_three(
    machine: Machine, third: int, in_one_sweep: bool
) -> None:
    alpha = machine.repo("alpha")
    machine.account(4)
    spent: dict[int, int] = {}
    transcript = machine.transcript(2, alpha, SESSION)
    for slot, hour, cache_read in ((2, 8, 1_000), (3, 9, 20_000), (third, 10, 300_000)):
        _ran(slot, _at(hour))
        write(transcript, *_turn(_at(hour, 10), f"m{hour}", alpha, cache_read))
        spent[slot] = spent.get(slot, 0) + tokens(cache_read=cache_read)
        if not in_one_sweep:
            usage_stats.sweep(now=_at(hour, 30), tz=IST)
    usage_stats.sweep(now=NOW, tz=IST)

    found = _by_slot()
    assert {slot: total for slot, (_, total) in found.items()} == spent
    assert sum(turns for turns, _ in found.values()) == 3


def test_past_turns_recorded_before_this_are_split_too(machine: Machine) -> None:
    """The split is made as the turns are read, from rows every release has written: a move
    made, and swept, before the upgrade counts right after it with nothing recorded again."""
    alpha = machine.repo("alpha")
    machine.account(3)
    transcript = machine.transcript(2, alpha, SESSION)
    write(transcript, *_turn(_at(8, 10), "a", alpha, 1_000), *_turn(_at(9, 10), "b", alpha, 5_000))
    usage_stats.sweep(now=NOW, tz=IST)
    assert _by_slot() == {2: (2, tokens(cache_read=1_000) + tokens(cache_read=5_000))}

    _ran(2, _at(8))
    _ran(3, _at(9))

    assert _by_slot() == {2: (1, tokens(cache_read=1_000)), 3: (1, tokens(cache_read=5_000))}


# --- the edges of a move ------------------------------------------------------------------


def test_a_turn_cut_off_by_the_move_stays_with_the_account_it_ran_on(machine: Machine) -> None:
    """An agent killed mid-turn leaves requests no hook recorded. The first Stop on the new
    account reads them with its own turn: two turns, one each, and the closed turn's metrics
    row is filled with its own tokens alone."""
    alpha = machine.repo("alpha")
    add_project(alpha)
    machine.account(3)
    _ran(2, _at(8))
    transcript = machine.session(2, alpha, SESSION, *_turn(_at(8, 10), "a1", alpha, 1_000))
    _read("stop hook", machine, transcript, _at(8, 10))
    write(transcript, *_turn(_at(8, 50), "cut", alpha, 7_000))  # killed: no Stop, no SessionEnd

    _ran(3, _at(9))
    write(transcript, *_turn(_at(9, 10), "b1", alpha, 40_000))
    _read("stop hook", machine, transcript, _at(9, 10))

    assert _by_slot() == {
        2: (2, tokens(cache_read=1_000) + tokens(cache_read=7_000)),
        3: (1, tokens(cache_read=40_000)),
    }
    with store_session() as store:
        turns = store.turn_usages(SESSION)
        session = store.session_usage(SESSION)
    assert [turn.seq for turn in turns] == [1, 2, 3]
    assert session is not None and session.turns == 3
    assert session.total_tokens == sum(turn.total_tokens for turn in turns)
    usage_stats.sweep(now=NOW, tz=IST)  # read on from the hook's state: nothing twice
    assert sum(turns for turns, _ in _by_slot().values()) == 3


def test_a_cut_off_turns_tokens_are_not_the_next_turns_metrics(machine: Machine) -> None:
    alpha = machine.repo("alpha")
    info = add_project(alpha)
    machine.account(3)
    _ran(2, _at(8))
    transcript = machine.session(2, alpha, SESSION, *_turn(_at(8, 10), "a1", alpha, 1_000))
    _read("stop hook", machine, transcript, _at(8, 10))
    _ran(3, _at(9))
    write(
        transcript, *_turn(_at(8, 50), "cut", alpha, 7_000), *_turn(_at(9, 10), "b", alpha, 40_000)
    )
    with store_session() as store:
        row = store.open_turn(
            metrics_service.baseline_turn(info.id, session_id=SESSION, reason=ClientReason.disabled)
        )
    _read("stop hook", machine, transcript, _at(9, 10))

    with store_session() as store:
        (closed,) = store.turn_metrics(session_id=SESSION)
        assert store.turn_usages(SESSION)[-1].trace_id == row.trace_id
    assert closed.tokens_in == tokens(cache_read=40_000, output=0)


def test_the_old_process_ending_late_counts_under_the_account_it_ran_on(machine: Machine) -> None:
    """One slow to exit fires its SessionEnd once the replacement's row is written."""
    alpha = machine.repo("alpha")
    add_project(alpha)
    machine.account(3)
    _ran(2, _at(8))
    transcript = machine.session(2, alpha, SESSION, *_turn(_at(8, 10), "a1", alpha, 1_000))
    _read("stop hook", machine, transcript, _at(8, 10))
    write(transcript, *_turn(_at(8, 59), "cut", alpha, 7_000))
    _ran(3, _at(9))
    with pytest.MonkeyPatch.context() as patch:
        pin_hook_clock(patch, _at(9, 1))
        hooks_service.session_ended(alpha, session_id=SESSION, transcript_path=str(transcript))

    assert _by_slot() == {2: (2, tokens(cache_read=1_000) + tokens(cache_read=7_000))}


def test_work_resumed_with_no_prompt_is_cut_where_the_session_moved(machine: Machine) -> None:
    """A turn is what lies between two prompts, and a resumed session can go on without one
    (a background task's notice): the sweep cuts at the move itself."""
    alpha = machine.repo("alpha")
    machine.account(3)
    _ran(2, _at(8))
    _ran(3, _at(9))
    machine.session(
        2,
        alpha,
        SESSION,
        *_turn(_at(8, 10), "a", alpha, 1_000),
        request(_at(9, 10), "msg_b", cwd=alpha, cache_read=5_000),
    )
    usage_stats.sweep(now=NOW, tz=IST)

    assert _by_slot() == {2: (1, tokens(cache_read=1_000)), 3: (1, tokens(cache_read=5_000))}


def test_a_session_left_by_a_clear_after_the_move_keeps_its_split(machine: Machine) -> None:
    """``/clear`` moves the fleet row to the new session; what the old one ran on stays known."""
    alpha = machine.repo("alpha")
    machine.account(3)
    _ran(2, _at(8))
    moved = _ran(3, _at(9))
    machine.session(
        2,
        alpha,
        SESSION,
        *_turn(_at(8, 10), "a", alpha, 1_000),
        *_turn(_at(9, 10), "b", alpha, 5_000),
    )
    with store_session() as store:
        assert store.adopt_fleet_agent_session(moved, SESSION, OTHER, _at(10))
        assert store.get_meta(f"{FLEET_HELD}{SESSION}") == moved
    usage_stats.sweep(now=NOW, tz=IST)

    assert _by_slot() == {2: (1, tokens(cache_read=1_000)), 3: (1, tokens(cache_read=5_000))}


# --- no move, no change ---------------------------------------------------------------------


def test_a_session_with_no_switch_on_record_counts_as_before(machine: Machine) -> None:
    """One the fleet never ran, one it ran on a single account, and one whose windows chose no
    account: each under the account whose folder holds its transcript, its turns cut as they
    always were."""
    alpha = machine.repo("alpha")
    machine.account(3)
    never, single, unchosen = (f"{n}{SESSION[1:]}" for n in "678")
    _ran(2, _at(8), session=single)
    _ran(2, _at(9), session=single)  # a restart on the same account
    _ran(None, _at(8), session=unchosen)
    for slot, session in ((3, never), (2, single), (3, unchosen)):
        machine.session(
            slot,
            alpha,
            session,
            *_turn(_at(8, 10), f"{session}a", alpha, 1_000),
            request(_at(9, 10), f"msg_{session}b", cwd=alpha),  # the same turn goes on
        )
    usage_stats.sweep(now=NOW, tz=IST)

    each = tokens(cache_read=1_000) + tokens()
    assert _by_slot() == {2: (1, each), 3: (2, 2 * each)}
    assert accounts_table(_stats()).caption is None, "its sessions add up: nothing to explain"


def test_a_hook_stamps_an_unmoved_sessions_turn_with_its_own_clock(machine: Machine) -> None:
    alpha = machine.repo("alpha")
    add_project(alpha)
    _ran(2, _at(8))
    transcript = machine.session(2, alpha, SESSION, *_turn(_at(8, 10), "a", alpha, 1_000))
    _read("stop hook", machine, transcript, _at(8, 30))

    with store_session() as store:
        (turn,) = store.turn_usages(SESSION)
    assert turn.recorded_at == _at(8, 30), "when the Stop ran, not the last request's time"


def test_another_agent_handed_the_work_takes_none_of_the_sessions_turns(machine: Machine) -> None:
    """A hand-off to another agent starts fresh, its row on the old session until its own
    begins: that agent never ran it."""
    alpha = machine.repo("alpha")
    machine.account(3)
    _ran(2, _at(8))
    _ran(3, _at(9), agent="codex")
    machine.session(2, alpha, SESSION, *_turn(_at(9, 10), "a", alpha, 1_000))
    usage_stats.sweep(now=NOW, tz=IST)

    assert _by_slot() == {2: (1, tokens(cache_read=1_000))}


@pytest.mark.parametrize("its_own_began", [True, False], ids=["on its own session", "not yet"])
def test_a_fresh_hand_over_takes_none_of_the_session_it_took_over(
    machine: Machine, its_own_began: bool
) -> None:
    """A fresh replacement of the same agent takes over the claims, never the session: the old
    one resumed later, by hand, on its own account is still that account's. The replacement's
    own session is its own, and so is one it goes on to with a ``/clear``."""
    alpha = machine.repo("alpha")
    machine.account(3)
    _ran(2, _at(8))
    fresh = _ran(3, _at(9), took_over=SESSION)
    if its_own_began:
        with store_session() as store:
            assert store.adopt_fleet_agent_session(fresh, SESSION, OTHER, _at(10))
            assert store.adopt_fleet_agent_session(fresh, OTHER, f"8{SESSION[1:]}", _at(10))
    for session, name in ((SESSION, "old"), (OTHER, "own")):
        machine.session(2, alpha, session, *_turn(_at(9, 30), name, alpha, 1_000))
    usage_stats.sweep(now=NOW, tz=IST)

    each = tokens(cache_read=1_000)
    assert _by_slot() == ({2: (1, each), 3: (1, each)} if its_own_began else {2: (2, 2 * each)})


def test_a_fresh_hand_over_that_goes_back_to_the_old_session_runs_it(machine: Machine) -> None:
    """``/resume`` of it in the replacement's own pane: from then on it runs there."""
    alpha = machine.repo("alpha")
    machine.account(3)
    _ran(2, _at(8))
    fresh = _ran(3, _at(9), took_over=SESSION)
    with store_session() as store:
        assert store.adopt_fleet_agent_session(fresh, SESSION, OTHER, _at(10))
        assert store.adopt_fleet_agent_session(fresh, OTHER, SESSION, _at(10))
        row = store.get_fleet_agent(fresh)
    assert row is not None and row.launch_spec == LaunchSpec(binary="claude")
    machine.session(2, alpha, SESSION, *_turn(_at(9, 30), "a", alpha, 1_000))
    usage_stats.sweep(now=NOW, tz=IST)

    assert _by_slot() == {3: (1, tokens(cache_read=1_000))}


def test_runs_answer_before_the_first_and_for_one_that_chose_no_account() -> None:
    runs = SessionRuns([SessionRun(_at(10), 3), SessionRun(_at(9), None), SessionRun(_at(8), 2)])

    assert [runs.slot_at(_at(hour), own=1) for hour in (7, 8, 9, 10, 11)] == [1, 2, 1, 3, 3]
    assert runs.moved_since(None, own=2) and runs.moved_since(_at(8), own=2)
    assert not runs.moved_since(_at(10), own=2)
    assert not SessionRuns([SessionRun(_at(8), 2)]).moved_since(None, own=None)
    assert not SessionRuns().moved_since(None, own=2)


# --- what shows it ----------------------------------------------------------------------------


def _moved_machine(machine: Machine) -> None:
    alpha = machine.repo("alpha")
    machine.account(3, "pro")
    machine.account(2, "max")
    _ran(2, _at(8))
    _ran(3, _at(9))
    machine.session(
        2,
        alpha,
        SESSION,
        *_turn(_at(8, 10), "a", alpha, 1_000),
        *_turn(_at(9, 10), "b", alpha, 9_000),
    )
    usage_stats.sweep(now=NOW, tz=IST)


def test_the_accounts_block_and_the_command_show_the_split(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app's Accounts block and ``metrics stats`` read one figure, each account's plan its
    own: the moved turns are never shown on the plan of the account they left."""
    _moved_machine(machine)
    stats = _stats()
    rows = {row.slot: row for row in stats.accounts.rows}
    assert (rows[2].subscription, rows[3].subscription) == ("max", "pro")
    assert stats.accounts.by_type == {"max": 1, "pro": 1}
    assert stats.accounts.top is not None and stats.accounts.top.slot == 3
    whole = tokens(cache_read=1_000) + tokens(cache_read=9_000)
    assert rows[3].share == round(tokens(cache_read=9_000) / whole, 4)

    console = Console(width=120, record=True, file=None, force_terminal=False)
    with console.capture() as drawn:
        console.print(accounts_table(stats))
    lines = drawn.get().splitlines()
    assert any("account 3 ★" in line and "pro" in line for line in lines), lines
    assert any("account 2" in line and "max" in line for line in lines), lines
    assert stats.sessions == 1 and lines[-1].strip() == MOVED_NOTE, "two rows of one session each"

    monkeypatch.setattr(usage_stats, "maybe_sweep", lambda **_: usage_stats.SweepReport())
    printed = CliRunner().invoke(app, ["--json", "metrics", "stats", "--range", "lifetime"])
    assert printed.exit_code == 0, printed.output
    shown = UsageStats.model_validate(json.loads(printed.output))
    assert _by_slot(shown) == _by_slot(stats)


def test_a_days_rollup_counts_both_accounts(machine: Machine) -> None:
    _moved_machine(machine)
    today = date(NOW.year, NOW.month, NOW.day)
    (day,) = usage_stats.daily_rollups(today, today, now=NOW, tz=IST)

    assert (day.accounts.active, day.accounts.by_type) == (2, {"max": 1, "pro": 1})
    whole = tokens(cache_read=1_000) + tokens(cache_read=9_000)
    assert day.accounts.top_account_share == round(tokens(cache_read=9_000) / whole, 4)
    assert (day.sessions, day.turns, day.tokens.total) == (1, 2, whole)


@pytest.mark.parametrize("now_on", ["max", None], ids=["another plan", "a login gone"])
@pytest.mark.parametrize("known", ["noted", "cached by the release before"])
def test_a_moved_turn_keeps_the_plan_its_account_had(
    machine: Machine, now_on: str | None, known: str
) -> None:
    """A day counted once stays as it was (the share sends a changed one again): the moved
    turns are on the plan their account had then, whatever it has now."""
    _moved_machine(machine)
    if known != "noted":
        with store_session() as store:
            store.delete_meta(usage_stats._PLANS_KEY)
    today = date(NOW.year, NOW.month, NOW.day)
    before = usage_stats.daily_rollups(today, today, now=NOW, tz=IST)
    assert before[0].accounts.by_type == {"max": 1, "pro": 1}

    login = machine.account(3, now_on) / ".credentials.json"
    if now_on is None:
        login.unlink()
    for _ in range(2):  # read again, twice: the second finds what the first noted
        with store_session() as store:
            read = json.loads(store.get_meta(usage_stats._TYPES_KEY) or "{}")
            aged = datetime.now(UTC) - usage_stats.ACCOUNT_TYPES_MAX_AGE
            store.set_meta(usage_stats._TYPES_KEY, json.dumps({**read, "at": aged.isoformat()}))
        usage_stats.sweep(now=NOW, tz=IST)
        with store_session() as store:
            types = usage_stats.account_types(store, refresh=False)
        assert types[3] == (now_on or usage_stats.UNKNOWN_TYPE), "the premise"
        assert usage_stats.daily_rollups(today, today, now=NOW, tz=IST) == before


def test_a_turn_after_the_plan_changed_is_on_the_new_one() -> None:
    kept = [(_at(8), "pro"), (_at(10), "max"), (_at(12), "pro")]
    assert [usage_stats._plan_at(kept, _at(hour)) for hour in (7, 8, 9, 10, 11, 13)] == [
        "pro", "pro", "pro", "max", "max", "pro",
    ]  # fmt: skip
    assert usage_stats._plan_at([], _at(8)) is None


def test_the_plans_kept_are_each_change_and_never_a_login_that_could_not_be_read(
    machine: Machine,
) -> None:
    """A slot's first is what the figures said until now, known or not: a day sent on it stays."""
    with store_session() as store:
        reads = [
            ({3: "pro"}, _at(9)),
            ({3: "unknown"}, _at(10)),
            ({3: "max", 4: "unknown"}, _at(11)),
        ]
        for types, now in [*reads, ({3: "max", 4: "api"}, _at(12))]:
            usage_stats._note_plans(store, {3: "team"}, _at(8), types, now)
        kept = usage_stats._plans(store)
        store.set_meta(usage_stats._PLANS_KEY, "not what it writes")
        assert usage_stats._plans(store) == {}
    assert kept == {
        3: [(_at(8), "team"), (_at(9), "pro"), (_at(11), "max")],
        4: [(_at(11), "unknown"), (_at(12), "api")],
    }


# --- the move's own record --------------------------------------------------------------------


def test_a_real_fleet_switch_splits_the_session_it_resumes(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``fleet spawn`` on slot 2, a turn, ``fleet switch``, a turn on slot 3: the rows those
    two wrote say where each ran, and nothing here writes one."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    _two_slots_with_usage(monkeypatch, work=95, personal=10)
    monkeypatch.setattr(usage_stats, "_ephemeral_roots", lambda: ())
    first = fleet_service.spawn(project, "coder", worktree=False, account="2").agent
    assert first.session_id is not None
    folder = core.accounts_root() / "2" / "projects" / project_folder(project.root)
    ran_on_two = first.created_at
    transcript = write(
        folder / f"{first.session_id}.jsonl", *_turn(ran_on_two, "a", project.root, 1_000)
    )
    _with_transcript(first, transcript)

    receipt = fleet_service.switch(project, first.label, spawned_by="user")
    assert (receipt.from_slot, receipt.to_slot, receipt.resumed) == (2, 3, True), receipt.notes
    moved_at = receipt.started.created_at
    write(transcript, *_turn(moved_at + timedelta(minutes=5), "b", project.root, 5_000))
    later = moved_at + timedelta(minutes=10)
    usage_stats.sweep(now=later)

    stats = usage_stats.stats("lifetime", now=later)
    assert _by_slot(stats) == {
        2: (1, tokens(cache_read=1_000)),
        3: (1, tokens(cache_read=5_000)),
    }


def test_a_real_fresh_switch_leaves_the_old_session_to_its_account(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``fleet switch --fresh`` on to slot 3, and the old session resumed by hand on slot 2."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there (GS1)
    _two_slots_with_usage(monkeypatch, work=95, personal=10)
    monkeypatch.setattr(usage_stats, "_ephemeral_roots", lambda: ())
    first = fleet_service.spawn(project, "coder", worktree=False, account="2").agent
    assert first.session_id is not None
    folder = core.accounts_root() / "2" / "projects" / project_folder(project.root)
    transcript = write(
        folder / f"{first.session_id}.jsonl", *_turn(first.created_at, "a", project.root, 1_000)
    )
    _with_transcript(first, transcript)

    receipt = fleet_service.switch(project, first.label, fresh=True, spawned_by="user")
    started = receipt.started
    assert (receipt.to_slot, receipt.resumed) == (3, False), receipt.notes
    assert started.session_id not in (None, first.session_id)
    assert started.launch_spec is not None and started.launch_spec.took_over == first.session_id
    write(transcript, *_turn(started.created_at + timedelta(minutes=5), "b", project.root, 5_000))
    later = started.created_at + timedelta(minutes=10)
    usage_stats.sweep(now=later)

    assert _by_slot(usage_stats.stats("lifetime", now=later)) == {
        2: (2, tokens(cache_read=1_000) + tokens(cache_read=5_000))
    }
