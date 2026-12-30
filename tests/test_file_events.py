"""#92, FS1: macOS's file-event service, fseventsd, holding GBs of memory: read truly, said by
rlx, and given back from the app.

fseventsd can stop freeing after days of file activity and grow to tens of GB. rlx read its
resident size, which leaves out compressed memory: it said 10 GB of 63. It reads the footprint
now, as ``top`` prints it, and says it in the Doctor's ``file events`` row (from 1 GB), the
memory signal a busy hold and ``fleet capacity`` name, power saver's words, every held spawn's
refusal, and the watcher's line to the manager at 1 GB and each doubling. The row's *Free it*
restarts the service behind macOS's own administrator dialog.

Every reading here is a stand-in ``top`` sample (``core.file_events._sample``) and every
restart a stand-in answer (``services.file_events._ask_macos``): no test lists this machine's
processes, runs ``osascript`` or ``killall``, or signals anything. The suite's own fixture
(``conftest.unread_file_events``) makes every other test read nothing, and fail if it asks.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Button

from aisquare.cli.ui.views.doctor import COMMAND, DoctorView, names_a_command, ui_way
from aisquare.core import file_events, load, memory, paths, spawn
from aisquare.core.agent_adapters import adapters
from aisquare.core.config import PowerSaverSettings, WatchSettings
from aisquare.core.store import store_session
from aisquare.models import (
    CheckStatus,
    FleetAgent,
    ManagerBoard,
    ProjectInfo,
    TeamEvent,
    TeamSession,
)
from aisquare.services import diagnostics, onboarding, power_saver, remote_needs
from aisquare.services import file_events as file_events_service
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services import watch as watch_service
from tests.test_captain_sidebar import until
from tests.test_remote_needs import Fleet, _sources

REAL_SAMPLE = file_events._sample
REAL_ASK = file_events_service._ask_macos
"""The real reader and the real restart, kept before the suite's fixture turns them off; run
here only against stand-in programs."""
T0 = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)
GB = 1024**3
MIB = 1024**2
BOARD_A = "prj_fseventsaaaa01"
BOARD_B = "prj_fseventsbbbb01"
FSEVENTSD = (
    "/System/Library/Frameworks/CoreServices.framework/Versions/A/Frameworks/"
    "FSEvents.framework/Versions/A/Support/fseventsd"
)

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="a stand-in top is a shell script")


def sample(size: str | None) -> str:
    """``top -l 1 -pid <pid> -stats pid,command,mem`` as macOS prints it: the machine's summary,
    the columns' heads, then fseventsd's row, only when ``size`` is given."""
    lines = [
        "Processes: 537 total, 7 running, 530 sleeping, 2773 threads ",
        "PhysMem: 47G used (3464M wired, 26G compressor), 412M unused.",
        "Swapins: 343312(0), 9903556(0)",
        "",
        "PID    COMMAND   MEM   ",
    ]
    if size is not None:
        lines.append(f"7172   fseventsd {size:<6}")
    return "\n".join(lines) + "\n"


def mib_for(count: int) -> int:
    """The MiB ``top`` prints for ``count`` bytes (rounded up)."""
    return -(-count // MIB)


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch) -> Callable[[int | None], list[int]]:
    """This process on macOS, its ``top`` the stand-in: ``mac(bytes)`` sets what fseventsd
    holds (``None``: not running) and returns the list each sample appends to."""
    calls: list[int] = []
    monkeypatch.setattr(sys, "platform", "darwin")

    def set_to(count: int | None) -> list[int]:
        text = sample(None if count is None else f"{mib_for(count)}M")

        def top() -> str:
            calls.append(1)
            return text

        monkeypatch.setattr(file_events, "_sample", top)
        return calls

    return set_to


# --- the probe -------------------------------------------------------------------------------


def test_parse_reads_the_footprint_top_prints_compressed_memory_counted() -> None:
    """The incident's own figures: ``top`` said 63G where ``ps``'s resident size was 10.3 GB."""
    assert file_events.parse(sample("63G")) == 63 * 1024**3
    assert file_events.size_said(63 * 1024**3) == "63 GB", "as Activity Monitor shows it"
    assert file_events.parse(sample("3632K")) == 3632 * 1024
    assert file_events.parse(sample("2861M+")) == 2861 * MIB, "grew since the last sample"
    assert file_events.parse(sample("2861M-")) == 2861 * MIB
    assert file_events.parse(sample("1.5G")) == 3 * 1024**3 // 2
    assert file_events.parse(sample("512B")) == 512


def test_parse_reads_no_other_row_and_no_size_it_does_not_know() -> None:
    assert file_events.parse(sample(None)) is None and file_events.parse(None) is None
    assert file_events.parse("7172 fseventsd-helper 63G\n") is None
    assert file_events.parse("7172 fseventsd N/A\n") is None
    assert file_events.parse("7172 fseventsd 10562412\n") is None, "a bare number has no unit"


def test_only_the_systems_own_service_is_taken() -> None:
    """Root's, started by launchd, by its whole name: never a user's process called that."""
    others = (
        "    1     0     0 /sbin/launchd\n"
        "  700     1   501 /Users/me/bin/fseventsd\n"
        "  701   700     0 /opt/x/fseventsd\n"
        "  812     1   501 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome\n"
        "  900     1     0 /usr/libexec/fseventsd-helper\n"
        "  901     1     0 /opt/bin/notfseventsd\n"
    )
    assert file_events.service_pid(others) is None
    assert file_events.service_pid(others + f" 7172     1     0 {FSEVENTSD}\n") == 7172
    assert file_events.service_pid(None) is None


@pytest.mark.parametrize("platform", ["linux", "win32", "cygwin"])
def test_off_macos_nothing_is_read_or_run(platform: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[int] = []

    def top() -> str:
        ran.append(1)
        return sample("63G")

    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(file_events, "_sample", top)
    assert file_events.footprint_bytes() is None
    assert diagnostics._check_file_events() is None, "no row off macOS"
    head = memory.Headroom(500, 32_000, "warn", None, "proc")
    assert load.file_events_held(head) is None
    assert file_events_service.after_tick(T0) is None
    assert file_events_service.free() == "only macOS has this service"
    assert ran == [], "top is never run off macOS"


def test_on_macos_it_reads_the_sample_and_never_raises(
    mac: Callable[[int | None], list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = mac(11 * GB)
    assert file_events.footprint_bytes() == mib_for(11 * GB) * MIB and calls == [1]
    mac(None)
    assert file_events.footprint_bytes() is None, "no fseventsd running"

    def broken() -> str:
        raise OSError("top went away")

    monkeypatch.setattr(file_events, "_sample", broken)
    assert file_events.footprint_bytes() is None
    monkeypatch.setattr(file_events, "_sample", lambda: None)
    assert file_events.footprint_bytes() is None


def test_heavy_is_from_1_gb_and_sizes_are_said_as_rlx_says_them() -> None:
    assert file_events.WARN_BYTES == GB
    assert not file_events.heavy(GB - 1) and file_events.heavy(GB)
    assert not file_events.heavy(None)
    assert file_events.size_said(GB) == "1 GB"
    assert file_events.size_said(GB * 23 // 2) == "11.5 GB"
    assert file_events.size_said(1010 * MIB) == "1010 MB", "under 1 GB, as top writes it"
    assert file_events.size_said(3632 * 1024) == "3.5 MB"
    assert file_events.size_said(4096) == "4 KB" and file_events.size_said(999) == "999 B"


def _stand_in(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return str(path)


@posix_only
def test_the_real_reader_asks_ps_then_top_for_that_pid_without_our_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_sample`` against stand-in programs (never the real ones): their argv, ``LC_ALL=C``, no
    identity variable, and nothing read when either fails or is not there."""
    seen = tmp_path / "seen"
    identity = spawn.IDENTITY_ENV_VARS[0]
    note = f'printf "%s\\n" "$(basename "$0") $*" "LC_ALL=$LC_ALL" "ID=${identity}" >> "{seen}"\n'
    ps = _stand_in(
        tmp_path / "ps", note + f'printf " 900 1 501 /x/fseventsd\\n 7172 1 0 {FSEVENTSD}\\n"\n'
    )
    top = _stand_in(tmp_path / "top", note + 'printf "PID COMMAND MEM\\n7172 fseventsd 63G\\n"\n')
    monkeypatch.setattr(file_events, "_sample", REAL_SAMPLE)
    monkeypatch.setattr(file_events, "_PS", ps)
    monkeypatch.setattr(file_events, "_TOP", top)
    monkeypatch.setenv(identity, "a-session-of-ours")
    monkeypatch.setattr(sys, "platform", "darwin")

    assert file_events.footprint_bytes() == 63 * 1024**3
    assert seen.read_text().splitlines() == [
        "ps -A -o pid=,ppid=,uid=,comm=",
        "LC_ALL=C",
        "ID=",
        "top -l 1 -pid 7172 -stats pid,command,mem",
        "LC_ALL=C",
        "ID=",
    ]

    _stand_in(tmp_path / "top", "exit 1\n")
    assert REAL_SAMPLE() is None, "a top that fails reads nothing"
    monkeypatch.setattr(file_events, "_TOP", str(tmp_path / "no-such-top"))
    assert REAL_SAMPLE() is None
    _stand_in(tmp_path / "ps", 'printf "    1 /sbin/launchd\\n"\n')
    assert REAL_SAMPLE() is None, "no fseventsd: top is not asked"


