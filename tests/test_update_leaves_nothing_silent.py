"""``rlx upgrade`` and the app's Update say what happened, and leave the service running.

What a walk of one release's update to the next found (VAL1, 0.10.5), each reproduced there:

* after an Update that failed, the next press was refused and nobody was told why: the rlx
  service the failed run had started again was a child of the process that became the app, so
  once asked to stop it ended as a zombie, which read as alive until the wait gave up; and the
  app opened over the reason before it was printed. The service then stayed stopped;
* the fleet's watcher, started before the update, kept the old release and nothing said so;
* ``rlx upgrade 0.10.4`` was a bare usage error;
* run minutes after a publish, it ended in "the upgrade did not take effect", as PyPI's index,
  which uv installs from, trails the JSON that names the release. Only install.sh waited.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import instances, locking, selfcli
from aisquare.core.version import __version__
from aisquare.services import (
    diagnostics,
    install_route,
    lifecycle,
    onboarding,
    service_host,
    updates,
)
from aisquare.services import fleet as fleet_service
from aisquare.services import watch as watch_service
from aisquare.services.install_route import LatestRelease
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_lifecycle_upgrade import (
    Machine,
    Tool,
    _a_service,
    _one_object,
    machine,  # noqa: F401
    tool,  # noqa: F401
)
from tests.test_ui_doctor_handoff import Terminal, terminal  # noqa: F401

REPO = Path(__file__).resolve().parents[1]
NO_SERVICE_HERE = pytest.mark.skipif(
    sys.platform == "win32", reason="native Windows has no rlx service of its own"
)

#: The real one, captured before the seams' fixture closes the module's.
_REAL_INDEX_SERVES = install_route.index_serves


def _flat(text: str) -> str:
    return " ".join(text.split())


# --- the press after a failed one -----------------------------------------------------------------


OPENED = 99
"""The exit code of a run that became the app (:func:`app_opens`)."""


@pytest.fixture
def app_opens(
    terminal: Terminal,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Terminal:
    """``exec_self`` as the real one: what opened is recorded, and nothing after it runs."""

    def exec_self(args: list[str]) -> None:
        terminal.reopened.append(list(args))
        raise SystemExit(OPENED)

    monkeypatch.setattr(selfcli, "exec_self", exec_self)
    return terminal


@NO_SERVICE_HERE
def test_a_service_whose_parent_never_reads_its_exit_still_stops(
    tmp_path: Path, real_service: list[Any]
) -> None:
    """What the second press met: a service this process started and never waits for, as the app
    does not for one the update's process started before it became the app."""
    child = [
        sys.executable,
        "-P",
        "-c",
        "from aisquare.services import service_host as s; s.run_service(parts=[])",
    ]
    with open(tmp_path / "service.log", "ab") as out:
        started = service_host._spawn_service(child, out)
    deadline = time.monotonic() + 30
    while service_host.running_service() is None:
        assert time.monotonic() < deadline, (tmp_path / "service.log").read_text("utf-8")
        time.sleep(0.05)

    assert service_host.stop_service() is True

    os.kill(started.pid, 0)  # control: signal 0 still reaches it, as nobody read its exit
    assert service_host.running_service() is None


@pytest.mark.parametrize(
    ("argv", "opens"),
    [
        (["upgrade", "--one-click"], ["ui", "--after-update"]),
        (["upgrade", "--yes", "--reopen"], ["ui"]),
    ],
    ids=["restart-and-update", "doctors-update"],
)
def test_a_refused_update_says_why_before_the_app_opens_over_it(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    app_opens: Terminal,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    opens: list[str],
) -> None:
    def stop_service(**_: Any) -> bool:
        raise service_host.ServiceError("the rlx service (pid 7) did not stop within 15 s")

    monkeypatch.setattr(service_host, "stop_service", stop_service)

    result = runner.invoke(app, argv)

    assert result.exit_code == OPENED, "control: the app did open"
    assert app_opens.reopened == [opens] and len(app_opens.prompts) == 1, "read, then Enter"
    assert "the rlx service (pid 7) did not stop within 15 s" in _flat(result.stderr)
    assert machine.installs == []


