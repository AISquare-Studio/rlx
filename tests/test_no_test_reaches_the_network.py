"""No test reaches the network: the suite-wide guard is in force (#80).

A package-wide guard (the thirteenth): it proves the autouse that covers every test, rather than
scanning files. ``test_with_the_registry_unreadable_a_limit_still_reaches_the_worker_that_says_why``
sent made-up tokens to ``api.anthropic.com``'s usage API in every run since f2d33811 (tester
#5112). The guard (``tests/keychain_guard/rlx_network_guard.py``, installed by
``tests/conftest.py``'s ``network_guard`` and ``no_real_network``) refuses every host but this
machine in the pytest process, in every Python child that inherits the suite's environment, and
in a ``python -E`` or ``-I`` child through the suite's ``.pth``. It fails the test that tried,
naming it and the host. The native suites and the opt-in e2e are let through (``NETWORK_FILES``).

Every probe aims at a stand-in no packet can reach: TEST-NET-1 (``192.0.2.1``, RFC 5737) and the
``.invalid`` top-level domain (RFC 2606). A broken guard would try those, and nothing real. Each
probe writes its refusal to a log of its own (:func:`own_log`), so the run's log, where any line
fails the test, stays clean.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from tests.conftest import NETWORK_GUARD_BOOT, network_allowed, network_guard_pth
from tests.keychain_guard import rlx_network_guard as guard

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

UNGUARDED = (
    "import sys\n"
    "print('guarded' if getattr(sys, '_rlx_tests_network_guard', False) else 'unguarded')\n"
)
"""Whether a child has the guard, asked without a socket."""


@pytest.fixture
def own_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """This test's refusals go to a file of its own, for it to read (children inherit it)."""
    log = tmp_path / "network-refusals.jsonl"
    monkeypatch.setenv(guard.LOG_VAR, str(log))
    return log


def _tried(log: Path) -> list[tuple[str, str, object]]:
    entries, _ = guard.read_log(log)
    return [(entry["event"], entry["host"], entry["port"]) for entry in entries]


def test_the_guard_is_in_force_for_every_test() -> None:
    """The hook is in this process, the run's log and bootstrap are named for its children,
    the ``.pth`` that reaches a ``-E`` child is in place, and this file is no exception."""
    assert guard.installed()
    assert os.environ.get(guard.LOG_VAR), "the run's log, for every child"
    assert os.environ.get(guard.BOOT_VAR) == NETWORK_GUARD_BOOT
    assert not guard.is_open(), "this file reaches no network"
    assert network_guard_pth().read_text(encoding="utf-8") == guard.PTH_LINE


def test_a_connection_off_this_machine_is_refused_and_named(own_log: Path) -> None:
    with pytest.raises(guard.NetworkRefused, match=r"192\.0\.2\.1:9"):
        socket.create_connection(STAND_IN, timeout=1)
    assert _tried(own_log) == [("socket.connect", "192.0.2.1", 9)]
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
    assert [event for event, _, _ in _tried(own_log)] == [
        "socket.getaddrinfo",
        "socket.gethostbyname",
    ]
    assert {host for _, host, _ in _tried(own_log)} == {STAND_IN_NAME}


def test_a_refusal_the_product_swallows_still_fails_its_test(own_log: Path) -> None:
    """urllib turns the refusal into a ``URLError``, which the product may catch: the line in
    the log is what fails the test (conftest's ``no_real_network`` reads the run's)."""
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(f"http://{STAND_IN[0]}:{STAND_IN[1]}/", timeout=1)
    entries, _ = guard.read_log(own_log)
    assert [(e["event"], e["host"]) for e in entries] == [("socket.connect", "192.0.2.1")]
    said = guard.failure("tests/x.py::test_y", entries)
    assert said.startswith("tests/x.py::test_y reached for the network: socket.connect 192.0.2.1:9")
    assert "claude_accounts._http_get" in said, "it says where to stub"


