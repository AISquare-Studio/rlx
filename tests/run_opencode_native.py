"""Run the native opencode suite; an all-skipped pytest run is a failure.

``python -m tests.run_opencode_native --version <v>`` checks that the ``opencode`` on PATH is
``<v>``, one of :data:`OPENCODE_VERSIONS`, runs every ``tests/test_opencode_native*.py`` with
``AISQUARE_TEST_OPENCODE=1``, and fails when a test failed or skipped, or none ran.
``--any-version`` runs on whatever is installed. ``--part 1`` and ``--part 2`` run one half each,
for two jobs at once. The model is a stand-in on loopback: no login, no spend.

A test is named as it starts and a failure told in full as it ends (``tests.failures_at_once``): a
job stopped at its time limit has said so by then.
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

from aisquare.core.agent_adapters.types import version_in

#: The opencode releases the beta is held to: the one its plugin, settings and screens were read on.
OPENCODE_VERSIONS = ("2.7.0",)
NATIVE_MODULES = tuple(sorted(Path(__file__).parent.glob("test_opencode_native*.py")))
#: The one file that takes as long as all others together: 481 of 940 seconds on CI's runner,
#: 30 December 2026. A new file goes to the others.
LONGEST = "test_opencode_native.py"
PARTS = {
    1: tuple(module for module in NATIVE_MODULES if module.name == LONGEST),
    2: tuple(module for module in NATIVE_MODULES if module.name != LONGEST),
}

TOLD = ("-v", "-ra", "-p", "tests.failures_at_once")


def installed_version() -> str:
    """The version ``opencode --version`` prints (``opencode v2.7.0``), as rlx reads it."""
    asked = ["opencode", "--version"]
    shown = subprocess.run(asked, check=True, text=True, encoding="utf-8", capture_output=True)
    return version_in(shown.stdout) or ""


def kept(asked: str) -> None:
    """``RuntimeError`` unless the ``opencode`` on PATH is still ``asked`` after the run: one that
    installed its own update ran the tests after that on another release."""
    now = installed_version()
    if now != asked:
        raise RuntimeError(
            f"opencode {asked} became {now!r} during the run: the tests after that ran on it"
        )


def run(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.run_opencode_native")
    chosen = parser.add_mutually_exclusive_group(required=True)
    chosen.add_argument("--version", choices=OPENCODE_VERSIONS, help="the release installed")
    chosen.add_argument("--any-version", action="store_true", help="whatever is installed")
    parser.add_argument("--part", type=int, choices=PARTS, help="this half alone")
    asked = parser.parse_args(argv)
    version = installed_version()
    if not asked.any_version and version != asked.version:
        raise RuntimeError(f"Expected opencode {asked.version}, got {version!r}")
    print(f"opencode {version}", flush=True)
    with tempfile.TemporaryDirectory(prefix="asq-opencode-check-") as directory:
        report = Path(directory) / "results.xml"
        modules = [str(module) for module in PARTS.get(asked.part, NATIVE_MODULES)]
        result = subprocess.run(
            [sys.executable, "-m", "pytest", *TOLD, *modules, f"--junitxml={report}"],
            env={**os.environ, "AISQUARE_TEST_OPENCODE": "1"},
        )
        if result.returncode:
            return result.returncode
        cases = ET.parse(report).findall(".//testcase")
        skipped = [str(case.get("name")) for case in cases if case.find("skipped") is not None]
        if not cases or skipped:
            raise RuntimeError(f"Native opencode tests that did not run: {skipped or 'all'}")
    kept(version)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