@pytest.mark.parametrize("ends", [True, False, None], ids=["it-ends", "it-does-not", "ctrl-c"])
def test_a_service_still_stopping_as_the_update_gives_up_comes_back(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    ends: bool | None,
) -> None:
    """It took the quit request, so it ends once it is done, and where it does not start at
    login nothing else would start it again. A Ctrl-C in that wait leaves it stopped, said."""
    service = _a_service(7, "0.9.0")
    waited: list[int] = []
    started: list[str] = []

    def stop_service(**_: Any) -> bool:
        raise service_host.StillStopping(
            "the rlx service (pid 7) did not stop within 15 s", service
        )

    def wait_gone(instance: instances.Instance, timeout: float, **_: Any) -> bool:
        waited.append(instance.pid)
        if ends is None:
            raise KeyboardInterrupt
        return ends

    def start_service(**_: Any) -> Any:
        started.append("start")
        return _a_service(8, "0.9.0")

    monkeypatch.setattr(service_host, "stop_service", stop_service)
    monkeypatch.setattr(service_host, "start_service", start_service)
    monkeypatch.setattr(instances, "wait_gone", wait_gone)

    result = runner.invoke(app, ["upgrade", "--yes"])

    said = _flat(result.stderr)
    assert result.exit_code == 1 and machine.installs == [], result.output
    assert said.index("did not stop within 15 s") < said.index("· the rlx service"), said
    assert waited == [7]
    if ends:
        assert started == ["start"]
        assert "the rlx service runs again (pid 8), on 0.9.0" in said, said
    else:
        assert started == [], "never a second one beside it"
        assert "once it has, start it again: rlx service start" in said, said


@pytest.mark.parametrize("as_json", [False, True], ids=["said", "json"])
def test_a_failed_update_says_whether_the_service_it_stopped_runs_again(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    as_json: bool,
) -> None:
    def start_service(**_: Any) -> Any:
        raise service_host.ServiceError("the rlx service did not start: no room on the disk")

    monkeypatch.setattr(service_host, "stop_service", lambda **_: True)
    monkeypatch.setattr(service_host, "start_service", start_service)
    machine.installer_exit, machine.new_version = 2, "0.9.0"

    result = runner.invoke(app, [*(["--json"] if as_json else []), "upgrade", "--yes"])

    assert result.exit_code == 1, result.output
    note = "· the rlx service did not start again: no room on the disk"
    assert note in _flat(result.stderr if as_json else result.stdout), result.output
    if as_json:
        assert _one_object(result.stdout)["error"] == "upgrade_failed", "one object all the same"


@pytest.mark.parametrize("as_json", [False, True], ids=["said", "json"])
def test_ctrl_c_in_uvs_run_starts_the_service_it_stopped_again(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    as_json: bool,
) -> None:
    """Said as the note it is (``·``), never as a step that goes on (``…``)."""

    def interrupted(*_args: Any, **_kwargs: Any) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(install_route, "run_installer", interrupted)
    monkeypatch.setattr(service_host, "stop_service", lambda **_: True)
    monkeypatch.setattr(service_host, "start_service", lambda **_: _a_service(8, "0.9.0"))

    result = runner.invoke(app, [*(["--json"] if as_json else []), "upgrade", "--yes"])

    assert result.exit_code != 0, "control: it was interrupted"
    said = result.stderr if as_json else result.stdout
    assert "· the rlx service runs again (pid 8), on 0.9.0" in _flat(said), result.output
    if as_json:
        assert "the rlx service" not in result.stdout, "stdout is for the one object"


# --- a version with no --version ------------------------------------------------------------------


def test_a_bare_version_is_the_version_asked_for(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
) -> None:
    machine.new_version = "0.7.0"

    bare = runner.invoke(app, ["upgrade", "0.7.0", "--yes"])
    named = runner.invoke(app, ["upgrade", "--version", "0.7.0", "--yes"])
    both = runner.invoke(app, ["upgrade", "0.7.0", "--version", "v0.7.0", "--yes"])

    assert (bare.exit_code, named.exit_code, both.exit_code) == (0, 0, 0), bare.output
    assert bare.stdout == named.stdout == both.stdout
    assert [argv[-1] for argv, _env, _err in machine.installs] == ["aisquare-cli[serve]@0.7.0"] * 3


