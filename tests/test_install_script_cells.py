"""The container cells' version checks, when a release is published while they run.

tests/install/cell.sh (RUN 4) and tests/install/release-cell.sh (RUN 2) install from PyPI
itself and compare with what PyPI calls the latest. On v0.10.4's publish, two cells had read
0.10.3 before the upload and failed on the 0.10.4 the installer rightly reached, and a third
failed on an index that was still behind. These tests run those two sections of the REAL
scripts, cut out of them by their own markers, against a PyPI that moves on cue, and hold
them to what they prove on every other day. No container, no network, no waiting.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

if sys.platform == "win32":  # pragma: no cover - POSIX shell scripts
    pytest.skip("the install cells are POSIX shell scripts", allow_module_level=True)

INSTALL = Path(__file__).resolve().parent / "install"
SH = shutil.which("sh") or "/bin/sh"
OLD, NEW = "0.10.3", "0.10.4"
#: What install.sh says when the index has not caught up with a release.
LAGS = f"PyPI is still catching up with {NEW}, which came out moments ago."
IDLE = "Nothing to do."


def _section(script: str, start: str, end: str) -> str:
    """``script`` from the line ``start`` up to the line ``end`` begins."""
    text = (INSTALL / script).read_text(encoding="utf-8")
    assert text.count(f"\n{start}") == 1 and text.count(f"\n{end}") == 1, (start, end)
    return text[text.index(f"\n{start}") : text.index(f"\n{end}")]


@dataclass
class Ran:
    status: int
    said: str
    installs: int
    sleeps: list[str]


def _run(
    tmp_path: Path, section: str, *, installed: str, latest: list[str], runs: list[tuple[str, str]]
) -> Ran:
    """``section`` on a machine at ``installed``. PyPI's JSON says each of ``latest`` in turn
    and each run of the installer is the next of ``runs``, the version it leaves and what it
    says; the last of either repeats."""
    state = tmp_path / "state"
    bin_dir = tmp_path / "bin"
    for directory in (state, bin_dir):
        directory.mkdir()
    (state / "installed").write_text(installed, encoding="utf-8")
    (state / "latest").write_text("".join(f"{v}\n" for v in latest), encoding="utf-8")
    (state / "leaves").write_text("".join(f"{v}\n" for v, _ in runs), encoding="utf-8")
    (state / "says").write_text("".join(f"{said}\n" for _, said in runs), encoding="utf-8")
    turn = (
        f'turn() {{ echo x >>"{state}/$1.turns"; n=$(wc -l <"{state}/$1.turns"); '
        f'all=$(wc -l <"{state}/$2"); [ "$n" -le "$all" ] || n=$all; '
        f'sed -n "$((n))p" "{state}/$2"; }}'
    )
    stubs = {
        "curl": f'{turn}\nprintf \'{{"info":{{"a":1,"version":"%s"}}}}\' "$(turn curl latest)"',
        "uv": f'printf 0.5.0 >"{state}/installed"',
        "aisquare": f'echo "aisquare $(cat "{state}/installed")"',
        "sleep": f'echo "$*" >>"{state}/slept"',
        "installer": (
            f'{turn}\nturn left leaves | tr -d "\\n" >"{state}/installed"\nturn said says'
        ),
    }
    for name, body in stubs.items():
        stub = bin_dir / name
        stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        stub.chmod(0o755)
    prelude = (
        "set -eu\n"
        "fail() { printf 'FAIL: %s\\n' \"$*\"; exit 1; }\n"
        "head1() { printf '%s\\n' \"$*\"; }\n"
        "amber_checks() { :; }\n"
        f"AGENT=none AGENT_FLAG=--no-agent INSTALLER='{bin_dir}/installer'\n"
    )
    result = subprocess.run(
        [SH, "-c", prelude + section],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
        stdin=subprocess.DEVNULL,
        timeout=60,
    )
    turns = state / "left.turns"
    slept = state / "slept"
    return Ran(
        result.returncode,
        result.stdout + result.stderr,
        len(turns.read_text(encoding="utf-8").splitlines()) if turns.exists() else 0,
        slept.read_text(encoding="utf-8").splitlines() if slept.exists() else [],
    )


def _upgrade(tmp_path: Path, latest: list[str], runs: list[tuple[str, str]]) -> Ran:
    section = _section("cell.sh", "pinned=0.5.0", 'head1 "CELL PASSED')
    return _run(tmp_path, section, installed=NEW, latest=latest, runs=runs)


def _rerun(tmp_path: Path, latest: list[str], runs: list[tuple[str, str]], installed: str) -> Ran:
    section = _section("release-cell.sh", "# RUN 2 ", 'head1 "PASS: ')
    return _run(tmp_path, section, installed=installed, latest=latest, runs=runs)


@pytest.mark.parametrize(
    ("latest", "runs", "installs"),
    [
        ([OLD], [(OLD, "")], 1),
        ([OLD, NEW], [(NEW, "")], 1),
        ([NEW], [(OLD, LAGS), (OLD, LAGS), (NEW, "")], 3),
    ],
    ids=["no-publish", "published-after-the-read", "index-behind"],
)
def test_the_upgrade_cell_passes_over_a_publish(
    tmp_path: Path, latest: list[str], runs: list[tuple[str, str]], installs: int
) -> None:
    ran = _upgrade(tmp_path, latest, runs)
    assert ran.status == 0, ran.said
    assert f"upgrade: 0.5.0 -> {runs[-1][0]}" in ran.said, ran.said
    assert ran.installs == installs and len(ran.sleeps) == installs - 1, ran


@pytest.mark.parametrize(
    ("latest", "runs", "why"),
    [
        ([NEW], [("0.5.0", "")], "did NOT move off the 0.5.0 pin"),
        ([NEW], [(OLD, "")], f"expected {NEW}"),
        ([OLD, NEW], [("0.9.0", "")], f"expected {OLD} (or {NEW}"),
        ([NEW], [(OLD, LAGS)], f"expected {NEW}"),
    ],
    ids=["never-moved", "an-older-one", "neither-of-the-two", "behind-for-good"],
)
def test_the_upgrade_cell_still_fails_on_any_other_version(
    tmp_path: Path, latest: list[str], runs: list[tuple[str, str]], why: str
) -> None:
    ran = _upgrade(tmp_path, latest, runs)
    assert ran.status == 1 and f"FAIL: {why}" in ran.said.replace("the version ", ""), ran.said
    assert ran.installs <= 6, "the wait has no end"


@pytest.mark.parametrize(
    ("latest", "runs", "sleeps"),
    [
        ([OLD], [(OLD, IDLE)], 0),
        ([NEW], [(NEW, "Upgrading"), (NEW, IDLE)], 0),
        ([NEW], [(OLD, LAGS), (NEW, "Upgrading"), (NEW, IDLE)], 1),
    ],
    ids=["no-publish", "published-after-run-1", "index-behind"],
)
def test_the_release_cell_passes_over_a_publish(
    tmp_path: Path, latest: list[str], runs: list[tuple[str, str]], sleeps: int
) -> None:
    ran = _rerun(tmp_path, latest, runs, installed=OLD)
    assert ran.status == 0, ran.said
    assert ran.installs == len(runs) and len(ran.sleeps) == sleeps, ran


@pytest.mark.parametrize(
    ("installed", "installs"),
    [(NEW, 1), (OLD, 2)],
    ids=["current-before-the-run", "current-after-the-upgrade"],
)
def test_the_release_cell_still_fails_when_a_current_machine_is_worked_on(
    tmp_path: Path, installed: str, installs: int
) -> None:
    """The cell's point (#399): a current release that finds something to do is red, at once
    on an ordinary day, and in the run after the upgrade when a release landed."""
    ran = _rerun(tmp_path, [NEW], [(NEW, "Upgrading")], installed=installed)
    assert ran.status == 1 and "FAIL: run 2 did not short-circuit" in ran.said, ran.said
    assert ran.installs == installs, ran
