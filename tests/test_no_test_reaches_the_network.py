"""No test reaches the network: the suite-wide guard is in force (#80).

A package-wide guard (the thirteenth): it proves the autouse that covers every test, rather than
scanning files. ``test_with_the_registry_unreadable_a_limit_still_reaches_the_worker_that_says_why``
sent made-up tokens to ``api.anthropic.com``'s usage API in every run since f2d33811 (tester
#5112). The guard (``tests/keychain_guard/rlx_network_guard.py``, installed by
``tests/conftest.py``'s ``network_guard`` and ``no_real_network``) refuses every host but this
machine in the pytest process, in every Python child that inherits the suite's environment, and
in a run-owned venv in a ``python -E`` or ``-I`` child through the suite's ``.pth``. It fails the
test that tried, naming it and the host, and the session for a refusal outside every test's
window. The files that may reach the network are listed by name (``NETWORK_FILES``).

On this machine it closes one port, the explainability proxy's (CI9): the proxy's health reads
read a developer's REAL proxy there in every run, so their tests passed or failed by what ran on
the machine. They are stubbed at one seam now (conftest's ``no_real_proxy``), and anything else
that reaches the port fails, naming it.

Every probe aims at a stand-in no packet can reach: TEST-NET-1 (``192.0.2.1``, RFC 5737) and the
``.invalid`` top-level domain (RFC 2606). A broken guard would try those, and nothing real. Each
probe writes its refusal to a log of its own (:func:`own_log`), so the run's log, where any line
fails the test, stays clean.
"""

from __future__ import annotations

import errno
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from aisquare.core import tls
from aisquare.core.config import ExplainabilitySettings
from aisquare.services import destinations
from aisquare.services import explainability as explainability_service
from tests import conftest
from tests.conftest import (
    NETWORK_FILES,
    NETWORK_GUARD_BOOT,
    PROXY_PORT_MARK,
    network_allowed,
    network_guard_pth,
    run_owns_the_venv,
)
from tests.keychain_guard import rlx_network_guard as guard
from tests.proxy_stub import healthy_proxy

ROOT = Path(__file__).resolve().parents[1]
STAND_IN = ("192.0.2.1", 9)
"""TEST-NET-1's first address, on the discard port: no route anywhere leads to it."""
STAND_IN_NAME = "rlx-tests-network-guard.invalid"
"""A name no resolver answers (RFC 2606)."""

PROBE = (
    "import socket, sys\n"
    "try:\n"
    "    socket.create_connection(('192.0.2.1', 9), timeout=1)\n"
    "except PermissionError as exc:\n"
    "    print(type(exc).__name__)\n"
    "except OSError as exc:\n"
    "    print('REACHED', type(exc).__name__)\n"
    "else:\n"
    "    print('CONNECTED')\n"
)
"""A child's attempt on the stand-in: ``NetworkRefused`` when the guard is in it."""

GUARDED = (
    "import sys\n"
    "print('guarded' if getattr(sys, '_rlx_tests_network_guard', False) else 'unguarded')\n"
)
"""Whether a child has the guard, asked without a socket."""

PROXY_CONNECT = (
    "import sys\n"
    "try:\n"
    f"    sys.audit('socket.connect', None, ('127.0.0.1', {guard.PROXY_PORT}))\n"
    "except PermissionError as exc:\n"
    "    print(type(exc).__name__)\n"
    "else:\n"
    "    print('let through')\n"
)
"""A child's connect to the proxy's port, judged and never made: the audit event alone, raised
by hand (``sys.audit``), starts no socket."""

PTH_ONLY = pytest.mark.skipif(
    not run_owns_the_venv(),
    reason="the .pth goes only into a venv the run owns (CI, or RLX_TESTS_OWN_VENV), never the "
    "shared .venv (#3690); a -E or -I child is guarded there alone",
)


@pytest.fixture
def own_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """This test's refusals go to a file of its own, for it to read (children inherit it)."""
    log = tmp_path / "network-refusals.jsonl"
    monkeypatch.setenv(guard.LOG_VAR, str(log))
    return log


def _tried(log: Path) -> list[tuple[str, str, object, str]]:
    entries, _ = guard.read_log(log)
    return [(e["event"], e["host"], e["port"], e["where"]) for e in entries]


def _child(flags: list[str], code: str, env: dict[str, str] | None = None) -> str:
    run = subprocess.run(
        [sys.executable, *flags, "-c", code], capture_output=True, text=True, env=env, timeout=60
    )
    return run.stdout.strip() or run.stderr.strip()


# --- in force ----------------------------------------------------------------------------------


def test_the_guard_is_in_force_for_every_test() -> None:
    """The hook and the wrappers are in this process, the run's log and switch are set for its
    children, and this file is no exception. The ``.pth`` is in place where the run owns the
    venv, and nowhere else."""
    assert guard.installed()
    # Only the methods the platform's socket has: Windows' has no sendmsg (reviewer #5381).
    present = [name for name in guard.WRAPPED if hasattr(socket.socket, name)]
    expected = set(guard.WRAPPED) - ({"sendmsg"} if sys.platform == "win32" else set())
    assert set(present) == expected, present
    assert all(getattr(socket.socket, name).__name__ == name for name in present)
    assert all(hasattr(getattr(socket.socket, name), "__wrapped__") for name in present)
    assert os.environ.get(guard.LOG_VAR), "the run's log, for every child"
    assert os.environ.get(guard.BOOT_VAR) == "1", "a switch, never a path"
    assert not guard.is_open(), "this file reaches no network"
    pth = network_guard_pth()
    if run_owns_the_venv():
        assert pth.read_text(encoding="utf-8") == guard.pth_line(NETWORK_GUARD_BOOT)
    else:
        assert not pth.exists(), "never in a venv the run does not own (#3690)"