# --- the Doctor's row ------------------------------------------------------------------------


def test_the_row_is_ok_with_the_size_under_1_gb(mac: Callable[[int | None], list[int]]) -> None:
    mac(18 * MIB)
    row = diagnostics._check_file_events()
    assert row is not None and row.name == file_events.CHECK and row.status is CheckStatus.ok
    assert "fseventsd" in row.detail and "18 MB" in row.detail and "1 GB" in row.detail
    assert row.fix is None and row.ui_fix is None
    assert onboarding.fix_commands([row]) == [], "nothing to free"


@pytest.mark.parametrize("held", [GB, 63 * GB])
def test_from_1_gb_it_warns_the_shell_gets_the_restart_and_asq_a_button(
    held: int, mac: Callable[[int | None], list[int]]
) -> None:
    mac(held)
    row = diagnostics._check_file_events()
    assert row is not None and row.status is CheckStatus.warn
    said = file_events.size_said(mib_for(held) * MIB)
    assert f"macOS's file-event service (fseventsd) is using {said}" in row.detail
    assert "a known macOS problem" in row.detail and "http" not in row.detail + str(row.ui_fix)
    assert row.fix is not None and row.fix.startswith("sudo killall fseventsd")
    assert "no agent runs sudo" in row.fix and "owner" in row.fix
    assert names_a_command(row.fix), "so asq never shows the shell's fix as plain words"
    assert row.ui_fix is not None and not COMMAND.search(row.ui_fix)
    assert "sudo" not in row.ui_fix and "killall" not in row.ui_fix
    assert "Press Free it, below" in row.ui_fix and "never sees the password" in row.ui_fix
    assert ui_way(row, {}, manager="manager") == row.ui_fix, "no Ask button: a manager can't"
    [fix] = onboarding.fix_commands([row])
    assert (fix.title, fix.label, fix.check) == ("Free it", "Free it", "file events")
    assert fix.in_app and fix.scope == "machine" and not fix.pane and not fix.quiet


