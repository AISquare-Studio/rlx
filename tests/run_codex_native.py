"""Run the mandatory native CI fixture; an all-skipped pytest run is a failure.

``python -m tests.run_codex_native --version <v>`` checks that the ``codex`` on PATH is
``<v>``, one of :data:`CODEX_VERSIONS` (the CI matrix runs each), then runs
``tests/test_codex_native.py`` and the captain's press at a real approval
(:data:`CAPTAIN_TEST`) with ``AISQUARE_TEST_CODEX=1``, and fails unless a test ran that was
not skipped, the captain's test was reported, and none failed. ``--any-version`` is the
nightly leg's: whatever ``latest`` installed, said in the log, so Codex's drift shows before
a user meets it.
``--no-skips`` is the macOS leg's: there Codex's sandbox starts a command, so its sandbox and
automatic-reviewer tests run, and one skipped fails the leg. pytest dumps a native test's
threads at :data:`HANG_DUMP_SECONDS`, past the slowest one's healthy run.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path

#: The Codex releases the beta is held to (R7 of 0.10.0): 0.164.0, its floor, 0.166.0, which
#: the owner runs, and 0.174.0, the current one, which a new user gets (CX1; 0.167.0 before
#: it, #112). CI runs the suite on each.
CODEX_VERSIONS = ("0.164.0", "0.166.0", "0.174.0")
NATIVE_MODULE = Path(__file__).with_name("test_codex_native.py")
#: The captain's ``press yes`` and ``press no`` at a real Codex approval view in a fleet
#: window: the one live test of the key the captain's yes sends, Codex's approve key ``y``
#: (CC2), which the recorded screens cannot prove a release still binds and draws. Every leg
#: runs it beside :data:`NATIVE_MODULE`: one where it is not reported, or failed, fails, and
#: under ``--no-skips`` one where it skipped.
CAPTAIN_MODULE = Path(__file__).with_name("test_codex_native_fleet_captain.py")
CAPTAIN_TEST = "test_the_captain_presses_yes_and_no_at_a_real_codex_approval"

#: When pytest dumps a native test's threads (``faulthandler_timeout``), for this suite alone:
#: 1.5 times the slowest native test's longest passing run, rounded up to ten seconds:
#: ``test_real_codex_reaches_the_store_from_its_sandbox_and_rings_only_for_a_human`` on macOS
#: under Codex 0.174.0, 336.14 s in run 47324312160 (job 145011441972; 268.41 s on ubuntu
#: 0.174.0 in the same run, job 145011442186). It holds while that test passes in up to 364 s,
#: 510 / 1.4, the most ``test_codex_ci_runner`` allows. Under 0.167.0 that test took 303 s on
#: macOS (run 45647266263; 283.6 s in 46541119203; 199-273 s on ubuntu), and 450 s held it
#: (CI5). The suite's 300 s (pyproject.toml) was where that test ended on macOS, and there
#: the dump fired as it removed its home, inside the suite's Keychain guard (an audit hook).
#: CPython 3.12's watchdog never finishes a dump that walks a thread running an audit hook:
#: pytest's cancel at the test's end waited for it, and the leg ran out its 30 minutes (job
#: 144599732190). It stays under half the shortest leg's job timeout (ubuntu's 20 minutes,
#: 600 s): a test that hangs in a leg's first half is still named before the leg is cancelled.
HANG_DUMP_SECONDS = 510


def installed_version() -> str:
    """The version ``codex --version`` prints (``codex-cli 0.166.0``), its last word."""
    shown = subprocess.run(["codex", "--version"], check=True, text=True, capture_output=True)
    words = shown.stdout.split()
    return words[-1] if words else ""


def run(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.run_codex_native")
    chosen = parser.add_mutually_exclusive_group(required=True)
    chosen.add_argument(
        "--version", choices=CODEX_VERSIONS, help="the release the matrix leg installed"
    )
    chosen.add_argument(
        "--any-version",
        action="store_true",
        help="run on whatever codex is installed (the nightly leg on latest)",
    )
    parser.add_argument(
        "--no-skips",
        action="store_true",
        help="fail when any test skipped (every CI leg: one whose sandbox cannot run them fails)",
    )
    asked = parser.parse_args(argv)
    version = installed_version()
    if not asked.any_version and version != asked.version:
        raise RuntimeError(f"Expected Codex {asked.version}, got {version!r}")
    print(f"codex-cli {version}", flush=True)
    with tempfile.TemporaryDirectory(prefix="asq-codex-check-") as directory:
        report = Path(directory) / "results.xml"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-ra",
                "--durations=0",
                "-o",
                f"faulthandler_timeout={HANG_DUMP_SECONDS}",
                str(NATIVE_MODULE),
                f"{CAPTAIN_MODULE}::{CAPTAIN_TEST}",
                f"--junitxml={report}",
            ],
            env={**os.environ, "AISQUARE_TEST_CODEX": "1"},
        )
        if result.returncode:
            return result.returncode
        reported = ET.parse(report).findall(".//testcase")
        cases = [
            case for case in reported if case.get("classname") == f"tests.{NATIVE_MODULE.stem}"
        ]
        captain = [
            case
            for case in reported
            if case.get("classname") == f"tests.{CAPTAIN_MODULE.stem}"
            and case.get("name") == CAPTAIN_TEST
        ]
        if not cases:
            raise RuntimeError(f"No test cases reported for {NATIVE_MODULE.name}")
        if not captain:
            raise RuntimeError(f"No test case reported for {CAPTAIN_MODULE.name}::{CAPTAIN_TEST}")
        for module, ran in ((NATIVE_MODULE, cases), (CAPTAIN_MODULE, captain)):
            if any(case.find(tag) is not None for case in ran for tag in ("failure", "error")):
                raise RuntimeError(f"Native Codex tests failed in {module.name}")
        if not any(case.find("skipped") is None for case in cases):
            raise RuntimeError(f"Native Codex tests all skipped in {NATIVE_MODULE.name}")
        skipped = [
            case.get("name") for case in (*cases, *captain) if case.find("skipped") is not None
        ]
        if asked.no_skips and skipped:
            names = ", ".join(map(str, skipped))
            raise RuntimeError(f"Native Codex tests skipped where this leg runs them all: {names}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
