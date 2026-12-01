"""#92: macOS's file-event service, fseventsd, holding GBs of memory, said by rlx.

On the owner's Mac fseventsd held 11 GB after ten days up, and every busy hold said only
"memory pressure warn". rlx can't give that memory back (a restart needs sudo, which rlx never
runs), so it says it in three places: the Doctor's ``file events`` row (warns from 2 GB; the
shell's fix is ``sudo killall fseventsd``, asq says it in rlx's words), the memory signal a
busy hold and ``fleet capacity`` name, and one quiet watcher line a day at most.

Every reading here comes from a stand-in ``ps`` listing (``core.file_events._ps``): no test
lists this machine's processes, and nothing is ever signalled. The suite's own fixture
(``conftest.unread_file_events``) makes every other test read nothing.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.cli.ui.views.doctor import COMMAND, names_a_command, ui_way
from aisquare.core import file_events, load, memory, paths, spawn
from aisquare.core.config import WatchSettings
from aisquare.core.store import store_session
from aisquare.models import CheckStatus, ProjectInfo, TeamSession
from aisquare.services import diagnostics
from aisquare.services import file_events as file_events_service
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services import watch as watch_service
from tests.test_remote_needs import Fleet, _sources

REAL_PS = file_events._ps
"""The real listing, kept before the suite's fixture turns it off."""
T0 = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)
GB = 10**9
BOARD_A = "prj_fseventsaaaa01"
BOARD_B = "prj_fseventsbbbb01"
FSEVENTSD = (
    "/System/Library/Frameworks/CoreServices.framework/Versions/A/Frameworks/"
    "FSEvents.framework/Versions/A/Support/fseventsd"
)

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="a stand-in ps is a shell script")


def listing(kib: int | None) -> str:
    """``ps -A -o rss=,comm=`` as macOS prints it: right-aligned KiB, then the executable,
    which may hold spaces; fseventsd's line only when ``kib`` is given."""
    lines = [
        "    16 /sbin/launchd",
        " 52000 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "  4000 /usr/libexec/fseventsd-helper",
        "  3000 /opt/bin/notfseventsd",
    ]
    if kib is not None:
        lines.insert(2, f"{kib:>9} {FSEVENTSD}")
    return "\n".join(lines) + "\n"


def kib_for(count: int) -> int:
    """The KiB ``ps`` prints for a resident size of ``count`` bytes (rounded up)."""
    return -(-count // 1024)


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch) -> Callable[[int | None], list[int]]:
    """This process on macOS, its ``ps`` the stand-in: ``mac(bytes)`` sets what fseventsd
    holds (``None``: not running) and returns the list each listing appends to."""
    calls: list[int] = []
    monkeypatch.setattr(sys, "platform", "darwin")

    def set_to(count: int | None) -> list[int]:
        text = listing(None if count is None else kib_for(count))

        def ps() -> str:
            calls.append(1)
            return text

        monkeypatch.setattr(file_events, "_ps", ps)
        return calls

    return set_to


# --- the probe -------------------------------------------------------------------------------


def test_parse_reads_fseventsds_line_in_kib_and_no_other() -> None:
    assert file_events.parse(listing(11_345_920)) == 11_345_920 * 1024
    assert file_events.parse(listing(None)) is None, "a helper or a longer name is not it"
    assert file_events.parse("") is None and file_events.parse(None) is None
    assert file_events.parse(f"  12k {FSEVENTSD}\n") is None, "no number, no reading"
    assert file_events.parse("9216 fseventsd\n") == 9216 * 1024, "a bare name too"


