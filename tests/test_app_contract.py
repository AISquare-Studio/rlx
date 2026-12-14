"""Handoff 0.11.0, 7.1, part P: every process row the app calls, called, and its reply
checked against its schema.

7.1 lists every command rlxapp calls. This suite has the process rows (part P); the socket
rows are rlxd-client's ``tests/contract.rs`` (part R, ``cargo test -p rlxd-client --test
contract``). :data:`ROWS` is the whole table, in 7.1's order, with the ids both suites use
(P1-P11, R1-R10) and each row's calls as 7.1's Call column writes them.

How each process row runs:

- **P2** ``rlx upgrade --yes --restart-daemons [--end-ptys] [--wait-runs M] --json-lines``
  and **P3** ``rlx --json upgrade --check`` run in this process, through ``main``, the
  function the ``rlx`` console script runs, with ``sys.argv`` the row's argv, stdout and
  stderr captured apart at the file descriptors, and the exit code read as a process
  would see it (:func:`_rlx_here`). A real ``rlx upgrade`` process would reinstall the CLI
  running the suite, or ask PyPI. So, as tests/test_upgrade_daemons.py does, the
  installer's outside world is its stand-ins (``tool``; tests/installer_seams.py closes
  the real ones), and rlxd is tests/fake_rlxd.py (``fake``), a real process that
  registers as rlxd and answers rlxd's command line.
- **P8** ``rlx daemon install`` and **P9** ``rlx ui --help`` run as processes, this
  checkout's ``rlx`` (:func:`_rlx_process`). P8 installs from tests/stub_releases.py's
  stub releases server (test_rlxd_install.py's ``stub``) into a temp folder. ``rlx ui`` is
  checked by its ``--help``, which never opens a terminal.
- **P10** ``rlxd serve --detach``, ``rlxd status --json`` and ``rlxd stop`` run the real
  rlxd that ``RLXD_BIN`` names, in a home with a short path (tests/real_rlxd.py). The
  Python suite's shards build no rlxd, so there they skip. tests/test_daemon_registry.py
  imports them, so rlxd.yml's interop step, which runs that file with ``RLXD_BIN`` and
  ``RLXD_INTEROP_REQUIRED``, runs them too, and fails them if no rlxd is there.
- **Held** rows (:data:`HELD`), 7.1's ``needs 0.10.2`` ones, have a test that skips.
  Since the 0.10.2 sync their 0.10.2 PRs are on rc/0.11.0, and none of the rows is built
  yet: each skip's reason says what of 0.11.0 it waits for, and its board task when it has
  one, then names those PRs (:data:`NOT_BUILT`). Un-holding a row means writing its test
  where its skip is. A check held inside a row that runs (:data:`HELD_CHECKS`) skips the
  same way, and is un-held by deleting its skip.
  **P11** ``rlxd autostart on|off`` is one: rlxd takes over the login registration of
  0.10.2's ``rlx service`` (board task 19), so its test skips, and touches no login item.

Every test runs with HOME, USERPROFILE, CLAUDE_CONFIG_DIR,
CLAUDE_SECURESTORAGE_CONFIG_DIR, AISQUARE_HOME and RLX_HOME in temp folders, and a
recording ``claude`` first on PATH that must never start (:func:`app_contract_env`).
rlxd's rows run in their own short home, with RLX_HOME unset, so that AISQUARE_HOME
names it.

The schemas each reply is validated against, with jsonschema:

- rlxd/schemas/v1, generated from rlxd-proto: ``event.json`` (each ``--json-lines``
  line), ``envelope.json`` (every rlxd reply) and ``status-reply.json`` (``rlxd serve
  --detach``'s and ``rlxd status --json``'s data);
- tests/app_contract_schemas, this suite's own, for what has no v1 schema:
  ``upgrade-step.json``, ``upgrade-done.json`` and ``upgrade-error.json`` (7.8's upgrade
  events' data), ``upgrade-check.json`` (7.8's keys), ``rlxd-stop.json`` and
  ``daemon-install.json``. No pydantic model describes these replies.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TypeVar

import jsonschema
import pytest
from jsonschema.protocols import Validator

from aisquare.cli import app as cli_app
from aisquare.core.version import __version__
from aisquare.models import ProjectInfo
from aisquare.services import install_route, rlxd_install
from aisquare.services.upgrade_daemons import as_rlxd_version
from tests.fakebin import executable_fake
from tests.installer_seams import no_real_installer  # noqa: F401 - autouse, applied by import
from tests.real_rlxd import Rlxd, rlx_program, rlxd  # noqa: F401 - the fixture, by name
from tests.test_fleet_host_choice import FakeRlxd, fake_rlxd  # noqa: F401 - fixtures, by name
from tests.test_fleet_pause_resume import fleet, tmux  # noqa: F401 - fixtures, by name
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _settings,
    project,
    repo,
)
from tests.test_rlxd_install import Stub, stub  # noqa: F401 - the fixture, by name
from tests.test_upgrade_daemons import Daemons, fake, tool  # noqa: F401 - fixtures, by name

REPO = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"

posix_only = pytest.mark.skipif(
    WINDOWS, reason="Windows can't replace a running rlx: its route refuses (4.2)"
)


# --- the table ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    """One row of 7.1: its id (P1-P11, R1-R10, as both suites name them), its calls as the
    Call column writes them, and its Via and Tag columns as they are."""

    id: str
    calls: tuple[str, ...]
    via: str
    tag: str

    @property
    def process(self) -> bool:
        return self.via.startswith("process")


INSTALL_SH = "install.sh --app --version V --json-lines"
INSTALL_PS1 = "install.ps1 -App -Version V -JsonLines"
UPGRADE = "rlx upgrade --yes --restart-daemons [--end-ptys] [--wait-runs M] --json-lines"
CHECK = "rlx --json --schema-version 1 upgrade --check"
ACCOUNTS_ADD = "rlx accounts add --json-lines [--slot N] [--timeout S]"
ACCOUNTS_LIST = "rlx --json --schema-version 1 accounts list [--usage]"
DOCTOR = "rlx --json --schema-version 1 doctor"
FLEET_LS = "rlx --json --schema-version 1 fleet ls"
BOARD = "rlx --json --schema-version 1 board"
DAEMON_INSTALL = "rlx daemon install"
UI = "rlx ui"
SERVE = "rlxd serve --detach"
STATUS = "rlxd status --json"
STOP = "rlxd stop"
AUTOSTART = "rlxd autostart on|off"
FOLLOW_EVERY = "rlx --json --schema-version 1 fleet ls --all --every-project --follow"
FOLLOW_ONE = "rlx --json --schema-version 1 fleet ls --all --project <id> --follow"
PAUSE_ONE = "rlx --json fleet pause <label> [--project <id>]"
HOST_GET = "rlx --json config get fleet.host"
HOST_SET = "rlx --json config set fleet.host rlxd"
HOST_LS = "rlx --json fleet ls --all"
HOST_SPAWN = "rlx --json fleet spawn …"
HOST_RESTART = "rlx --json fleet restart <label>"
HOST_RESUME = "rlx --json fleet resume"

ROWS: tuple[Row, ...] = (
    Row("P1", (INSTALL_SH, INSTALL_PS1), "process", "needs 0.10.2: #568"),
    Row("P2", (UPGRADE,), "process", "independent"),
    Row("P3", (CHECK,), "process", "independent: bare `--json` now, the envelope after A1"),
    Row("P4", (ACCOUNTS_ADD,), "process", "needs 0.10.2: #564"),
    Row("P5", (ACCOUNTS_LIST,), "process", "needs 0.10.2: #578 (A1)"),
    Row("P6", (DOCTOR,), "process", "needs 0.10.2: #578 (A1); its rlxd row: #566"),
    Row(
        "P7",
        (FLEET_LS, BOARD, HOST_GET, HOST_SET, HOST_LS, HOST_SPAWN, HOST_RESTART, HOST_RESUME),
        "process",
        "fleet ls: needs 0.10.2: #562, #563; board: needs 0.10.2: #578 (A1); "
        "fleet.host: independent (board task 88)",
    ),
    Row("P8", (DAEMON_INSTALL,), "process", "independent"),
    Row("P9", (UI,), "process, in the user's terminal", "independent"),
    Row("P10", (SERVE, STATUS, STOP), "process", "independent"),
    Row("P11", (AUTOSTART,), "process", "needs 0.10.2: #588, #601, #602 (board task 19)"),
    Row("P12", (FOLLOW_EVERY, FOLLOW_ONE), "process", "independent"),
    Row("P13", (PAUSE_ONE,), "process", "independent"),
    Row("R1", ("hello",), "socket", "independent"),
    Row("R2", ("gate.pair", "gate.pair_wait"), "socket", "independent"),
    Row("R3", ("status",), "socket", "independent"),
    Row("R4", ("events.subscribe",), "socket", "independent (fleet and board topics: 3.3)"),
    Row("R5", ("space.ensure", "space.erase"), "socket", "independent"),
    Row(
        "R6",
        (
            "run.start",
            "run.decide",
            "run.resume",
            "run.cancel",
            "run.get",
            "run.list",
            "run.events",
        ),
        "socket",
        "independent",
    ),
    Row(
        "R7",
        ("job.put", "job.delete", "job.list", "job.pause", "job.resume", "job.run_now"),
        "socket",
        "independent",
    ),
    Row("R8", ("connectors.list", "connectors.call", "connectors.login"), "socket", "independent"),
    Row(
        "R9",
        ("pty.list", "pty.subscribe {read_only: true}"),
        "socket",
        "independent (fleet panes: after 1.8)",
    ),
    Row("R10", ("env.set", "env.get"), "socket", "independent"),
)
"""7.1, as rev 8 of the handoff has it. The socket rows are part R's."""

