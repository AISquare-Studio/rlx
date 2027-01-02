"""DK1: Tidy knows whose a numbered scratch folder is, and judges it by the rules it has.

Claude Code names a session's scratch folder by a number (``claude-<uid>/s/<number>/``), where it
was ``<project>/<session id>``. Tidy looked for the id, so it could not tell whose such a folder
was and kept every one: 188 GB of sessions that were over read as live work. The number follows
from the session's id, so it can be told.

It makes rlx delete more on everyone's machine, so most of this is what stays. Every test that
``test_tidy`` has of a session's folder runs there on numbered folders too: the same rules, word
for word. Here is what only a number brings.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import cachedir, claude_accounts, orchestrator
from aisquare.core.store import FLEET_HELD, store_session
from aisquare.models import FleetAgent, LaunchSpec, ProjectInfo, TeamEvent
from aisquare.services import agent_tmp, tidy
from aisquare.services import fleet as fleet_service
from tests import test_tidy as by_id
from tests.test_tidy import BOARD, BY_ID, HOUR, aged, numbered, planned, row, rules, tag
from tests.test_tidy_in_its_own_home import ended_agents_temp

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="as test_tidy: rlx tidy deletes nothing on native Windows"
)

tmux = by_id.tmux
claude_on_path = by_id.claude_on_path
repo = by_id.repo
project = by_id.project
board = by_id.board
sandboxed = by_id.sandboxed
no_background_git = by_id.no_background_git

DAY = timedelta(days=1)
OLD = 8 * DAY
PERIODIC_PASS = tidy.periodic_pass


@pytest.fixture(autouse=True)
def on_numbered_folders(monkeypatch: pytest.MonkeyPatch) -> None:
    """What ``test_tidy``'s helpers make of a session's folder is a numbered one here."""
    monkeypatch.setattr(by_id, "session_dir", numbered)


# --- whose it is -------------------------------------------------------------------------------


def _session(path: Path) -> str:
    return str(path.__dict__["session"])


def _over(ago: timedelta = OLD, **how: Any) -> Path:
    """A numbered folder of a session over ``ago``, untouched since, with a cache in it."""
    found = numbered(ended=ago, **how)
    tag(found / "scratchpad" / "target")
    aged(found, ago)
    return found


def _cache(folder: Path) -> Path:
    return folder / "scratchpad" / "target"


def test_the_number_is_the_one_claude_code_gives() -> None:
    """Twelve digits, zeros in front too. Another rule would take folders for the wrong one's."""
    known = {
        "00000000-0000-4000-8000-000000000001": "646178507792",
        "00000000-0000-4000-8000-000000000002": "420493146214",
        "00000000-0000-4000-8000-000000000006": "038397873784",
    }
    assert {session: claude_accounts.scratch_number(session) for session in known} == known


def test_both_ways_of_naming_are_judged_side_by_side(tmp_path: Path) -> None:
    old = BY_ID(ended=OLD)
    aged(old, OLD)
    new = _over()
    assert rules(planned(tmp_path)) == {old: tidy.SESSION_DIR, new: tidy.SESSION_DIR}


def test_a_number_no_session_has_is_kept_whatever_its_age(tmp_path: Path) -> None:
    folder = _over()
    stranger = folder.with_name("000000000007")
    folder.rename(stranger)
    named = folder.with_name("notes")
    named.mkdir()
    tag(named / "scratchpad" / "target")
    aged(folder.parent, OLD)
    made = planned(tmp_path)
    assert made.items == [] and not made.whose
    assert _cache(stranger).is_dir()


def test_a_number_two_sessions_share_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _over()
    other = _over(3 * DAY)
    assert set(rules(planned(tmp_path))) == {folder, _cache(other)}
    real = claude_accounts.scratch_number
    both = {_session(folder), _session(other)}
    monkeypatch.setattr(
        claude_accounts, "scratch_number", lambda s: folder.parts[-1] if s in both else real(s)
    )
    assert planned(tmp_path).items == []


