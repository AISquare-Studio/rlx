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
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import cachedir, claude_accounts
from aisquare.core.store import FLEET_HELD, store_session
from aisquare.models import ProjectInfo, TeamEvent
from aisquare.services import fleet as fleet_service
from aisquare.services import tidy
from tests import test_tidy as by_id
from tests.test_tidy import BOARD, BY_ID, HOUR, aged, numbered, planned, row, rules, tag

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


# --- the first pass lists, and frees none -----------------------------------------------------


@pytest.fixture
def passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tidy, "periodic_pass", PERIODIC_PASS)
    monkeypatch.setattr(tidy, "_numbered", tidy._Numbered("list"))


def _lines() -> list[TeamEvent]:
    with store_session() as store:
        return [e for e in store.events_since(BOARD, 0, limit=100) if "tidy" in (e.text or "")]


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
    assert first is not None and first.freed == {tidy.SESSION_DIR: 1} and not old.exists()
    assert folder.is_dir() and _cache(recent).is_dir(), "listed, not freed"
    said = tidy.first_list_path().read_text(encoding="utf-8")
    assert "reviewer-ended, over since " in said
    assert tidy.LISTED_WHY[tidy.SESSION_DIR] in said and tidy.LISTED_WHY[tidy.SESSION_CACHE] in said
    assert folder.parts[-1] in said and recent.parts[-1] in said
    [line] = [e for e in _lines() if "scratch folders" in (e.text or "")]
    assert line.kind == "note" and line.to_role is None, "a plain line: it wakes no one"
    assert "tidy-first-list.txt" in str(line.text)

    for hours in (1, 12, 23):
        assert tidy.periodic_pass(now + hours * HOUR) is not None
        assert folder.is_dir() and _cache(recent).is_dir(), f"{hours} h after the list"
    assert len([e for e in _lines() if "scratch folders" in (e.text or "")]) == 1, "said once"

    day = tidy.periodic_pass(now + 24 * HOUR)
    assert day is not None and day.freed == {tidy.SESSION_DIR: 1, tidy.SESSION_CACHE: 1}
    assert not folder.exists() and recent.is_dir() and not _cache(recent).exists()


@pytest.mark.usefixtures("passes")
def test_nothing_is_freed_where_the_list_cannot_be_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = _over()
    monkeypatch.setattr(tidy, "first_list_path", lambda: tidy.stamp_path() / "under" / "a-file")
    now = datetime.now(UTC)
    tidy._write_stamp({})
    with pytest.raises(OSError):
        tidy.periodic_pass(now)
    assert tidy.read_stamp().get("failed") and "numbered_from" not in tidy.read_stamp()
    with pytest.raises(OSError):
        tidy.periodic_pass(now + 30 * HOUR)
    assert folder.is_dir()


@pytest.mark.usefixtures("passes")
def test_a_pass_that_fails_after_the_list_keeps_its_day(monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _over()
    now = datetime.now(UTC)
    assert tidy.periodic_pass(now) is not None
    begins = tidy.read_stamp()["numbered_from"]
    with monkeypatch.context() as broken:
        broken.setattr(tidy, "apply", lambda *a, **k: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            tidy.periodic_pass(now + HOUR)
    assert tidy.read_stamp()["numbered_from"] == begins
    assert tidy.periodic_pass(now + 25 * HOUR) is not None and not folder.exists()


@pytest.mark.usefixtures("passes")
def test_no_day_is_lost_where_there_was_nothing_to_list(tmp_path: Path) -> None:
    """The first there is to free is the first that is listed, however late it comes."""
    now = datetime.now(UTC)
    assert tidy.periodic_pass(now) is not None and "numbered_from" not in tidy.read_stamp()
    folder = _over()
    assert tidy.periodic_pass(now + 2 * HOUR) is not None and folder.is_dir()
    assert tidy.first_list_path().is_file()


def test_a_clock_set_back_lists_again_rather_than_wait_for_years() -> None:
    now = datetime.now(UTC)
    far = {"numbered_from": (now + 400 * DAY).isoformat()}
    assert tidy._listing_stage(far, now) == "list" == tidy._listing_stage({}, now)
    soon = {"numbered_from": (now + HOUR).isoformat()}
    assert tidy._listing_stage(soon, now) == "wait"
    assert tidy._listing_stage(soon, now + HOUR) == "free"


def test_a_persons_own_tidy_says_whose_each_is_and_frees_it_now(tmp_path: Path) -> None:
    folder = _over()
    shown = CliRunner().invoke(app, ["tidy", "--dry-run"], env={"COLUMNS": "400"})
    assert shown.exit_code == 0, shown.output
    assert folder.parts[-1] in shown.output and "reviewer-ended, over since" in shown.output
    assert folder.is_dir()
    told = json.loads(CliRunner().invoke(app, ["--json", "tidy", "--dry-run"]).stdout)
    assert any(found["path"].endswith(folder.parts[-1]) for found in told["paths"])
    [(where, whose)] = told["whose"].items()
    assert where.endswith(folder.parts[-1]) and whose.startswith("reviewer-ended, over since")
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
    tidy._write_stamp({"numbered_from": (now - DAY).isoformat()})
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
    assert held.name == "reviewer-ended's session temp" and held.project == BOARD
    assert "live sessions' work" not in held.why and "reviewer-ended ended" in held.why