def test_the_usage_line_shows_the_version_as_one_that_may_be_left_out(runner: CliRunner) -> None:
    result = runner.invoke(app, ["upgrade", "--help"])

    assert re.search(r"Usage: .*upgrade \[OPTIONS\] \[V\](?!\])", _flat(result.stdout)), (
        result.output
    )


def test_two_versions_or_a_word_that_is_none_are_refused_in_plain_words(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
) -> None:
    two = runner.invoke(app, ["upgrade", "0.7.0", "--version", "0.8.0", "--yes"])
    word = runner.invoke(app, ["upgrade", "now", "--yes"])

    assert two.exit_code == 2 and machine.installs == []
    assert "two versions were asked for, 0.7.0 and --version 0.8.0: name one" in _flat(two.stderr)
    assert word.exit_code == 1
    assert re.search(r"rlx upgrade takes a version such as \S+, not 'now'", _flat(word.stderr))


# --- a release minutes old ------------------------------------------------------------------------


@pytest.fixture
def index(
    machine: Machine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., list[str]]:
    """PyPI's index: each answer it gives in turn, the last one for good, and a uv that
    installs what it serves. Returns what was run, in order."""

    def set_up(
        *answers: bool | None, serves: str = "0.9.0", stuck: bool = False, retry_exit: int = 0
    ) -> list[str]:
        ran: list[str] = []
        left = list(answers)
        has_it = [False]
        machine.new_version = serves

        def index_serves(version: str) -> bool | None:
            assert version == "0.9.1", "asked for the release PyPI's JSON named"
            answer = left.pop(0) if len(left) > 1 else left[0]
            has_it[0] = answer is True
            ran.append("index")
            return answer

        def run_installer(argv: Any, *, env: Any, to_stderr: bool) -> int:
            first = not machine.installs
            machine.installs.append((list(argv), dict(env), to_stderr))
            ran.append("uv")
            if not first and retry_exit:
                return retry_exit
            if has_it[0] and not stuck:
                machine.new_version = "0.9.1"
            return 0

        monkeypatch.setattr(install_route, "index_serves", index_serves)
        monkeypatch.setattr(install_route, "run_installer", run_installer)
        return ran

    return set_up


WAITING = "uv installed {}, not 0.9.1: PyPI may still be catching up with a release this new."


def test_an_upgrade_waits_for_an_index_that_trails_pypis_json(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    index: Callable[..., list[str]],
) -> None:
    ran = index(False, False, True)

    result = runner.invoke(app, ["upgrade", "--yes"])

    assert result.exit_code == 0, result.output
    assert "✓ rlx 0.9.1 (was 0.9.0)" in result.stdout, result.stdout
    assert WAITING.format("0.9.0") in _flat(result.stdout), "a silent minute reads as a hang"
    # uv only once the index has it: each run replaces the install under the running fleet.
    assert ran == ["uv", "index", "index", "index", "uv"]
    assert machine.slept == [lifecycle.PYPI_LAG_SECONDS] * 3
    assert machine.installs[0] == machine.installs[1], "the same command, refresh and floor"