def test_the_venv_is_the_runs_on_a_github_runner_or_where_named_never_the_projects(
    tmp_path: Path,
) -> None:
    """A runner GitHub hosts, or a scratch venv named by its prefix; never the project's own
    ``.venv``, whatever the environment says (reviewer #5290, minor 4)."""
    scratch, project = tmp_path / "scratch-venv", ROOT / ".venv"
    hosted = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}
    assert run_owns_the_venv(hosted, prefix=scratch)
    assert not run_owns_the_venv({"GITHUB_ACTIONS": "true"}, prefix=scratch), "exported alone"
    assert not run_owns_the_venv({**hosted, "ACT": "true"}, prefix=scratch), "act, locally"
    assert not run_owns_the_venv({**hosted, "RUNNER_ENVIRONMENT": "self-hosted"}, prefix=scratch), (
        "a self-hosted runner's interpreter outlives the job"
    )
    assert run_owns_the_venv({"RLX_TESTS_OWN_VENV": str(scratch)}, prefix=scratch)
    assert not run_owns_the_venv({"RLX_TESTS_OWN_VENV": str(tmp_path)}, prefix=scratch)
    assert not run_owns_the_venv({"RLX_TESTS_OWN_VENV": str(project)}, prefix=project)
    assert not run_owns_the_venv(hosted, prefix=project), "never the project's own .venv"
    assert not run_owns_the_venv({"CI": "true"}, prefix=scratch)
    assert not run_owns_the_venv({}, prefix=scratch)


def test_a_socket_class_without_a_method_is_wrapped_for_the_ones_it_has(own_log: Path) -> None:
    """Windows' sockets have no ``sendmsg``: the wrappers go on what exists, and installing
    raises nothing (reviewer #5290, major 1, which stopped every Windows test at import)."""

    class NoSendmsg:
        def connect(self, address: object) -> str:
            return "connected"

        def sendto(self, data: bytes, address: object) -> int:
            return len(data)

    assert guard.wrap_methods(NoSendmsg) == ["connect", "sendto"]
    assert not hasattr(NoSendmsg, "sendmsg") and not hasattr(NoSendmsg, "connect_ex")
    assert guard.wrap_methods(NoSendmsg) == [], "never twice"
    assert NoSendmsg().connect(("127.0.0.1", 9)) == "connected"
    with pytest.raises(guard.NetworkRefused):
        NoSendmsg().connect((STAND_IN_NAME, 9))
    assert _tried(own_log) == [("socket.connect", STAND_IN_NAME, 9, "before the call")]


def test_a_child_keeps_the_keychain_guard_when_the_network_guard_cannot_install(
    tmp_path: Path,
) -> None:
    """``sitecustomize`` installs the Keychain guard first, and the network guard apart from
    it: a bootstrap that fails says so on stderr and stops nothing (reviewer #5290, major 1).
    Shown with a stand-in directory whose network bootstrap raises."""
    import shutil

    from tests.conftest import KEYCHAIN_GUARD_DIR

    stand_in = tmp_path / "guard-dir"
    shutil.copytree(KEYCHAIN_GUARD_DIR, stand_in, ignore=shutil.ignore_patterns("__pycache__"))
    (stand_in / "network_guard_boot.py").write_text("raise RuntimeError('no sendmsg here')\n")
    code = (
        "import sys\n"
        "print('keychain' if 'rlx_keychain_guard' in sys.modules else 'no keychain guard')\n"
    )
    env = {**os.environ, "PYTHONPATH": str(stand_in), guard.BOOT_VAR: "0"}
    run = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60
    )
    assert run.stdout.strip() == "keychain", run.stdout + run.stderr
    assert "the network guard did not install" in run.stderr, run.stderr


def test_no_sample_matches_a_pattern_pytest_collects_by_default() -> None:
    """The samples run only when named (an explicit path is collected whatever its name): one
    called ``*_test.py`` was collected by every full run, and its reach failed the session
    (reviewer #5290, major 2)."""
    samples = sorted((ROOT / "tests" / "network_guard_samples").glob("*.py"))
    assert {path.name for path in samples} >= {
        "sample_swallows_a_refusal.py",
        "sample_reaches_outside_any_window.py",
        "sample_reads_the_proxy_port.py",
    }
    for path in samples:
        assert not (path.name.startswith("test_") or path.name.endswith("_test.py")), path.name


# --- what is refused, in this process -----------------------------------------------------------


def test_a_connection_off_this_machine_is_refused_and_named(own_log: Path) -> None:
    with pytest.raises(guard.NetworkRefused, match=r"192\.0\.2\.1:9"):
        socket.create_connection(STAND_IN, timeout=1)
    assert _tried(own_log) == [("socket.connect", "192.0.2.1", 9, "audit")]
    [entry] = guard.read_log(own_log)[0]
    assert entry["test"].startswith(
        "tests/test_no_test_reaches_the_network.py::"
        "test_a_connection_off_this_machine_is_refused_and_named"
    )


def test_a_name_looked_up_off_this_machine_is_refused(own_log: Path) -> None:
    """Resolving a name is a DNS query: refused before it is sent, however it is asked."""
    with pytest.raises(guard.NetworkRefused):
        socket.getaddrinfo(STAND_IN_NAME, 443)
    with pytest.raises(guard.NetworkRefused):
        socket.gethostbyname(STAND_IN_NAME)
    with pytest.raises(guard.NetworkRefused):
        socket.gethostbyname_ex(STAND_IN_NAME)
    assert {host for _, host, _, _ in _tried(own_log)} == {STAND_IN_NAME}


