"""OA6, PR 1: rlx reads its folders' size against a limit the person sets.

``[tidy] limit_gb`` is ``"auto"`` (the lower of a tenth of the free space and 25 GB), a number
of GB, or ``0`` for no limit. Each periodic pass counts rlx's folders in full and keeps the
count in its stamp, or keeps the last one under the manager's cost rule (#8100). The Doctor's
disk row, ``rlx tidy`` and App settings say the size against the limit. Nothing is freed by it
and nobody is asked: that is OA6's next step. On native Windows, where tidy deletes nothing, the
pass runs and counts as anywhere else, frees nothing, and the words say so (the manager's ruling
on the Windows fix): these tests run there for real.

Every test is in the suite's sandbox: its home, its system temp dir (``no_tidy_of_the_machine``)
and a stubbed free space (``tidy._volume_free``); no ``statvfs`` of this machine's disk is read.
"""

from __future__ import annotations

import asyncio
import json
import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from textual.geometry import Region
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Input, Label, Select, Static, TabbedContent
from textual.widgets._select import SelectCurrent
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.settings_kit import HelpPanel
from aisquare.cli.ui.views.app_settings import (
    PREFERENCES_TAB,
    TIDY_LIMIT,
    TIDY_LIMIT_GB,
    AppSettingsView,
)
from aisquare.core import cachedir, paths
from aisquare.core.config import TidySettings, load_config, save_config
from aisquare.core.store import store_session
from aisquare.models import CheckStatus, DoctorCheck
from aisquare.services import diagnostics, tidy
from aisquare.services import watch as watch_service
from tests.test_ui_app_settings import AppHost, settle

GB = 10**9
T0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
PERIODIC_PASS = tidy.periodic_pass
PASS_DUE = tidy.pass_due
"""The real job, kept before the suite's fixture turns it off for every other test."""


