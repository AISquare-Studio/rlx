"""The suite's network guard: an audit hook that keeps every test, and every Python child it
starts, off the network (#80).

``test_with_the_registry_unreadable_a_limit_still_reaches_the_worker_that_says_why`` made a real
HTTPS request to ``api.anthropic.com``'s usage API with made-up tokens, in every whole-file run
since f2d33811 (tester #5112). #54 keeps the developer's credentials out of the tests; this keeps
the tests off every real service, credentials or not.

It refuses, by raising :class:`NetworkRefused` (a ``PermissionError``) before a packet goes out:

- a socket connecting, or sending a datagram, to anything but this machine: a loopback or
  unspecified address, ``localhost`` or a ``*.localhost`` name, or a Unix socket;
- a name looked up that is not one of those (``socket.getaddrinfo``, ``gethostbyname``,
  ``gethostbyaddr``, ``getnameinfo``): resolving it is a DNS query. An IP literal is no query,
  and its connect is what is judged.

The hook is installed three ways, as the Keychain guard is and one more:

- in each pytest process, by ``tests/conftest.py``;
- in every Python child that inherits the suite's environment, by ``sitecustomize.py`` in this
  directory, which conftest puts first on ``PYTHONPATH``;
- in a ``python -E`` child, which ignores ``PYTHONPATH`` (``core.selfcli`` starts every
  ``aisquare`` child so, and a Codex agent's hooks run so): through a ``.pth`` in the venv's
  ``site-packages`` (:data:`PTH_NAME`, written by conftest), which ``site`` runs even under
  ``-E`` and ``-I``. It does nothing unless the environment names :data:`BOOT_VAR`, which only
  a test run sets: every other Python of the venv starts as it did.

One hook per process, whichever way loaded it first (:data:`INSTALLED_MARK` on ``sys``). What it
reads is the environment, never module state, so two copies of this module (the pytest
process's ``tests.keychain_guard.rlx_network_guard`` and a bootstrap's ``rlx_network_guard``)
agree: :data:`OPEN_VAR` lifts it for a test that is allowed the network, and its children.

Each refusal is one JSON line in the file :data:`LOG_VAR` names: the test (a child inherits
``PYTEST_CURRENT_TEST``), the event, the host and port. conftest reads it after each test and fails
the test, naming it and the host: a refusal the product swallows as an ``OSError`` (urllib's
``URLError``) still fails the test that caused it.

Every probe of the guard's own aims at a stand-in that cannot be reached: TEST-NET-1
(``192.0.2.0/24``, RFC 5737) and the ``.invalid`` top-level domain (RFC 2606). A broken guard
would try those, and nothing real.
"""

from __future__ import annotations

import ipaddress
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

LOG_VAR = "RLX_TESTS_NETWORK_LOG"
"""The file each refusal is a line of (conftest's, or a guard test's own)."""
OPEN_VAR = "RLX_TESTS_NETWORK_OPEN"
"""``1`` while a test that may reach the network runs (conftest's ``NETWORK_FILES``)."""
BOOT_VAR = "RLX_TESTS_NETWORK_GUARD"
"""The bootstrap the ``.pth`` runs (``network_guard_boot.py``), set by a test run alone."""
PTH_NAME = "rlx_tests_network_guard.pth"
"""The ``.pth`` conftest writes into the venv's ``site-packages`` for ``-E`` children."""
PTH_LINE = (
    "import os; _rlx_boot = os.environ.get('RLX_TESTS_NETWORK_GUARD'); "
    "_rlx_boot and __import__('runpy').run_path(_rlx_boot)\n"
)
"""The ``.pth``'s one line: ``site`` executes a line that starts with ``import``."""
INSTALLED_MARK = "_rlx_tests_network_guard"
"""Set on ``sys`` once a hook is in: never two, however many copies of this module load."""

EVENTS = frozenset(
    {
        "socket.connect",
        "socket.sendto",
        "socket.sendmsg",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.gethostbyaddr",
        "socket.getnameinfo",
    }
)
"""The audit events judged: a connection, a datagram, and each way a name is resolved."""

ADVICE = (
    "a test reaches no real service: stub the call at its seam (the usage fetch is "
    "claude_accounts._http_get, as tests/test_usage_aware_accounts.py's _Usage does), or serve "
    "it on 127.0.0.1; a test file that exists to talk to a real agent's API is listed in "
    "tests/conftest.py's NETWORK_FILES"
)


