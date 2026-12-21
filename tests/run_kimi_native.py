"""Run the native Kimi Code CLI fixture (KB1, #110); an all-skipped pytest run is a failure.

``python -m tests.run_kimi_native --version <v>`` checks that the ``kimi`` on PATH is ``<v>``,
one of :data:`KIMI_VERSIONS` (CI's ``kimi`` job installs it), then runs every
``tests/test_kimi_native*.py`` (the fleet's, KB1, and the wire journals' transcript reader reads,
KB2) with ``AISQUARE_TEST_KIMI=1``, and fails unless a test of each ran that was not skipped,
and none failed. ``--any-version`` runs on whatever ``kimi`` is installed,
said in the log. ``--no-skips`` fails when any test skipped but a step of the end-to-end
scenario that waits for a pull request in review (:func:`waiting_skips`: ``WAITING`` of
``tests/test_kimi_native_e2e``, each by its own test case and its own words), which it names in
the log. It checks the version again after the run (:func:`kept`): a Kimi Code that updated
itself meanwhile fails the run, by both versions. The suite's model is a loopback stub with a
fake key: no account, no login, no spend.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from pathlib import Path

#: The Kimi Code CLI releases the beta is held to: 2.9.0, the one its hooks, flags and dialogs
#: were read on (#110). CI runs the suite on each.
KIMI_VERSIONS = ("2.9.0",)
OPT_IN = frozenset({"test_kimi_native_kickoff_load.py"})
"""Native modules CI never runs: each also skips unless a variable of its own is set (the
#117 live 10-launch check under load, ``AISQUARE_TEST_KIMI_LOAD``), so ``--no-skips`` would
fail on it. Run by hand, as each one's docstring says."""
NATIVE_MODULES = tuple(
    sorted(
        module
        for module in Path(__file__).parent.glob("test_kimi_native*.py")
        if module.name not in OPT_IN
    )
)
E2E = "tests.test_kimi_native_e2e"
"""The one module whose skips ``--no-skips`` may take: the end-to-end scenario's."""


def waiting_skips() -> dict[str, str]:
    """The skips ``--no-skips`` takes, by the test case that may skip so, each with the reason it
    must give: the scenario's step that waits for each pull request of its ``WAITING``, as the
    scenario's ``waiting_reason`` words it (``waits for #855: …``). No other test, number or
    words."""
    from tests.test_kimi_native_e2e import WAITING, WAITING_TEST, waiting_reason

    return {f"{WAITING_TEST}[{pull}]": waiting_reason(pull) for pull in WAITING}


def unnamed_skips(
    cases: Sequence[ET.Element], taken: Mapping[str, str] | None = None
) -> tuple[list[str], list[str]]:
    """The skipped cases of ``cases`` (JUnit ``testcase`` elements) by name: those ``--no-skips``
    fails, then those it takes (``taken``, else :func:`waiting_skips`), each with its reason: a
    case of :data:`E2E`, named in ``taken``, skipped for the very reason ``taken`` gives it."""
    allowed = waiting_skips() if taken is None else taken
    failing: list[str] = []
    waiting: list[str] = []
    for case in cases:
        skipped = case.find("skipped")
        if skipped is None:
            continue
        name, reason = str(case.get("name")), skipped.get("message") or ""
        if case.get("classname") == E2E and name in allowed and allowed[name] == reason:
            waiting.append(f"{name}: {reason}")
        else:
            failing.append(name)
    return failing, waiting


def installed_version() -> str:
    """The version ``kimi --version`` prints (``2.9.0``), its last word."""
    shown = subprocess.run(["kimi", "--version"], check=True, text=True, capture_output=True)
    words = shown.stdout.split()
    return words[-1] if words else ""


def kept(asked: str) -> None:
    """``RuntimeError`` unless the ``kimi`` on PATH is still ``asked`` after the run: a Kimi Code
    that installed its own update ran the tests after that on another release."""
    now = installed_version()
    if now != asked:
        raise RuntimeError(
            f"Kimi Code {asked} became {now!r} during the run: the tests after that ran on it"
        )


def run(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.run_kimi_native")
    chosen = parser.add_mutually_exclusive_group(required=True)
    chosen.add_argument("--version", choices=KIMI_VERSIONS, help="the release CI installed")
    chosen.add_argument(
        "--any-version", action="store_true", help="run on whatever kimi is installed"
    )
    parser.add_argument(
        "--no-skips", action="store_true", help="fail when any test skipped (CI's job)"
    )
    asked = parser.parse_args(argv)
    version = installed_version()
    if not asked.any_version and version != asked.version:
        raise RuntimeError(f"Expected Kimi Code {asked.version}, got {version!r}")
    print(f"kimi {version}", flush=True)
    if not NATIVE_MODULES:
        raise RuntimeError("No tests/test_kimi_native*.py modules")
    with tempfile.TemporaryDirectory(prefix="asq-kimi-check-") as directory:
        report = Path(directory) / "results.xml"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-ra",
                "--durations=0",
                *(str(module) for module in NATIVE_MODULES),
                f"--junitxml={report}",
            ],
            # npm installs nothing meanwhile: no update of Kimi Code's own.
            env={**os.environ, "AISQUARE_TEST_KIMI": "1", "npm_config_offline": "true"},
        )
        kept(version)
        if result.returncode:
            return result.returncode
        cases = ET.parse(report).findall(".//testcase")
        for module in NATIVE_MODULES:
            own = [case for case in cases if case.get("classname") == f"tests.{module.stem}"]
            if not own:
                raise RuntimeError(f"No test cases reported for {module.name}")
            if any(case.find(tag) is not None for case in own for tag in ("failure", "error")):
                raise RuntimeError(f"Native Kimi Code tests failed in {module.name}")
            if not any(case.find("skipped") is None for case in own):
                raise RuntimeError(f"Native Kimi Code tests all skipped in {module.name}")
            skipped, waiting = unnamed_skips(own)
            for line in waiting:
                print(f"{module.name}: {line}", flush=True)
            if asked.no_skips and skipped:
                names = ", ".join(skipped)
                raise RuntimeError(f"Native Kimi Code tests skipped in {module.name}: {names}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