SENDS: dict[str, tuple[int, Callable[[socket.socket], object]]] = {
    "connect": (socket.SOCK_STREAM, lambda s: s.connect((STAND_IN_NAME, 9))),
    "connect_ex": (socket.SOCK_STREAM, lambda s: s.connect_ex((STAND_IN_NAME, 9))),
    "sendto": (socket.SOCK_DGRAM, lambda s: s.sendto(b"x", (STAND_IN_NAME, 9))),
    "sendto-flags": (socket.SOCK_DGRAM, lambda s: s.sendto(b"x", 0, (STAND_IN_NAME, 9))),
    "sendmsg": (  # through getattr: Windows' sockets have no sendmsg (nor its stubs)
        socket.SOCK_DGRAM,
        lambda s: getattr(s, "sendmsg")([b"x"], [], 0, (STAND_IN_NAME, 9)),  # noqa: B009
    ),
}
"""Each way a raw socket is handed a NAME, and the kind of socket it takes."""


@pytest.mark.parametrize("way", sorted(SENDS))
def test_a_name_given_to_a_socket_is_refused_before_the_call_resolves_it(
    own_log: Path, way: str
) -> None:
    """A raw socket given a NAME resolves it in C, a DNS query, before any audit event: the
    wrapped method refuses it first (reviewer #5256, minor 1)."""
    kind, send = SENDS[way]
    if way == "sendmsg" and not hasattr(socket.socket, "sendmsg"):
        pytest.skip("this platform's sockets have no sendmsg")
    with socket.socket(socket.AF_INET, kind) as sock, pytest.raises(guard.NetworkRefused):
        send(sock)
    event = "socket.sendto" if way.startswith("sendto") else f"socket.{way}"
    assert _tried(own_log) == [(event, STAND_IN_NAME, 9, "before the call")]


def test_a_tls_socket_given_a_name_is_refused_before_the_call(own_log: Path) -> None:
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2  # SH3 (CodeQL #32): never an older TLS
    wrapped = context.wrap_socket(socket.socket(), server_hostname=STAND_IN_NAME)
    with wrapped, pytest.raises(guard.NetworkRefused):
        wrapped.connect((STAND_IN_NAME, 443))
    assert _tried(own_log) == [("socket.connect", STAND_IN_NAME, 443, "before the call")]


def test_a_refusal_the_product_swallows_is_still_logged(own_log: Path) -> None:
    """urllib turns the refusal into a ``URLError``, which the product may catch: the line in
    the log is what fails the test (:func:`test_a_swallowed_refusal_fails_the_test_that_made_it`
    runs one)."""
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(f"http://{STAND_IN[0]}:{STAND_IN[1]}/", timeout=1)
    entries, _ = guard.read_log(own_log)
    assert [(e["event"], e["host"]) for e in entries] == [("socket.connect", "192.0.2.1")]
    said = guard.failure("tests/x.py::test_y", entries)
    assert said.startswith("tests/x.py::test_y reached for the network: socket.connect 192.0.2.1:9")
    assert "claude_accounts.http_get" in said, "it says where to stub"