def test_this_machine_is_let_through(own_log: Path) -> None:
    """A server of the test's own, on loopback, by address and by ``localhost``."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        for host in ("127.0.0.1", "localhost"):
            with socket.create_connection((host, port), timeout=5):
                pass
    assert socket.getaddrinfo("localhost", None)
    assert _tried(own_log) == []


@pytest.mark.parametrize("flags", [[], ["-E"], ["-I"], ["-E", "-P"]], ids=str)
def test_a_child_is_refused_however_it_is_started(own_log: Path, flags: list[str]) -> None:
    """Through ``sitecustomize`` on ``PYTHONPATH``, or, for a ``-E`` or ``-I`` child, which
    skips ``PYTHONPATH`` (every ``aisquare`` child ``core.selfcli`` starts is ``-E -P``), the
    ``.pth``. The child logs to this test's log, named by the test it ran under."""
    child = subprocess.run(
        [sys.executable, *flags, "-c", PROBE], capture_output=True, text=True, timeout=60
    )
    assert child.stdout.strip() == "NetworkRefused", child.stdout + child.stderr
    entries, _ = guard.read_log(own_log)
    assert [(e["event"], e["host"], e["port"]) for e in entries] == [
        ("socket.connect", "192.0.2.1", 9)
    ]
    assert entries[0]["pid"] != os.getpid() and "test_a_child_is_refused" in entries[0]["test"]


def test_the_pth_does_nothing_where_no_test_run_names_it(own_log: Path) -> None:
    """Every other Python of the venv starts as it did: with no bootstrap named, a ``-E``
    child has no guard. Asked without a socket."""
    env = {k: v for k, v in os.environ.items() if k != guard.BOOT_VAR}
    child = subprocess.run(
        [sys.executable, "-E", "-c", UNGUARDED], capture_output=True, text=True, env=env, timeout=60
    )
    assert child.stdout.strip() == "unguarded", child.stdout + child.stderr
    named = subprocess.run(
        [sys.executable, "-E", "-c", UNGUARDED], capture_output=True, text=True, timeout=60
    )
    assert named.stdout.strip() == "guarded", named.stdout + named.stderr


def test_the_network_opens_for_the_native_suites_and_the_e2e_alone(
    own_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """By file name, as ``real_home`` is (#54): the native suites, which drive the real Claude
    Code and Codex, and the opt-in real-account e2e. Lifted, the hook lets the stand-in by;
    judged without a socket (``refusal``), so nothing is sent either way."""
    for name in (
        "test_claude_native.py",
        "test_claude_native_fleet.py",
        "test_codex_native.py",
        "test_codex_native_fleet_captain.py",
        "test_cross_account_e2e.py",
    ):
        assert network_allowed(name), name
    for name in ("test_usage_aware_accounts.py", "test_no_test_reaches_the_network.py"):
        assert not network_allowed(name), name
    event, args = "socket.connect", (None, STAND_IN)
    with pytest.raises(guard.NetworkRefused):
        guard._hook(event, args)
    monkeypatch.setenv(guard.OPEN_VAR, "1")
    guard._hook(event, args)  # lifted: no refusal
    assert len(_tried(own_log)) == 1


@pytest.mark.parametrize(
    ("event", "args", "reached"),
    [
        ("socket.connect", (None, "/tmp/rlx.sock"), None),
        ("socket.connect", (None, ("127.0.0.1", 80)), None),
        ("socket.connect", (None, ("::1", 80, 0, 0)), None),
        ("socket.connect", (None, ("::ffff:127.0.0.1", 80, 0, 0)), None),
        ("socket.connect", (None, ("0.0.0.0", 80)), None),
        ("socket.connect", (None, ("localhost", 80)), None),
        ("socket.connect", (None, ("app.localhost", 80)), None),
        ("socket.connect", (None, ("192.0.2.1", 9)), ("192.0.2.1", 9)),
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
        ("socket.bind", (None, ("192.0.2.1", 9)), None),
        ("open", ("/etc/hosts", "r", 0), None),
    ],
    ids=lambda value: str(value)[:40],
)
def test_each_way_out_is_judged(event: str, args: tuple[object, ...], reached: object) -> None:
    """``refusal`` alone: it starts nothing and sends nothing."""
    assert guard.refusal(event, args) == reached