WHOLE = ""
"""A hold's part: the whole call."""
ENVELOPE = "the --schema-version 1 envelope"
"""A hold's part: the envelope, which A1 (#578) adds, where the bare ``--json`` runs now."""
A1 = "#578"
"""A1's 0.10.2 PR, as 7.1's tags name it ("needs 0.10.2: #578 (A1)")."""
NOT_BUILT = "not built yet: "
"""How a hold's reason starts since the 0.10.2 sync, which put every 0.10.2 PR 7.1 waits
for on rc/0.11.0: what of 0.11.0 the hold waits for, with its board task as ``board task
N`` (no ``#``, which names a PR) or ``no board task yet``, then the PRs, on rc now."""

HELD: dict[tuple[str, str], str] = {
    (INSTALL_SH, WHOLE): (
        f"{NOT_BUILT}install.sh --app and its install.* lines (3.2, 7.8; no board task yet); "
        "0.10.2's #568 is on rc"
    ),
    (INSTALL_PS1, WHOLE): (
        f"{NOT_BUILT}install.ps1 -App and its install.* lines (3.2, 7.8; no board task yet); "
        "0.10.2's #568 is on rc"
    ),
    (CHECK, ENVELOPE): (
        f"{NOT_BUILT}A1, --schema-version 1's envelope (3.1; board task 7); 0.10.2's #578 is on rc"
    ),
    (ACCOUNTS_ADD, WHOLE): (
        f"{NOT_BUILT}sign-in as JSON lines (5.2, 7.8; no board task yet); 0.10.2's #564 is on rc"
    ),
    (ACCOUNTS_LIST, WHOLE): (
        f"{NOT_BUILT}A1, --schema-version 1's envelope (3.1; board task 7); 0.10.2's #578 is on rc"
    ),
    (DOCTOR, WHOLE): (
        f"{NOT_BUILT}A1, --schema-version 1's envelope (3.1; board task 7), and its rlxd row "
        "(3.4; no board task yet); 0.10.2's #578 and #566 are on rc"
    ),
    (FLEET_LS, WHOLE): (
        f"{NOT_BUILT}the fleet on rlxd's PTYs and A2's envelope (1.8, 3.1; no board task yet); "
        "0.10.2's #562 and #563 are on rc"
    ),
    (BOARD, WHOLE): (
        f"{NOT_BUILT}A1, --schema-version 1's envelope (3.1; board task 7); 0.10.2's #578 is on rc"
    ),
    (AUTOSTART, WHOLE): (
        f"{NOT_BUILT}rlxd taking over 0.10.2's rlx service and its login registration (1.3; "
        "board task 19); 0.10.2's #588, #601 and #602 are on rc"
    ),
}
"""The rows 7.1 tags ``needs 0.10.2``, and the part of upgrade --check it holds for A1:
each one's test skips with this reason (:data:`NOT_BUILT`), which names its 0.10.2 PRs."""

WINDOWS_ONE_LINER = "irm https://aisquare.studio/rlx/install.ps1 | iex"
"""The repo's Windows install line (README.md)."""
NAMES_INSTALL_PS1 = "the Windows refusal names install.ps1's one-liner"
"""A held check's part: P2's Windows refusal, once install.ps1 is a native installer."""

HELD_CHECKS: dict[tuple[str, str], str] = {
    (UPGRADE, NAMES_INSTALL_PS1): (
        f"{NOT_BUILT}install.ps1 as a native installer (3.4 D; board task 53): until then it "
        "hands off to WSL2, so the refusal names the install's own command; 0.10.2's #568 is "
        "on rc"
    ),
}
"""Checks held inside rows 7.1 tags independent: each is a part of a row that runs, waiting
on 0.11.0 work that follows a 0.10.2 PR (:data:`NOT_BUILT`). They sit outside 7.1's
held-set equality, as #4372 has it for part R's, and each has its test."""

TestFunction = TypeVar("TestFunction", bound=Callable[..., None])

COVERED: dict[str, list[str]] = {}
"""Each call, and the tests that call it."""
HOLDING: dict[tuple[str, str], list[str]] = {}
"""Each held call or part, and the tests that skip for it."""


def covers(call: str) -> Callable[[TestFunction], TestFunction]:
    """Registers the test as one that calls ``call`` (7.1's Call column)."""

    def record(test: TestFunction) -> TestFunction:
        COVERED.setdefault(call, []).append(test.__name__)
        return test

    return record