def test_this_machine_is_let_through(own_log: Path) -> None:
    """A server of the test's own, on loopback, by address and by ``localhost``."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        for host in ("127.0.0.1", "localhost"):
            with socket.create_connection((host, port), timeout=5):
                pass
    if socket.has_ipv6:
        with socket.create_server(("::1", 0), family=socket.AF_INET6) as server:
            socket.create_connection(("::1", server.getsockname()[1]), timeout=5).close()
    assert socket.getaddrinfo("localhost", None)
    assert _tried(own_log) == []


# --- children ------------------------------------------------------------------------------------


def test_a_child_on_pythonpath_is_refused_through_sitecustomize(own_log: Path) -> None:
    """With the ``.pth``'s switch off, a child gets the guard from the Keychain guard's
    ``sitecustomize`` alone: the route a Python child of another interpreter takes (tester
    #5258, mutant G6)."""
    env = {**os.environ, guard.BOOT_VAR: "0"}
    assert _child([], PROBE, env) == "NetworkRefused"
    entries, _ = guard.read_log(own_log)
    assert [(e["event"], e["host"], e["port"]) for e in entries] == [
        ("socket.connect", "192.0.2.1", 9)
    ]
    assert entries[0]["pid"] != os.getpid() and "test_a_child_on_pythonpath" in entries[0]["test"]


@PTH_ONLY
@pytest.mark.parametrize("flags", [["-E"], ["-I"], ["-E", "-P"]], ids=str)
def test_a_child_that_skips_pythonpath_is_refused_through_the_pth(
    own_log: Path, flags: list[str]
) -> None:
    """``-E`` and ``-I`` skip ``PYTHONPATH`` (every ``aisquare`` child ``core.selfcli`` starts is
    ``-E -P``): the ``.pth`` guards them, in a venv the run owns."""
    assert _child(flags, PROBE) == "NetworkRefused"
    entries, _ = guard.read_log(own_log)
    assert [(e["event"], e["host"]) for e in entries] == [("socket.connect", "192.0.2.1")]


def test_the_pth_runs_its_own_file_alone_and_only_when_switched_on(tmp_path: Path) -> None:
    """The line runs the bootstrap at its literal path while the switch is ``1``. A variable
    naming another file runs nothing (reviewer #5256, minor 2): checked by the line itself, and
    in a ``-E`` child, where the run owns the venv and the ``.pth`` is in place."""
    line = guard.pth_line(NETWORK_GUARD_BOOT)
    assert line.startswith("import os; ") and line.endswith("\n") and line.count("\n") == 1
    assert repr(NETWORK_GUARD_BOOT) in line and "== '1'" in line
    elsewhere = tmp_path / "elsewhere.py"
    mark = tmp_path / "ran"
    elsewhere.write_text(f"open({str(mark)!r}, 'w').close()\n", encoding="utf-8")
    env = {**os.environ, guard.BOOT_VAR: str(elsewhere)}
    assert _child(["-E"], GUARDED, env) == "unguarded"
    assert not mark.exists(), "the .pth ran a file the environment named"
    off = {k: v for k, v in os.environ.items() if k != guard.BOOT_VAR}
    assert _child(["-E"], GUARDED, off) == "unguarded"
    if run_owns_the_venv():
        assert _child(["-E"], GUARDED) == "guarded"


@pytest.fixture
def placing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where :func:`tests.conftest._place_network_guard_pth` puts the ``.pth`` in this test: a
    scratch ``site-packages`` the run owns, never the interpreter's."""
    site = tmp_path / "site-packages"
    site.mkdir()
    pth = site / guard.PTH_NAME
    monkeypatch.setattr(conftest, "network_guard_pth", lambda: pth)
    monkeypatch.setattr(conftest, "run_owns_the_venv", lambda: True)
    return pth


def _refused(
    pth: Path,
    monkeypatch: pytest.MonkeyPatch,
    sibling: str | None,
    error: OSError | None = None,
) -> None:
    """Windows' answer to a rename over a file another process has open (#6644): ``WinError 5``,
    or ``error``. ``sibling`` is what another worker placed at the ``.pth`` just before, if
    anything."""
    real = os.replace

    def replace(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        if Path(target) != pth:
            real(source, target)
            return
        if sibling is not None:
            pth.write_text(sibling, encoding="utf-8")
        raise error if error is not None else PermissionError(13, "Access is denied")

    monkeypatch.setattr(os, "replace", replace)


def test_a_worker_refused_the_pth_goes_on_when_another_placed_it_whole(
    placing: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """xdist's workers race to place the ``.pth``, and Windows refuses a replace while another
    process has it open: a whole shard errored in setup (#6644, #6671). The line in place by
    then is the run's, so setup goes on, and the refused worker's staged copy is gone."""
    line = guard.pth_line(NETWORK_GUARD_BOOT)
    _refused(placing, monkeypatch, sibling=line)
    conftest._place_network_guard_pth()
    assert placing.read_text(encoding="utf-8") == line
    assert sorted(path.name for path in placing.parent.iterdir()) == [guard.PTH_NAME]


def test_a_worker_refused_with_no_pth_there_yet_tries_again(
    placing: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal is no word on the ``.pth``: a sibling's rename still under way leaves nothing to
    read. Looked for once, the line was not there, and 2240 tests of one worker errored (WG1)."""
    real = os.replace
    tried: list[str | os.PathLike[str]] = []

    def replace(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        if Path(target) == placing:
            tried.append(target)
            if len(tried) == 1:
                raise PermissionError(13, "Access is denied")
        real(source, target)

    monkeypatch.setattr(os, "replace", replace)
    conftest._place_network_guard_pth()
    assert placing.read_text(encoding="utf-8") == guard.pth_line(NETWORK_GUARD_BOOT)
    assert len(tried) == 2
    assert sorted(path.name for path in placing.parent.iterdir()) == [guard.PTH_NAME]


WORKERS = 4


def _wait_for(marks: Path, pattern: str, count: int) -> None:
    until = time.monotonic() + 60
    while len(list(marks.glob(pattern))) < count:
        assert time.monotonic() < until, f"{count} {pattern} never came"
        time.sleep(0.001)


def _refuse_as_windows_does(pth: Path, marks: Path, me: str) -> None:
    """In this process, what Windows does to a worker while a sibling's rename over ``pth`` is
    under way: its own is refused, and so is a read. The rename lasts until every sibling has
    been refused both, so each of them meets it."""
    replace, read_text = os.replace, Path.read_text
    renaming = marks / "renaming"
    refused: list[bool] = []

    def replacing(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        if Path(target) != pth:
            replace(source, target)
            return
        try:
            renaming.mkdir()
        except FileExistsError:
            refused.append(True)
            raise PermissionError(13, "Access is denied") from None
        try:
            _wait_for(marks, "refused-*", WORKERS - 1)
            replace(source, target)
        finally:
            renaming.rmdir()

    def reading(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == pth and renaming.exists():
            if refused:
                (marks / f"refused-{me}").touch()
            raise PermissionError(13, "Permission denied")
        return read_text(path, *args, **kwargs)

    setattr(os, "replace", replacing)  # noqa: B010 - this process is the test's own child
    setattr(Path, "read_text", reading)  # noqa: B010


def _place_beside_the_others(root: str, me: str) -> None:
    """One worker of :func:`test_workers_that_place_the_pth_at_once_all_go_on`, in a process of
    its own: in each round's folder it places the ``.pth`` as the other workers do."""
    for race in sorted(Path(root).iterdir()):
        pth = race / "site-packages" / guard.PTH_NAME
        setattr(conftest, "network_guard_pth", lambda pth=pth: pth)  # noqa: B010
        setattr(conftest, "run_owns_the_venv", lambda: True)  # noqa: B010
        if sys.platform != "win32":
            _refuse_as_windows_does(pth, race, me)
        (race / f"ready-{me}").touch()
        _wait_for(race, "ready-*", WORKERS)
        conftest._place_network_guard_pth()


def test_workers_that_place_the_pth_at_once_all_go_on(tmp_path: Path) -> None:
    """xdist's workers, each a process: whichever of them Windows refuses, none fails and the line
    is there, whole (WG1). On Windows the refusals are its own, over many rounds; elsewhere a
    rename is never refused, so each process is refused as Windows would (one round)."""
    races = tmp_path / "races"
    for number in range(25 if sys.platform == "win32" else 1):
        (races / f"{number:02}" / "site-packages").mkdir(parents=True)
    code = f"import sys; from {__name__} import _place_beside_the_others as p; p(*sys.argv[1:])"
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(races), str(me)],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        for me in range(WORKERS)
    ]  # fmt: skip
    try:
        said = [worker.communicate(timeout=120)[0] for worker in workers]
    finally:
        for worker in workers:
            worker.kill()
            worker.wait()
    assert [(worker.returncode, text) for worker, text in zip(workers, said, strict=True)] == (
        [(0, "")] * WORKERS
    )
    for race in races.iterdir():
        placed = race / "site-packages" / guard.PTH_NAME
        assert placed.read_text(encoding="utf-8") == _LINE


_LINE = guard.pth_line(NETWORK_GUARD_BOOT)
#: What a ``.pth`` may hold that is not exactly this run's line. Each still fails the run: the
#: line is whole or it is not the line (review of #746, minor 1).
_NOT_THE_LINE = {
    "an-older-run": "import os; print('an older run')\n",
    "the-line-then-another": _LINE + "import os\n",
    "the-line-without-its-newline": _LINE.rstrip("\n"),
    "empty": "",
    "another-boots-line": guard.pth_line(str(Path(NETWORK_GUARD_BOOT).with_name("other_boot.py"))),
}


@pytest.mark.parametrize(
    ("found", "already"),
    [
        pytest.param(None, True, id="missing"),
        *(
            pytest.param(content, already, id=f"{name}-{'already' if already else 'by-a-sibling'}")
            for name, content in _NOT_THE_LINE.items()
            for already in (True, False)
        ),
    ],
)
def test_a_refused_pth_that_is_missing_or_wrong_still_fails_the_run(
    found: str | None, already: bool, placing: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tolerated only when the line is in place, whole: a ``.pth`` missing, or holding anything
    else, would leave a ``-E`` child unguarded, so a refusal that lasts still stands. Found there
    already (the first read), or placed by a sibling just before the refusal (the read after it).
    The staged copy goes all the same."""
    if found is not None and already:
        placing.write_text(found, encoding="utf-8")
    _refused(placing, monkeypatch, sibling=None if already else found)
    monkeypatch.setattr(conftest, "_PTH_REFUSED_FOR", 0.1)
    with pytest.raises(PermissionError):
        conftest._place_network_guard_pth()
    assert sorted(path.name for path in placing.parent.iterdir()) == (
        [] if found is None else [guard.PTH_NAME]
    )
    if found is not None:
        assert placing.read_text(encoding="utf-8") == found


def test_a_replace_that_fails_otherwise_still_fails_and_leaves_no_staged_copy(
    placing: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not a refusal (a disk that failed, a volume gone): the run fails as it always did, and the
    staged copy goes too (review of #746, nit 3)."""
    _refused(placing, monkeypatch, sibling=None, error=OSError(errno.EIO, "I/O error"))
    with pytest.raises(OSError) as failure:
        conftest._place_network_guard_pth()
    assert failure.value.errno == errno.EIO
    assert list(placing.parent.iterdir()) == []


# --- the run's own failures ----------------------------------------------------------------------


def _session(sample: str) -> subprocess.CompletedProcess[str]:
    """A pytest of this suite on one of ``tests/network_guard_samples``, which the suite never
    collects itself (``sample_*``)."""
    return subprocess.run(
        [
            sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q",
            f"tests/network_guard_samples/{sample}.py",
        ],
        cwd=ROOT, capture_output=True, text=True, timeout=300, check=False,
    )  # fmt: skip


def test_a_swallowed_refusal_fails_the_test_that_made_it() -> None:
    """The #5112 shape: a product that catches the refusal (``URLError``) and lets the test
    pass. ``no_real_network`` reads the log at teardown and fails the test anyway, naming it and
    the host (tester #5258, mutant G5)."""
    run = _session("sample_swallows_a_refusal")
    said = run.stdout + run.stderr
    assert run.returncode != 0, said
    assert (
        "sample_swallows_a_refusal.py::test_swallows_a_refusal reached for the network: "
        "socket.connect 192.0.2.1:9"
    ) in said, said


def test_a_refusal_outside_every_tests_window_fails_the_session() -> None:
    """A module fixture reached before its test's window opened: the session's end fails on it
    (reviewer #5256, minor 5)."""
    run = _session("sample_reaches_outside_any_window")
    said = run.stdout + run.stderr
    assert run.returncode != 0, said
    assert "the network was reached outside every test's window: socket.connect 192.0.2.1:9" in said
    assert "test_uses_a_module_fixture_that_reached (setup)" in said, said


def test_a_read_of_the_proxy_port_past_its_seam_fails_the_test_and_names_the_seam() -> None:
    """CI9: a read of the proxy's port the stub does not catch (raw ``urllib``, swallowed as
    ``probe_proxy`` swallows it) fails the test that made it, naming the port and where to stub
    it. Refused at the connect's audit event, before the call: a real proxy there is never read."""
    run = _session("sample_reads_the_proxy_port")
    said = run.stdout + run.stderr
    assert run.returncode != 0, said
    assert (
        "sample_reads_the_proxy_port.py::test_reads_the_proxy_port reached for the network: "
        f"socket.connect 127.0.0.1:{guard.PROXY_PORT}"
    ) in said, said
    assert "services.explainability.urlopen" in said, said


# --- who may reach the network --------------------------------------------------------------------


def test_the_network_opens_for_the_listed_files_alone(
    own_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """By exact file name, as ``real_home`` is (#54): the native suites, which drive the real
    Claude Code and Codex, and the opt-in real-account e2e. A new native file is let in on
    purpose, never by a prefix (reviewer #5256, minor 4). Lifted, the hook lets the stand-in
    by; judged without a socket, so nothing is sent either way."""
    assert all((ROOT / "tests" / name).is_file() for name in NETWORK_FILES), NETWORK_FILES
    for name in NETWORK_FILES:
        assert network_allowed(name), name
    for name in (
        "test_claude_native_new.py",
        "test_codex_native2.py",
        "test_usage_aware_accounts.py",
        "test_no_test_reaches_the_network.py",
    ):
        assert not network_allowed(name), name
    event, args = "socket.connect", (None, STAND_IN)
    with pytest.raises(guard.NetworkRefused):
        guard._hook(event, args)
    monkeypatch.setenv(guard.OPEN_VAR, "1")
    guard._hook(event, args)  # lifted: no refusal
    assert len(_tried(own_log)) == 1


OPENERS = frozenset(
    {
        "tests/conftest.py",
        "tests/test_no_test_reaches_the_network.py",
        "tests/keychain_guard/rlx_network_guard.py",
        "tests/keychain_guard/network_guard_boot.py",
        "tests/keychain_guard/sitecustomize.py",
    }
)
"""The files that may name the guard's switches or reach into the guard at all."""
_OPENING = re.compile(r"RLX_TESTS_NETWORK|rlx_network_guard")
"""The switches by name, and the guard's module, which patching ``is_open`` has to import. The
bootstrap's file name lifts nothing (the Keychain guard's pin names it as a path)."""


def test_nothing_but_conftest_and_the_guards_own_files_can_lift_it() -> None:
    """Any test could ``setenv`` the open switch or patch ``is_open`` and reach the network
    unnamed (reviewer #5256, minor 4): only conftest, which decides by :data:`NETWORK_FILES`, and
    the guard's own files name them, across the whole tree."""
    naming = sorted(
        path.relative_to(ROOT).as_posix()
        for base in ("src", "tests")
        for path in (ROOT / base).rglob("*.py")
        if _OPENING.search(path.read_text(encoding="utf-8", errors="replace"))
    )
    assert sorted(set(naming) - OPENERS) == []
    assert "tests/conftest.py" in naming


def test_what_the_guard_cannot_see_is_named() -> None:
    """Windows' asyncio proactor, ``python -S``, a scrubbed environment, a child that is not
    Python, a venv the run does not own (reviewer #5256, minor 3 and FYI)."""
    said = " ".join(guard.KNOWN_LIMITS)
    for limit in ("proactor", "python -S", "scrubbed", "not Python", "does not own the venv"):
        assert limit in said, limit


# --- what is judged ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("event", "args", "reached"),
    [
        ("socket.connect", (None, "/tmp/rlx.sock"), None),
        ("socket.connect", (None, ("127.0.0.1", 80)), None),
        ("socket.connect", (None, ("127.8.9.10", 80)), None),
        ("socket.connect", (None, ("::1", 80, 0, 0)), None),
        ("socket.connect", (None, ("::ffff:127.0.0.1", 80, 0, 0)), None),
        ("socket.connect", (None, ("localhost", 80)), None),
        ("socket.connect", (None, ("0.0.0.0", 80)), ("0.0.0.0", 80)),
        ("socket.connect", (None, ("app.localhost", 80)), ("app.localhost", 80)),
        ("socket.connect", (None, ("192.0.2.1", 9)), ("192.0.2.1", 9)),
        ("socket.connect", (None, ("::ffff:192.0.2.1", 9, 0, 0)), ("::ffff:192.0.2.1", 9)),
        ("socket.connect", (None, ("10.0.0.1", 443)), ("10.0.0.1", 443)),
        ("socket.connect", (None, ("2001:db8::1", 443, 0, 0)), ("2001:db8::1", 443)),
        ("socket.connect", (None, (STAND_IN_NAME, 443)), (STAND_IN_NAME, 443)),
        ("socket.getaddrinfo", ("localhost", 80, 0, 0, 0), None),
        ("socket.getaddrinfo", (None, 80, 0, 0, 0), None),
        ("socket.getaddrinfo", ("192.0.2.1", 9, 0, 0, 0), None),
        ("socket.getaddrinfo", (STAND_IN_NAME, 443, 0, 0, 0), (STAND_IN_NAME, 443)),
        ("socket.getaddrinfo", (STAND_IN_NAME.encode(), 443, 0, 0, 0), (STAND_IN_NAME, 443)),
        ("socket.gethostbyname", (STAND_IN_NAME,), (STAND_IN_NAME, None)),
        ("socket.gethostbyaddr", ("192.0.2.1",), ("192.0.2.1", None)),
        ("socket.gethostbyaddr", ("127.0.0.1",), None),
        ("socket.getnameinfo", (("192.0.2.1", 9), 0), ("192.0.2.1", None)),
        ("socket.sendto", (None, ("192.0.2.1", 53)), ("192.0.2.1", 53)),
        ("socket.sendto", (None, ("127.0.0.1", 53)), None),
        ("socket.sendmsg", (None, None), None),
        ("socket.connect", (None, ("127.0.0.1", 9090)), ("127.0.0.1", 9090)),
        ("socket.connect", (None, ("127.8.9.10", 9090)), ("127.8.9.10", 9090)),
        ("socket.connect", (None, ("localhost", 9090)), ("localhost", 9090)),
        ("socket.connect", (None, ("::1", 9090, 0, 0)), ("::1", 9090)),
        ("socket.connect", (None, ("::ffff:127.0.0.1", 9090, 0, 0)), ("::ffff:127.0.0.1", 9090)),
        ("socket.sendto", (None, ("127.0.0.1", 9090)), ("127.0.0.1", 9090)),
        ("socket.connect", (None, ("127.0.0.1", 9091)), None),
        ("socket.getaddrinfo", ("localhost", 9090, 0, 0, 0), None),
        ("socket.bind", (None, ("192.0.2.1", 9)), None),
        ("open", ("/etc/hosts", "r", 0), None),
    ],
    ids=lambda value: str(value)[:40],
)
def test_each_way_out_is_judged(event: str, args: tuple[object, ...], reached: object) -> None:
    """``refusal`` alone: it starts nothing and sends nothing. Only a literal loopback address
    and the plain name ``localhost`` are this machine (reviewer #5256, minor 1), and on it the
    proxy's port is closed (CI9); looking ``localhost`` up sends nothing, whatever the port."""
    assert guard.refusal(event, args) == reached


@pytest.mark.parametrize(
    ("address", "refused"),
    [
        ((STAND_IN_NAME, 9), (STAND_IN_NAME, 9)),
        ((STAND_IN_NAME.encode(), 9), (STAND_IN_NAME, 9)),
        (("app.localhost", 9), ("app.localhost", 9)),
        (("localhost", 9), None),
        (("192.0.2.1", 9), None),
        (("[2001:db8::1]", 9), None),
        ("/tmp/rlx.sock", None),
        (None, None),
    ],
    ids=str,
)
def test_a_name_is_what_a_wrapped_method_refuses(address: object, refused: object) -> None:
    """``named`` alone: an IP literal goes to the C call, whose audit event judges it."""
    assert guard.named(address) == refused


# --- the explainability proxy's port on this machine (CI9) ---------------------------------------


def test_the_port_the_guard_closes_is_the_proxy_port_rlx_ships() -> None:
    """``explainability.proxy_url``'s default and the ``local`` destination's: a moved default
    fails here, not as reads of a developer's real proxy."""
    shipped = {
        ExplainabilitySettings().proxy_url,
        *(env.proxy_url for env in destinations.ENVIRONMENTS if env.name == "local"),
    }
    assert len(shipped) == 1, shipped
    [url] = shipped
    assert url is not None
    assert urlsplit(url).port == guard.PROXY_PORT == 9090, url
    assert guard.local(urlsplit(url).hostname), url


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_the_proxy_port_on_this_machine_is_refused_and_names_its_seam(
    own_log: Path, host: str
) -> None:
    """Judged by the hook, without a socket: nothing is sent either way."""
    address = (host, guard.PROXY_PORT, 0, 0) if ":" in host else (host, guard.PROXY_PORT)
    with pytest.raises(guard.NetworkRefused) as refused:
        guard._hook("socket.connect", (None, address))
    said = str(refused.value)
    assert f"refused socket.connect to {host}:{guard.PROXY_PORT} in tests/" in said, said
    assert "services.explainability.urlopen" in said, "it names the seam"
    assert "healthy_proxy" in said and "@pytest.mark.proxy_port" in said, said
    assert "claude_accounts.http_get" not in said, "the advice for a host off this machine"
    entries, _ = guard.read_log(own_log)
    assert _tried(own_log) == [("socket.connect", host, guard.PROXY_PORT, "audit")]
    failed = guard.failure("tests/x.py::test_y", entries)
    assert failed.startswith(
        f"tests/x.py::test_y reached for the network: socket.connect {host}:{guard.PROXY_PORT}"
    ), failed
    assert "services.explainability.urlopen" in failed, failed
    assert "claude_accounts.http_get" not in failed, failed


def test_a_run_s_failure_gives_each_advice_its_refusals_call_for() -> None:
    proxy = {"event": "socket.connect", "host": "127.0.0.1", "port": guard.PROXY_PORT}
    off = {"event": "socket.connect", "host": "192.0.2.1", "port": 9}
    for say in (lambda e: guard.failure("t.py::t", e), guard.outside):
        assert guard.ADVICE in say([off]) and guard.PROXY_ADVICE not in say([off])
        assert guard.PROXY_ADVICE in say([proxy]) and guard.ADVICE not in say([proxy])
        assert guard.ADVICE in say([off, proxy]) and guard.PROXY_ADVICE in say([off, proxy])


def test_a_child_is_refused_the_proxy_port_as_this_process_is(own_log: Path) -> None:
    """A child inherits no lift: the guard in it (``sitecustomize``) closes the port too."""
    assert guard.PROXY_PORT_OPEN_VAR not in os.environ
    assert _child([], PROXY_CONNECT) == "NetworkRefused"
    assert _tried(own_log) == [("socket.connect", "127.0.0.1", guard.PROXY_PORT, "audit")]


def test_a_test_that_may_reach_the_network_is_still_refused_the_proxy_port_and_its_child_too(
    own_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``NETWORK_FILES`` test opens the network for itself and its children
    (:data:`~guard.OPEN_VAR`), and the proxy's port stays closed for both: the open network
    was let through ahead of the port rule (CI9b n1, #7965). The ``proxy_port`` mark alone
    lifts it. Judged without a socket: nothing is sent either way."""
    monkeypatch.setenv(guard.OPEN_VAR, "1")
    assert guard.PROXY_PORT_OPEN_VAR not in os.environ
    guard._hook("socket.connect", (None, STAND_IN))  # off this machine: the network is open
    with pytest.raises(guard.NetworkRefused):
        guard._hook("socket.connect", (None, ("127.0.0.1", guard.PROXY_PORT)))
    assert _child([], PROXY_CONNECT) == "NetworkRefused"
    refused = ("socket.connect", "127.0.0.1", guard.PROXY_PORT, "audit")
    assert _tried(own_log) == [refused, refused]

    monkeypatch.setenv(guard.PROXY_PORT_OPEN_VAR, "1")
    guard._hook("socket.connect", (None, ("127.0.0.1", guard.PROXY_PORT)))  # lifted
    assert _child([], PROXY_CONNECT) == "let through"
    assert _tried(own_log) == [refused, refused]


def test_the_proxy_port_rule_is_lifted_by_its_switch_alone() -> None:
    assert guard.proxy_port_closed(guard.PROXY_PORT, {})
    assert guard.proxy_port_closed(guard.PROXY_PORT, {guard.PROXY_PORT_OPEN_VAR: "0"})
    assert not guard.proxy_port_closed(guard.PROXY_PORT, {guard.PROXY_PORT_OPEN_VAR: "1"})
    assert not guard.proxy_port_closed(guard.PROXY_PORT + 1, {})
    assert not guard.proxy_port_closed(None, {})


@pytest.mark.proxy_port
def test_a_test_marked_proxy_port_may_reach_the_port_and_so_may_its_children(
    own_log: Path,
) -> None:
    """The opt-in, for a test that serves its own stand-in there: the port is let through, here
    and in a child, and the health read is the real one. Judged without a socket."""
    assert os.environ[guard.PROXY_PORT_OPEN_VAR] == "1"
    assert vars(explainability_service)["urlopen"] is tls.urlopen, "the read is not stubbed"
    guard._hook("socket.connect", (None, ("127.0.0.1", guard.PROXY_PORT)))  # lifted: no refusal
    assert _child([], PROXY_CONNECT) == "let through"
    assert _tried(own_log) == []


PROXY_PORT_FILES = frozenset({"tests/test_no_test_reaches_the_network.py"})
"""The test files that may mark a test ``proxy_port``, by name, as ``NETWORK_FILES`` are: this
one, for the opt-in's own test. A file that serves a stand-in on the proxy's port is added here."""
_MARKING = re.compile(
    r"mark\.proxy_port\b"
    r"|PROXY_PORT_MARK"
    r"|(?:add_marker|Mark)\(\s*[\"']proxy_port[\"']"
    r"|getattr\(\s*(?:pytest\.)?mark\s*,\s*[\"']proxy_port[\"']"
)
"""What marks a test ``proxy_port``: the mark by attribute (``@pytest.mark.proxy_port``, a
``pytestmark``, a ``marks=``), conftest's name for it, or its name handed to pytest's own marking
(``add_marker``, ``pytest.Mark``, ``getattr(pytest.mark, …)``). Never the bare word: a string
``"proxy_port"`` in src is a setting's or a field's name, not a mark (CI9b n2, #7965)."""


def test_the_proxy_port_opens_for_the_listed_files_alone() -> None:
    marking = sorted(
        path.relative_to(ROOT).as_posix()
        for base in ("src", "tests")
        for path in (ROOT / base).rglob("*.py")
        if _MARKING.search(path.read_text(encoding="utf-8", errors="replace"))
    )
    deciding = {"tests/conftest.py", "tests/keychain_guard/rlx_network_guard.py"}  # its advice
    assert sorted(set(marking) - PROXY_PORT_FILES - deciding) == []
    assert conftest.PROXY_PORT_MARK == PROXY_PORT_MARK == "proxy_port"


@pytest.mark.parametrize(
    ("line", "marks"),
    [
        pytest.param("@pytest.mark.proxy_port", True, id="decorator"),
        pytest.param("pytestmark = [pytest.mark.proxy_port]", True, id="pytestmark"),
        pytest.param("pytest.param(1, marks=pytest.mark.proxy_port)", True, id="marks"),
        pytest.param("request.node.add_marker('proxy_port')", True, id="add_marker"),
        pytest.param('getattr(pytest.mark, "proxy_port")', True, id="getattr"),
        pytest.param('pytest.Mark("proxy_port", (), {})', True, id="Mark"),
        pytest.param("from tests.conftest import PROXY_PORT_MARK", True, id="conftest-s-name"),
        pytest.param('settings = {"proxy_port": 9090}', False, id="a-setting-s-key"),
        pytest.param('config.get("proxy_port")', False, id="a-setting-read"),
        pytest.param("proxy_port = urlsplit(url).port", False, id="a-variable"),
    ],
)
def test_a_mark_is_what_marks_a_test_proxy_port_and_the_bare_word_is_not(
    line: str, marks: bool
) -> None:
    """What :func:`test_the_proxy_port_opens_for_the_listed_files_alone` lists a file for
    (CI9b n2): a src setting named ``proxy_port`` would have been listed as a mark."""
    assert bool(_MARKING.search(line)) is marks, line


def test_the_proxy_s_health_read_answers_as_a_port_nothing_listens_on(own_log: Path) -> None:
    """``probe_proxy`` on the shipped default opens no socket in a test (conftest's
    ``no_real_proxy``) and says, word for word, what a port of this machine nothing listens on
    says, read for real: as on a CI runner with no proxy, whatever runs on this one."""
    with socket.socket() as freed:  # an ephemeral port, let go: nothing listens there
        freed.bind(("127.0.0.1", 0))
        port = freed.getsockname()[1]
    real = explainability_service.probe_proxy(f"http://127.0.0.1:{port}", timeout=10)
    stubbed = explainability_service.probe_proxy(f"http://127.0.0.1:{guard.PROXY_PORT}")
    assert "refused" in real.reason.lower(), real
    assert stubbed == explainability_service.ProxyProbe(
        False, real.reason.replace(f":{port}/", f":{guard.PROXY_PORT}/")
    )
    for url in ("http://localhost:9090", "http://[::1]:9090/"):
        assert not explainability_service.probe_proxy(url).healthy
    assert _tried(own_log) == []


def test_a_stand_in_on_an_ephemeral_port_is_read_for_real(own_log: Path) -> None:
    """The stub answers for the proxy's port alone: ``tests/proxy_stub.py``'s stand-in is the
    way to test a healthy proxy, and it is read."""
    with healthy_proxy() as url:
        assert urlsplit(url).port != guard.PROXY_PORT
        assert explainability_service.probe_proxy(url) == explainability_service.ProxyProbe(
            True, "proxy healthy"
        )
    assert _tried(own_log) == []