@pytest.fixture
def free(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """The free space every volume reports, as the test sets it: 267 GB, the plan's reading of
    the owner's Mac. One volume, unless a test says otherwise."""
    space = {"bytes": 267 * GB}
    monkeypatch.setattr(tidy, "_volume_free", lambda path: (1, space["bytes"]))
    return space


def _limit(value: float | str) -> None:
    config = load_config()
    config.tidy = TidySettings(limit_gb=value)
    save_config(config)


# --- the setting -------------------------------------------------------------------------------


def test_the_limit_is_automatic_by_default_and_takes_a_number_of_gb_or_0() -> None:
    assert TidySettings().limit_gb == "auto"
    assert TidySettings(limit_gb=" Auto ").limit_gb == "auto"
    assert TidySettings(limit_gb="40").limit_gb == 40.0
    assert TidySettings(limit_gb=2.5).limit_gb == 2.5
    assert TidySettings(limit_gb=0).limit_gb == 0.0
    for refused in (-1, float("inf"), float("nan"), True, "lots", ""):
        with pytest.raises(ValidationError):
            TidySettings(limit_gb=refused)


def test_config_sets_the_limit_and_lists_it() -> None:
    runner = CliRunner()
    listed = tomllib.loads(runner.invoke(app, ["config", "list"]).stdout)
    assert listed["tidy"]["limit_gb"] == "auto", "the list prints the default too"
    assert runner.invoke(app, ["config", "set", "tidy.limit_gb", "40"]).exit_code == 0
    assert load_config().tidy.limit_gb == 40.0
    shown = runner.invoke(app, ["config", "get", "tidy.limit_gb"])
    assert shown.exit_code == 0 and shown.stdout.strip().endswith("40.0"), shown.stdout
    assert tomllib.loads(runner.invoke(app, ["config", "list"]).stdout)["tidy"]["limit_gb"] == 40
    for refused in ("-1", "inf", "lots", "true"):
        result = runner.invoke(app, ["config", "set", "tidy.limit_gb", refused])
        assert result.exit_code != 0, refused
        assert load_config().tidy.limit_gb == 40.0, f"{refused!r} wrote nothing"
    assert runner.invoke(app, ["config", "set", "tidy.limit_gb", "0"]).exit_code == 0
    assert load_config().tidy.limit_gb == 0.0
    assert runner.invoke(app, ["config", "set", "tidy.limit_gb", "auto"]).exit_code == 0
    assert load_config().tidy.limit_gb == "auto"
    assert 'limit_gb = "auto"' in paths.config_path().read_text(), "the default set: kept (CF1)"
    assert runner.invoke(app, ["config", "unset", "tidy.limit_gb"]).exit_code == 0
    assert "limit_gb" not in paths.config_path().read_text(), "unset: not in the file"


# --- the limit and the free space ------------------------------------------------------------


@pytest.mark.parametrize(
    ("setting", "free_space", "limit"),
    [
        ("auto", 267 * GB, 25 * GB),  # the owner's Mac: min(26.7, 25)
        ("auto", 50 * GB, 5 * GB),  # a fuller disk: a tenth of it
        ("auto", 0, 0),
        ("auto", None, None),  # the free space unread: no limit is known
        (40.0, 267 * GB, 40 * GB),
        (2.5, None, int(2.5 * GB)),  # a number needs no free space
        (0.0, 267 * GB, None),  # no limit
    ],
)
def test_the_limit_in_bytes(
    setting: float | str, free_space: int | None, limit: int | None
) -> None:
    assert tidy.limit_bytes(setting, free_space) == limit


def test_free_space_is_the_least_of_the_volumes_the_counted_roots_are_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees = tmp_path / "proj" / tidy.WORKTREES_DIR
    trees.mkdir(parents=True)
    temp = tmp_path / "agents-temp"
    temp.mkdir()
    not_made = tmp_path / "accounts-temp" / "not" / "made"
    volumes = {trees: (1, 300 * GB), temp: (2, 80 * GB), tmp_path: (3, 120 * GB)}
    asked: list[Path] = []

    def volume_free(path: Path) -> tuple[int, int]:
        asked.append(path)
        return volumes[path]

    monkeypatch.setattr(tidy, "_volume_free", volume_free)
    roots = tidy.Roots(trees=frozenset({trees}), temp=frozenset({temp, not_made}))

    assert tidy.free_bytes(roots) == 80 * GB
    assert tmp_path in asked, "a root not made yet is on the volume of the folder above it"
    assert tidy.free_bytes(tidy.Roots(trees=frozenset({trees}))) == 300 * GB

    def unreadable(path: Path) -> tuple[int, int]:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(tidy, "_volume_free", unreadable)
    assert tidy.free_bytes(roots) is None


# --- the count, in the periodic pass ---------------------------------------------------------


@dataclass
class Counted:
    """A periodic pass whose plan frees nothing and whose roots are two folders in the test's
    own ``tmp_path``, with what they take and each walk the pass made of them."""

    roots: tidy.Roots
    bytes: int
    walks: list[tuple[Path, ...]] = field(default_factory=list)

    def run(self, at: datetime) -> dict[str, Any]:
        """One pass at ``at``, due whatever the last one was, and the stamp it wrote."""
        config = load_config()
        config.tidy = config.tidy.model_copy(update={"every_minutes": 1})
        save_config(config)
        tidy.periodic_pass(at)
        return tidy.read_stamp()


@pytest.fixture
def counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, free: dict[str, int]) -> Counted:
    monkeypatch.setattr(tidy, "periodic_pass", PERIODIC_PASS)
    monkeypatch.setattr(tidy, "pass_due", PASS_DUE)
    (tmp_path / "system-temp").mkdir(exist_ok=True)  # where the pass's lock is
    trees = tmp_path / "proj" / tidy.WORKTREES_DIR
    (trees / "coder-1").mkdir(parents=True)
    (trees / "coder-1" / "build.bin").write_bytes(b"b" * 300_000)
    temp = tmp_path / "agents-temp"
    (temp / "agent-key").mkdir(parents=True)
    (temp / "agent-key" / "run.log").write_bytes(b"t" * 50_000)
    roots = tidy.Roots(trees=frozenset({trees.resolve()}), temp=frozenset({temp.resolve()}))
    entries = [*trees.iterdir(), *temp.iterdir()]
    made = Counted(roots, sum(cachedir.allocated_bytes(entry) for entry in entries))

    def plan(*, now: datetime | None = None, size_kept: bool = True) -> tidy.Plan:
        result = tidy.Plan()
        result.roots = roots
        return result

    real = tidy._measure

    def measure(roots: Any, deadline: float, *, caches: bool = False) -> Any:
        made.walks.append(tuple(sorted(roots)))
        return real(roots, deadline, caches=caches)

    monkeypatch.setattr(tidy, "plan", plan)
    monkeypatch.setattr(tidy, "_measure", measure)
    return made