class NetworkRefused(PermissionError):
    """A test, or a child it started, tried to reach a host that is not this machine."""


def install() -> None:
    """Put the hook in this process, once (an audit hook can't be removed)."""
    if not getattr(sys, INSTALLED_MARK, False):
        sys.addaudithook(_hook)
        setattr(sys, INSTALLED_MARK, True)


def installed() -> bool:
    return bool(getattr(sys, INSTALLED_MARK, False))


def is_open(environ: Any = None) -> bool:
    """Whether the network is lifted for what runs now (:data:`OPEN_VAR`)."""
    return (os.environ if environ is None else environ).get(OPEN_VAR) == "1"


def local(host: object) -> bool:
    """Whether ``host`` is this machine: ``None`` or empty (any), ``localhost`` or a
    ``*.localhost`` name, a loopback or unspecified address (an IPv4-mapped one too)."""
    if host is None:
        return True
    if isinstance(host, bytes | bytearray):
        host = bytes(host).decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    name = host.strip().strip("[]").rstrip(".").lower()
    if name in ("", "localhost") or name.endswith(".localhost"):
        return True
    address = _address(name)
    if address is None:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback or address.is_unspecified


def refusal(event: str, args: Sequence[Any]) -> tuple[str, object] | None:
    """``(host, port)`` that ``event`` with ``args`` would reach off this machine, or ``None``
    when it reaches nothing (or nothing but this machine). Starts nothing."""
    if event not in EVENTS:
        return None
    if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        address = args[1] if len(args) > 1 else None
        if not isinstance(address, tuple) or not address:
            return None  # a Unix socket's path, or a connected socket's send
        host, port = address[0], address[1] if len(address) > 1 else None
        return None if local(host) else (str(host), port)
    if event == "socket.getnameinfo":
        address = args[0] if args else None
        host = address[0] if isinstance(address, tuple) and address else None
        return None if local(host) else (str(host), None)
    host = args[0] if args else None
    port = args[1] if event == "socket.getaddrinfo" and len(args) > 1 else None
    if event != "socket.gethostbyaddr" and _address(_name(host)) is not None:
        return None  # an IP literal resolves without a query; its connect is judged
    return None if local(host) else (_name(host), port)


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if not event.startswith("socket.") or is_open():
        return
    reached = refusal(event, args)
    if reached is not None:
        _refuse(event, *reached)


def _refuse(event: str, host: str, port: object) -> None:
    entry: dict[str, Any] = {
        "test": os.environ.get("PYTEST_CURRENT_TEST", "(outside a test)"),
        "pid": os.getpid(),
        "event": event,
        "host": host,
        "port": port if isinstance(port, int | str) or port is None else str(port),
    }
    log = os.environ.get(LOG_VAR)
    if log:
        with open(log, "a", encoding="utf-8") as out:
            out.write(json.dumps(entry) + "\n")
    where = host if port is None else f"{host}:{port}"
    raise NetworkRefused(f"rlx test guard: refused {event} to {where} in {entry['test']}: {ADVICE}")


def read_log(log: str | os.PathLike[str], start: int = 0) -> tuple[list[dict[str, Any]], int]:
    """The refusals written to ``log`` from byte ``start`` on, and where the file ends."""
    try:
        with open(log, "rb") as source:
            source.seek(start)
            data = source.read()
    except FileNotFoundError:
        return [], start
    entries = [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]
    return entries, start + len(data)


def failure(nodeid: str, entries: Sequence[dict[str, Any]]) -> str:
    """What a test the guard refused fails with: the test, and each host it tried."""
    tried = "; ".join(
        f"{entry.get('event')} {entry.get('host')}"
        + ("" if entry.get("port") is None else f":{entry.get('port')}")
        + f" (pid {entry.get('pid')}, {entry.get('test')})"
        for entry in entries
    )
    return f"{nodeid} reached for the network: {tried}. {ADVICE}"


def _name(host: object) -> str:
    if isinstance(host, bytes | bytearray):
        return bytes(host).decode("ascii", "replace")
    return "" if host is None else str(host)


def _address(name: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(name.strip("[]").split("%", 1)[0])
    except ValueError:
        return None


__all__ = [
    "BOOT_VAR",
    "LOG_VAR",
    "OPEN_VAR",
    "PTH_LINE",
    "PTH_NAME",
    "NetworkRefused",
    "failure",
    "install",
    "installed",
    "is_open",
    "local",
    "read_log",
    "refusal",
]
