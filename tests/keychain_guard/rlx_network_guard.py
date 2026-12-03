"""The suite's network guard: keeps every test, and every Python child it starts, off the network
(#80).

``test_with_the_registry_unreadable_a_limit_still_reaches_the_worker_that_says_why`` made a real
HTTPS request to ``api.anthropic.com``'s usage API with made-up tokens, in every whole-file run
since f2d33811 (tester #5112). #54 keeps the developer's credentials out of the tests; this keeps
the tests off every real service, credentials or not.

It refuses, by raising :class:`NetworkRefused` (a ``PermissionError``) before a packet goes out,
anything but this machine, which is a literal loopback address (``127.0.0.0/8``, ``::1``, or one
mapped into IPv6), the plain name ``localhost``, or a Unix socket; and on this machine, the
explainability proxy's port (:data:`PROXY_PORT`), where a developer's real proxy listens (CI9):

- a socket connecting or sending a datagram given a NAME (``socket.socket``'s ``connect``,
  ``connect_ex``, ``sendto`` and ``sendmsg``, wrapped): refused before the C call, which would
  resolve the name, a DNS query, before any audit event is raised (reviewer #5256, minor 1);
- a socket connecting or sending to an address (the audit events ``socket.connect``,
  ``socket.sendto``, ``socket.sendmsg``);
- a name looked up (``socket.getaddrinfo``, ``gethostbyname``, ``gethostbyaddr``,
  ``getnameinfo``). An IP literal is no query: its connect is judged. ``None`` or ``""`` asks for
  this machine's own addresses.

It is installed three ways:

- in each pytest process, by ``tests/conftest.py``;
- in every Python child that inherits the suite's environment, by ``sitecustomize.py`` in this
  directory, which conftest puts first on ``PYTHONPATH``;
- in a ``python -E`` or ``-I`` child, which skips ``PYTHONPATH`` (``core.selfcli`` starts every
  ``aisquare`` child so): through a ``.pth`` (:data:`PTH_NAME`) that conftest writes only into a
  venv the run owns, CI's or a scratch one, never the project's shared ``.venv`` (#3690). Its one
  line (:func:`pth_line`) runs the bootstrap at a LITERAL path, and only while :data:`BOOT_VAR`
  is ``1``, which only a test run sets: nothing in the environment names a file for it to run.

One install per process, whichever way loaded it first (:data:`INSTALLED_MARK` on ``sys``). What it
reads is the environment, never module state, so two copies of this module (the pytest
process's ``tests.keychain_guard.rlx_network_guard`` and a bootstrap's ``rlx_network_guard``)
agree: :data:`OPEN_VAR` lifts it for a test that is allowed the network, and its children.

Each refusal is one JSON line in the file :data:`LOG_VAR` names: the test (a child inherits
``PYTEST_CURRENT_TEST``), the event, the host and port, and where it was refused. conftest reads
it after each test and fails the test, naming it and the host (a refusal the product swallows as
an ``OSError``, urllib's ``URLError``, still fails it), and at the session's end fails on any line
outside every test's window.

What it cannot see is :data:`KNOWN_LIMITS`.

Every probe of the guard's own aims at a stand-in that cannot be reached: TEST-NET-1
(``192.0.2.0/24``, RFC 5737) and the ``.invalid`` top-level domain (RFC 2606).
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import sys
from collections.abc import Callable, Sequence
from typing import Any

LOG_VAR = "RLX_TESTS_NETWORK_LOG"
"""The file each refusal is a line of (conftest's, or a guard test's own)."""
OPEN_VAR = "RLX_TESTS_NETWORK_OPEN"
"""``1`` while a test that may reach the network runs (conftest's ``NETWORK_FILES``): every host
but the proxy's port on this machine (:data:`PROXY_PORT`)."""
BOOT_VAR = "RLX_TESTS_NETWORK_GUARD"
"""``1`` while a test run is in force: the ``.pth``'s switch, never a path."""
PTH_NAME = "rlx_tests_network_guard.pth"
"""The ``.pth`` conftest writes into a run-owned venv's ``site-packages`` for ``-E`` children."""
INSTALLED_MARK = "_rlx_tests_network_guard"
"""Set on ``sys`` once the guard is in: never twice, however many copies of this module load."""
PROXY_PORT = 9090
"""The explainability proxy's port as rlx ships it (``explainability.proxy_url``'s default,
``http://127.0.0.1:9090``; ``tests/test_no_test_reaches_the_network.py`` pins the two together).
On a machine that runs the real proxy (an owner's Mac) a loopback connect there reads a REAL
service, so a test that made one passed or failed by what ran there (CI9). It is refused as a
host off this machine is, on every loopback address and by ``localhost``, and also while the
network is open (:data:`OPEN_VAR`): a test that may reach the network, and its children, have
no business with a developer's proxy either (CI9b n1). Only the ``proxy_port`` mark lifts it
(:data:`PROXY_PORT_OPEN_VAR`). Any other loopback port is a test's own: a stand-in served on an
ephemeral port is let through."""
PROXY_PORT_OPEN_VAR = "RLX_TESTS_NETWORK_PROXY_OPEN"
"""``1`` while a test marked ``proxy_port`` runs, one that serves its own stand-in on
:data:`PROXY_PORT` (conftest's ``no_real_proxy``): the port rule is lifted for it and its
children."""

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

WRAPPED = ("connect", "connect_ex", "sendto", "sendmsg")
"""``socket.socket``'s methods wrapped, to refuse a name before the C call resolves it."""

KNOWN_LIMITS = (
    "Windows' asyncio proactor (ConnectEx, WSASendTo in _overlapped) raises no audit event and "
    "takes no socket.socket method: an IP literal reached through it is not seen. A name still "
    "is, as asyncio resolves it with getaddrinfo first, and the suite's asyncio clients talk to "
    "loopback servers of their own.",
    "a child started with python -S runs no site, so neither the .pth nor sitecustomize: the "
    "suite starts none.",
    "a child whose environment is scrubbed (env -i, or one that drops RLX_TESTS_*) has neither "
    "the switch nor PYTHONPATH.",
    "a child that is not Python (git, curl, node, the real claude and codex) is out of reach of "
    "any Python hook: the native suites, which run the real agents, are NETWORK_FILES.",
    "where the run does not own the venv (a developer's .venv), no .pth is written, so a -E or -I "
    "child is unguarded there; CI's and a scratch venv's are guarded.",
)
"""What the guard cannot see, and why (reviewer #5256, minor 3 and FYI)."""

ADVICE = (
    "a test reaches no real service: stub the call at its seam (the usage fetch is "
    "claude_accounts._http_get, as tests/test_usage_aware_accounts.py's _Usage does), or serve "
    "it on 127.0.0.1; a test file that exists to talk to a real agent's API is listed in "
    "tests/conftest.py's NETWORK_FILES"
)
PROXY_ADVICE = (
    f"port {PROXY_PORT} on this machine is the explainability proxy's, a real one on a "
    "developer's machine: the proxy's health read is stubbed for every test at "
    "services.explainability.urlopen (tests/conftest.py's no_real_proxy), so stub this call at "
    "its seam too, or point proxy_url at a stand-in on an ephemeral port "
    "(tests/proxy_stub.py's healthy_proxy); a test that serves its own stand-in on that port "
    "is marked @pytest.mark.proxy_port"
)


class NetworkRefused(PermissionError):
    """A test, or a child it started, tried to reach a host that is not this machine."""


def pth_line(boot: str) -> str:
    """The ``.pth``'s one line: ``site`` executes a line that starts with ``import``. It runs
    ``boot``, a literal path, while :data:`BOOT_VAR` is ``1``, and nothing else ever."""
    return (
        f"import os; os.environ.get({BOOT_VAR!r}) == '1' and "
        f"__import__('runpy').run_path({boot!r})\n"
    )


def install() -> None:
    """Put the audit hook and the method wrappers in this process, once (a hook can't be
    removed)."""
    if getattr(sys, INSTALLED_MARK, False):
        return
    setattr(sys, INSTALLED_MARK, True)
    sys.addaudithook(_hook)
    wrap_methods(socket.socket)


def wrap_methods(cls: type) -> list[str]:
    """Wrap each of :data:`WRAPPED` that ``cls`` has, and say which: Windows' sockets have no
    ``sendmsg`` (reviewer #5290: wrapping it raised at conftest's import, and no Windows test
    ran)."""
    wrapped: list[str] = []
    for name in WRAPPED:
        real = getattr(cls, name, None)
        if real is None or hasattr(real, "__wrapped__"):
            continue
        setattr(cls, name, _wrapped(name, real))
        wrapped.append(name)
    return wrapped


def installed() -> bool:
    return bool(getattr(sys, INSTALLED_MARK, False))


def is_open(environ: Any = None) -> bool:
    """Whether the network is lifted for what runs now (:data:`OPEN_VAR`)."""
    return (os.environ if environ is None else environ).get(OPEN_VAR) == "1"


def proxy_port_closed(port: object, environ: Any = None) -> bool:
    """Whether ``port``, on this machine, is the proxy's (:data:`PROXY_PORT`) and not lifted
    for what runs now (:data:`PROXY_PORT_OPEN_VAR`)."""
    lifted = (os.environ if environ is None else environ).get(PROXY_PORT_OPEN_VAR) == "1"
    return port == PROXY_PORT and not lifted


def local(host: object) -> bool:
    """Whether ``host`` is this machine: a literal loopback address (an IPv4-mapped one too)
    or the plain name ``localhost``. ``None`` or ``""`` are this machine's own addresses."""
    if host is None:
        return True
    if isinstance(host, bytes | bytearray):
        host = bytes(host).decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    name = host.strip().strip("[]").rstrip(".").lower()
    if name in ("", "localhost"):
        return True
    address = _address(name)
    if address is None:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback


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
        if local(host) and not proxy_port_closed(port):
            return None
        return _name(host), port
    if event == "socket.getnameinfo":
        address = args[0] if args else None
        host = address[0] if isinstance(address, tuple) and address else None
        return None if local(host) else (_name(host), None)
    host = args[0] if args else None
    port = args[1] if event == "socket.getaddrinfo" and len(args) > 1 else None
    if event != "socket.gethostbyaddr" and _address(_name(host)) is not None:
        return None  # an IP literal resolves without a query; its connect is judged
    return None if local(host) else (_name(host), port)


def proxy_port_reached(event: str, args: Sequence[Any]) -> tuple[str, object] | None:
    """``(host, port)`` when ``event`` with ``args`` reaches the proxy's port on this machine
    and its rule is not lifted (:func:`proxy_port_closed`), else ``None``: judged ahead of the
    open network (:data:`OPEN_VAR`), which a test that may reach the network lifts and its
    children inherit, so the port is closed for them too (CI9b n1, #7965). Starts nothing."""
    if event not in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        return None
    address = args[1] if len(args) > 1 else None
    if not isinstance(address, tuple) or len(address) < 2:
        return None
    host, port = address[0], address[1]
    return (_name(host), port) if local(host) and proxy_port_closed(port) else None


def named(address: object) -> tuple[str, object] | None:
    """``(name, port)`` when ``address`` gives a host by a name that is not ``localhost``: what a
    wrapped method refuses before the C call resolves it."""
    if not isinstance(address, tuple) or not address:
        return None
    host = address[0]
    if not isinstance(host, str | bytes | bytearray):
        return None
    name = _name(host)
    if _address(name.strip("[]")) is not None or local(name):
        return None
    return name, address[1] if len(address) > 1 else None


def _wrapped(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
    def guarded(self: socket.socket, *args: Any) -> Any:
        if not is_open():
            if name in ("connect", "connect_ex"):
                address = args[0] if args else None
            elif name == "sendto":
                address = args[-1] if len(args) > 1 else None
            else:  # sendmsg(buffers[, ancdata[, flags[, address]]])
                address = args[3] if len(args) > 3 else None
            reached = named(address)
            if reached is not None:
                _refuse(f"socket.{name}", *reached, where="before the call")
        return real(self, *args)

    guarded.__name__ = guarded.__qualname__ = name
    guarded.__wrapped__ = real  # type: ignore[attr-defined]
    return guarded


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if not event.startswith("socket."):
        return
    reached = proxy_port_reached(event, args)
    if reached is None and not is_open():
        reached = refusal(event, args)
    if reached is not None:
        _refuse(event, *reached, where="audit")


def _refuse(event: str, host: str, port: object, *, where: str) -> None:
    entry: dict[str, Any] = {
        "test": os.environ.get("PYTEST_CURRENT_TEST", "(outside a test)"),
        "pid": os.getpid(),
        "event": event,
        "host": host,
        "port": port if isinstance(port, int | str) or port is None else str(port),
        "where": where,
    }
    log = os.environ.get(LOG_VAR)
    if log:
        with open(log, "a", encoding="utf-8") as out:
            out.write(json.dumps(entry) + "\n")
    at = host if port is None else f"{host}:{port}"
    advice = PROXY_ADVICE if local(host) else ADVICE
    raise NetworkRefused(f"rlx test guard: refused {event} to {at} in {entry['test']}: {advice}")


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
    """What a test the guard refused fails with: the test, each host it tried, and what to do:
    the proxy's port on this machine names its own seam (:data:`PROXY_ADVICE`)."""
    return f"{nodeid} reached for the network: {_tried(entries)}. {_advice(entries)}"


def outside(entries: Sequence[dict[str, Any]]) -> str:
    """What the session fails with for refusals no test's window held: a session or module
    fixture's, or a child that outlived its test."""
    return (
        f"the network was reached outside every test's window: {_tried(entries)}. "
        f"{_advice(entries)}"
    )


def _advice(entries: Sequence[dict[str, Any]]) -> str:
    """:data:`ADVICE` for a host off this machine, :data:`PROXY_ADVICE` for the proxy's port on
    it; both when the entries hold both."""
    said = [PROXY_ADVICE] if any(local(entry.get("host")) for entry in entries) else []
    if not entries or any(not local(entry.get("host")) for entry in entries):
        said.insert(0, ADVICE)
    return "; and ".join(said)


def _tried(entries: Sequence[dict[str, Any]]) -> str:
    return "; ".join(
        f"{entry.get('event')} {entry.get('host')}"
        + ("" if entry.get("port") is None else f":{entry.get('port')}")
        + f" (pid {entry.get('pid')}, {entry.get('test')})"
        for entry in entries
    )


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
    "KNOWN_LIMITS",
    "LOG_VAR",
    "OPEN_VAR",
    "PROXY_ADVICE",
    "PROXY_PORT",
    "PROXY_PORT_OPEN_VAR",
    "PTH_NAME",
    "WRAPPED",
    "NetworkRefused",
    "failure",
    "install",
    "installed",
    "is_open",
    "local",
    "named",
    "outside",
    "proxy_port_closed",
    "pth_line",
    "read_log",
    "refusal",
    "wrap_methods",
]