@pytest.mark.parametrize("how", ["upgrade", "one-click", "json"])
def test_an_index_still_behind_after_the_wait_is_said_calmly(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    terminal: Terminal,  # noqa: F811
    index: Callable[..., list[str]],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """Nothing is wrong here, so it says what to do and when, not "did not take effect … or
    reinstall from nothing"; the service it stopped runs again."""
    ran = index(False)
    monkeypatch.setattr(service_host, "stop_service", lambda **_: True)
    monkeypatch.setattr(service_host, "start_service", lambda **_: _a_service(8, "0.9.0"))
    argv = {
        "upgrade": ["upgrade", "--yes"],
        "one-click": ["upgrade", "--one-click"],
        "json": ["--json", "upgrade", "--yes"],
    }[how]

    result = runner.invoke(app, argv)

    said = _flat(result.stdout if how == "json" else result.stderr)
    assert result.exit_code == 1, "it did not move, and a script is told so"
    calm = "PyPI is still catching up with 0.9.1, which came out moments ago"
    assert calm in said, said
    assert "did not take effect" not in said and "install.sh" not in said, said
    assert ran == ["uv", *["index"] * lifecycle.PYPI_LAG_TRIES], "replaced for nothing"
    assert 30 <= sum(machine.slept) <= 60, machine.slept
    assert "the rlx service runs again (pid 8)" in _flat(result.output), result.output
    assert "✗" not in result.output, "a note, as install.sh says it: nothing went wrong"
    if how == "json":
        assert _one_object(result.stdout)["error"] == "pypi_behind"
        assert WAITING.format("0.9.0") in _flat(result.stderr), result.stderr
        return
    assert f"· {calm}. rlx 0.9.0 is still installed and works as before" in said, said
    if how == "upgrade":
        assert said.endswith("Run the same upgrade again in a minute: rlx upgrade"), said
    else:
        assert said.endswith("Try the update again in a minute."), said
        assert terminal.reopened == [["ui", "--after-update"]] and len(terminal.prompts) == 1


@pytest.mark.parametrize("trailed", [0, 2], ids=["had-it-at-once", "after-a-lag"])
def test_an_index_that_had_the_release_while_uv_did_not_move_is_still_a_failure(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    index: Callable[..., list[str]],
    trailed: int,
) -> None:
    """The real no-op keeps its words and its way out, and says why it waits no longer. uv gets
    one run at an index that has the release: each more replaces the install for nothing."""
    ran = index(*[False] * trailed, True, stuck=True)

    result = runner.invoke(app, ["upgrade", "--yes"])

    assert result.exit_code == 1
    assert (
        "still reports 0.9.0, not 0.9.1 — the upgrade did not take effect, although PyPI's "
        "index has 0.9.1"
    ) in _flat(result.stderr), result.stderr
    assert "catching up with 0.9.1" not in result.stderr, result.stderr
    assert ran == ["uv", *["index"] * trailed, "index", "uv"]


def test_a_release_between_the_two_is_no_failure_when_the_index_has_the_latest(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    index: Callable[..., list[str]],
) -> None:
    """It moved, so it is what uv picks: not waited for again, and not called a problem."""
    ran = index(True, stuck=True, serves="0.9.0.1")

    result = runner.invoke(app, ["upgrade", "--yes"])

    assert result.exit_code == 0, result.output
    assert "✓ rlx 0.9.0.1 (was 0.9.0)" in _flat(result.stdout), result.stdout
    assert "in a minute to get it" not in _flat(result.stdout), result.stdout
    assert ran == ["uv", "index", "uv"]


@pytest.mark.parametrize(
    ("answer", "retry_exit"), [(None, 0), (True, 2)], ids=["index-unreadable", "uv-fails"]
)
def test_what_cannot_be_told_from_a_lag_is_not_called_one_nor_a_no_op(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    index: Callable[..., list[str]],
    answer: bool | None,
    retry_exit: int,
) -> None:
    index(answer, stuck=answer is None, retry_exit=retry_exit)

    result = runner.invoke(app, ["upgrade", "--yes"])

    said = _flat(result.stderr)
    assert result.exit_code == 1
    assert "could not get 0.9.1 from PyPI yet, which may still be catching up with it" in said
    assert "did not take effect" not in said, said


@pytest.mark.parametrize("comes", [True, False], ids=["it-comes", "still-behind"])
def test_a_release_between_the_two_is_waited_past_too(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    index: Callable[..., list[str]],
    comes: bool,
) -> None:
    """0.9.0 to 0.9.0.1 while 0.9.1 is on its way: it did move, and says what is still to come."""
    index(False, comes, serves="0.9.0.1")

    result = runner.invoke(app, ["upgrade", "--yes"])

    said = _flat(result.stdout)
    assert result.exit_code == 0, result.output
    assert WAITING.format("0.9.0.1") in said, said
    if comes:
        assert "✓ rlx 0.9.1 (was 0.9.0)" in said and "in a minute to get it" not in said, said
    else:
        assert "✓ rlx 0.9.0.1 (was 0.9.0)" in said, said
        assert (
            "PyPI is still catching up with 0.9.1, which came out moments ago. Run the same "
            "upgrade again in a minute to get it"
        ) in said, said


def test_ctrl_c_ends_the_wait_and_not_the_upgrade(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    index: Callable[..., list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def interrupted(_seconds: float) -> None:
        raise KeyboardInterrupt

    ran = index(False)
    monkeypatch.setattr(lifecycle, "_lag_sleep", interrupted)
    monkeypatch.setattr(service_host, "stop_service", lambda **_: True)
    monkeypatch.setattr(service_host, "start_service", lambda **_: _a_service(8, "0.9.0"))

    result = runner.invoke(app, ["upgrade", "--yes"])

    assert result.exit_code == 1 and ran == ["uv"], result.output
    assert "rlx 0.9.0 is still installed and works as before" in _flat(result.stderr)
    assert "the rlx service runs again (pid 8)" in _flat(result.stdout), "left stopped"


def test_only_an_upgrade_to_pypis_latest_waits(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
) -> None:
    """A pin is never waited for: uv refuses a version its index does not have. And with PyPI
    not answering, or naming nothing newer than what uv installed, there is nothing to wait on."""
    machine.new_version = "0.9.0"
    pinned = runner.invoke(app, ["upgrade", "0.9.1", "--yes"])
    machine.latest = LatestRelease(None, "could not reach PyPI (offline)")
    unasked = runner.invoke(app, ["upgrade", "--yes"])
    machine.latest, machine.new_version = LatestRelease("0.9.1"), "0.9.2"
    ahead = runner.invoke(app, ["upgrade", "--yes"])

    assert pinned.exit_code == 1 and "0.9.1 was asked for" in _flat(pinned.stderr)
    assert unasked.exit_code == 0 and ahead.exit_code == 0, ahead.output
    assert machine.slept == [] and len(machine.installs) == 3


def test_the_index_is_asked_as_uv_and_install_sh_ask_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """PyPI's CDN keeps a copy of the page per Accept header: another could have a release uv is
    not served yet. The address, the header, the tries and the pause are install.sh's."""
    page = b"aisquare_cli-0.10.4.1-py3-none-any.whl aisquare_cli-0.10.40-py3-none-any.whl"
    asked: list[Any] = []

    class _Page:
        def __enter__(self) -> _Page:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self) -> bytes:
            return page

    def open_url(request: Any, *, timeout: float) -> _Page:
        asked.append(request)
        return _Page()

    def down(request: Any, *, timeout: float) -> _Page:
        raise OSError("no route to host")

    monkeypatch.setattr(install_route, "open_url", open_url)
    assert [_REAL_INDEX_SERVES(v) for v in ("0.10.4", "0.10.4.1")] == [False, True]
    script = (REPO / "install.sh").read_text(encoding="utf-8")
    assert f'PYPI_SIMPLE_URL="{asked[0].full_url}"\n' in script
    assert f'PYPI_SIMPLE_ACCEPT="{asked[0].get_header("Accept")}"\n' in script
    assert f"PYPI_LAG_TRIES={lifecycle.PYPI_LAG_TRIES}\n" in script
    assert f"PYPI_LAG_SECONDS={lifecycle.PYPI_LAG_SECONDS:.0f}\n" in script

    monkeypatch.setattr(install_route, "open_url", down)
    assert _REAL_INDEX_SERVES("0.10.4") is None, "no answer is not a no"


# --- the watcher that keeps the old release -------------------------------------------------------

RESTART = "`rlx watch --stop`, then `rlx watch --detach`"


@pytest.fixture
def watcher() -> Iterator[Callable[[str | None], None]]:
    """A watcher that runs on this home, pid 4242, of a given release; ``None`` is one from
    before 0.10.6, which records none."""
    watch_service.watch_dir().mkdir(parents=True, exist_ok=True)
    held = locking.open_lock_file(watch_service.lock_path())
    locking.acquire(held, wait_s=0)

    def runs(release: str | None) -> None:
        watch_service.pid_path().write_text("4242", encoding="utf-8")
        watch_service.release_path().unlink(missing_ok=True)
        if release is not None:
            watch_service.release_path().write_text(f"4242 {release}\n", encoding="utf-8")
        watch_service._save_watch_state({"last_scan_at": datetime.now(tz=UTC).isoformat()})

    try:
        yield runs
    finally:
        os.close(held)


def test_a_watcher_records_the_release_it_runs_while_it_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Stop(BaseException):
        pass

    seen: list[watch_service.Status] = []

    def tick(self: watch_service.Watcher, now: datetime | None = None) -> Any:
        seen.append(watch_service.watch_status())
        raise Stop

    monkeypatch.setattr(watch_service.Watcher, "tick", tick)
    with pytest.raises(Stop):
        watch_service.run(interval=1, on_tick=lambda report: None)

    assert (seen[0].pid, seen[0].release) == (os.getpid(), __version__)
    assert seen[0].left_on(__version__) is None
    assert not watch_service.release_path().exists() and not watch_service.pid_path().exists()


def test_another_watchers_leftover_release_is_not_this_ones(
    watcher: Callable[[str | None], None],
) -> None:
    watcher(None)
    watch_service.release_path().write_text("99 0.10.6\n", encoding="utf-8")

    found = watch_service.watch_status()

    assert found.pid == 4242 and found.release is None
    assert found.left_on("0.10.6") == "an older rlx"


@pytest.mark.parametrize(
    ("release", "runs"), [("0.9.0", "rlx 0.9.0"), (None, "an older rlx")], ids=["named", "older"]
)
def test_the_upgrades_last_line_names_the_watcher_it_left_behind_and_how_to_restart_it(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    watcher: Callable[[str | None], None],
    release: str | None,
    runs: str,
) -> None:
    watcher(release)

    result = runner.invoke(app, ["upgrade", "--yes"])
    notes = _one_object(runner.invoke(app, ["--json", "upgrade", "--yes"]).stdout)["notes"]

    assert result.exit_code == 0, result.output
    line = f"the fleet watcher (pid 4242) still runs {runs}; restart it on rlx 0.9.1: {RESTART}"
    assert _flat(result.stdout).endswith(line), result.stdout
    assert notes[-1] == line


@pytest.mark.parametrize(
    ("to", "way"),
    [
        ("0.10.6", "; restart it on rlx 0.10.6: `rlx watch --restart`"),
        (
            "0.11.0",
            "; the next start of rlx or its service restarts it, or do it now: "
            "`rlx watch --restart`",
        ),
        ("0.10.5", f"; restart it on rlx 0.10.5: {RESTART}"),
    ],
)
def test_the_upgrades_last_line_names_the_one_command_where_the_release_has_it(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    watcher: Callable[[str | None], None],
    to: str,
    way: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The release now installed runs it: ``watch --restart`` came with 0.10.6, and one before
    it, which a move back goes to, says "No such option". From 0.10.8 a start of rlx does it."""
    monkeypatch.setattr(watch_service, "_window_of", lambda pid: "%1")
    watcher("0.9.0")
    machine.new_version = to

    result = runner.invoke(app, ["upgrade", to, "--yes"])

    assert result.exit_code == 0, result.output
    assert _flat(result.stdout).endswith(way), result.stdout


def test_the_upgrade_says_nothing_of_a_watcher_that_runs_the_new_release_or_of_none(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    watcher: Callable[[str | None], None],
) -> None:
    """One the home's move started again runs the new release already."""
    watcher("0.9.1")
    moved = runner.invoke(app, ["upgrade", "--yes"])

    assert moved.exit_code == 0 and "fleet watcher" not in moved.stdout, moved.stdout


def test_the_doctor_warns_of_a_watcher_on_another_release_with_the_way_to_restart_it(
    watcher: Callable[[str | None], None],
) -> None:
    fix = "rlx watch --restart"
    watcher("0.9.0")
    named = diagnostics._check_watcher()
    watcher(None)
    older = diagnostics._check_watcher()
    watcher(__version__)
    current = diagnostics._check_watcher()

    assert (named.status.value, named.fix) == ("warn", fix)
    assert "running (pid 4242) on rlx 0.9.0, and this is rlx " in named.detail, named.detail
    assert (older.status.value, older.fix) == ("warn", fix)
    assert "running (pid 4242) on an older rlx" in older.detail, older.detail
    assert current.status.value == "ok", current.detail
    buttons = [(button.title, button.argv) for button in onboarding.fix_commands([named])]
    assert buttons == [("Restart the watcher", ("watch", "--restart"))]


@pytest.mark.parametrize("ends", [True, False], ids=["it-ends", "it-does-not"])
def test_a_restart_waits_for_the_old_watcher_to_end_before_it_starts_one(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ends: bool
) -> None:
    """One step, never two: a stop alone made the Doctor's row pass, and took the app's way to
    start it again with it."""
    order: list[str] = []
    asked = [0]

    def running_pid() -> int | None:
        asked[0] += 1
        return None if ends and asked[0] > 3 else 4242

    def open_window(*_args: Any, **_kwargs: Any) -> None:
        order.append("start")
        monkeypatch.setattr(watch_service, "running_pid", lambda: 4343)

    def stop_detached() -> int:
        order.append("stop")
        return 4242

    monkeypatch.setattr(watch_service, "stop_detached", stop_detached)
    monkeypatch.setattr(watch_service, "running_pid", running_pid)
    monkeypatch.setattr(watch_service, "_sleep", lambda _seconds: order.append("wait"))
    monkeypatch.setattr(fleet_service, "open_window", open_window)

    result = runner.invoke(app, ["watch", "--restart"])

    if ends:
        assert result.exit_code == 0, result.output
        assert order == ["stop", "wait", "wait", "wait", "start"]
        assert "✓ watching (pid 4343)" in _flat(result.stdout)
    else:
        assert result.exit_code == 1 and "start" not in order, "never a second one beside it"
        said = _flat(result.stderr)
        assert "the old watcher (pid 4242) is still stopping" in said, said
        assert "then no watcher runs. Try again in a moment: `rlx watch --restart`" in said, said


def test_a_restart_beside_a_watcher_it_could_not_ask_to_stop_never_calls_it_stopping(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One that has not said its pid yet (``-1``) was asked nothing: it goes on running."""
    monkeypatch.setattr(watch_service, "stop_detached", lambda: -1)
    monkeypatch.setattr(watch_service, "running_pid", lambda: 4343)
    monkeypatch.setattr(watch_service, "_sleep", lambda _seconds: None)

    result = runner.invoke(app, ["watch", "--restart"])

    assert result.exit_code == 1
    assert "a watcher already runs for this home (pid 4343)" in _flat(result.stderr), result.stderr


def test_watch_status_names_the_release(
    runner: CliRunner, watcher: Callable[[str | None], None]
) -> None:
    watcher("0.9.0")

    said = json.loads(runner.invoke(app, ["--json", "watch", "--status"]).stdout)

    assert (said["pid"], said["release"]) == (4242, "0.9.0")


def test_the_reopened_app_names_the_watcher_the_update_left_behind(
    watcher: Callable[[str | None], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A one-click update that worked opens the app at once, so nobody reads its last line. In
    the app, with no command to type. After a way back only: an older one the reopened app
    restarts itself (``watch.renew``), and it sent the person to the Doctor for it."""
    watcher("0.9.2")
    monkeypatch.setattr(updates, "__version__", "0.9.0")
    updates.record_press([])
    failed = updates.reattach_after_update()
    updates.record_press([])
    monkeypatch.setattr(updates, "__version__", "0.9.1")

    moved = updates.reattach_after_update()

    assert moved is not None and moved.toast() == (
        "✓ rlx 0.9.1 — 0 agents reattached. The fleet watcher still runs rlx 0.9.2: restart it "
        "from the Doctor"
    )
    watcher("0.9.0")
    updates.record_press([])
    monkeypatch.setattr(updates, "__version__", "0.9.2")
    older = updates.reattach_after_update()
    assert older is not None and older.toast() == "✓ rlx 0.9.2 — 0 agents reattached"
    assert failed is not None and "watcher" not in failed.toast(), "it did not move"
