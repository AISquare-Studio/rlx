"""CI's opencode jobs: the pinned release on every run, the newest nightly, no test skipped, and
the release still the same one at the end."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from tests import run_opencode_native
from tests.ci_matrix import workflow

PACKAGE = "@opencode/cli"
"""opencode 2 on npm: ``opencode-ai`` is opencode 1, which rlx does not drive."""


def _commands(job: str) -> list[str]:
    steps: list[dict[str, Any]] = workflow()["jobs"][job]["steps"]
    return [line.strip() for step in steps for line in str(step.get("run", "")).splitlines()]


def _installs(job: str) -> list[str]:
    """What the job installs, after the folder it goes to."""
    return [
        line.partition('"$RUNNER_TEMP/opencode" ')[2]
        for line in _commands(job)
        if line.startswith("npm install")
    ]


def test_ci_runs_the_suite_on_each_release_it_is_held_to_and_nightly_on_the_latest() -> None:
    jobs = workflow()["jobs"]
    releases = jobs["opencode"]["strategy"]["matrix"]["opencode"]
    assert tuple(releases) == run_opencode_native.OPENCODE_VERSIONS
    pinned = "${{ matrix.opencode }}"
    assert _installs("opencode") == [f"{PACKAGE}@{pinned}"]
    assert f"python -m tests.run_opencode_native --version {pinned}" in _commands("opencode")
    assert _installs("opencode-latest") == [f"{PACKAGE}@latest"]
    assert "python -m tests.run_opencode_native --any-version" in _commands("opencode-latest")
    assert {"opencode", "opencode-latest"} <= set(jobs["ci-ok"]["needs"])


def test_the_latest_release_decides_no_pull_request() -> None:
    first, *others = workflow()["jobs"]["opencode-latest"]["steps"]
    nightly = "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
    assert "npm" not in first["run"] and others
    assert {step["if"] for step in others} == {nightly}


def _runs(
    monkeypatch: pytest.MonkeyPatch, report: str, *versions: str, returncode: int = 0
) -> list[list[str]]:
    """The runner's children, none started: ``opencode --version`` says each of ``versions`` in
    turn, and pytest writes ``report``."""
    ran: list[list[str]] = []
    said = iter(versions)

    def run(argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        words = list(argv)
        if words[-1] == "--version":
            return subprocess.CompletedProcess(words, 0, f"opencode v{next(said)}\n", "")
        ran.append(words)
        out = next(word for word in words if word.startswith("--junitxml="))
        Path(out.partition("=")[2]).write_text(report, encoding="utf-8")
        return subprocess.CompletedProcess(words, returncode)

    monkeypatch.setattr(subprocess, "run", run)
    return ran


PASSED = "<testsuite><testcase name='ran'/></testsuite>"
SKIPPED = "<testsuite><testcase name='ran'/><testcase name='left'><skipped/></testcase></testsuite>"


def test_a_run_of_every_native_file_that_all_passed_is_a_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = _runs(monkeypatch, PASSED, "2.7.0", "2.7.0")
    assert run_opencode_native.run(["--version", "2.7.0"]) == 0
    (words,) = ran
    here = {str(path) for path in Path(__file__).parent.glob("test_opencode_native*.py")}
    assert len(here) >= 3 and here <= set(words)


@pytest.mark.parametrize(
    ("report", "why"),
    [(SKIPPED, r"did not run: \['left'\]"), ("<testsuite/>", "did not run: all")],
)
def test_a_test_that_skipped_or_none_at_all_is_a_failure(
    monkeypatch: pytest.MonkeyPatch, report: str, why: str
) -> None:
    _runs(monkeypatch, report, "2.7.0", "2.7.0")
    with pytest.raises(RuntimeError, match=why):
        run_opencode_native.run(["--any-version"])


def test_a_failed_test_fails_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    _runs(monkeypatch, PASSED, "2.7.0", "2.7.0", returncode=1)
    assert run_opencode_native.run(["--any-version"]) == 1


def test_another_release_than_asked_for_or_one_that_updated_itself_is_no_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _runs(monkeypatch, PASSED, "2.8.0")
    with pytest.raises(RuntimeError, match=r"Expected opencode 2\.7\.0, got '2\.8\.0'"):
        run_opencode_native.run(["--version", "2.7.0"])
    _runs(monkeypatch, PASSED, "2.7.0", "2.8.0")
    with pytest.raises(RuntimeError, match=r"2\.7\.0 became '2\.8\.0' during the run"):
        run_opencode_native.run(["--version", "2.7.0"])