@pytest.mark.parametrize("known", ["its board row", "a fleet row", "held before a clear"])
def test_every_session_this_home_knows_counts_for_whose_a_number_is(
    tmp_path: Path, project: ProjectInfo, known: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second of two may be known by any of the three, a live row's too: it is no less two."""
    folder = _over()
    second = "11111111-1111-4111-8111-111111111111"
    if known == "its board row":
        BY_ID(session=second, ended=OLD)
    elif known == "a fleet row":
        row(project, second)
    else:
        with store_session() as store:
            store.set_meta(f"{FLEET_HELD}{second}", row(project, _session(_over())).id)
    with store_session() as store:
        assert second in store.every_session_id()
    real = claude_accounts.scratch_number
    monkeypatch.setattr(
        claude_accounts, "scratch_number", lambda s: folder.parts[-1] if s == second else real(s)
    )
    assert folder not in rules(planned(tmp_path))


# --- what keeps one, beyond the old rules ------------------------------------------------------


def test_nothing_goes_while_a_restart_could_still_take_the_session_up(tmp_path: Path) -> None:
    assert fleet_service.RECENTLY_ENDED == tidy.RESUMABLE
    recent, past = _over(23 * HOUR), _over(25 * HOUR)
    assert rules(planned(tmp_path)) == {_cache(past): tidy.SESSION_CACHE}
    assert _cache(recent).is_dir()


@pytest.mark.parametrize("line", ["{0}/scratchpad/venv/bin/python -m http.server", "tail -f {0}/x"])
def test_a_program_run_out_of_the_folder_keeps_it(
    tmp_path: Path, sandboxed: list[str], line: str
) -> None:
    """The old name held the session's id, so such a program named the session. A number does
    not: it is looked for by itself, in the plan and again just before anything goes."""
    folder = _over()
    made = planned(tmp_path)
    assert set(rules(made)) == {folder}
    sandboxed.append(line.format(folder))
    assert planned(tmp_path).items == []
    report = tidy.apply(made)
    assert folder.is_dir() and not report.freed and not report.failed
    assert [why for _item, why in report.not_freed] == ["skipped: the session is no longer ended"]


def test_a_number_that_comes_to_be_two_sessions_after_the_plan_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _over()
    made = planned(tmp_path)
    real = tidy._numbers
    monkeypatch.setattr(tidy, "_numbers", lambda store: {**real(store), folder.parts[-1]: "other"})
    report = tidy.apply(made)
    assert folder.is_dir() and not report.freed
    assert "no longer this session's alone" in report.not_freed[0][1]


@pytest.mark.parametrize("held", ["live", "paused", "resting"])
def test_a_live_paused_or_resting_agents_folder_is_kept(
    tmp_path: Path, project: ProjectInfo, held: str
) -> None:
    folder = _over()
    now = datetime.now(UTC)
    over: dict[str, Any] = {"ended_at": now - OLD, "ended_by": "stopped", "paused_at": now - OLD}
    row(project, _session(folder), **({} if held == "live" else over))
    assert planned(tmp_path).items == []


# --- its agent, which may go on ----------------------------------------------------------------


def _agent(project: ProjectInfo, session: str, began: timedelta, **how: Any) -> FleetAgent:
    """A row of coder-7, made ``began`` ago; with ``ended``, stopped that long ago."""
    ended = how.pop("ended", None)
    now = datetime.now(UTC)
    if ended is not None:
        how |= {"ended_at": now - ended, "ended_by": how.get("ended_by", "stopped")}
    how.setdefault("label", "coder-7")
    how = {"role": "coder", "agent": "claude-code", **how}
    return row(project, session, created_at=now - began, **how)


def _left(folder: Path, agent: FleetAgent) -> None:
    """``agent`` ran ``folder``'s session, and left it by a ``/clear`` or a hand-over."""
    with store_session() as store:
        store.set_meta(f"{FLEET_HELD}{_session(folder)}", agent.id)


def _before_a_clear(ago: timedelta = OLD) -> Path:
    return _over(ago, fleet_row=False)


@pytest.mark.parametrize("state", ["live", "paused", "resting"])
@pytest.mark.parametrize("how", ["resumed", "resumed after another clear", "afresh"])
def test_the_folder_from_before_a_clear_stays_while_its_agent_goes_on(
    tmp_path: Path, project: ProjectInfo, how: str, state: str
) -> None:
    """The tie to the folder stays on the row that was there; a restart makes a new one."""
    folder = _before_a_clear()
    now = datetime.now(UTC)
    over: dict[str, Any] = {"ended_at": now - OLD, "ended_by": "stopped", "paused_at": now - OLD}
    goes_on = {} if state == "live" else over
    second = str(uuid.uuid4())
    first = _agent(project, second, OLD + DAY, ended=6 * DAY + 12 * HOUR)
    _left(folder, first)
    assert set(rules(planned(tmp_path))) == {_cache(folder)}, "over, and not for 7 days"
    if how == "resumed":
        _agent(project, second, 6 * DAY, label="coder-8", **goes_on)
    elif how == "afresh":
        _agent(project, str(uuid.uuid4()), 6 * DAY, **goes_on)
    else:
        between = _agent(project, str(uuid.uuid4()), 6 * DAY, label="coder-8", ended=5 * DAY)
        with store_session() as store:
            store.set_meta(f"{FLEET_HELD}{second}", between.id)
        assert between.session_id is not None
        _agent(project, between.session_id, 5 * DAY, label="coder-9", **goes_on)
    assert planned(tmp_path).items == []


KEYS = ("a" * agent_tmp.KEY_LENGTH, "b" * agent_tmp.KEY_LENGTH)


def _keyed(key: str | None) -> dict[str, Any]:
    return {"launch_spec": LaunchSpec(binary="claude", tmp_key=key)}


@pytest.mark.parametrize(
    ("later", "stays"),
    [
        pytest.param({**_keyed(KEYS[1])}, False, id="another key: another agent"),
        pytest.param({**_keyed(KEYS[0]), "label": "coder-9"}, True, id="its key, a new label"),
        pytest.param({**_keyed(None)}, True, id="no key: it may be"),
        pytest.param({}, True, id="nothing of its launch: it may be"),
        pytest.param({**_keyed(KEYS[1]), "role": "tester"}, True, id="another role: it may be"),
        pytest.param({**_keyed(KEYS[1]), "agent": "codex"}, True, id="another program: it may be"),
        pytest.param({**_keyed(KEYS[1]), "agent": None}, True, id="no program said: it may be"),
    ],
)
def test_a_label_used_again_keeps_a_folder_only_where_it_may_be_the_same_agent(
    tmp_path: Path, project: ProjectInfo, later: dict[str, Any], stays: bool
) -> None:
    """Some coder-1 is nearly always there, and a project's one manager is always "manager": by
    the label alone the folders of all earlier ones stayed for good (review of #1080)."""
    folder = _before_a_clear()
    _left(folder, _agent(project, str(uuid.uuid4()), OLD + DAY, ended=OLD, **_keyed(KEYS[0])))
    _agent(project, str(uuid.uuid4()), 6 * DAY, **later)
    assert set(rules(planned(tmp_path))) == (set() if stays else {folder})


def test_a_change_of_role_in_between_leaves_it_open_whose_the_label_is(
    tmp_path: Path, project: ProjectInfo
) -> None:
    """A replacement in another role gets a new key: a coder, a tester and a coder again may be
    one agent, though the two coders' keys differ."""
    folder = _before_a_clear()
    _left(folder, _agent(project, str(uuid.uuid4()), OLD + DAY, ended=OLD, **_keyed(KEYS[0])))
    between = _keyed("c" * agent_tmp.KEY_LENGTH)
    _agent(project, str(uuid.uuid4()), 7 * DAY, ended=6 * DAY, role="tester", **between)
    last = _agent(project, str(uuid.uuid4()), 5 * DAY, **_keyed(KEYS[1]))
    assert planned(tmp_path).items == [], "a coder again: it may be the same one"
    with store_session() as store:
        store.mark_fleet_agent_stopped(last.id)
    assert planned(tmp_path).items == [], "ended just now: a day from there"


def test_another_agents_going_on_keeps_nothing(tmp_path: Path, project: ProjectInfo) -> None:
    """Nor one that had the label before it, nor its namesake in another project."""
    folder = _before_a_clear()
    first = _agent(project, str(uuid.uuid4()), OLD + DAY, ended=OLD)
    _left(folder, first)
    _agent(project, str(uuid.uuid4()), 6 * DAY, label="coder-8")
    with store_session() as store:
        other = store.onboard_project(ProjectInfo(id="prj_other", root=tmp_path / "other"))
    _agent(other, str(uuid.uuid4()), 6 * DAY)
    _agent(project, str(uuid.uuid4()), OLD + 2 * DAY)
    assert set(rules(planned(tmp_path))) == {folder}


def test_a_day_counts_from_the_agents_end_where_a_clear_came_before(
    tmp_path: Path, project: ProjectInfo
) -> None:
    folder = _before_a_clear()
    agent = _agent(project, str(uuid.uuid4()), OLD + DAY, ended=HOUR)
    _left(folder, agent)
    made = planned(tmp_path)
    assert made.items == [], "Restart is offered for it"
    assert _cache(folder).is_dir()


@pytest.mark.parametrize("killed", [HOUR, 2 * DAY])
def test_a_day_counts_from_the_agents_end_where_team_prune_came_before(
    tmp_path: Path, project: ProjectInfo, killed: timedelta
) -> None:
    """Idle, its session ended by ``team prune`` 8 days ago, and killed by a reboot since."""
    folder = _before_a_clear()
    _agent(project, _session(folder), OLD + DAY, ended=killed, ended_by="died")
    made = planned(tmp_path)
    if killed == HOUR:
        assert made.items == []
    else:
        assert rules(made) == {_cache(folder): tidy.SESSION_CACHE}, "not whole: not 7 days over"


def test_an_agent_whose_end_nobody_told_is_taken_to_go_on(
    tmp_path: Path, project: ProjectInfo
) -> None:
    folder = _before_a_clear()
    second = str(uuid.uuid4())
    _left(folder, _agent(project, second, OLD + DAY, ended=OLD))
    _agent(project, second, 6 * DAY, ended=5 * DAY, ended_by=None)
    assert planned(tmp_path).items == []


@pytest.mark.parametrize("what", ["goes on", "ended again"])
def test_an_agent_that_came_back_after_the_plan_keeps_its_folder(
    tmp_path: Path, project: ProjectInfo, what: str
) -> None:
    folder = _before_a_clear()
    second = str(uuid.uuid4())
    _left(folder, _agent(project, second, OLD + DAY, ended=2 * DAY))
    made = planned(tmp_path)
    assert set(rules(made)) == {_cache(folder)}
    _agent(project, second, HOUR, **({} if what == "goes on" else {"ended": HOUR / 2}))
    report = tidy.apply(made)
    assert _cache(folder).is_dir() and not report.freed and not report.failed
    [(_item, why)] = report.not_freed
    assert ("no longer ended" if what == "goes on" else "can still be restarted") in why


def test_a_link_in_place_of_the_scratch_root_is_not_followed(tmp_path: Path) -> None:
    folder = _over()
    assert set(rules(planned(tmp_path))) == {folder}
    root = folder.parent
    elsewhere = tmp_path / "elsewhere"
    shutil.move(root, elsewhere)
    root.symlink_to(elsewhere, target_is_directory=True)
    made = planned(tmp_path)
    assert made.items == [] and not made.whose


# --- the first pass lists, and frees none -----------------------------------------------------


@pytest.fixture
def passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tidy, "periodic_pass", PERIODIC_PASS)
    monkeypatch.setattr(tidy, "_numbered", tidy._Numbered("list"))