@pytest.mark.parametrize("platform", ["linux", "win32", "cygwin"])
def test_off_macos_nothing_is_read_and_ps_never_runs(
    platform: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[int] = []

    def ps() -> str:
        ran.append(1)
        return listing(kib_for(11 * GB))

    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(file_events, "_ps", ps)
    assert file_events.resident_bytes() is None
    assert diagnostics._check_file_events() is None, "no row off macOS"
    head = memory.Headroom(500, 32_000, "warn", None, "proc")
    assert load.file_events_held(head) is None
    assert file_events_service.after_tick(T0) is None
    assert ran == [], "ps is never run off macOS"


def test_on_macos_it_reads_the_listing_and_never_raises(
    mac: Callable[[int | None], list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = mac(11 * GB)
    assert file_events.resident_bytes() == kib_for(11 * GB) * 1024 and calls == [1]
    mac(None)
    assert file_events.resident_bytes() is None, "no fseventsd running"

    def broken() -> str:
        raise OSError("ps went away")

    monkeypatch.setattr(file_events, "_ps", broken)
    assert file_events.resident_bytes() is None
    monkeypatch.setattr(file_events, "_ps", lambda: None)
    assert file_events.resident_bytes() is None


def test_heavy_is_from_2_gb_and_sizes_are_said_as_rlx_says_them() -> None:
    assert file_events.WARN_BYTES == 2 * GB
    assert not file_events.heavy(2 * GB - 1) and file_events.heavy(2 * GB)
    assert not file_events.heavy(None)
    assert file_events.size_said(2 * GB) == "2.0 GB"
    assert file_events.size_said(11_618_222_080) == "11.6 GB"
    assert file_events.size_said(18_200_000) == "18.2 MB"
    assert file_events.size_said(4_000) == "4 KB" and file_events.size_said(999) == "999 B"


@posix_only
def test_the_real_listing_runs_ps_once_in_c_locale_without_our_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_ps`` against a stand-in binary (never the real ``/bin/ps``): its argv, ``LC_ALL=C``,
    no identity variable, and ``None`` on a failure or with no binary."""
    seen = tmp_path / "seen"
    stand_in = tmp_path / "ps"
    stand_in.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" "LC_ALL=$LC_ALL" "ID=${spawn.IDENTITY_ENV_VARS[0]}" > "{seen}"\n'
        f'printf "  9216 {FSEVENTSD}\\n"\n'
    )
    stand_in.chmod(0o755)
    monkeypatch.setattr(file_events, "_ps", REAL_PS)
    monkeypatch.setattr(file_events, "_PS", str(stand_in))
    monkeypatch.setenv(spawn.IDENTITY_ENV_VARS[0], "a-session-of-ours")
    monkeypatch.setattr(sys, "platform", "darwin")

    assert file_events.resident_bytes() == 9216 * 1024
    assert seen.read_text().splitlines() == ["-A -o rss=,comm=", "LC_ALL=C", "ID="]

    stand_in.write_text("#!/bin/sh\nexit 1\n")
    assert REAL_PS() is None, "a ps that fails reads nothing"
    monkeypatch.setattr(file_events, "_PS", str(tmp_path / "no-such-ps"))
    assert REAL_PS() is None


# --- the Doctor's row ------------------------------------------------------------------------


def test_the_row_is_ok_with_the_size_under_2_gb(mac: Callable[[int | None], list[int]]) -> None:
    mac(18_200_000)
    row = diagnostics._check_file_events()
    assert row is not None and row.name == "file events" and row.status is CheckStatus.ok
    assert "fseventsd" in row.detail and "18.2 MB" in row.detail and "2.0 GB" in row.detail
    assert row.fix is None and row.ui_fix is None
    mac(2 * GB - 1024)
    edge = diagnostics._check_file_events()
    assert edge is not None and edge.status is CheckStatus.ok


@pytest.mark.parametrize("held", [2 * GB, 11_618_222_080])
def test_from_2_gb_it_warns_the_shell_gets_the_restart_and_asq_rlxs_words(
    held: int, mac: Callable[[int | None], list[int]]
) -> None:
    mac(held)
    row = diagnostics._check_file_events()
    assert row is not None and row.status is CheckStatus.warn
    said = file_events.size_said(kib_for(held) * 1024)
    assert f"macOS's file-event service (fseventsd) is using {said}" in row.detail
    assert row.fix is not None and row.fix.startswith("sudo killall fseventsd")
    assert "no agent runs sudo" in row.fix and "owner" in row.fix
    assert names_a_command(row.fix), "so asq never shows the shell's fix as plain words"
    assert row.ui_fix is not None and not COMMAND.search(row.ui_fix)
    assert "sudo" not in row.ui_fix and "killall" not in row.ui_fix
    assert ui_way(row, {}, manager="manager") == row.ui_fix, "no Ask button: a manager can't sudo"


def test_a_sudo_line_is_a_command_asq_never_shows() -> None:
    assert names_a_command("sudo killall fseventsd")
    without = diagnostics._warn("file events", "big", "sudo killall fseventsd")
    assert without.ui_fix is None
    assert ui_way(without, {}) != without.fix, "R13: never the sudo line, even with no ui_fix"


def test_the_doctor_lists_it_between_fleet_capacity_and_the_watcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(file_events, "resident_bytes", lambda: 11 * GB)
    names = [row.name for row in diagnostics.doctor()]
    at = names.index("file events")
    assert names[at - 1] == "fleet capacity" and names[at + 1] == "fleet watcher", names


def test_the_doctor_has_no_row_where_it_reads_nothing() -> None:
    assert "file events" not in [row.name for row in diagnostics.doctor()]


# --- a busy hold's reason and fleet capacity -------------------------------------------------


def _warn_head() -> memory.Headroom:
    return memory.Headroom(900, 49_152, "warn", None, "darwin")


def test_the_memory_signal_names_it_from_2_gb_and_only_then() -> None:
    calm, heat, at = load.CpuLoad(0.5, 14, None), load.Thermal(0, "test"), load.Thresholds()
    named = load.evaluate(calm, _warn_head(), heat, at, file_events=11_618_222_080).busy
    assert named is not None and named.name == "memory pressure"
    assert named.said() == (
        "memory pressure warn (fseventsd, macOS's file-event service, holds 11.6 GB), "
        "busy at >= warn"
    )
    under = load.evaluate(calm, _warn_head(), heat, at, file_events=2 * GB - 1).busy
    assert under is not None and under.said() == "memory pressure warn, busy at >= warn"
    unread = load.evaluate(calm, _warn_head(), heat, at).busy
    assert unread is not None and "fseventsd" not in unread.said()


def test_a_read_lists_processes_only_while_pressure_is_at_warn_or_worse(
    mac: Callable[[int | None], list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = mac(11 * GB)
    monkeypatch.setattr(memory, "headroom", lambda: replace(_warn_head(), pressure="normal"))
    assert load.read(load.Thresholds()).busy is None and calls == []
    monkeypatch.setattr(memory, "headroom", _warn_head)
    busy = load.read(load.Thresholds()).busy
    assert busy is not None and "fseventsd, macOS's file-event service, holds" in busy.said()
    assert calls == [1]
    monkeypatch.setattr(memory, "headroom", lambda: replace(_warn_head(), pressure="critical"))
    assert "fseventsd" in str(load.read(load.Thresholds()).busy) and calls == [1, 1]


def test_fleet_capacity_names_it_beside_memory_pressure(
    mac: Callable[[int | None], list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    mac(11 * GB)
    monkeypatch.setattr(memory, "headroom", _warn_head)
    report = fleet_service.capacity()
    [signal] = [s for s in report.signals if s.name == "memory pressure"]
    assert signal.verdict == "busy" and "holds 11.0 GB" in signal.value
    row = diagnostics._check_fleet_capacity()
    assert row.status is CheckStatus.warn and "fseventsd" in row.detail


# --- the watcher's line ----------------------------------------------------------------------


@pytest.fixture
def boards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Two projects on the store; ``boards[project] = n`` sets its live agents."""
    with store_session() as store:
        for board in (BOARD_A, BOARD_B):
            root = tmp_path / board
            root.mkdir()
            store.onboard_project(ProjectInfo(id=board, root=root))
    live: dict[str, int] = {BOARD_A: 1, BOARD_B: 3}
    monkeypatch.setattr(fleet_service, "_live_by_project", lambda: (dict(live), {}))
    return live


def _notes(board: str) -> list[Any]:
    with store_session() as store:
        return [e for e in store.recent_events(board, limit=50) if e.kind == "note"]


def test_from_2_gb_one_quiet_line_on_the_busiest_board_in_rlxs_words(
    mac: Callable[[int | None], list[int]], boards: dict[str, int]
) -> None:
    mac(11_618_222_080)
    said = file_events_service.after_tick(T0)
    assert said == (
        "macOS's file-event service (fseventsd) is using 11.6 GB of memory, and keeps it until "
        "it restarts. rlx's Doctor says how to get it back. This line comes at most once a day."
    )
    assert not COMMAND.search(said) and "sudo" not in said
    [note] = _notes(BOARD_B)
    assert note.text == said and note.to_role is None and note.session_id is None
    assert _notes(BOARD_A) == []
    manager = TeamSession(
        id="aaaa1111-0000-0000-0000-000000000092",
        project_id=BOARD_B,
        role="manager",
        started_at=T0,
        last_seen_at=T0,
    )
    assert team_service.wake_class(note, manager) == "info", "it wakes no one"
    stamp = json.loads(file_events_service.stamp_path().read_text())
    assert stamp == {"said_at": T0.isoformat(), "bytes": kib_for(11_618_222_080) * 1024}


def test_under_2_gb_or_with_no_live_agent_it_says_nothing(
    mac: Callable[[int | None], list[int]], boards: dict[str, int]
) -> None:
    mac(2 * GB - 1024)
    assert file_events_service.after_tick(T0) is None
    mac(5 * GB)
    boards.clear()
    assert file_events_service.after_tick(T0) is None
    assert _notes(BOARD_A) == [] and _notes(BOARD_B) == []
    assert not file_events_service.stamp_path().exists()


def test_at_most_once_a_day(mac: Callable[[int | None], list[int]], boards: dict[str, int]) -> None:
    mac(5 * GB)
    assert file_events_service.after_tick(T0) is not None
    assert file_events_service.after_tick(T0 + timedelta(hours=23, minutes=59)) is None
    assert len(_notes(BOARD_B)) == 1
    assert file_events_service.after_tick(T0 + timedelta(days=1)) is not None
    assert len(_notes(BOARD_B)) == 2


def test_a_restarted_watcher_reads_the_days_line_from_its_stamp(
    mac: Callable[[int | None], list[int]], boards: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    mac(5 * GB)
    assert file_events_service.after_tick(T0) is not None
    monkeypatch.setattr(file_events_service, "_last_said", None)  # a new process
    assert file_events_service.after_tick(T0 + timedelta(hours=12)) is None
    assert len(_notes(BOARD_B)) == 1


def test_a_stamp_that_cant_be_written_still_keeps_it_to_once_a_day(
    mac: Callable[[int | None], list[int]], boards: dict[str, int]
) -> None:
    mac(5 * GB)
    file_events_service.stamp_path().mkdir(parents=True)  # a folder where the stamp goes
    assert file_events_service.after_tick(T0) is not None
    assert file_events_service.after_tick(T0 + timedelta(hours=1)) is None
    assert len(_notes(BOARD_B)) == 1


@pytest.mark.parametrize(
    "body", ["{", "[]", '{"said_at": "yesterday"}', '{"said_at": "2026-12-01T05:00:00"}', ""]
)
def test_a_torn_or_unreadable_stamp_is_no_line_said(
    body: str, mac: Callable[[int | None], list[int]], boards: dict[str, int]
) -> None:
    path = file_events_service.stamp_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    mac(5 * GB)
    assert file_events_service.after_tick(T0 + timedelta(hours=1)) is not None


def test_a_fifo_at_the_stamp_is_never_waited_on(
    mac: Callable[[int | None], list[int]], boards: dict[str, int]
) -> None:
    # Asks os itself, not sys.platform: `mac` has just set that to "darwin" (#731's Windows CI).
    if not hasattr(os, "mkfifo"):
        pytest.skip("a FIFO is POSIX's")
    path = file_events_service.stamp_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(path)
    mac(5 * GB)
    assert file_events_service._said_at() is None
    assert file_events_service.after_tick(T0) is not None


def test_the_busiest_board_is_the_most_live_agents_the_first_by_id_on_a_tie(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counts = {"prj_b": 2, "prj_a": 2, "prj_c": 1}
    monkeypatch.setattr(fleet_service, "_live_by_project", lambda: (counts, {}))
    assert file_events_service.busiest_board() == "prj_a"
    counts["prj_c"] = 3
    assert file_events_service.busiest_board() == "prj_c"
    counts.clear()
    assert file_events_service.busiest_board() is None


def test_the_line_waits_for_a_team(
    mac: Callable[[int | None], list[int]], boards: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import orchestrator

    mac(5 * GB)
    monkeypatch.setattr(orchestrator, "team_enabled", lambda: False)
    assert file_events_service.after_tick(T0) is None
    assert _notes(BOARD_B) == [] and not file_events_service.stamp_path().exists()


# --- from the watcher's tick -----------------------------------------------------------------


@pytest.fixture
def looks(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[datetime]]:
    seen: list[datetime] = []

    def look(now: datetime) -> str | None:
        seen.append(now)
        return None

    monkeypatch.setattr(file_events_service, "after_tick", look)
    yield seen


def _watcher() -> watch_service.Watcher:
    fleet = Fleet(agents=[])
    return watch_service.Watcher(
        WatchSettings(auto_stop=False),
        needs_sources=lambda: replace(_sources(fleet), list_projects=list),
        stale=False,
        tidy=False,
    )


def test_the_tick_looks_every_ten_minutes(looks: list[datetime]) -> None:
    watcher = _watcher()
    for minutes in (0, 5, 9, 10, 15, 20):
        watcher.tick(T0 + timedelta(minutes=minutes))
    assert looks == [T0, T0 + timedelta(minutes=10), T0 + timedelta(minutes=20)]
    assert file_events_service.LOOK_EVERY_S == 600


def test_a_look_that_raises_costs_the_tick_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(now: datetime) -> str | None:
        raise RuntimeError("the store is busy")

    monkeypatch.setattr(file_events_service, "after_tick", broken)
    report = _watcher().tick(T0)
    assert report.at == T0 and paths.watch_dir().is_dir()