def test_a_sudo_line_is_a_command_asq_never_shows() -> None:
    assert names_a_command("sudo killall fseventsd")
    without = diagnostics._warn("file events", "big", "sudo killall fseventsd")
    assert without.ui_fix is None
    assert ui_way(without, {}) != without.fix, "R13: never the sudo line, even with no ui_fix"


def test_the_doctor_lists_it_between_fleet_capacity_and_the_watcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(file_events, "footprint_bytes", lambda: 11 * GB)
    names = [row.name for row in diagnostics.doctor()]
    at = names.index("file events")
    assert names[at - 1] == "fleet capacity" and names[at + 1] == "fleet watcher", names


def test_the_doctor_has_no_row_where_it_reads_nothing() -> None:
    assert "file events" not in [row.name for row in diagnostics.doctor()]


# --- a busy hold's reason and fleet capacity -------------------------------------------------


def _warn_head() -> memory.Headroom:
    return memory.Headroom(900, 49_152, "warn", None, "darwin")


def test_the_memory_signal_names_it_from_1_gb_and_only_then() -> None:
    calm, heat, at = load.CpuLoad(0.5, 14, None), load.Thermal(0, "test"), load.Thresholds()
    named = load.evaluate(calm, _warn_head(), heat, at, file_events=GB * 23 // 2).busy
    assert named is not None and named.name == "memory pressure"
    assert named.said() == (
        "memory pressure warn (fseventsd, macOS's file-event service, holds 11.5 GB), "
        "busy at >= warn"
    )
    under = load.evaluate(calm, _warn_head(), heat, at, file_events=GB - 1).busy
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
    assert signal.verdict == "busy" and "holds 11 GB" in signal.value
    row = diagnostics._check_fleet_capacity()
    assert row.status is CheckStatus.warn and "fseventsd" in row.detail


# --- every held spawn ------------------------------------------------------------------------

NAMED = "fseventsd, macOS's file-event service, holds 51 GB"


def test_a_spawn_held_for_any_reason_names_it_from_1_gb(
    mac: Callable[[int | None], list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The holds of the day it took 51 GB were for the CPU load and for bursts: none named it."""
    mac(51 * GB)
    why = "app is held, nothing started: the machine is busy — cpu load 1.5; retry in 15 s"
    held = fleet_service._held_for_room("capacity_busy", why, retry_at=T0)
    assert str(held) == f"{why}. Also, {NAMED}: ⚠ in rlx's sidebar gives it back"
    assert held.code == "capacity_busy" and held.retry_at == T0
    twice = fleet_service._held_for_room("capacity_busy", f"memory pressure warn ({NAMED})")
    assert str(twice).count("fseventsd") == 1, "named by the memory signal already"
    monkeypatch.setattr(power_saver, "_file_events_read", None)
    mac(GB - MIB)
    assert str(fleet_service._held_for_room("capacity_busy", why)) == why
    monkeypatch.setattr(power_saver, "_file_events_read", None)
    mac(None)
    assert str(fleet_service._held_for_room("capacity_busy", why)) == why


def test_a_persons_held_press_names_it_among_the_numbers(
    mac: Callable[[int | None], list[int]],
) -> None:
    mac(51 * GB)
    busy = load.Signal("cpu load", "1.50 per CPU (load5 21.0 / 14)", ">= 1 per CPU", "busy")
    for held in (
        fleet_service._busy_for_a_person("app", 5, 3, busy),
        fleet_service._burst_for_a_person("app", 5, 3, ["a", "b"], {"a"}, 0.25),
    ):
        assert held.details.endswith(f" · {NAMED}") and NAMED not in str(held)


def test_every_refusal_for_want_of_room_goes_through_the_one_that_names_it() -> None:
    """In the source: a refusal added later cannot leave it out."""
    import ast
    import inspect

    left_out = [
        node.lineno
        for node in ast.walk(ast.parse(inspect.getsource(fleet_service)))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "CapacityRefused"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value in ("capacity_busy", "capacity_memory")
    ]
    assert left_out == []


# --- Free it ---------------------------------------------------------------------------------


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[int]]:
    """macOS answering *Free it* with a stand-in: ``asked(status, stderr)`` sets the answer and
    returns the list each ask appends to. In a person's session, not an agent's."""
    for name in (spawn.LAUNCH_AGENT_ENV, *_tool_shell_marks()):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list[int] = []

    def answer(status: int = 0, said: str = "", raises: Exception | None = None) -> list[int]:
        def ask() -> tuple[int, str]:
            calls.append(1)
            if raises is not None:
                raise raises
            return status, said

        monkeypatch.setattr(file_events_service, "_ask_macos", ask)
        return calls

    return answer


def _tool_shell_marks() -> list[str]:
    return [a.capabilities.tool_shell_env for a in adapters() if a.capabilities.tool_shell_env]


def test_what_macos_is_asked_to_run_is_one_fixed_line_behind_its_own_dialog() -> None:
    """The whole of it: the administrator's dialog is macOS's, no password is given in the
    script, and nothing is put into it."""
    script = file_events_service.RESTART
    assert script == (
        'do shell script "/usr/bin/killall fseventsd" with prompt '
        "\"rlx would like to restart macOS's file-event service, to free the memory it "
        'holds." with administrator privileges'
    )
    assert "password" not in script and "user name" not in script and "sudo" not in script


@posix_only
def test_the_real_restart_hands_that_line_to_osascript_and_no_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_ask_macos`` against a stand-in program, never the real ``osascript``."""
    seen = tmp_path / "seen"
    program = _stand_in(
        tmp_path / "osascript",
        f'for each in "$@"; do printf "[%s]\\n" "$each"; done > "{seen}"\n'
        'echo "execution error: User canceled. (-128)" >&2\nexit 1\n',
    )
    assert file_events_service._OSASCRIPT == "/usr/bin/osascript"
    monkeypatch.setattr(file_events_service, "_OSASCRIPT", program)
    status, said = REAL_ASK()
    assert status == 1 and "(-128)" in said
    assert seen.read_text() == f"[-e]\n[{file_events_service.RESTART}]\n"


@posix_only
def test_an_app_that_quits_closes_the_dialog_it_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The thread that waits for the answer ends at once: Python waits for it before it exits."""
    up = tmp_path / "up"
    program = _stand_in(tmp_path / "osascript", f'touch "{up}"\nexec sleep 60\n')
    monkeypatch.setattr(file_events_service, "_OSASCRIPT", program)
    answers: list[tuple[int, str]] = []
    waiting = threading.Thread(target=lambda: answers.append(REAL_ASK()), daemon=True)
    waiting.start()
    deadline = time.monotonic() + 20
    while not up.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    file_events_service.stop_asking()
    waiting.join(20)
    assert not waiting.is_alive() and answers[0][0] != 0, "ended, and never read as a yes"
    file_events_service.stop_asking()  # none up: nothing to end


@posix_only
@pytest.mark.parametrize("moment", ["while the size is read", "as the dialog starts"])
def test_a_quit_right_after_the_press_leaves_no_dialog(
    moment: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The size is read before macOS is asked, up to ten seconds: a quit in that time found no
    dialog to close, and it came up once rlx was gone, the terminal blank behind it."""
    for name in (spawn.LAUNCH_AGENT_ENV, *_tool_shell_marks()):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(file_events_service, "_ask_macos", REAL_ASK)
    program = _stand_in(tmp_path / "osascript", "exec sleep 60\n")
    monkeypatch.setattr(file_events_service, "_OSASCRIPT", program)
    started: list[subprocess.Popen[str]] = []
    real = subprocess.Popen

    def read() -> int:
        if moment == "while the size is read":
            file_events_service.stop_asking()
        return 5 * GB

    def start(*args: Any, **kwargs: Any) -> subprocess.Popen[str]:
        started.append(real(*args, **kwargs))
        if moment == "as the dialog starts":
            file_events_service.stop_asking()  # before the line that keeps it
        return started[-1]

    monkeypatch.setattr(file_events, "footprint_bytes", read)
    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(file_events_service, "ANSWER_WITHIN_S", 10.0)
    assert file_events_service.free_if_heavy() == (False, "rlx closed, so nothing changed")
    assert len(started) == (moment == "as the dialog starts")
    assert all(each.returncode not in (None, 0) for each in started), "ended, never a yes"
    file_events_service.may_ask()  # the next app of this process asks again
    assert file_events_service._closing is False


def test_macos_asks_one_question_at_a_time(
    asked: Callable[..., list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sidebar's row and the Doctor's button each ask on a thread of their own."""
    calls = asked()
    up, answered = threading.Event(), threading.Event()

    def ask() -> tuple[int, str]:
        calls.append(1)
        up.set()
        answered.wait(20)
        return 0, ""

    monkeypatch.setattr(file_events_service, "_ask_macos", ask)
    first: list[str | None] = []
    waiting = threading.Thread(target=lambda: first.append(file_events_service.free()))
    waiting.start()
    assert up.wait(20)
    second = file_events_service.free()
    answered.set()
    waiting.join(20)
    assert second == "macOS is asking already, in the dialog that is up" and calls == [1]
    assert first == [None]
    assert file_events_service.free() is None and calls == [1, 1], "and then it asks again"


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ((0, ""), None),
        (
            (1, "0:99: execution error: User canceled. (-128)"),
            "macOS's dialog was closed, so nothing changed",
        ),
        (
            (1, "0:99: execution error: No matching processes (1)"),
            "macOS did not restart it; restarting the Mac gives the memory back too",
        ),
        (
            (0, "", subprocess.TimeoutExpired("osascript", 300)),
            "macOS's dialog had no answer for 5 minutes, so nothing changed",
        ),
        ((0, "", OSError("gone")), "this Mac could not show its administrator dialog"),
    ],
)
def test_free_says_what_came_of_it_in_rlxs_words(
    answer: tuple[Any, ...], why: str | None, asked: Callable[..., list[int]]
) -> None:
    calls = asked(*answer)
    assert file_events_service.free() == why and calls == [1]
    assert why is None or not COMMAND.search(why)


def test_an_agents_session_never_puts_the_dialog_on_the_persons_screen(
    asked: Callable[..., list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = asked()
    monkeypatch.setenv(spawn.LAUNCH_AGENT_ENV, "claude-code")
    why = file_events_service.free()
    assert why is not None and "an agent's session never asks" in why and calls == []


def test_the_button_runs_the_restart_and_no_command_of_rlxs(
    asked: Callable[..., list[int]], mac: Callable[[int | None], list[int]]
) -> None:
    def never(args: Any, *, cwd: Path | None = None) -> Any:
        pytest.fail(f"Free it ran a command: {args}")

    mac(5 * GB)
    row = diagnostics._check_file_events()
    assert row is not None
    [fix] = onboarding.fix_commands([row])
    calls = asked()
    done = onboarding.apply_fix(fix, None, run=never)
    assert done.ok and done.said() == "✓ Free it" and calls == [1]
    asked(1, "User canceled. (-128)")
    refused = onboarding.apply_fix(fix, None, run=never)
    assert refused.said() == "✗ Free it: macOS's dialog was closed, so nothing changed"


def test_the_doctor_asks_macos_only_when_its_button_is_pressed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drawn, drawn again and left alone, the Doctor asks for nothing; one press asks once, and
    the checks run again after it. The platform is the runner's own here: what the button calls
    is a stand-in."""
    heavy = diagnostics._warn(file_events.CHECK, "holding 5.0 GB", "sudo killall fseventsd")
    after = [diagnostics._ok(file_events.CHECK, "holding 4.2 MB")]
    calls: list[int] = []
    monkeypatch.setattr(file_events_service, "free", lambda: calls.append(1))

    class Host(App[None]):
        def compose(self) -> ComposeResult:
            yield DoctorView(refresh=lambda cwd: list(after))

    async def go() -> None:
        app = Host()
        async with app.run_test(size=(110, 40)) as pilot:
            view = app.query_one(DoctorView)
            for _ in range(2):
                view.show([heavy])
                await until(pilot, lambda: bool(view.query("#fix-0")), what="the button")
            button = view.query_one("#fix-0", Button)
            assert str(button.label) == "Free it"
            assert button.tooltip is not None and not names_a_command(str(button.tooltip))
            assert calls == []
            button.press()
            await until(pilot, lambda: view.checks == after, what="the checks run again")
            assert calls == [1]
            await until(pilot, lambda: not view.fixes, what="the button gone")

    asyncio.run(go())


# --- power saver -----------------------------------------------------------------------------


def test_power_saver_names_it_beside_the_pressure_it_causes() -> None:
    usage = power_saver.Usage(20.0, 12.0, "warn", file_events=63 * GB)
    named = "memory pressure warn (fseventsd, macOS's file-event service, holds 63 GB)"
    settings = PowerSaverSettings(enabled=True)
    assert usage.said() == f"20% CPU · 12% memory · {named}"
    verdict = power_saver.judge(usage, settings, "darwin")
    assert verdict.pressure and named in verdict.why(usage, settings)
    assert named in power_saver.note_on(settings, usage)
    assert power_saver.Usage.from_saved(usage.as_json()) == usage, "kept between ticks"
    light = replace(usage, file_events=20 * MIB)
    assert light.said() == "20% CPU · 12% memory · memory pressure warn"
    assert not light.file_events_heavy and usage.file_events_heavy


def test_power_saver_reads_it_at_most_once_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[int] = []

    def read() -> int:
        reads.append(1)
        return 5 * GB

    monkeypatch.setattr(file_events, "footprint_bytes", read)
    for at in (100.0, 105.0, 159.0):
        assert power_saver.file_events_held(iter([at]).__next__) == 5 * GB
    assert reads == [1]
    power_saver.file_events_held(iter([160.0]).__next__)
    assert reads == [1, 1]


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
        return [e for e in store.recent_events(board, limit=50) if e.kind == "watch"]


def test_from_1_gb_one_line_to_the_busiest_boards_manager_in_rlxs_words(
    mac: Callable[[int | None], list[int]], boards: dict[str, int]
) -> None:
    mac(GB * 23 // 2)
    said = file_events_service.after_tick(T0)
    assert said == (
        "macOS's file-event service holds 11.5 GB. ⚠ in rlx's sidebar gives it back. Tell your "
        "person: macOS asks them for an administrator, so no agent can do it. It is a known "
        "macOS problem: after days of activity the service (fseventsd) keeps memory it no longer "
        "needs, and can take gigabytes an hour more until it restarts. This line comes again "
        "when it has doubled."
    )
    assert "sidebar gives it back" in said[:80], "what to do shows in the stream's one row"
    assert not COMMAND.search(said) and "sudo" not in said
    [note] = _notes(BOARD_B)
    assert note.text == said and note.to_role == "manager" and note.session_id is None
    assert _notes(BOARD_A) == []
    manager = TeamSession(
        id="aaaa1111-0000-0000-0000-000000000092",
        project_id=BOARD_B,
        role="manager",
        started_at=T0,
        last_seen_at=T0,
    )
    assert team_service.wake_class(note, manager) == "wake", "its manager hears of it"
    stamp = json.loads(file_events_service.stamp_path().read_text())
    assert stamp == {"said_at": T0.isoformat(), "bytes": mib_for(GB * 23 // 2) * MIB}


def _seat(
    label: str,
    *,
    board: str = BOARD_B,
    manager: str | None = None,
    ended: bool = False,
    role: str = "manager",
) -> str:
    """A manager's row and session on ``board``, in project B, or another ``role``'s of
    ``manager``'s; its session's id."""
    session = f"ses-{label}"
    with store_session() as store:
        store.upsert_session(
            TeamSession(id=session, project_id=board, role=role, started_at=T0, last_seen_at=T0)
        )
        store.upsert_fleet_agent(
            FleetAgent(
                id=f"agt_{label}",
                project_id=BOARD_B,
                board=board,
                label=label,
                role=role,
                binary="claude",
                tmux_socket="asq",
                pane_id=f"%{len(label)}",
                session_id=session,
                cwd=Path("/w"),
                spawned_by="user",
                created_at=T0,
                ended_at=T0 if ended else None,
                manager=manager,
            )
        )
    return session


def _open_boards(names: tuple[str, ...]) -> None:
    """Project B with several managers, called ``names``, added in that order."""
    boards = [
        ManagerBoard(
            project_id=BOARD_B, board_id=BOARD_B, name=name, added_at=T0 + timedelta(seconds=n)
        )
        for n, name in enumerate(names)
    ]
    with store_session() as store:
        store.open_manager_boards(boards[0], boards[1])
        for board in boards[2:]:
            store.open_manager_boards(None, board)


@pytest.fixture
def nudged(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str | None]]:
    """Each wake asked for: the project and the board."""
    sent: list[tuple[str, str | None]] = []

    def nudge(project_id: str, *, reason: str, board: str | None = None) -> bool:
        sent.append((project_id, board))
        return True

    monkeypatch.setattr(fleet_service, "nudge_manager", nudge)
    return sent


@pytest.mark.parametrize(
    ("down", "wrapping", "told"),
    [
        ((), (), "manager"),
        (("manager",), (), "docs"),
        (("manager", "docs", "web"), (), "manager"),
        ((), ("manager",), "docs"),  # it may be gone before it tells the person
        (("docs", "web"), ("manager",), "manager"),
    ],
)
def test_of_several_managers_the_first_that_runs_is_told_and_no_other(
    down: tuple[str, ...],
    wrapping: tuple[str, ...],
    told: str,
    mac: Callable[[int | None], list[int]],
    boards: dict[str, int],
    nudged: list[tuple[str, str | None]],
) -> None:
    names = ("manager", "docs", "web")
    _open_boards(names)
    with store_session() as store:
        for name in wrapping:
            store.set_manager_wrapping(BOARD_B, name, T0)
    for name in names:
        _seat(name, manager=name, ended=name in down)
    mac(5 * GB)
    assert file_events_service.after_tick(T0) is not None
    [line] = _notes(BOARD_B)
    assert (line.to_role, line.manager) == ("manager", told)
    with store_session() as store:
        reads = {
            name: line.seq
            in {e.seq for e in store.recent_events(BOARD_B, limit=50, managers=(name,))}
            for name in names
        }
    assert reads == {name: name == told for name in names}
    assert nudged == [(BOARD_B, BOARD_B)]


@pytest.mark.parametrize(("docs_down", "told"), [(False, "docs"), (True, "manager")])
def test_the_one_with_work_is_told_before_an_idle_one_unless_it_is_down(
    docs_down: bool,
    told: str,
    mac: Callable[[int | None], list[int]],
    boards: dict[str, int],
    nudged: list[tuple[str, str | None]],
) -> None:
    _open_boards(("manager", "docs"))
    _seat("manager", manager="manager")
    _seat("docs", manager="docs", ended=docs_down)
    _seat("writer", manager="docs", role="coder")
    mac(5 * GB)
    assert file_events_service.after_tick(T0) is not None
    [line] = _notes(BOARD_B)
    assert line.manager == told


def test_a_manager_on_a_shared_board_is_told_on_the_board_it_reads(
    mac: Callable[[int | None], list[int]],
    boards: dict[str, int],
    nudged: list[tuple[str, str | None]],
) -> None:
    _seat("manager", board=BOARD_A)
    mac(5 * GB)
    assert file_events_service.after_tick(T0) is not None
    assert _notes(BOARD_B) == []
    [line] = _notes(BOARD_A)
    assert line.meta["manager_project"] == BOARD_B, "and is for its fleet's manager alone"
    assert nudged == [(BOARD_B, BOARD_A)]


def test_the_line_leaves_the_managers_open_question_to_the_person(
    mac: Callable[[int | None], list[int]],
    boards: dict[str, int],
    nudged: list[tuple[str, str | None]],
) -> None:
    """A note with no session addressed to the manager is the person's reply to it: written as
    one, the line took the manager's open question off the phone and the app."""
    session = _seat("manager")

    def asked() -> list[str]:
        with store_session() as store:
            project = store.get_project(BOARD_B)
            assert project is not None
            found = remote_needs.needs_from_board(
                store.recent_events(BOARD_B, limit=50),
                store.team_sessions(BOARD_B),
                store.fleet_agents(BOARD_B),
                project=project,
                now=T0 + timedelta(minutes=1),
            )
        return [item.kind for item in found]

    with store_session() as store:
        store.add_team_event(
            TeamEvent(
                id="evt_asks",
                project_id=BOARD_B,
                session_id=session,
                kind="question",
                text="ship it?",
                created_at=T0,
            )
        )
    before = asked()
    assert before == ["board_question"]
    mac(5 * GB)
    assert file_events_service.after_tick(T0) is not None
    assert asked() == before


def test_under_1_gb_or_with_no_live_agent_it_says_nothing(
    mac: Callable[[int | None], list[int]], boards: dict[str, int]
) -> None:
    mac(900 * MIB)
    assert file_events_service.after_tick(T0) is None
    mac(5 * GB)
    boards.clear()
    assert file_events_service.after_tick(T0) is None
    assert _notes(BOARD_A) == [] and _notes(BOARD_B) == []
    assert not file_events_service.stamp_path().exists()


def _said_at(
    sizes: list[int], mac: Callable[[int | None], list[int]], *, every: timedelta
) -> list[int]:
    """The sizes, of ``sizes`` read one after another, that the watcher said a line at."""
    said = []
    for n, held in enumerate(sizes):
        mac(held)
        if file_events_service.after_tick(T0 + n * every) is not None:
            said.append(held)
    return said


def test_it_is_said_again_at_each_doubling_and_not_by_the_day(
    mac: Callable[[int | None], list[int]], boards: dict[str, int]
) -> None:
    """1.2 GB to 51 GB in nine hours is six lines, where 0.10.6 said the first and no other;
    the same size for a week is none."""
    grown = [GB * 6 // 5, GB * 3 // 2, 2 * GB, 3 * GB, 4 * GB, 7 * GB, 9 * GB, 17 * GB, 33 * GB]
    said = _said_at([*grown, 51 * GB], mac, every=timedelta(hours=1))
    assert said == [GB * 6 // 5, 2 * GB, 4 * GB, 9 * GB, 17 * GB, 33 * GB]
    assert _said_at([51 * GB] * 7, mac, every=timedelta(days=1)) == []
    assert len(_notes(BOARD_B)) == 6


def test_a_size_that_wavers_around_a_doubling_is_said_once(
    mac: Callable[[int | None], list[int]], boards: dict[str, int]
) -> None:
    around = [4 * GB, 4 * GB - 50 * MIB, 4 * GB + 50 * MIB, 4 * GB - 50 * MIB, 4 * GB]
    assert _said_at(around, mac, every=timedelta(minutes=10)) == [4 * GB]


def test_a_size_that_wavers_around_1_gb_is_said_once_until_half_of_it_is_back(
    mac: Callable[[int | None], list[int]], boards: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    around = [GB, 900 * MIB, GB, 520 * MIB, GB + MIB]
    assert _said_at(around, mac, every=timedelta(minutes=10)) == [GB]
    monkeypatch.setattr(file_events_service, "_last_said", None)  # nor does a new watcher
    assert _said_at(around, mac, every=timedelta(minutes=10)) == []
    assert _said_at([500 * MIB, GB], mac, every=timedelta(minutes=10)) == [GB]
    # From 2 GB on, under 1 GB is a restart between two looks, whatever it took since.
    grown = [2 * GB, 900 * MIB, GB + MIB]
    assert _said_at(grown, mac, every=timedelta(minutes=10)) == [2 * GB, GB + MIB]


def test_once_the_memory_is_back_the_next_growth_is_said_from_1_gb(
    mac: Callable[[int | None], list[int]], boards: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _said_at([51 * GB, 3 * MIB], mac, every=timedelta(minutes=10)) == [51 * GB]
    assert not file_events_service.stamp_path().exists(), "forgotten for the next watcher too"
    assert _said_at([GB, 2 * GB], mac, every=timedelta(minutes=10)) == [GB, 2 * GB]
    # Restarted while no watcher looked: far less than was said is a new growth.
    assert _said_at([40 * GB], mac, every=timedelta(minutes=10)) == [40 * GB]
    monkeypatch.setattr(file_events_service, "_last_said", None)
    assert _said_at([GB, 2 * GB], mac, every=timedelta(minutes=10)) == [GB, 2 * GB]


def test_a_restarted_watcher_reads_the_last_size_from_its_stamp(
    mac: Callable[[int | None], list[int]], boards: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """0.10.6's stamp too: the same file, with the same two entries."""
    assert _said_at([5 * GB], mac, every=timedelta(0)) == [5 * GB]
    monkeypatch.setattr(file_events_service, "_last_said", None)  # a new process
    assert _said_at([5 * GB, 7 * GB, 8 * GB], mac, every=timedelta(days=2)) == [8 * GB]


def test_a_stamp_that_cant_be_written_still_keeps_it_to_once_a_doubling(
    mac: Callable[[int | None], list[int]], boards: dict[str, int]
) -> None:
    file_events_service.stamp_path().mkdir(parents=True)  # a folder where the stamp goes
    sizes = [5 * GB, 5 * GB, 9 * GB, 3 * MIB, 3 * MIB, GB]
    assert _said_at(sizes, mac, every=timedelta(hours=1)) == [5 * GB, 9 * GB, GB]


@pytest.mark.parametrize(
    "body", ["{", "[]", '{"said_at": "yesterday"}', '{"bytes": "5 GB"}', '{"bytes": true}', ""]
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
    assert file_events_service._said_at_size() == 0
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