def _lines() -> list[TeamEvent]:
    with store_session() as store:
        return [e for e in store.events_since(BOARD, 0, limit=100) if "tidy" in (e.text or "")]


def _said() -> list[str]:
    return [str(e.text) for e in _lines() if "scratch folders" in (e.text or "")]


@pytest.mark.usefixtures("passes")
def test_the_first_pass_lists_what_would_go_and_why_and_frees_it_a_day_later(
    tmp_path: Path,
) -> None:
    old = BY_ID(ended=OLD)
    aged(old, OLD)
    folder, recent = _over(), _over(2 * DAY)
    planned(tmp_path)
    now = datetime.now(UTC)
    first = tidy.periodic_pass(now)
    assert first is not None and first.freed == {}
    assert old.is_dir() and folder.is_dir() and _cache(recent).is_dir(), "listed, not freed"
    said = tidy.first_list_path().read_text(encoding="utf-8")
    assert re.search(r"reviewer-ended-\w{8}, over since ", said)
    assert tidy.LISTED_WHY[tidy.SESSION_DIR] in said and tidy.LISTED_WHY[tidy.SESSION_CACHE] in said
    assert old.name in said and folder.parts[-1] in said and recent.parts[-1] in said
    [line] = [e for e in _lines() if "scratch folders" in (e.text or "")]
    assert line.kind == "note" and line.to_role is None, "a plain line: it wakes no one"
    assert "tidy-first-list.txt" in str(line.text)

    for hours in (1, 12, 23):
        assert tidy.periodic_pass(now + hours * HOUR) is not None
        assert old.is_dir() and folder.is_dir(), f"{hours} h after the list"
        assert _cache(recent).is_dir(), f"{hours} h after the list"
    assert len([e for e in _lines() if "scratch folders" in (e.text or "")]) == 1, "said once"

    day = tidy.periodic_pass(now + 24 * HOUR)
    assert day is not None and day.freed == {tidy.SESSION_DIR: 2, tidy.SESSION_CACHE: 1}
    assert (
        not old.exists() and not folder.exists() and recent.is_dir() and not _cache(recent).exists()
    )