def test_a_pass_counts_rlx_s_folders_in_full_and_keeps_the_count_in_its_stamp(
    counted: Counted,
) -> None:
    stamp = counted.run(T0)

    assert counted.walks == [tuple(sorted(counted.roots.trees)), tuple(sorted(counted.roots.temp))]
    count = stamp["count"]
    # At least the 350,000 bytes written: blocks round it up where the system has them, and
    # Windows reports none, so there it is the files' sizes alone (integration-7's Windows run)
    assert count["bytes"] == counted.bytes >= 350_000
    assert count["at"] == T0.isoformat()
    assert isinstance(count["seconds"], float) and count["seconds"] >= 0
    assert count["free_bytes"] == stamp["free_bytes"] == 267 * GB
    assert stamp["limit_bytes"] == 25 * GB
    assert tidy.last_count() == tidy.Count(
        counted.bytes, T0, count["seconds"], 267 * GB, limit=25 * GB
    )


def test_the_walk_is_skipped_while_the_last_count_holds(
    counted: Counted, free: dict[str, int]
) -> None:
    """The manager's rule (#8100): the last total under half the limit, the last walk under
    24 h old, and the free space not dropped by more than a tenth of the limit since."""
    counted.run(T0)
    free["bytes"] -= int(2.5 * GB)  # a tenth of the 25 GB limit: not more
    stamp = counted.run(T0 + timedelta(hours=23, minutes=59))

    assert len(counted.walks) == 2, "one pass's walk of its two roots, then none"
    assert stamp["count"]["at"] == T0.isoformat(), "the last count kept"
    assert stamp["free_bytes"] == 267 * GB - int(2.5 * GB), "the free space read anew"


@pytest.mark.parametrize("why", ["half the limit", "a day old", "free space dropped", "clock back"])
def test_the_walk_is_taken_again_once_the_last_count_does_not_hold(
    counted: Counted, free: dict[str, int], why: str
) -> None:
    counted.run(T0)
    later = T0 + timedelta(hours=1)
    if why == "half the limit":
        _limit(2 * counted.bytes / GB)  # the last total is half the limit now: not under it
    elif why == "a day old":
        later = T0 + timedelta(hours=24)
    elif why == "free space dropped":
        free["bytes"] -= int(2.5 * GB) + 1
    else:
        later = T0 - timedelta(minutes=1)
    stamp = counted.run(later)

    assert len(counted.walks) == 4, why
    assert stamp["count"]["at"] == later.isoformat(), why


def test_with_no_limit_the_pass_walks_nothing(counted: Counted) -> None:
    _limit(0)
    stamp = counted.run(T0)

    assert counted.walks == [] and "count" not in stamp
    assert stamp["limit_bytes"] is None and stamp["free_bytes"] == 267 * GB