def holds(call: str, part: str = WHOLE) -> Callable[[TestFunction], TestFunction]:
    """Registers the test as the one that holds ``call`` (or its ``part``) until it can run."""

    def record(test: TestFunction) -> TestFunction:
        HOLDING.setdefault((call, part), []).append(test.__name__)
        return test

    return record


def _hold_reason(call: str, part: str = WHOLE) -> str:
    return {**HELD, **HELD_CHECKS}[(call, part)]


# --- what every test runs in -------------------------------------------------------------


@dataclass(frozen=True)
class ContractEnv:
    """The temp folders a test runs in, and where the recording ``claude`` writes."""

    home: Path
    claude_starts: Path


@pytest.fixture
def app_contract_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ContractEnv]:
    """HOME and USERPROFILE, Claude Code's two folders and rlx's home in temp folders, and a
    recording ``claude`` first on PATH: the test fails if anything starts it. AISQUARE_HOME
    is conftest's ``isolated_home``; RLX_HOME names the same folder."""
    root = tmp_path / "app-contract"
    home = root / "home"
    home.mkdir(parents=True)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("CLAUDE_SECURESTORAGE_CONFIG_DIR", str(root / "claude-securestorage"))
    aisquare_home = Path(os.environ["AISQUARE_HOME"])
    assert aisquare_home.is_relative_to(tmp_path), aisquare_home
    monkeypatch.setenv("RLX_HOME", str(aisquare_home))
    bin_dir = root / "bin"
    bin_dir.mkdir()
    starts = root / "claude-starts"
    executable_fake(
        bin_dir,
        "claude",
        posix=f'echo "$*" >> "{starts}"',
        windows=f'echo %* >> "{starts}"',
        exit_code=1,
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    yield ContractEnv(home, starts)
    assert not starts.exists(), f"claude was started: {starts.read_text(encoding='utf-8')!r}"


pytestmark = pytest.mark.usefixtures("app_contract_env")


# --- running the rows --------------------------------------------------------------------


@dataclass(frozen=True)
class Exited:
    """What a process left: its exit code, stdout and stderr."""

    code: int
    stdout: str
    stderr: str


def _exit_code(code: object) -> int:
    """``SystemExit``'s code as the process's exit status: ``None`` is 0, an int is itself,
    and anything else is 1 (Python prints it on stderr)."""
    if code is None:
        return 0
    return code if isinstance(code, int) else 1


def _rlx_here(
    capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, *argv: str
) -> Exited:
    """``rlx <argv>`` in this process, as the ``rlx`` console script runs it: its ``main``,
    with ``sys.argv`` the console script's. stdout and stderr are read apart, at the file
    descriptors, so what a child process the command starts writes there counts too."""
    capfd.readouterr()
    monkeypatch.setattr(sys, "argv", [rlx_program(), *argv])
    try:
        cli_app.main()
    except SystemExit as exc:
        code = _exit_code(exc.code)
    else:
        code = 0
    out, err = capfd.readouterr()
    return Exited(code, out, err)


Rlx = Callable[..., Exited]
"""``rlx(*argv)``: ``rlx <argv>`` run in this process (:func:`_rlx_here`)."""


@pytest.fixture
def rlx(capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> Rlx:
    """Runs ``rlx <argv>`` in this process, as its console script does (:func:`_rlx_here`)."""

    def run(*argv: str) -> Exited:
        return _rlx_here(capfd, monkeypatch, *argv)

    return run


@pytest.fixture
def upgrading(fake: Daemons, tool: Path) -> Daemons:  # noqa: F811 - fixtures, by name
    """tests/test_upgrade_daemons.py's world: rlxd is tests/fake_rlxd.py at 1.0.0 (``fake``,
    not yet started); rlx a uv tool install of 1.0.0, PyPI's latest 2.0.0, and the
    installer a stand-in that succeeds (``tool``)."""
    return fake


def _rlx_process(*argv: str) -> Exited:
    """``rlx <argv>`` as a process of its own: this checkout's console script, in the
    environment the test set, with no terminal.

    Read as UTF-8, which rlx writes to a pipe on every platform (``console.
    ensure_utf8_output``), not in the locale's code page: on Windows that is cp1252, which
    has no byte 0x90, and ``rlx ui --help``'s box (rich's ``┐``, E2 94 90) left stdout
    ``None``."""
    done = subprocess.run(
        [rlx_program(), *argv],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    return Exited(done.returncode, done.stdout, done.stderr)


# --- the schemas -------------------------------------------------------------------------

V1 = REPO / "rlxd" / "schemas" / "v1"
OWN = Path(__file__).with_name("app_contract_schemas")


def _validator(path: Path) -> Validator:
    schema = json.loads(path.read_text(encoding="utf-8"))
    kind = jsonschema.validators.validator_for(schema)
    kind.check_schema(schema)
    return kind(schema)


EVENT = _validator(V1 / "event.json")
ENVELOPE_SCHEMA = _validator(V1 / "envelope.json")
STATUS_REPLY = _validator(V1 / "status-reply.json")
UPGRADE_EVENTS = {
    "upgrade.step": _validator(OWN / "upgrade-step.json"),
    "upgrade.done": _validator(OWN / "upgrade-done.json"),
    "upgrade.error": _validator(OWN / "upgrade-error.json"),
}
UPGRADE_CHECK = _validator(OWN / "upgrade-check.json")
RLXD_STOP = _validator(OWN / "rlxd-stop.json")
DAEMON_INSTALLED = _validator(OWN / "daemon-install.json")

#: 7.3's ``time``: RFC 3339, in UTC, to the millisecond. event.json says so as
#: ``format: date-time``, which jsonschema checks only with a package the suite lacks.
EVENT_TIME = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")

#: 7.8's ``upgrade.step`` names, in the order the upgrade takes them.
STEPS = ("check", "stop_daemons", "install", "rlxd", "refresh_hooks", "start_daemons")


def _valid(instance: Any, validator: Validator, what: str) -> None:
    errors = sorted(
        f"{'/'.join(str(key) for key in error.absolute_path) or '(root)'}: {error.message}"
        for error in validator.iter_errors(instance)
    )
    schema = validator.schema
    title = schema.get("title") if isinstance(schema, dict) else None
    assert not errors, f"{what} does not match {title}: {errors}"


def _document(stdout: str, what: str) -> dict[str, Any]:
    """stdout as one JSON document, and nothing else."""
    try:
        document = json.loads(stdout)
    except ValueError:
        pytest.fail(f"{what}: stdout is not one JSON document: {stdout!r}")
    assert isinstance(document, dict), document
    return document


def _envelope(said: subprocess.CompletedProcess[str], what: str) -> dict[str, Any]:
    """An rlxd command's stdout: one envelope (7.2)."""
    document = _document(said.stdout, what)
    _valid(document, ENVELOPE_SCHEMA, what)
    return document


def _upgrade_events(stdout: str) -> list[dict[str, Any]]:
    """``--json-lines``' stdout (7.8): every line an event envelope (7.3, event.json) of
    topic ``upgrade``, one of 7.8's three types with its data's schema, ``seq`` strictly
    increasing, and nothing else; one end, ``upgrade.done`` or ``upgrade.error``, last."""
    lines = stdout.splitlines()
    assert lines, "nothing on stdout"
    events: list[dict[str, Any]] = []
    for number, line in enumerate(lines, 1):
        try:
            event = json.loads(line)
        except ValueError:
            pytest.fail(f"stdout's line {number} is not JSON: {line!r}")
        what = f"stdout's line {number}"
        _valid(event, EVENT, what)
        assert EVENT_TIME.match(event["time"]), (what, event["time"])
        assert event["topic"] == "upgrade", (what, event)
        assert event["type"] in UPGRADE_EVENTS, (what, event)
        _valid(event["data"], UPGRADE_EVENTS[event["type"]], f"{what}, {event['type']}")
        events.append(event)
    seqs = [event["seq"] for event in events]
    assert seqs == sorted(set(seqs)), f"seq must increase strictly: {seqs}"
    ends = [event for event in events if event["type"] != "upgrade.step"]
    assert ends == [events[-1]], f"one end, last: {[event['type'] for event in events]}"
    return events


def _steps(events: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(e["data"]["step"], e["data"]["status"]) for e in events if e["type"] == "upgrade.step"]


def _ended(events: list[dict[str, Any]], type_: str) -> dict[str, Any]:
    last = events[-1]
    assert last["type"] == type_, [event["type"] for event in events]
    data: dict[str, Any] = last["data"]
    return data


# --- P1: install.sh --app, install.ps1 -App ----------------------------------------------


@holds(INSTALL_SH)
def test_p1_install_sh_app_json_lines() -> None:
    """Once 3.2 is built: ``sh install.sh --app --version V --json-lines`` against
    ``AISQUARE_INSTALL_PACKAGE`` and the stub releases server prints 7.8's install.* lines
    and ends ``install.done`` with absolute paths."""
    reason = _hold_reason(INSTALL_SH)
    assert "#568" in reason
    pytest.skip(reason)


@holds(INSTALL_PS1)
def test_p1_install_ps1_app_json_lines() -> None:
    """Once 3.2 is built: ``install.ps1 -App -Version V -JsonLines``, the same on Windows."""
    reason = _hold_reason(INSTALL_PS1)
    assert "#568" in reason
    pytest.skip(reason)


# --- P2: rlx upgrade --yes --restart-daemons [--end-ptys] [--wait-runs M] --json-lines ---


def _as_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The install's facts made Windows', as tests/test_upgrade_daemons.py's ``_on_windows``
    does."""
    facts = install_route.facts()
    monkeypatch.setattr(install_route, "facts", lambda: replace(facts, platform="win32"))


UPGRADE_ARGV = ("upgrade", "--yes", "--restart-daemons", "--json-lines")
"""P2's argv without its two optional flags."""


@posix_only
@covers(UPGRADE)
def test_p2_upgrade_restarts_rlxd_on_the_new_release_and_ends_upgrade_done(
    upgrading: Daemons, rlx: Rlx
) -> None:
    old = upgrading.start()

    done = rlx(*UPGRADE_ARGV)

    assert done.code == 0, done
    events = _upgrade_events(done.stdout)
    data = _ended(events, "upgrade.done")
    assert (data["from"], data["to"], data["restarted"]) == ("1.0.0", "2.0.0", ["rlxd"])
    steps = _steps(events)
    taken = list(dict.fromkeys(step for step, _ in steps))
    assert taken == [step for step in STEPS if step in taken], f"7.8's order: {steps}"
    assert {"check", "stop_daemons", "install", "rlxd", "start_daemons"} <= set(taken), steps
    assert [s for s in steps if s[1] == "failed"] == [], steps
    new = upgrading.wait_live("rlxd", not_pid=old.pid)
    assert upgrading.rlxd.daemon_status() == {"pid": new.pid, "version": "2.0.0"}


@posix_only
@covers(UPGRADE)
def test_p2_a_live_pty_refuses_ptys_live_and_end_ptys_ends_it_and_upgrades(
    upgrading: Daemons, rlx: Rlx
) -> None:
    old = upgrading.start()
    upgrading.state(ptys=[{"pty_id": "p1", "pid": 7, "argv": ["sh"], "exited": False}])

    refused = rlx(*UPGRADE_ARGV)

    assert refused.code == 1, refused
    assert _ended(_upgrade_events(refused.stdout), "upgrade.error")["code"] == "ptys_live"
    assert [daemon.pid for daemon in upgrading.live("rlxd")] == [old.pid], "nothing stopped"

    ended = rlx("upgrade", "--yes", "--restart-daemons", "--end-ptys", "--json-lines")

    assert ended.code == 0, ended
    assert _ended(_upgrade_events(ended.stdout), "upgrade.done")["restarted"] == ["rlxd"]
    assert upgrading.read_state()["killed"] == ["p1"]


@posix_only
@covers(UPGRADE)
def test_p2_a_run_in_flight_refuses_runs_in_flight_and_wait_runs_waits_for_it(
    upgrading: Daemons, rlx: Rlx
) -> None:
    old = upgrading.start()
    upgrading.state(runs=[{"run_id": "r1", "kind": "task", "state": "running"}])

    refused = rlx(*UPGRADE_ARGV)

    assert refused.code == 1, refused
    assert _ended(_upgrade_events(refused.stdout), "upgrade.error")["code"] == "runs_in_flight"
    assert [daemon.pid for daemon in upgrading.live("rlxd")] == [old.pid], "nothing stopped"

    run_ends = threading.Timer(1.5, lambda: upgrading.state(runs=[]))
    run_ends.start()
    try:
        waited = rlx("upgrade", "--yes", "--restart-daemons", "--wait-runs", "1", "--json-lines")
    finally:
        run_ends.cancel()
        run_ends.join()

    assert waited.code == 0, waited
    assert _ended(_upgrade_events(waited.stdout), "upgrade.done")["restarted"] == ["rlxd"]


@covers(UPGRADE)
def test_p2_where_rlx_cant_replace_itself_the_row_ends_upgrade_error_and_stops_nothing(
    upgrading: Daemons, rlx: Rlx, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows rlx can't replace its own running files, so its route refuses the row's
    upgrade: one ``upgrade.error``, exit 1, rlxd left running. The refusal says what works on
    this build: the install's own command (uv tool install --force for a uv tool), run after
    rlx and its daemons exit, and never --restart-daemons. The held check below takes over
    once #568 is in. Run on every OS with the install's facts made Windows', as
    tests/test_upgrade_daemons.py's Windows test does; on windows-latest they are Windows'
    own."""
    old = upgrading.start()
    _as_windows(monkeypatch)

    refused = rlx(*UPGRADE_ARGV)

    assert refused.code == 1, refused
    message = _ended(_upgrade_events(refused.stdout), "upgrade.error")["message"]
    assert "uv tool install --force" in message, message
    assert "after rlx and its daemons exit" in message, message
    assert "--restart-daemons" not in message, message
    assert [daemon.pid for daemon in upgrading.live("rlxd")] == [old.pid], "nothing stopped"


@holds(UPGRADE, NAMES_INSTALL_PS1)
def test_p2_where_rlx_cant_replace_itself_the_refusal_names_install_ps1s_one_liner(
    upgrading: Daemons, rlx: Rlx, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once 3.4 D makes install.ps1 a native installer (the hub's ruling (A)): the Windows
    refusal names its one-liner, the repo's Windows install line, to run after rlx and its
    daemons exit. Until then install.ps1 hands off to WSL2, where it would install a second
    rlx and leave this one as it is, so the refusal names the install's own command (the
    test above). 0.10.2's #568 left install.ps1 the WSL2 shim, so the 0.10.2 sync keeps
    this held: board task 53 un-holds it by deleting its first three lines."""
    reason = _hold_reason(UPGRADE, NAMES_INSTALL_PS1)
    assert "#568" in reason
    pytest.skip(reason)
    assert WINDOWS_ONE_LINER in (REPO / "README.md").read_text(encoding="utf-8")
    old = upgrading.start()
    _as_windows(monkeypatch)

    refused = rlx(*UPGRADE_ARGV)

    assert refused.code == 1, refused
    message = _ended(_upgrade_events(refused.stdout), "upgrade.error")["message"]
    assert WINDOWS_ONE_LINER in message, message
    assert "after rlx and its daemons exit" in message, message
    assert "--restart-daemons" not in message, message
    assert [daemon.pid for daemon in upgrading.live("rlxd")] == [old.pid], "nothing stopped"


# --- P3: rlx --json --schema-version 1 upgrade --check ------------------------------------


@covers(CHECK)
def test_p3_upgrade_check_under_bare_json_has_7_8s_keys(upgrading: Daemons, rlx: Rlx) -> None:
    """Bare ``--json`` now, as 7.1 tags it: the payload itself carries 7.8's 11 keys."""
    upgrading.start()
    upgrading.state(
        runs=[{"run_id": "r1", "kind": "task", "state": "running"}],
        ptys=[{"pty_id": "p1", "pid": 7, "argv": ["sh"], "exited": False}],
    )

    checked = rlx("--json", "upgrade", "--check")

    assert checked.code == 0, checked
    payload = _document(checked.stdout, "upgrade --check")
    _valid(payload, UPGRADE_CHECK, "upgrade --check")
    assert [daemon["kind"] for daemon in payload["daemons"]] == ["rlxd"]
    assert [run["run_id"] for run in payload["runs_in_flight"]] == ["r1"]
    assert [pty["pty_id"] for pty in payload["ptys"]] == ["p1"]


@holds(CHECK, ENVELOPE)
def test_p3_upgrade_check_under_schema_version_1_is_the_envelope() -> None:
    """Once A1 is in: ``rlx --json --schema-version 1 upgrade --check`` prints
    envelope.json's ``{schema_version: 1, ok: true, data}``, with the 11 keys in ``data``."""
    reason = _hold_reason(CHECK, ENVELOPE)
    assert "#578" in reason
    pytest.skip(reason)


# --- P4-P7: accounts add, accounts list, doctor, fleet ls, board -------------------------


@holds(ACCOUNTS_ADD)
def test_p4_accounts_add_json_lines() -> None:
    """Once 5.2 is built: ``rlx accounts add --json-lines`` with fake-claude's login
    fixtures prints 7.8's ``signin.*`` lines, and is cancelled by SIGTERM or a closed
    stdin."""
    reason = _hold_reason(ACCOUNTS_ADD)
    assert "#564" in reason
    pytest.skip(reason)


@holds(ACCOUNTS_LIST)
def test_p5_accounts_list_envelope() -> None:
    """Once A1 is in: ``rlx --json --schema-version 1 accounts list [--usage]``'s
    envelope, with 7.4's keychain state."""
    reason = _hold_reason(ACCOUNTS_LIST)
    assert "#578" in reason
    pytest.skip(reason)


@holds(DOCTOR)
def test_p6_doctor_envelope() -> None:
    """Once A1 and 3.4's rlxd row are built: ``rlx --json --schema-version 1 doctor``'s
    envelope, with its rlxd row."""
    reason = _hold_reason(DOCTOR)
    assert "#578" in reason and "#566" in reason
    pytest.skip(reason)


@holds(FLEET_LS)
def test_p7_fleet_ls_envelope() -> None:
    """Once 1.8 and A2 are built: ``rlx --json --schema-version 1 fleet ls``'s envelope."""
    reason = _hold_reason(FLEET_LS)
    assert "#562" in reason and "#563" in reason
    pytest.skip(reason)


@holds(BOARD)
def test_p7_board_envelope() -> None:
    """Once A1 is in: ``rlx --json --schema-version 1 board``'s envelope."""
    reason = _hold_reason(BOARD)
    assert "#578" in reason
    pytest.skip(reason)


# --- P7, board task 88: the fleet's host, tmux or rlxd ----------------------------------------
#
# rlx-app's pins (a)-(e), confirmed 2026-12-07 and 2026-12-13 (contracts/t-fleet-host-choice.md):
# none changes without the rlx-app manager. Bare ``--json`` errors carry no message
# (``cli.common.fail``), so ``hint`` is the fix the app shows as it is.


def _document_of(stdout: str) -> Any:
    return json.loads(stdout.strip().splitlines()[-1])


@covers(HOST_GET)
@covers(HOST_SET)
def test_p7_config_get_and_set_fleet_host(real_fleet_default: None, rlx: Rlx) -> None:
    """(a) ``config get fleet.host`` gives the stored value alone, ``tmux`` by default (``rlxd``
    on native Windows); (b) ``config set fleet.host rlxd`` gives the value stored, as get
    prints it; a bad value is ``invalid_value``, naming the key, its ``detail`` what it may be."""
    default = "rlxd" if sys.platform == "win32" else "tmux"
    got = rlx("--json", "config", "get", "fleet.host")
    assert (got.code, _document_of(got.stdout)) == (0, {"fleet.host": default}), got
    put = rlx("--json", "config", "set", "fleet.host", "rlxd")
    assert (put.code, _document_of(put.stdout)) == (0, {"fleet.host": "rlxd"}), put
    got = rlx("--json", "config", "get", "fleet.host")
    assert (got.code, _document_of(got.stdout)) == (0, {"fleet.host": "rlxd"}), got
    bad = rlx("--json", "config", "set", "fleet.host", "screen")
    assert bad.code == 1, bad
    on_windows = "native Windows has no tmux, so it is 'rlxd'"
    why = on_windows if sys.platform == "win32" else "it is 'tmux' or 'rlxd'"
    assert _document_of(bad.stdout) == {
        "error": "invalid_value",
        "ref": "fleet.host",
        "detail": f"invalid value for 'fleet.host': 'screen' ({why})",  # shown as it is (#102)
    }


@covers(HOST_GET)
@covers(HOST_SET)
def test_p7_native_windows_runs_the_fleet_on_rlxd_and_refuses_tmux(
    native_windows_here: None, rlx: Rlx
) -> None:
    got = rlx("--json", "config", "get", "fleet.host")
    assert (got.code, _document_of(got.stdout)) == (0, {"fleet.host": "rlxd"}), got
    for value in ("tmux", "screen"):  # neither is told that tmux would do
        bad = rlx("--json", "config", "set", "fleet.host", value)
        assert bad.code == 1, bad
        assert _document_of(bad.stdout) == {
            "error": "invalid_value",
            "ref": "fleet.host",
            "detail": f"invalid value for 'fleet.host': '{value}' "
            "(native Windows has no tmux, so it is 'rlxd')",
        }


@covers(HOST_LS)
def test_p7_fleet_ls_gives_every_agent_every_key_the_other_hosts_null(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    rlx: Rlx,
) -> None:
    """(d) A mixed fleet: an agent on rlxd has ``agent.pane_id``, ``agent.socket_path``,
    ``agent.tmux_socket`` and ``tmux_session`` null, its ``agent.pty_id`` set; one on tmux has
    ``agent.pty_id`` null. Each row says its ``host``, the listing ``spawn_host``; and each
    agent's process carries ``AISQUARE_FLEET_AGENT``, its row's ``agent.id``."""
    from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
    from aisquare.services import fleet as fleet_service

    _settings(monkeypatch, host="tmux")
    on_tmux = fleet_service.spawn(project, "coder", worktree=False).agent
    _settings(monkeypatch, host="rlxd")
    on_rlxd = fleet_service.spawn(project, "coder", worktree=False).agent

    listed = rlx("--json", "fleet", "ls", "--all", "--project", project.id)
    assert listed.code == 0, listed
    data = _document_of(listed.stdout)
    _valid({"schema_version": 1, "ok": True, "data": data}, FLEET_LS_SCHEMA, "fleet ls --json")
    assert data["spawn_host"] == "rlxd"
    rows = {row["agent"]["id"]: row for row in data["agents"]}
    tmux_row, rlxd_row = rows[on_tmux.id], rows[on_rlxd.id]
    assert tmux_row["host"] == "tmux" and tmux_row["agent"]["pty_id"] is None
    assert tmux_row["agent"]["pane_id"] == on_tmux.pane_id and tmux_row["tmux_session"]
    assert rlxd_row["host"] == "rlxd" and rlxd_row["agent"]["pty_id"] == on_rlxd.pty_id
    for key in ("pane_id", "socket_path", "tmux_socket"):
        assert key in rlxd_row["agent"] and rlxd_row["agent"][key] is None, key
    assert "tmux_session" in rlxd_row and rlxd_row["tmux_session"] is None
    [window] = tmux.spawned
    [pty] = fake_rlxd.spawned
    assert window["env"][FLEET_AGENT_ENV_VAR] == tmux_row["agent"]["id"]  # type: ignore[index]
    assert pty["env"][FLEET_AGENT_ENV_VAR] == rlxd_row["agent"]["id"]


@covers(HOST_SPAWN)
def test_p7_spawn_on_an_unusable_host_is_host_unavailable_naming_the_setting(
    both_hosts_here: None,
    project: ProjectInfo,  # noqa: F811
    rlx: Rlx,
) -> None:
    """(c) With ``fleet.host`` rlxd and no rlxd installed: ``host_unavailable``, ``ref``
    ``fleet.host``, the fix as ``hint``, the cause as ``detail``; nothing starts anywhere."""
    assert rlx("--json", "config", "set", "fleet.host", "rlxd").code == 0
    spawned = rlx("--json", "fleet", "spawn", "agent", "--project", project.id)
    assert spawned.code == 1, spawned
    said = _document_of(spawned.stdout)
    assert set(said) == {"error", "ref", "hint", "detail"}, said
    assert (said["error"], said["ref"]) == ("host_unavailable", "fleet.host")
    assert said["hint"].startswith("Install rlxd with ")
    assert said["hint"].endswith(" config set fleet.host tmux")
    assert said["detail"] == "rlxd is not installed beside rlx"


@covers(HOST_RESTART)
@covers(HOST_RESUME)
def test_p7_restart_and_resume_on_the_agents_own_unusable_host_name_the_agent(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    rlx: Rlx,
) -> None:
    """(e) An agent on rlxd, stopped (restart) or paused (resume), with rlxd unusable and the
    setting tmux: ``host_unavailable``, ``ref`` the agent's label, its own host's fix; never a
    start on tmux."""
    from aisquare.services import fleet as fleet_service

    _settings(monkeypatch, host="rlxd")
    stopped = fleet_service.spawn(project, "coder", worktree=False).agent
    fleet_service.stop(project, stopped.label, force=True)
    paused = fleet_service.spawn(project, "coder", worktree=False).agent
    assert rlx("--json", "fleet", "pause", "--project", project.id).code == 0
    _settings(monkeypatch, host="tmux")
    fake_rlxd.running = fake_rlxd.installed = False

    for argv, label in (
        (("fleet", "restart", stopped.label, "--project", project.id), stopped.label),
        (("fleet", "resume", "--project", project.id), paused.label),
    ):
        refused = rlx("--json", *argv)
        assert refused.code == 1, refused
        said = _document_of(refused.stdout)
        assert set(said) == {"error", "ref", "hint", "detail"}, said
        assert (said["error"], said["ref"]) == ("host_unavailable", label)
        assert said["hint"].endswith("then restart the agent")
    assert tmux.spawned == [], "nothing on the other host"


# --- P8: rlx daemon install --------------------------------------------------------------

HOST = rlxd_install.host_target()


@covers(DAEMON_INSTALL)
def test_p8_daemon_install_puts_rlxd_and_rlxd_hook_beside_rlx(stub: Stub) -> None:  # noqa: F811 - the fixture, by name
    """``rlx daemon install`` against the stub releases server (1.2): exit 0, and an
    executable rlxd and rlxd-hook of rlx's own version in uv's tool bin directory. rlxd says
    it by its first three parts, as Cargo holds three (task #78)."""
    installed = _rlx_process("daemon", "install")

    assert installed.code == 0, installed
    names = sorted(rlxd_install.binary_names(HOST))
    assert stub.bin_entries() == names
    for name in names:
        path = stub.bin_dir / name
        assert path.is_file() and (WINDOWS or os.access(path, os.X_OK)), path
    archive = rlxd_install.archive_name(HOST)
    assert stub.requested()[-2:] == [
        f"/v{__version__}/rlxd-SHA256SUMS",
        f"/v{__version__}/{archive}",
    ]
    if not WINDOWS:  # the stand-in is a shell script; on Windows only its bytes are there
        said = subprocess.run(
            [str(stub.bin_dir / "rlxd"), "--version"], capture_output=True, text=True, check=True
        )
        assert said.stdout.strip() == f"rlxd {as_rlxd_version(__version__)}"


@covers(DAEMON_INSTALL)
def test_p8_daemon_install_under_json_names_what_it_installed(stub: Stub) -> None:  # noqa: F811 - the fixture, by name
    installed = _rlx_process("--json", "daemon", "install")

    assert installed.code == 0, installed
    payload = _document(installed.stdout, "daemon install")
    _valid(payload, DAEMON_INSTALLED, "daemon install")
    assert (payload["version"], payload["target"]) == (__version__, HOST)
    assert payload["releases_url"] == stub.url
    assert payload["bin_dir"] == str(stub.bin_dir)
    assert all(Path(binary).is_file() for binary in payload["binaries"]), payload


# --- P9: rlx ui --------------------------------------------------------------------------


@covers(UI)
def test_p9_rlx_ui_help_exits_0() -> None:
    """``rlx ui`` runs in the user's terminal, which the app opens. The suite checks it by
    ``rlx ui --help``, which only prints its usage: it never opens a terminal, nor starts
    asq's UI or tmux."""
    helped = _rlx_process("ui", "--help")

    assert helped.code == 0, helped
    assert "Usage:" in helped.stdout and " ui" in helped.stdout, helped.stdout


# --- P10: rlxd serve --detach, rlxd status --json, rlxd stop ------------------------------
#
# tests/test_daemon_registry.py imports these three and `app_contract_env`, so that rlxd.yml's
# interop step runs them with the rlxd it built. Each asks for `app_contract_env` itself:
# this module's `pytestmark` does not go with them.


def _version_of(daemon: Rlxd) -> str:
    """The version ``rlxd --version`` says: ``rlxd 0.11.0``, or with a dev build's marker
    after it."""
    said = daemon.run("--version")
    assert said.returncode == 0, said
    name, version, *_marker = said.stdout.split()
    assert name == "rlxd", said.stdout
    return version


@covers(SERVE)
@pytest.mark.usefixtures("app_contract_env")
def test_p10_rlxd_serve_detach_starts_rlxd_once_and_prints_its_status(rlxd: Rlxd) -> None:  # noqa: F811 - the fixture, by name
    started = rlxd.run("serve", "--detach")

    assert started.returncode == 0, started
    envelope = _envelope(started, SERVE)
    assert envelope["ok"] is True, envelope
    _valid(envelope["data"], STATUS_REPLY, SERVE)
    assert envelope["data"]["pid"] > 0

    again = rlxd.run("serve", "--detach")

    assert again.returncode == 1, again
    refused = _envelope(again, f"a second {SERVE}")
    assert refused["ok"] is False and refused["error"]["code"] == "already_running", refused


@covers(STATUS)
@pytest.mark.usefixtures("app_contract_env")
def test_p10_rlxd_status_json_is_the_envelope_of_the_running_rlxd(rlxd: Rlxd) -> None:  # noqa: F811 - the fixture, by name
    """1.3's line: ``.schema_version == 1 and .ok and .data.pid > 0 and .data.version ==
    $v``, $v being the binary's version, which is rlx's (1.2)."""
    pid, _brain = rlxd.start()

    said = rlxd.run("status", "--json")

    assert said.returncode == 0, said
    envelope = _envelope(said, STATUS)
    assert envelope["schema_version"] == 1 and envelope["ok"] is True, envelope
    _valid(envelope["data"], STATUS_REPLY, STATUS)
    assert envelope["data"]["pid"] == pid > 0
    # rlx's first three parts, as Cargo holds three (task #78: rlx 0.10.2.1 is rlxd 0.10.2).
    assert envelope["data"]["version"] == _version_of(rlxd) == as_rlxd_version(__version__)


@covers(STOP)
@pytest.mark.usefixtures("app_contract_env")
def test_p10_rlxd_stop_stops_it_and_status_then_says_not_running(rlxd: Rlxd) -> None:  # noqa: F811 - the fixture, by name
    pid, _brain = rlxd.start()

    stopped = rlxd.run("stop")

    assert stopped.returncode == 0, stopped
    envelope = _envelope(stopped, STOP)
    assert envelope["ok"] is True, envelope
    _valid(envelope["data"], RLXD_STOP, STOP)
    assert envelope["data"]["pid"] == pid

    after = rlxd.run("status", "--json")

    assert after.returncode == 3, after
    refused = _envelope(after, f"{STATUS} after a stop")
    assert refused["ok"] is False and refused["error"]["code"] == "not_running", refused


# --- P11: rlxd autostart on|off -------------------------------------------------------------


@holds(AUTOSTART)
def test_p11_rlxd_autostart_on_off() -> None:
    """Once board task 19 builds it on 0.10.2's service: ``rlxd autostart on|off``
    against a temp home, only where it touches no LaunchAgent, systemd unit or logon task of
    this machine, else at its dry-run. Never the machine's login items."""
    reason = _hold_reason(AUTOSTART)
    assert "#588" in reason
    pytest.skip(reason)


# --- P12: fleet ls --follow, one project and every project ---------------------------------

FLEET_LS_SCHEMA = _validator(V1 / "cli-fleet-ls.json")
EVERY_PROJECT_SCHEMA = _validator(V1 / "cli-fleet-ls-every-project.json")


@pytest.fixture
def fake_fleet(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """tests/cli_envelope_fixtures.py's fleet (a working manager, an ended coder) and a second
    project with none, as the read that writes nothing returns them (``fleet.read_fleet``), and
    a parent gone at the follower's first look, so ``--follow`` ends after its start batch."""
    from datetime import UTC, datetime

    from aisquare.cli import fleet as fleet_cli
    from aisquare.services import fleet as fleet_service
    from aisquare.services import fleet_follow
    from tests import cli_envelope_fixtures as fixtures

    first = fixtures.PROJECT
    second = first.model_copy(update={"id": "prj_02second", "codename": "birch-wren"})
    agents = {first.id: fixtures.stub_agents(), second.id: []}

    class Store:
        """What the follower's choice of projects asks the store: the sidebar's, or one's."""

        def list_projects(self, *, all: bool = False) -> list[Any]:
            return [first, second]

        def get_project(self, project_id: str) -> Any:
            return next(p for p in (first, second) if p.id == project_id)

        def ui_state(self, key: str) -> None:
            return None

    def read(choose: Any, **_: Any) -> fleet_service.FleetRead:
        projects = list(choose(Store()))
        many = fleet_service.ManyAgents({p.id: agents[p.id] for p in projects}, {})
        return fleet_service.FleetRead(projects, many, [], {}, datetime.now(UTC), None)

    monkeypatch.setattr(fleet_service, "read_fleet", read)
    monkeypatch.setattr(fleet_follow.ParentWatch, "gone", lambda self: True)
    monkeypatch.setattr(fleet_cli, "_project", lambda ref: first)
    return [first, second]


@covers(FOLLOW_EVERY)
@covers(FOLLOW_ONE)
def test_p12_fleet_ls_follow_prints_one_v1_envelope_per_line(
    fake_fleet: list[Any], rlx: Rlx
) -> None:
    """Every project's snapshot, then ``synced``; one project's snapshot: each line one v1
    envelope, valid against its schema (#91)."""
    every = rlx("--json", "--schema-version", "1", "fleet", "ls", "--all", "--every-project",
                "--follow")  # fmt: skip
    assert every.code == 0, every
    lines = [json.loads(line) for line in every.stdout.splitlines()]
    for line in lines:
        _valid(line, EVERY_PROJECT_SCHEMA, "fleet ls --every-project --follow")
    assert [line["data"]["project"]["id"] for line in lines[:2]] == [p.id for p in fake_fleet]
    assert lines[2:] == [{"schema_version": 1, "ok": True, "data": {"synced": True, "projects": 2}}]
    one = rlx("--json", "--schema-version", "1", "fleet", "ls", "--all", "--project",
              fake_fleet[0].id, "--follow")  # fmt: skip
    assert one.code == 0, one
    [line] = [json.loads(said) for said in one.stdout.splitlines()]
    _valid(line, FLEET_LS_SCHEMA, "fleet ls --project --follow")
    assert [row["agent"]["label"] for row in line["data"]["agents"]] == ["manager", "coder-auth"]


# --- P13: fleet pause <label> -------------------------------------------------------------


@covers(PAUSE_ONE)
def test_p13_fleet_pause_of_a_label_prints_the_paused_agents_receipt(
    fleet: Any,  # noqa: F811
    rlx: Rlx,
) -> None:
    """On the fleet's fake tmux (tests/test_fleet_pause_resume.py's two projects): one coder
    paused alone, its receipt as ``fleet stop <label>`` prints one, the row paused (#93)."""
    coder = next(agent for key, agent in fleet.agents.items() if key.startswith("alpha/coder"))

    paused = rlx("--json", "fleet", "pause", coder.label, "--project", fleet.alpha.id)

    assert paused.code == 0, paused
    receipt = _document(paused.stdout, "fleet pause <label>")
    assert receipt["agent"]["id"] == coder.id and receipt["agent"]["paused_at"] is not None
    assert set(receipt) == {"agent", "claims_released", "release_failed", "killed", "marked_only"}


# --- the table's own checks --------------------------------------------------------------


def _tagged(row: Row) -> set[tuple[str, str]]:
    """What a row's Tag holds for 0.10.2: every call when it starts ``needs 0.10.2``, the
    calls a ``<name>: needs 0.10.2`` part names, and the envelope when it says ``the
    envelope after A1``."""
    if row.tag.startswith("needs 0.10.2"):
        return {(call, WHOLE) for call in row.calls}
    held: set[tuple[str, str]] = set()
    for part in row.tag.split("; "):
        name, _, said = part.partition(": ")
        if said.startswith("needs 0.10.2"):
            held |= {(call, WHOLE) for call in row.calls if call.endswith(f" {name}")}
    if "the envelope after A1" in row.tag:
        held |= {(call, ENVELOPE) for call in row.calls}
    return held


def _module_tests() -> dict[str, object]:
    return {name: value for name, value in globals().items() if name.startswith("test_")}


def test_every_process_call_has_a_test_that_this_module_collects() -> None:
    """7.1's Accept: a row with no test fails the suite. Each of a process row's calls has
    one that calls it or holds it, and each registered test is one pytest collects here."""
    calls = [call for row in ROWS if row.process for call in row.calls]
    held = {call for call, _ in HOLDING}
    assert [call for call in calls if call not in COVERED and call not in held] == []
    assert sorted(set(COVERED) | held) == sorted(calls), "a test names a call 7.1 lacks"
    tests = _module_tests()
    registered = [name for names in [*COVERED.values(), *HOLDING.values()] for name in names]
    assert [name for name in registered if not callable(tests.get(name))] == []
    rows = {name for name in tests if re.match(r"test_p\d+_", name)}
    assert sorted(rows - set(registered)) == [], "a row's test no call registers"
    ids = [row.id for row in ROWS]
    assert ids == [f"P{n}" for n in range(1, 14)] + [f"R{n}" for n in range(1, 11)]


def test_the_held_set_is_7_1s_needs_0_10_2_set() -> None:
    tagged = {key for row in ROWS if row.process for key in _tagged(row)}
    assert tagged == set(HELD), "HELD must be what 7.1's tags hold, exactly"
    held = set(HELD) | set(HELD_CHECKS)
    assert set(HOLDING) == held, "a hold with no test, or the reverse"
    assert [names for names in HOLDING.values() if len(names) != 1] == []
    whole = {call for call, part in HOLDING if part == WHOLE}
    assert not whole & set(COVERED), "a call both run and held whole"
    for (call, part), reason in HELD.items():
        row = next(row for row in ROWS if call in row.calls)
        # The PRs a hold names are its row's: those its Tag names, and A1's where it says A1.
        named = set(re.findall(r"#\d+", row.tag)) | ({A1} if "A1" in row.tag else set())
        prs = set(re.findall(r"#\d+", reason))
        assert reason.startswith(NOT_BUILT) and prs and prs <= named, (call, part, reason)
        assert "board task " in reason, (call, part, reason)
    # A held check is a part of a call that runs, in a row 7.1 does not hold, and it names
    # the 0.11.0 work it waits for and its 0.10.2 PR.
    for (call, part), reason in HELD_CHECKS.items():
        assert part != WHOLE and call in COVERED and (call, part) not in tagged, (call, part)
        assert reason.startswith(NOT_BUILT) and re.search(r"#\d+", reason), (call, part, reason)
        assert "board task " in reason, (call, part, reason)


HANDOFF = REPO / "docs" / "plans" / "0.11.0-handoff.md"
BEFORE_REV_7 = "d4bf761470317b139595bb209b2f976d30af3ceafeddf5d6fc1567288e68e8d8"
"""The sha256 of the in-tree handoff's 7.1 table while it is the revision before rev 7,
whose table differs (no ``rlx daemon install`` row, other argv and tags). #577 brings
rev 7; from then on the in-tree table must be :data:`ROWS`."""


def _handoff_table(text: str) -> tuple[str, list[tuple[tuple[str, ...], str, str]]]:
    """7.1's table in the handoff: its lines as written, and each row's calls (the Call
    column's code spans), its Via and its Tag."""
    lines = text.splitlines()
    start = next(n for n, line in enumerate(lines) if line.startswith("### 7.1 "))
    table: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("|"):
            table.append(line)
        elif table:
            break
    rows = []
    for line in table[2:]:
        cells = [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line)[1:-1]]
        call, via, _serves, _item, tag = cells
        rows.append((tuple(re.findall(r"`([^`]+)`", call)), via, tag))
    return "\n".join(table), rows


def test_the_table_is_the_in_tree_handoffs() -> None:
    written, rows = _handoff_table(HANDOFF.read_text(encoding="utf-8"))
    assert len(rows) >= 10, written
    if hashlib.sha256(written.encode()).hexdigest() == BEFORE_REV_7:
        pytest.skip("the in-tree handoff is the revision before rev 7; #577 brings rev 7's 7.1")
    assert rows == [(row.calls, row.via, row.tag) for row in ROWS]