@pytest.mark.usefixtures("passes")
def test_what_cannot_be_listed_stays_and_every_other_rule_frees_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A full disk writes no list, and is where Tidy is needed most: the whole pass failed, so it
    freed nothing by any rule (review of #1080)."""
    folder = _over()
    now = datetime.now(UTC)
    tidy._write_stamp({})
    with monkeypatch.context() as full:
        full.setattr(tidy, "first_list_path", lambda: tidy.stamp_path() / "under" / "a-file")
        for hours in (0, 30):
            other = ended_agents_temp()
            done = tidy.periodic_pass(now + hours * HOUR)
            assert done is not None and done.freed == {tidy.AGENT_TMPDIR: 1}, hours
            assert folder.is_dir() and not other.exists()
            stamp = tidy.read_stamp()
            assert not stamp.get("failed") and tidy.LISTED_FROM not in stamp and stamp["unlisted"]
            assert tidy.disk_use(budget_s=30, now=now + hours * HOUR).would_free > 0, "said"
    assert _said() == []
    assert tidy.periodic_pass(now + 32 * HOUR) is not None and folder.is_dir()
    assert tidy.first_list_path().is_file() and len(_said()) == 1, "the day begins once it is"


@pytest.mark.usefixtures("passes")
def test_a_first_pass_that_fails_after_its_list_says_it_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = _over()
    now = datetime.now(UTC)
    with monkeypatch.context() as broken:
        broken.setattr(tidy, "apply", lambda *a, **k: 1 / 0)
        for hours in (0, 2, 4):
            with pytest.raises(ZeroDivisionError):
                tidy.periodic_pass(now + hours * HOUR)
    assert len(_said()) == 1
    assert tidy.periodic_pass(now + 23 * HOUR) is not None and folder.is_dir()
    assert tidy.periodic_pass(now + 25 * HOUR) is not None and not folder.exists()


@pytest.mark.usefixtures("passes")
def test_the_day_begins_once_the_board_took_the_line(monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _over()
    now = datetime.now(UTC)
    with monkeypatch.context() as shut:
        shut.setattr(tidy, "_say", lambda board, text: False)
        assert tidy.periodic_pass(now) is not None and tidy.LISTED_FROM not in tidy.read_stamp()
    assert tidy.periodic_pass(now + 25 * HOUR) is not None and folder.is_dir(), "nobody was told"
    assert len(_said()) == 1
    assert tidy.periodic_pass(now + 50 * HOUR) is not None and not folder.exists()


@pytest.mark.usefixtures("passes")
def test_with_teams_off_there_is_no_board_to_wait_for(monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _over()
    now = datetime.now(UTC)
    monkeypatch.setattr(orchestrator, "team_enabled", lambda: False)
    assert tidy.periodic_pass(now) is not None and tidy.LISTED_FROM in tidy.read_stamp()
    assert tidy.periodic_pass(now + 25 * HOUR) is not None and not folder.exists()


@pytest.mark.usefixtures("passes")
def test_the_doctor_says_what_the_list_says_until_it_is_freed() -> None:
    """The pass had freed all it planned, so the row said that nothing would go, beside a list
    of it (review of #1080)."""
    folder = _over()
    now = datetime.now(UTC)
    whole = cachedir.allocated_bytes(folder)
    assert tidy.disk_use(budget_s=30, now=now).would_free == whole
    assert tidy.periodic_pass(now) is not None
    for hours in (0.5, 1.5):
        assert tidy.disk_use(budget_s=30, now=now + hours * HOUR).would_free == whole, hours
    assert tidy.periodic_pass(now + 25 * HOUR) is not None and not folder.exists()
    after = tidy.disk_use(budget_s=30, now=now + 25 * HOUR)
    assert after.would_free == 0 and after.as_of is not None, "by the pass again"


@pytest.mark.usefixtures("passes")
def test_a_pass_that_fails_after_the_list_keeps_its_day(monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _over()
    now = datetime.now(UTC)
    assert tidy.periodic_pass(now) is not None
    begins = tidy.read_stamp()[tidy.LISTED_FROM]
    with monkeypatch.context() as broken:
        broken.setattr(tidy, "apply", lambda *a, **k: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            tidy.periodic_pass(now + HOUR)
    assert tidy.read_stamp()[tidy.LISTED_FROM] == begins
    assert tidy.periodic_pass(now + 25 * HOUR) is not None and not folder.exists()


@pytest.mark.usefixtures("passes")
def test_no_day_is_lost_where_there_was_nothing_to_list(tmp_path: Path) -> None:
    """The first there is to free is the first that is listed, however late it comes."""
    now = datetime.now(UTC)
    assert tidy.periodic_pass(now) is not None and tidy.LISTED_FROM not in tidy.read_stamp()
    folder = _over()
    assert tidy.periodic_pass(now + 2 * HOUR) is not None and folder.is_dir()
    assert tidy.first_list_path().is_file()


def test_a_clock_set_back_lists_again_rather_than_wait_for_years() -> None:
    now = datetime.now(UTC)
    far = {tidy.LISTED_FROM: (now + 400 * DAY).isoformat()}
    assert tidy._listing_stage(far, now) == "list" == tidy._listing_stage({}, now)
    soon = {tidy.LISTED_FROM: (now + HOUR).isoformat()}
    assert tidy._listing_stage(soon, now) == "wait"
    assert tidy._listing_stage(soon, now + HOUR) == "free"


def test_a_persons_own_tidy_says_whose_each_is_and_frees_it_now(tmp_path: Path) -> None:
    folder = _over()
    shown = CliRunner().invoke(app, ["tidy", "--dry-run"], env={"COLUMNS": "400"})
    assert shown.exit_code == 0, shown.output
    assert folder.parts[-1] in shown.output
    assert re.search(r"reviewer-ended-\w{8}, over since", shown.output)
    assert folder.is_dir()
    told = json.loads(CliRunner().invoke(app, ["--json", "tidy", "--dry-run"]).stdout)
    assert any(found["path"].endswith(folder.parts[-1]) for found in told["paths"])
    [(where, whose)] = told["whose"].items()
    assert where.endswith(folder.parts[-1]) and re.match(r"reviewer-ended-\w{8}, over since", whose)
    assert CliRunner().invoke(app, ["tidy"]).exit_code == 0 and not folder.exists()


# --- what it costs ------------------------------------------------------------------------------


@pytest.mark.usefixtures("passes")
def test_a_folder_with_nothing_to_free_is_looked_at_once_a_day(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone keeps its folder for good: an hourly walk of it would be the watcher's day."""
    folder = numbered(ended=OLD)
    by_id._clone(repo, folder / "scratchpad" / "clone")
    aged(folder, OLD)
    looked: list[datetime] = []
    real = tidy._one_session

    def one(
        directory: Path, session_id: str, ended: datetime, at: datetime, *a: Any, **k: Any
    ) -> None:
        looked.append(at)
        real(directory, session_id, ended, at, *a, **k)

    monkeypatch.setattr(tidy, "_one_session", one)
    now = datetime.now(UTC)
    tidy._write_stamp({tidy.LISTED_FROM: (now - DAY).isoformat()})
    kept = []
    for hours in range(0, 26):
        done = tidy.periodic_pass(now + hours * HOUR)
        assert done is not None
        kept.append(done.kept)
    assert looked == [now, now + 24 * HOUR]
    assert len(set(kept)) == 1 and kept[0] >= 1, "said kept in every pass, looked at or not"
    planned_now = tidy.plan()
    assert len(looked) == 3 and planned_now.kept, "a person's look is a look"


def test_files_are_opened_only_where_the_whole_folder_would_go(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The look for bundles opens every file. One that goes whole is searched, and again just
    before it goes; one that stays for its age or for a clone is not."""
    for ago, clone in ((3 * DAY, False), (OLD, True)):
        stays = numbered(ended=ago)
        if clone:
            by_id._clone(repo, stays / "scratchpad" / "clone")
        aged(stays, ago)
    opened: list[str] = []
    real = cachedir._bundle_or_unread

    def read(path: Path | str) -> bool | None:
        opened.append(str(path))
        return real(path)

    monkeypatch.setattr(cachedir, "_bundle_or_unread", read)
    assert planned(tmp_path).items == [] and opened == []
    goes = numbered(ended=OLD)
    aged(goes, OLD)
    made = planned(tmp_path)
    assert set(rules(made)) == {goes} and {Path(path).name for path in opened} == {"notes.md"}
    opened.clear()
    assert tidy.apply(made).freed and opened, "read afresh just before it went"


# --- what is held is said by its agent --------------------------------------------------------


def test_a_held_numbered_folder_is_named_by_its_agent(tmp_path: Path) -> None:
    folder = numbered(ended=HOUR)
    made = planned(tmp_path)
    began = tidy._Began(None, False, None, None, None, ((folder.resolve(), 10**9),))
    [held] = tidy._held(made, tidy.Report(), began)
    label = f"reviewer-ended-{_session(folder)[:8]}"
    assert held.name == f"{label}'s session temp" and held.project == BOARD
    assert "live sessions' work" not in held.why and f"{label} ended" in held.why


@pytest.mark.parametrize("state", ["live", "paused"])
def test_a_folder_kept_for_an_agent_that_goes_on_is_said_to_be(
    tmp_path: Path, project: ProjectInfo, state: str
) -> None:
    """The ask said "coder-7 ended", though it goes on, so nobody learned why it stays."""
    folder = _before_a_clear()
    second = str(uuid.uuid4())
    _left(folder, _agent(project, second, OLD + DAY, ended=7 * DAY))
    now = datetime.now(UTC)
    over: dict[str, Any] = {"ended_at": now - DAY, "ended_by": "stopped", "paused_at": now - DAY}
    _agent(project, second, 6 * DAY, label="coder-8", **({} if state == "live" else over))
    made = planned(tmp_path)
    began = tidy._Began(None, False, None, None, None, ((folder.resolve(), 10**9),))
    [held] = tidy._held(made, tidy.Report(), began)
    assert (held.name, held.why) == ("coder-8's session temp", f"coder-8 is {state}")
