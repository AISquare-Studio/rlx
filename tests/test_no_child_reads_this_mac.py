"""No child the run starts reads this Mac (TP2, item 1).

conftest's autouse fixtures give the run's own process the suite's machine: plenty of memory,
an idle CPU, a cool die and no listing of this Mac's processes.
``tests/keychain_guard/rlx_machine_readings.py``, which the guard's ``sitecustomize``
installs in every child given the run's ``PYTHONPATH``, gives a child the same. Before it,
the installer's doctor, a child, read this Mac. On a Mac up for days (fseventsd at 6.6 GB,
where the doctor warns from 2 GB, and memory pressure at warn), two of
``test_install_script_functions``' tests failed with "file events", then "fleet capacity",
listed as unexpected (#8060).

Each child below asserts its stand-ins are in place before it reads, so a broken seam fails
here and never reads this Mac.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# The import of test_install_script_functions below skips this module on Windows, as that file
# skips itself there (install.sh is a POSIX shell script). Said here too, so that
# test_every_test_can_fail's sweep reads the skip as this module's own: inherited through an
# import, its four tests read as swept and never run (integration-5's Windows leg).
if sys.platform == "win32":  # pragma: no cover - the POSIX installer's children
    pytest.skip("the installer's helpers are POSIX shell", allow_module_level=True)

from aisquare.core import load, memory, paths
from aisquare.core.store import store_session
from tests.keychain_guard.rlx_machine_readings import LISTING_VAR
from tests.test_install_script_functions import _the_cli, base_path, sh

FSEVENTSD = (
    "/System/Library/Frameworks/CoreServices.framework/Versions/A/Frameworks/"
    "FSEvents.framework/Versions/A/Support/fseventsd"
)
HEAVY = f"  2929688 {FSEVENTSD}\n     1024 /usr/sbin/cfprefsd\n"
"""A stand-in ``ps -A -o rss=,comm=`` listing: fseventsd at 2,929,688 KiB, which the doctor
says as 3.0 GB (it warns from 2 GB). No Mac's figure: this Mac's was 6.6 GB."""

READ = (
    "import sys\n"
    "print('aisquare.core.file_events' in sys.modules)\n"
    "from aisquare.core import file_events\n"
    "import rlx_machine_readings as guard\n"
    "assert file_events._ps is guard.file_events_listing, 'the real _ps: not calling it'\n"
    "listing = file_events._ps()\n"
    "print(repr(listing))\n"
    "print(file_events.parse(listing))\n"
)
"""Run in a child: whether ``file_events`` was imported before the child asked for it, then
what its ``_ps`` answers and the size read from that."""

MACHINE = (
    "from aisquare.core import load, memory\n"
    "assert memory.headroom.__module__ == 'rlx_machine_readings', 'the real headroom'\n"
    "assert load.cpu_load.__module__ == 'rlx_machine_readings', 'the real cpu_load'\n"
    "assert load.thermal.__module__ == 'rlx_machine_readings', 'the real thermal'\n"
    "print(repr((memory.headroom(), load.cpu_load(), load.thermal())))\n"
)
"""Run in a child: its memory, load and thermal readings, once it has asserted that none is
this machine's."""

DOCTOR_RUN = (
    "DRY_RUN=0; WANT_SYSTEM_DEPS=0; WANT_PROJECT=0; run_doctor >/dev/null; "
    'summary; echo "UNEXPECTED=$UNEXPECTED"'
)
"""The installer's closing doctor and its summary, as the two tests that failed run them."""


def _in_a_child(code: str, **env: str) -> list[str]:
    """The lines ``code`` prints in a child Python given the run's environment and ``env``."""
    result = subprocess.run(
        [sys.executable, "-P", "-c", code],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_a_child_reads_no_listing_of_this_mac_s_processes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no listing given, a child's ``_ps`` answers ``None``, as the run's own does: no
    size, so no doctor row, no busy hold naming fseventsd, no watcher line. And the module was
    not imported until the child asked for it: the stand-in waits, it imports nothing."""
    monkeypatch.delenv(LISTING_VAR, raising=False)

    assert _in_a_child(READ) == ["False", "None", "None"]


def test_a_child_reads_the_listing_a_test_gives_it(tmp_path: Path) -> None:
    """``RLX_TESTS_FILE_EVENTS`` names the listing a child's ``_ps`` answers with, so a test
    can give a child a heavy fseventsd, as the in-process tests give their own process one."""
    listing = tmp_path / "ps.txt"
    listing.write_text(HEAVY, encoding="utf-8")

    seen = _in_a_child(READ, **{LISTING_VAR: str(listing)})

    assert seen == ["False", repr(HEAVY), str(2_929_688 * 1024)]


def test_a_child_reads_the_memory_and_load_the_run_reads() -> None:
    """A child's memory, load and thermal readings are the ones conftest gives this process
    (``roomy_memory``, ``calm_machine``), whatever this machine's are."""
    here = (memory.headroom(), load.cpu_load(), load.thermal())

    assert _in_a_child(MACHINE) == [repr(here)]


@pytest.mark.skipif(sys.platform != "darwin", reason="the doctor reads fseventsd on macOS only")
def test_the_installer_s_doctor_says_file_events_from_the_listing_and_from_nothing_else(
    tmp_path: Path, isolated_agent_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The planted check, through the path that failed: the installer's doctor, in a child of
    a child, lists "file events" only when the test gives it a heavy listing, and its row says
    the listing's 3.0 GB, so the size is the stand-in's and never this Mac's. Its fleet
    capacity row says the suite's memory, never this Mac's."""
    monkeypatch.delenv(LISTING_VAR, raising=False)
    paths.ensure_home()  # a home, so the fleet capacity row reads memory and load
    with store_session():
        pass
    cli = _the_cli(tmp_path)
    path = f"{cli}:{base_path(tmp_path)}"
    listing = tmp_path / "ps.txt"
    listing.write_text(HEAVY, encoding="utf-8")
    home = {"HOME": str(isolated_agent_home)}

    quiet = sh(DOCTOR_RUN, cwd=tmp_path, env=home, path=path, no_terminal=True)
    heavy = sh(
        DOCTOR_RUN,
        cwd=tmp_path,
        env={**home, LISTING_VAR: str(listing)},
        path=path,
        no_terminal=True,
    )
    doctor = subprocess.run(
        [str(cli / "aisquare"), "--json", "doctor"],
        cwd=tmp_path,
        env={**os.environ, **home, "PATH": path, LISTING_VAR: str(listing)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert "file events" not in quiet.stdout, quiet.stdout + quiet.stderr
    assert "fleet capacity" not in quiet.stdout, quiet.stdout + quiet.stderr
    said = heavy.stdout.split("Not expected, and worth a look:\n", 1)
    assert len(said) == 2 and "  file events\n" in said[1], heavy.stdout + heavy.stderr
    rows = {row["name"]: row for row in json.loads(doctor.stdout)}
    assert rows["file events"]["status"] == "warn", rows["file events"]
    assert "is using 3.0 GB of memory" in rows["file events"]["detail"], rows["file events"]
    capacity = rows["fleet capacity"]
    assert capacity["status"] == "ok", capacity
    assert capacity["detail"].startswith("65536 MB available, pressure normal"), capacity