def test_a_pass_that_fails_keeps_the_last_count(
    counted: Counted, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted.run(T0)

    def broken(*, now: datetime | None = None, size_kept: bool = True) -> tidy.Plan:
        raise OSError("the store would not open")

    monkeypatch.setattr(tidy, "plan", broken)
    with pytest.raises(OSError):
        counted.run(T0 + timedelta(hours=1))

    stamp = tidy.read_stamp()
    assert stamp["failed"] is True and stamp["count"]["at"] == T0.isoformat()


def test_a_count_that_fails_costs_the_pass_nothing(
    counted: Counted, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(roots: Any, deadline: float, *, caches: bool = False) -> Any:
        raise RuntimeError("a walk that broke")

    monkeypatch.setattr(tidy, "_measure", broken)
    stamp = counted.run(T0)

    assert stamp["last_pass_at"] == T0.isoformat() and "failed" not in stamp
    assert "count" not in stamp


def test_where_tidy_deletes_nothing_a_pass_still_counts_and_frees_nothing(
    counted: Counted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Native Windows (``DELETES`` false; the manager's ruling on the Windows fix): the pass is
    due on its interval and reads the size as anywhere else, the walk and the stamp's count, free
    space and limit, and calls no delete: what its plan holds is reported, not freed. Neither of
    apply's two ways to delete runs: the plan's actions, nor reap's branch sweep after them,
    which deletes merged ``fleet/`` branches (tester #8386, MINOR 1)."""
    monkeypatch.setattr(tidy, "DELETES", False)
    ended = tmp_path / "ended-tree"
    ended.mkdir()
    deleted: list[Path] = []
    swept: list[Any] = []

    def remove() -> str | None:
        deleted.append(ended)
        ended.rmdir()
        return None

    def plan(*, now: datetime | None = None, size_kept: bool = True) -> tidy.Plan:
        result = tidy.Plan()
        result.roots = replace(counted.roots, trees=frozenset({tmp_path.resolve()}))
        result.add([tidy.Item("ended-worktree", ended, 2 * GB)], remove)
        result.roots = counted.roots
        result.sweeps.append(swept.append)  # reap's: it would delete a merged fleet/ branch
        return result

    monkeypatch.setattr(tidy, "plan", plan)
    assert tidy.pass_due(T0)
    stamp = counted.run(T0)

    assert deleted == [] and ended.is_dir(), "no delete is called"
    assert swept == [], "no branch sweep runs"
    assert counted.walks == [tuple(sorted(counted.roots.trees)), tuple(sorted(counted.roots.temp))]
    assert stamp["count"]["bytes"] == counted.bytes and stamp["count"]["at"] == T0.isoformat()
    assert stamp["free_bytes"] == 267 * GB and stamp["limit_bytes"] == 25 * GB
    assert stamp["freed_bytes"] == 0 and stamp["not_freed"] == 1
    assert not tidy.pass_due(T0 + timedelta(seconds=30)), "its interval holds there too"
    monkeypatch.setattr(tidy, "DELETES", True)  # the control: where tidy deletes, both run
    tidy.apply(plan())
    assert deleted == [ended] and len(swept) == 1


# --- the Doctor's disk row ---------------------------------------------------------------------


def _after_the_size() -> str:
    """What the Doctor's row says after the size, with a limit: what tidy would free, or, where
    tidy deletes nothing (native Windows), that rlx frees none of it by itself."""
    return "tidy would free" if tidy.DELETES else tidy.FREES_NOTHING_HERE


def _use(**fields: Any) -> tidy.DiskUse:
    given: dict[str, Any] = {
        "worktrees": 50 * GB,
        "build_caches": 40 * GB,
        "session_temp": 13 * GB,
        "use_whole": True,
        "would_free": 0,
        "free_whole": True,
    }
    return tidy.DiskUse(**{**given, **fields})


def _row(monkeypatch: pytest.MonkeyPatch, use: tidy.DiskUse) -> DoctorCheck:
    with store_session():  # the home made: the row looks only at one that is there
        pass
    monkeypatch.setattr(tidy, "disk_use", lambda **kwargs: use)
    monkeypatch.setattr(watch_service, "watch_status", lambda: watch_service.Status(4242, None))
    return diagnostics._check_disk()


def test_the_doctor_says_the_size_against_the_limit_and_over_it_is_no_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Where tidy deletes. On native Windows, over the limit is the row's warning (below)."""
    monkeypatch.setattr(tidy, "DELETES", True)
    row = _row(monkeypatch, _use(limit=25 * GB))

    assert row.detail.startswith(
        "rlx's folders take 63.0 GB of their 25.0 GB limit: worktrees 50.0 GB"
    ), row.detail
    assert row.status is CheckStatus.ok and row.fix is None, "over the limit, nothing failed"


def test_without_a_limit_the_doctor_says_the_size_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _row(monkeypatch, _use())

    assert row.detail.startswith("rlx's folders take 63.0 GB: worktrees 50.0 GB"), row.detail
    assert "limit" not in row.detail


def test_a_look_cut_short_says_the_last_full_count_beside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cut = _use(
        session_temp=0,
        use_whole=False,
        limit=25 * GB,
        counted=63 * GB,
        counted_said="at 12:19",
    )
    row = _row(monkeypatch, cut)

    assert row.detail.startswith("rlx's folders take at least 50.0 GB of their 25.0 GB limit"), (
        row.detail
    )
    assert f"; the last full count was 63.0 GB at 12:19; {_after_the_size()}" in row.detail
    whole = _row(monkeypatch, _use(limit=25 * GB, counted=63 * GB, counted_said="at 12:19"))
    assert "last full count" not in whole.detail, "a whole look is newer than any count"


def test_nothing_reached_in_time_still_says_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    row = _row(
        monkeypatch,
        _use(worktrees=0, session_temp=0, use_whole=False, trees_whole=False, limit=5 * GB),
    )

    assert row.detail.startswith("rlx's folders: not reached in time; their limit is 5.0 GB")


def test_on_native_windows_with_a_limit_the_row_warns_over_it_and_never_on_what_tidy_would_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The manager's ruling (#8395): on native Windows, with a limit, the Doctor's disk row
    warns only when rlx's folders are over it, by the size and the limit its detail names;
    never on the 1 GB tidy would free, which the row does not name there and tidy frees none
    of. With no limit, 0.10.2's rule and words stand. Where tidy deletes, as before."""
    monkeypatch.setattr(tidy, "DELETES", False)
    small = {"worktrees": 10 * GB, "build_caches": 5 * GB, "session_temp": 2 * GB}
    reports = "rlx only reports this here: on native Windows it frees nothing"

    under = _row(monkeypatch, _use(**small, would_free=3 * GB, limit=25 * GB))
    over = _row(monkeypatch, _use(limit=25 * GB))  # 63.0 GB, nothing tidy would free
    cut = _row(
        monkeypatch,
        _use(**small, use_whole=False, limit=25 * GB, counted=63 * GB, counted_said="at 12:19"),
    )
    no_tree = _row(  # a home with no worktree (its fleet in WSL): trees read whole at 0 B
        monkeypatch, _use(worktrees=0, build_caches=0, session_temp=30 * GB, limit=25 * GB)
    )
    newer = _row(  # a whole look under it, beside an older count over it (freed by hand since)
        monkeypatch, _use(**small, limit=25 * GB, counted=63 * GB, counted_said="at 12:19")
    )
    unnamed = _row(  # the temp alone is over, but the look reached no size it names
        monkeypatch,
        _use(worktrees=0, session_temp=30 * GB, use_whole=False, trees_whole=False, limit=5 * GB),
    )
    unlimited = _row(monkeypatch, _use(**small, would_free=3 * GB))
    quiet = _row(monkeypatch, _use())

    assert under.status is CheckStatus.ok and under.fix is None, "3 GB to free, unnamed there"
    assert over.status is CheckStatus.warn and over.ui_fix == reports, over
    assert over.detail.startswith("rlx's folders take 63.0 GB of their 25.0 GB limit")
    assert cut.status is CheckStatus.warn, "the last full count it names is over"
    assert unnamed.status is CheckStatus.ok, unnamed.detail
    assert no_tree.status is CheckStatus.warn, "the temp over it, the size it names: 30.0 GB"
    assert no_tree.detail.startswith("rlx's folders take 30.0 GB of their 25.0 GB limit")
    assert newer.status is CheckStatus.ok, "a whole look is newer than the count, and names it not"
    assert "63.0 GB" not in newer.detail, newer.detail
    assert unlimited.status is CheckStatus.warn, "no limit: 0.10.2's 1 GB rule"
    assert "; tidy would free 3.0 GB" in unlimited.detail and unlimited.ui_fix == reports
    assert unlimited.fix is not None and "in WSL, where the fleet runs" in unlimited.fix
    assert quiet.status is CheckStatus.ok and quiet.fix is None
    monkeypatch.setattr(tidy, "DELETES", True)  # the control: where tidy deletes, as before
    assert _row(monkeypatch, _use(limit=25 * GB)).status is CheckStatus.ok
    elsewhere = _row(monkeypatch, _use(**small, would_free=3 * GB, limit=25 * GB))
    assert elsewhere.status is CheckStatus.warn and "tidy would free 3.0 GB" in elsewhere.detail


def test_the_doctor_s_look_reads_the_limit_and_the_stamp_s_count(
    free: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tidy, "_now", lambda: T0 + timedelta(minutes=5))
    tidy._write_stamp({"count": tidy.Count(63 * GB, T0, 132.4, 267 * GB).as_json()})
    free["bytes"] = 50 * GB

    use = tidy.disk_use(now=T0 + timedelta(minutes=5))

    assert use.limit == 5 * GB and use.counted == 63 * GB
    assert use.counted_said == tidy.pass_time_said(T0, T0 + timedelta(minutes=5))


# --- rlx tidy ------------------------------------------------------------------------------------


@pytest.fixture
def at_t0(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(tidy, "_now", lambda: T0 + timedelta(minutes=5))
    yield


def _here() -> str:
    """What the size's words against a limit end with here: nothing, or on native Windows that
    rlx frees none of it by itself (``tidy.FREES_NOTHING_HERE``)."""
    return "" if tidy.DELETES else f"; {tidy.FREES_NOTHING_HERE}"


def test_rlx_tidy_ends_with_the_size_against_the_limit(free: dict[str, int], at_t0: None) -> None:
    runner = CliRunner()
    before = runner.invoke(app, ["tidy", "--dry-run"])
    assert before.exit_code == 0, before.output
    assert before.output.rstrip().endswith(
        "rlx's folders have not been counted in full yet; their limit is 25.0 GB "
        f"(automatic: a tenth of the free space, at most 25.0 GB){_here()}"
    ), before.output

    tidy._write_stamp({"count": tidy.Count(63 * GB, T0, 132.4, 267 * GB).as_json()})
    _limit(40)
    after = runner.invoke(app, ["tidy"])
    when = tidy.pass_time_said(T0, T0 + timedelta(minutes=5))
    assert after.exit_code == 0, after.output
    assert after.output.rstrip().endswith(
        f"rlx's folders took 63.0 GB when last counted in full, {when}; their limit is 40.0 GB"
        f"{_here()}"
    ), after.output
    _limit(0)
    never = runner.invoke(app, ["tidy", "--dry-run"])
    assert never.output.rstrip().endswith("; no limit is set"), never.output


def test_on_native_windows_the_size_is_said_with_that_rlx_frees_none_of_it(
    free: dict[str, int], at_t0: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manager's ruling on the Windows fix: the Doctor's row and ``rlx tidy`` say the size
    against the limit, and that rlx frees nothing by itself there, in words (R13: no key, no
    command)."""
    monkeypatch.setattr(tidy, "DELETES", False)
    tidy._write_stamp({"count": tidy.Count(30 * GB, T0, 132.4, 267 * GB).as_json()})
    when = tidy.pass_time_said(T0, T0 + timedelta(minutes=5))

    shown = CliRunner().invoke(app, ["tidy", "--dry-run"])
    row = _row(monkeypatch, _use(limit=25 * GB))
    of_a_pass = _row(monkeypatch, _use(limit=25 * GB, as_of_said="at 12:19", freed_then=3 * GB))

    assert shown.exit_code == 0, shown.output
    assert shown.output.startswith(f"{tidy.REPORTS_ONLY}\n"), shown.output
    assert not re.search(r"\d\.\d", tidy.REPORTS_ONLY), "it names no release (tester #8386)"
    assert shown.output.rstrip().endswith(
        f"rlx's folders took 30.0 GB when last counted in full, {when}; their limit is 25.0 GB "
        "(automatic: a tenth of the free space, at most 25.0 GB); rlx frees none of it by "
        "itself on native Windows"
    ), shown.output
    assert row.detail == (
        "rlx's folders take 63.0 GB of their 25.0 GB limit: worktrees 50.0 GB (build caches "
        "40.0 GB of it), session and agent temp 13.0 GB; rlx frees none of it by itself on "
        "native Windows"
    ), "the size and the limit, then that: tidy frees nothing there either (reviewer #8372)"
    assert of_a_pass.detail == row.detail, "nor what tidy would free as of a pass"
    assert row.status is CheckStatus.warn, "over the limit there: its one warning (#8395)"
    for words in (shown.output, row.detail, row.ui_fix or ""):
        assert "tidy.limit_gb" not in words and "limit_gb" not in words
    _limit(0)  # no limit: the size is said as in 0.10.2, with no word on freeing
    never = CliRunner().invoke(app, ["tidy", "--dry-run"])
    unlimited = _row(monkeypatch, _use())
    assert never.output.rstrip().endswith("; no limit is set"), never.output
    assert tidy.FREES_NOTHING_HERE not in unlimited.detail, unlimited.detail


def test_rlx_tidy_json_holds_the_size_whole(free: dict[str, int], at_t0: None) -> None:
    tidy._write_stamp({"count": tidy.Count(63 * GB, T0, 132.4, 267 * GB).as_json()})
    runner = CliRunner()

    for argv in (["--json", "tidy", "--dry-run"], ["--json", "tidy"]):
        shown = json.loads(runner.invoke(app, argv).stdout)
        assert shown["size"] == {
            "limit_gb": "auto",
            "limit_bytes": 25 * GB,
            "free_bytes": 267 * GB,
            "counted": {
                "bytes": 63 * GB,
                "at": T0.isoformat(),
                "seconds": 132.4,
                "free_bytes": 267 * GB,
                "unreadable": [],
            },
            "over": None,
            "ask": None,
            "not_freed": [],
        }, argv


# --- App settings ---------------------------------------------------------------------------


def _preferences(pilot: Pilot[None], host: AppHost) -> Any:
    async def opened() -> None:
        await settle(pilot)
        host.query_one("#app-settings-tabs", TabbedContent).active = PREFERENCES_TAB
        await settle(pilot)

    return opened()


def _drive(scenario: Any, size: tuple[int, int] = (120, 50)) -> Any:
    async def run() -> Any:
        host = AppHost()
        async with host.run_test(size=size) as pilot:
            await pilot.pause()
            await _preferences(pilot, host)
            return await scenario(pilot, host)

    return asyncio.run(run())


async def _said_for(pilot: Pilot[None], host: AppHost, control: Widget) -> str:
    """What the page's panel says with the keyboard on ``control`` (SU2): its row's help."""
    control.focus()
    await pilot.pause()
    return host.query_one(HelpPanel).said


def test_the_app_says_the_limit_in_words_and_never_its_key(free: dict[str, int]) -> None:
    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        pane = host.query_one(f"#{PREFERENCES_TAB}")
        pick = host.query_one(f"#{TIDY_LIMIT}", Select)
        words = [str(label.render()) for label in pane.query(Label)]
        words += [str(line.render()) for line in pane.query(Static)]
        # What Automatic comes to is the panel's (SU2), said as the pick takes the keyboard.
        words.append(await _said_for(pilot, host, pick))
        return {
            "options": [str(said) for said, _value in pick._options],
            "value": pick.value,
            "typed": host.query_one(f"#{TIDY_LIMIT_GB}", Input).value,
            "words": words,
        }

    seen = _drive(scenario)
    assert seen["options"] == [
        "Automatic: 25.0 GB",
        "10 GB",
        "25 GB",
        "50 GB",
        "100 GB",
        "Never",
    ]
    assert (seen["value"], seen["typed"]) == ("auto", "")
    words = " ".join(seen["words"])
    label, about = AppSettingsView.disk_words()
    assert label in words and about in words
    for key in ("limit_gb", "tidy.", "[tidy]", "config set"):
        assert key not in words, f"R13: the app shows {key!r}"


@pytest.mark.parametrize("deletes", [True, False], ids=["deletes", "native-windows"])
def test_on_native_windows_the_disk_section_promises_no_freeing(
    free: dict[str, int], deletes: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manager's ruling on the Windows fix (tester #8386, MINOR 3): where tidy deletes
    nothing, App settings' Disk section neither says nor promises that rlx frees space by itself,
    and its words end as the Doctor's disk row does there. Where it deletes, it is as before. In
    words (R13)."""
    monkeypatch.setattr(tidy, "DELETES", deletes)

    async def scenario(pilot: Pilot[None], host: AppHost) -> tuple[list[str], str]:
        pane = host.query_one(f"#{PREFERENCES_TAB}")
        labels = [str(label.render()) for label in pane.query(".limit-words")]
        return labels, await _said_for(pilot, host, host.query_one(f"#{TIDY_LIMIT}", Select))

    labels, about = _drive(scenario)

    typed = AppSettingsView.LIMIT_TYPED_LABEL
    if deletes:
        assert labels == ["Free space by itself when rlx's folders take more than", typed]
        assert about == AppSettingsView.LIMIT_ABOUT and tidy.FREES_NOTHING_HERE not in about
    else:
        assert labels == ["Say the size of rlx's folders against a limit of", typed]
        assert about.endswith(f"; {tidy.FREES_NOTHING_HERE}."), about
        for words in (*labels, about):
            assert "Free space" not in words and "frees it" not in words, words
    for words in (*labels, about):
        for key in ("limit_gb", "tidy.", "[tidy]", "config set", "rlx tidy"):
            assert key not in words, f"R13: the app shows {key!r}"


def test_automatic_says_what_it_comes_to_on_a_fuller_disk(free: dict[str, int]) -> None:
    free["bytes"] = 50 * GB

    async def scenario(pilot: Pilot[None], host: AppHost) -> str:
        pick = host.query_one(f"#{TIDY_LIMIT}", Select)
        return str(pick._options[0][0])

    assert _drive(scenario) == "Automatic: 5.0 GB"


@pytest.mark.parametrize("size", [(120, 50), (80, 24)], ids=["120x50", "80x24"])
@pytest.mark.parametrize(
    ("free_bytes", "said"),
    [
        (267 * GB, "Automatic: 25.0 GB"),
        (9_999 * 10**6, "Automatic: 999 MB"),
        (999 * 10**6, "Automatic: 99.9 MB"),
    ],
    ids=["25GB", "widest", "under-100MB"],
)
def test_the_closed_pick_says_what_automatic_comes_to(
    free: dict[str, int], size: tuple[int, int], free_bytes: int, said: str
) -> None:
    """Tester #8243, MINOR 1: once the free space was read, the open list said what Automatic
    comes to, but the closed pick, which is what a person sees, still said "Automatic". Tester
    #8282, NIT 1: the 26-cell pick then cut the label's last word, "now", with no ellipsis.

    This reads the cells the terminal shows across the closed pick (the composited screen,
    scrolled to at 80x24), not the label's text: the whole label is drawn on the pick's one
    row, for 25 GB and for the widest figure the automatic limit says (999.9 MB, said in whole
    MB: "Automatic: 999.9 MB" wraps)."""
    free["bytes"] = free_bytes

    async def scenario(pilot: Pilot[None], host: AppHost) -> tuple[str, str, bool]:
        pick = host.query_one(f"#{TIDY_LIMIT}", Select)
        pick.scroll_visible(animate=False)
        await settle(pilot)
        shown = pick.query_one(SelectCurrent)
        return str(shown.label), _cells_drawn(host, shown.region), pick.expanded

    label, drawn, expanded = _drive(scenario, size)
    assert (label, expanded) == (said, False)
    rows = drawn.splitlines()
    # One line since SU1 (every settings control is one line tall): the label from the pick's
    # first cell, whole, with a cell after it.
    assert len(rows) == 1 and rows[0].startswith(f"{said} "), f"the closed pick draws {drawn!r}"


def _cells_drawn(host: AppHost, region: Region) -> str:
    """What the terminal shows across ``region``, row by row: the composited screen, cut by
    cells (``Strip.crop``), not a widget's text, which holds what its width cuts."""
    strips = host.screen._compositor.render_full_update(simplify=True).strips
    rows = []
    for y in range(region.y, region.bottom):
        (strip,) = strips[y]
        rows.append("".join(segment.text for segment in strip.crop(region.x, region.right)))
    return "\n".join(rows)


def test_a_size_picked_is_kept_and_ctrl_z_puts_automatic_back(free: dict[str, int]) -> None:
    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        pick = host.query_one(f"#{TIDY_LIMIT}", Select)
        pick.focus()
        pick.value = "50"
        await settle(pilot)
        seen: dict[str, Any] = {"kept": load_config().tidy.limit_gb}
        seen["said"] = [m for m, _ in host.notices if m.startswith("Saved ")]
        pick.value = "0"
        await settle(pilot)
        seen["never"] = load_config().tidy.limit_gb
        await pilot.press("ctrl+z")
        await settle(pilot)
        seen["undone once"] = load_config().tidy.limit_gb
        await pilot.press("ctrl+z")
        await settle(pilot)
        seen["undone"] = (load_config().tidy.limit_gb, pick.value)
        return seen

    seen = _drive(scenario)
    assert seen["kept"] == 50.0 and seen["never"] == 0.0
    assert seen["said"] == ["Saved the size rlx's folders may take · Undo: ctrl+z"]
    assert seen["undone once"] == 50.0
    assert seen["undone"] == ("auto", "auto")


def test_a_size_typed_is_kept_shown_in_the_pick_and_undone(free: dict[str, int]) -> None:
    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        pick = host.query_one(f"#{TIDY_LIMIT}", Select)
        typed = host.query_one(f"#{TIDY_LIMIT_GB}", Input)
        typed.focus()
        await settle(pilot)
        typed.value = "40"
        await pilot.press("enter")
        await settle(pilot)
        seen: dict[str, Any] = {
            "kept": load_config().tidy.limit_gb,
            "pick": (pick.value, [str(said) for said, _value in pick._options][-2:]),
            "typed": typed.value,
        }
        await pilot.press("ctrl+z")
        await settle(pilot)
        seen["undone"] = (load_config().tidy.limit_gb, pick.value, typed.value)
        return seen

    seen = _drive(scenario)
    assert seen["kept"] == 40.0
    assert seen["pick"] == ("40", ["40 GB", "Never"])
    assert seen["typed"] == "40"
    assert seen["undone"] == ("auto", "auto", ""), "Undo puts the setting back, not the text"


def test_a_size_that_is_no_number_is_refused_beside_its_field(free: dict[str, int]) -> None:
    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        view = host.query_one(AppSettingsView)
        typed = host.query_one(f"#{TIDY_LIMIT_GB}", Input)
        typed.focus()
        await settle(pilot)
        typed.value = "-3"
        await pilot.press("enter")
        await settle(pilot)
        return {
            "said": view.problem(typed),
            "written": paths.config_path().exists(),
            "limit": load_config().tidy.limit_gb,
        }

    seen = _drive(scenario)
    assert seen["said"].startswith("not saved: the size is a number of GB"), seen
    assert seen["written"] is False and seen["limit"] == "auto"


def test_a_size_set_from_a_shell_shows_as_its_own_row(free: dict[str, int]) -> None:
    _limit(7.5)

    async def scenario(pilot: Pilot[None], host: AppHost) -> tuple[Any, list[str], str]:
        pick = host.query_one(f"#{TIDY_LIMIT}", Select)
        typed = host.query_one(f"#{TIDY_LIMIT_GB}", Input)
        return pick.value, [str(said) for said, _value in pick._options], typed.value

    value, options, typed = _drive(scenario)
    assert value == "7.5" and "7.5 GB" in options and typed == "7.5"
