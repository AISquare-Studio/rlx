"""The native CI job must prove a pinned binary actually ran the fixture."""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path

import pytest

from tests import run_codex_native
from tests.test_ci_covers_the_ambient_environment import _strip_comments

#: The captain's live press at a real Codex approval as pytest reports it, passing
#: (``run_codex_native.CAPTAIN_TEST``, which every leg runs beside the native module).
CAPTAIN = (
    f'<testcase classname="tests.{run_codex_native.CAPTAIN_MODULE.stem}" '
    f'name="{run_codex_native.CAPTAIN_TEST}"/>'
)


@pytest.mark.parametrize(
    "outcome,message",
    [
        ("pass", None),
        ("renamed", None),
        ("parameterized", None),
        ("other-skipped", None),
        ("skip", "all skipped"),
        ("failure", "tests failed"),
        ("empty", "No test cases"),
        ("wrong-module", "No test cases"),
        ("captain-skipped", None),
        ("captain-missing", "No test case reported for test_codex_native_fleet_captain.py"),
        ("captain-renamed", "No test case reported for test_codex_native_fleet_captain.py"),
        ("captain-failure", "tests failed in test_codex_native_fleet_captain.py"),
    ],
)
def test_native_runner_rejects_green_pytest_runs_without_native_assertions(
    outcome: str, message: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def execute(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if command == ["codex", "--version"]:
            return subprocess.CompletedProcess(command, 0, stdout="codex-cli 0.166.0\n")
        assert kwargs["env"]["AISQUARE_TEST_CODEX"] == "1"  # type: ignore[index]
        assert any(arg.endswith("test_codex_native.py") for arg in command)
        captain_node = f"{run_codex_native.CAPTAIN_MODULE}::{run_codex_native.CAPTAIN_TEST}"
        assert captain_node in command, "the captain's live test runs on every leg"
        path = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml=")))
        name = "test_renamed" if outcome == "renamed" else "test_native"
        if outcome == "parameterized":
            name += "[fixture]"
        module = "tests.wrong" if outcome == "wrong-module" else "tests.test_codex_native"
        child = (
            '<skipped message="gate drifted"/>'
            if outcome == "skip"
            else "<failure/>"
            if outcome == "failure"
            else ""
        )
        case = (
            ""
            if outcome == "empty"
            else f'<testcase classname="{module}" name="{name}">{child}</testcase>'
        )
        if outcome == "other-skipped":
            case += (
                '<testcase classname="tests.test_codex_native" name="test_optional">'
                "<skipped/></testcase>"
            )
            case += (
                '<testcase classname="tests.unrelated" name="test_skipped"><skipped/></testcase>'
            )
        if outcome == "captain-skipped":
            case += CAPTAIN.replace("/>", "><skipped/></testcase>")
        elif outcome == "captain-renamed":
            case += CAPTAIN.replace(run_codex_native.CAPTAIN_TEST, "test_renamed")
        elif outcome == "captain-failure":
            case += CAPTAIN.replace("/>", "><failure/></testcase>")
        elif outcome != "captain-missing":
            case += CAPTAIN
        path.write_text(f"<testsuites><testsuite>{case}</testsuite></testsuites>")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.delenv("AISQUARE_TEST_CODEX", raising=False)
    monkeypatch.setattr(subprocess, "run", execute)
    if message is None:
        assert run_codex_native.run(["--version", "0.166.0"]) == 0
    else:
        with pytest.raises(RuntimeError, match=message):
            run_codex_native.run(["--version", "0.166.0"])


def test_no_skips_fails_a_leg_where_a_native_test_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The macOS leg runs every native test (Codex's sandbox starts a command there): one that
    skipped proves less than the leg says, and fails it; elsewhere a skip is a skip."""

    def execute(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if command == ["codex", "--version"]:
            return subprocess.CompletedProcess(command, 0, stdout="codex-cli 0.166.0\n")
        path = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml=")))
        path.write_text(
            '<testsuites><testsuite><testcase classname="tests.test_codex_native" name="ran"/>'
            '<testcase classname="tests.test_codex_native" name="test_sandboxed"><skipped/>'
            f"</testcase>{CAPTAIN}</testsuite></testsuites>"
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", execute)
    assert run_codex_native.run(["--version", "0.166.0"]) == 0
    with pytest.raises(RuntimeError, match="skipped where this leg runs them all: test_sandboxed"):
        run_codex_native.run(["--version", "0.166.0", "--no-skips"])


def test_no_skips_fails_a_leg_where_the_captains_live_test_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CC2: the captain's press at a real approval is the one live test of the key its yes
    sends. A leg where it skipped proved nothing of that key, and under ``--no-skips`` (every
    CI leg) fails."""

    def execute(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if command == ["codex", "--version"]:
            return subprocess.CompletedProcess(command, 0, stdout="codex-cli 0.166.0\n")
        path = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml=")))
        skipped = CAPTAIN.replace("/>", "><skipped/></testcase>")
        path.write_text(
            '<testsuites><testsuite><testcase classname="tests.test_codex_native" name="ran"/>'
            f"{skipped}</testsuite></testsuites>"
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", execute)
    assert run_codex_native.run(["--version", "0.166.0"]) == 0
    with pytest.raises(RuntimeError, match=f"them all: {run_codex_native.CAPTAIN_TEST}$"):
        run_codex_native.run(["--version", "0.166.0", "--no-skips"])


@pytest.mark.parametrize(
    "argv", [["--version", "0.164.0"], []], ids=["another release", "none named"]
)
def test_native_runner_refuses_a_codex_it_was_not_told_to_run(
    argv: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A leg runs the release it installed and names (``--version``, one of the beta's), or
    says it runs whatever is there (``--any-version``, the nightly's); a leg that names
    neither, or another release than the one it got, proves nothing and fails."""
    calls: list[list[str]] = []

    def execute(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="codex-cli 0.166.0")

    monkeypatch.setattr(subprocess, "run", execute)
    if argv:
        with pytest.raises(RuntimeError, match=re.escape("Expected Codex 0.164.0, got '0.166.0'")):
            run_codex_native.run(argv)
        assert calls == [["codex", "--version"]]
    else:
        with pytest.raises(SystemExit):
            run_codex_native.run(argv)
        assert calls == []


def _job(text: str, name: str) -> str:
    found = re.search(rf"^  {name}:\n(.*?)(?=^  [\w-]+:|\Z)", text, re.M | re.S)
    assert found, name
    return found[1]


def test_ci_runs_the_native_suite_on_every_release_the_beta_holds_and_latest_nightly() -> None:
    """R7 of 0.10.0: the ``codex`` job is a matrix of the beta's releases
    (``run_codex_native.CODEX_VERSIONS``: the floor, 0.166.0 and the current one), each
    installed and named to the runner, each required by ``ci-ok``; ``codex-latest`` runs the
    newest release nightly and by hand with ``--any-version``, and decides no other run."""
    text = _strip_comments(
        (Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml").read_text()
    )
    native = _job(text, "codex")
    matrix = re.search(r"^        codex: \[(.*)\]$", native, re.M)
    assert matrix and tuple(v.strip(' "') for v in matrix[1].split(",")) == (
        run_codex_native.CODEX_VERSIONS
    )
    assert re.search(r"^ +npm install .+ @openai/codex@\$\{\{ matrix.codex \}\}$", native, re.M)
    run = r"^ +python -m tests.run_codex_native --version \$\{\{ matrix.codex \}\} "
    # Every leg runs every test: the sandbox and reviewer tests run on ubuntu since its
    # bwrap brings up loopback (ubuntu-26.04, #114), and a runner whose bwrap cannot fails
    # the leg instead of skipping them unseen (the manager's ruling on seq 11678).
    assert re.search(run + r"--no-skips$", native, re.M)
    assert "every_test" not in native, "no leg may skip"
    # The current release, the last of CODEX_VERSIONS, on macOS as well (Seatbelt).
    current = re.escape(run_codex_native.CODEX_VERSIONS[-1])
    mac = rf'^ +- codex: "{current}"\n +os: macos-latest$'
    assert re.search(mac, native, re.M), "the macOS leg"
    assert re.search(r"^    runs-on: \$\{\{ matrix.os \}\}$", native, re.M)
    latest = _job(text, "codex-latest")
    assert re.search(r"^ +npm install .+ @openai/codex@latest$", latest, re.M)
    assert re.search(
        r"^ +run: python -m tests.run_codex_native --any-version --no-skips$", latest, re.M
    )
    gate = "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
    assert latest.count(f"if: {gate}") >= 4, "every step but the notice runs only then"
    needs = re.search(r"^    needs: \[(.*)\]$", _job(text, "ci-ok"), re.M)
    assert needs and {"codex", "codex-latest"} <= {n.strip() for n in needs[1].split(",")}


#: The slowest native test's longest passing run on a CI leg, in seconds:
#: ``test_real_codex_reaches_the_store_from_its_sandbox_and_rings_only_for_a_human`` on macOS
#: under Codex 0.174.0, 336.14 s in run 47324312160 (job 145011441972; 268.41 s on ubuntu
#: 0.174.0 in the same run, job 145011442186). Under 0.167.0 it was 303 s on macOS (run
#: 45647266263; 283.6 s in 46541119203; 199-273 s on ubuntu). The macOS leg runs the current
#: release, ``CODEX_VERSIONS[-1]``: its log's ``--durations=0`` names that test's time there.
SLOWEST_PASSING_NATIVE_SECONDS = 336.14


def test_a_native_test_is_dumped_only_past_the_slowest_ones_passing_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pytest dumps a test's threads at ``faulthandler_timeout``: the suite's 300 s, where the
    slowest native test ended on macOS under 0.167.0. There the dump fired inside the suite's
    Keychain guard (an audit hook), CPython 3.12's watchdog never finished it, pytest's cancel
    waited on it, and the leg ran out its job timeout (job 144599732190). The runner gives the
    native suite its own: past that test's passing runs with room, and under half the shortest
    leg's job timeout, so a test that hangs in a leg's first half is still named before it is
    cancelled."""
    commands: list[list[str]] = []
    current = run_codex_native.CODEX_VERSIONS[-1]  # the release the macOS leg runs

    def execute(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if command == ["codex", "--version"]:
            return subprocess.CompletedProcess(command, 0, stdout=f"codex-cli {current}\n")
        commands.append(command)
        path = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml=")))
        path.write_text(
            '<testsuites><testsuite><testcase classname="tests.test_codex_native" name="ran"/>'
            f"{CAPTAIN}</testsuite></testsuites>"
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", execute)
    assert run_codex_native.run(["--version", current, "--no-skips"]) == 0
    [pytest_run] = commands
    options = [pytest_run[at + 1] for at, arg in enumerate(pytest_run[:-1]) if arg == "-o"]
    given = [o.split("=", 1)[1] for o in options if o.startswith("faulthandler_timeout=")]
    root = Path(__file__).resolve().parents[1]
    suites = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    dumped_at = float(
        given[-1] if given else suites["tool"]["pytest"]["ini_options"]["faulthandler_timeout"]
    )
    assert dumped_at >= 1.4 * SLOWEST_PASSING_NATIVE_SECONDS, (
        f"a native test is dumped at {dumped_at:g} s; the slowest passes in up to "
        f"{SLOWEST_PASSING_NATIVE_SECONDS} s"
    )
    native = _job(_strip_comments((root / ".github/workflows/ci.yml").read_text()), "codex")
    limits = re.search(
        r"^    timeout-minutes: \$\{\{ matrix\.os == 'macos-latest' && (\d+) \|\| (\d+) \}\}$",
        native,
        re.M,
    )
    assert limits, "the native legs' job timeouts"
    assert dumped_at <= min(int(limits[1]), int(limits[2])) * 60 / 2
