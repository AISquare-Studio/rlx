"""A whole fleet through the move of rlx's files to another folder and back (0.10.8): the agents of
two projects, the watcher, the service and Remote, paused and resumed by rlx's own pause
(``services.home_migration``), on ``test_home_move_pauses_and_resumes``'s home from before 0.10.2.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import home_away, paths
from aisquare.core.store import store_session
from aisquare.services import home_change, home_copy, home_migration, lifecycle, tidy
from aisquare.services.home_change import ChangeFailed
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_codex_account_switch import codex_on_path  # noqa: F401
from tests.test_fleet_pause_resume import tmux  # noqa: F401
from tests.test_home_migration import installed, keychain, old_home, user_home  # noqa: F401
from tests.test_home_move_pauses_and_resumes import RESUMED, Home, _assert_all_back, home

__all__ = ["home"]  # a fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a link and POSIX modes")


@pytest.fixture
def disk(tmp_path: Path, home: Home, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(tidy, "pass_lock", lambda: tmp_path / "tidy.lock")
    monkeypatch.setattr(lifecycle, "refresh_recorded", lambda: ((), ()))
    monkeypatch.delenv(paths.RLX_HOME_ENV, raising=False)
    monkeypatch.delenv(paths.HOME_ENV_VAR, raising=False)
    made = tmp_path / "disk"
    made.mkdir()
    return made


def _what_runs(home: Home) -> dict[str, Any]:
    with store_session() as store:
        live = sorted(row.label for row in store.live_fleet_agents())
    return {"live": live, "watcher": home.watcher.running, "service": home.service.running}


AT_WORK = frozenset(RESUMED)
"""The move of the old home resumes each agent with a line to go on from, and the move to the disk
finds it at work on that."""
QUIET = {"live": [], "watcher": False, "service": False}


def test_an_old_home_goes_to_the_disk_as_one_act_and_back_with_every_agent_as_it_was(
    home: Home,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []
    first, second = home_copy.Copy.first_round, home_copy.Copy.second_round

    def round_one(copy: home_copy.Copy) -> None:
        first(copy)
        seen.append(_what_runs(home))

    def round_two(copy: home_copy.Copy, **options: Any) -> None:
        seen.append(_what_runs(home))
        second(copy, **options)

    monkeypatch.setattr(home_copy.Copy, "first_round", round_one)
    monkeypatch.setattr(home_copy.Copy, "second_round", round_two)
    assert paths.home_of()[0] == home.old

    there = home_change.change_home(str(disk))

    assert home.new.is_symlink() and there.folder == disk.resolve() / "rlx-home"
    assert home_away.why_no_home() is None
    _assert_all_back(home, root=home.new, cut=AT_WORK)
    running, quiet = seen
    assert quiet == QUIET, "nothing runs while it switches"
    assert running["watcher"] and running["service"] and len(running["live"]) == 3, (
        "and everything does while it copies"
    )
    assert any("resumed 3 agents" in line for line in there.resumed), there.resumed

    seen.clear()
    back = home_change.change_home("~/.rlx")

    assert not home.new.is_symlink() and home.new.is_dir()
    assert back.before.parent == disk.resolve() and seen[1] == QUIET
    _assert_all_back(home, root=home.new, cut=AT_WORK)


def test_a_switch_that_fails_has_the_whole_fleet_back_on_the_home_as_it_was(
    home: Home,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fails(copy: home_copy.Copy, **_: object) -> None:
        raise home_copy.CopyFailed("the disk is full")

    home_migration.move_home(pause=True)
    monkeypatch.setattr(home_copy.Copy, "second_round", fails)
    with pytest.raises(ChangeFailed, match="the disk is full"):
        home_change.change_home(str(disk))
    assert not home.new.is_symlink() and os.listdir(disk) == []
    _assert_all_back(home, root=home.new, cut=AT_WORK)
    with sqlite3.connect(home.new / "rlx.db") as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
