"""The bridge's one way out: an HTTPS request to Amazon Bedrock with the slot's key.

**Where a request may go.** Only to Bedrock's runtime endpoint for the slot's region
(``https://bedrock-runtime.<region>.amazonaws.com``, :func:`endpoint_in_use`). No file names
another: the one other place is a loopback ``http://`` endpoint that a test names in
:data:`TEST_ENDPOINT_ENV`, honoured only inside a pytest run, so neither an edited file nor a
variable left set in a shell can send the key anywhere else, or over clear HTTP.

**TLS** is rlx's one verified context (``core.tls.ssl_context``), and an ``HTTPS_PROXY`` the
machine names is honoured (``NO_PROXY`` too) through a ``CONNECT`` tunnel, as urllib does.

**The key** goes in one header, ``Authorization: Bearer <key>`` (a Bedrock API key), on the
connection to Bedrock alone. No error raised here quotes a header.

**Ending a request at once.** When Claude Code hangs up (Esc), the handler sets the request's
:class:`Cancel`, which shuts its socket down wherever its reader is: waiting for Bedrock's
first byte or in the middle of its stream. Closing alone would wait on the reader.
"""

from __future__ import annotations

import base64
import contextlib
import functools
import io
import json
import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import SplitResult, urlsplit

from aisquare.core import tls

if TYPE_CHECKING:
    import http.client

REGION: Final = re.compile(r"[a-z]{2}(?:-gov)?-[a-z]+-\d{1,2}")
"""An AWS region name: ``us-east-1``, ``eu-west-3``, ``us-gov-west-1`` (:func:`region_ok`)."""

CONNECT_TIMEOUT_S: Final = 30.0
READ_TIMEOUT_S: Final = 600.0
"""How long a read from Bedrock may wait: a reasoning model can think a long while before its
first token, and Claude Code's own request timeout is ten minutes."""
READ_SLICE_S: Final = 0.25
"""How long one wait on Bedrock's socket lasts before the request's cancel switch is looked at
again. A cut shuts the socket down, which wakes a waiting read on macOS and Linux but not on
Windows; there the read ends at its next slice instead, within this."""

TEST_ENDPOINT_ENV: Final = "AISQUARE_TEST_BEDROCK_ENDPOINT"
"""rlx's tests' switch: the loopback ``http://127.0.0.1:<port>`` of their fake Bedrock. Taken
only inside a pytest run (``PYTEST_CURRENT_TEST`` set too) and only as loopback; set anywhere
else, every request is refused rather than sent to AWS or elsewhere."""


class EndpointRefused(ValueError):
    """An endpoint the key may not be sent to."""


def region_ok(region: str) -> bool:
    """Whether ``region`` is an AWS region name, whole (no trailing line break)."""
    return REGION.fullmatch(region) is not None


def endpoint_for(region: str) -> str:
    """Bedrock's runtime endpoint for ``region``."""
    if not region_ok(region):
        raise EndpointRefused(f"{region!r} is not an AWS region name")
    return f"https://bedrock-runtime.{region}.amazonaws.com"


def _loopback(host: str | None) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


def _test_endpoint(parts: SplitResult) -> bool:
    """Whether ``parts`` is a fake Bedrock a test may name: plain http to loopback, on a port
    that is one, with no user, path, query or fragment."""
    try:
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "http"
        and _loopback(parts.hostname)
        and port is not None
        and parts.username is None
        and parts.password is None
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
    )


def endpoint_in_use(region: str) -> str:
    """Where a request for ``region`` goes: Bedrock's own endpoint, or inside a pytest run the
    fake Bedrock its test names (:data:`TEST_ENDPOINT_ENV`), and only that: a pytest run with
    no fake named sends nothing. :class:`EndpointRefused` for a region that is no such name,
    the switch set where it is not taken, or a pytest run without it."""
    named = os.environ.get(TEST_ENDPOINT_ENV)
    in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
    if not named and not in_pytest:
        return endpoint_for(region)
    if not named:  # a test's bridge never reaches AWS, whatever env it was started with
        raise EndpointRefused(
            f"inside a pytest run the bridge sends only to the fake Bedrock {TEST_ENDPOINT_ENV} "
            "names, and none is named"
        )
    if in_pytest and _test_endpoint(urlsplit(named)):
        return named.rstrip("/")
    raise EndpointRefused(
        f"{TEST_ENDPOINT_ENV} is for rlx's own tests: the bridge sends the slot's key only to "
        f"Amazon Bedrock in {region}"
    )


class Cancel:
    """One request's cancel switch. :meth:`keep_socket` registers the request's socket as it
    connects; :meth:`cut` (the handler, when Claude Code hung up) shuts every socket so
    registered down at once, and a socket registered after it is refused. The names are its
    own: rlx's name-graph guards join every function of one name."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self._set = False

    def is_cut(self) -> bool:
        with self._lock:
            return self._set

    def keep_socket(self, sock: socket.socket | None) -> bool:
        """Whether the request may go on: ``False`` once it was cut."""
        with self._lock:
            if self._set:
                return False
            if sock is not None:
                self._sockets.append(sock)
            return True

    def cut(self) -> None:
        with self._lock:
            self._set = True
            sockets, self._sockets = self._sockets, []
        for sock in sockets:
            _shut(sock)


class _SlicedReads(io.RawIOBase):
    """A socket's reads for ``http.client``, each wait at most :data:`READ_SLICE_S` long: a
    wait that ends with nothing read looks at the request's cancel switch and goes on until
    ``wait_s`` has passed in all, so a cut request's read ends by itself on every system.
    ``held`` is ``http.client``'s own reader of the socket: it keeps the socket open while
    this reads (as ``socket.makefile`` counts its readers), and closing this closes it."""

    def __init__(self, held: Any, sock: socket.socket, cancel: Cancel | None, wait_s: float):
        super().__init__()
        self._held, self._sock, self._cancel, self._wait_s = held, sock, cancel, wait_s

    def readable(self) -> bool:
        return True

    def fileno(self) -> int:
        return self._sock.fileno()

    def readinto(self, b: Any) -> int:
        deadline = time.monotonic() + self._wait_s
        while True:
            if self._cancel is not None and self._cancel.is_cut():
                raise ConnectionAbortedError("the request to Amazon Bedrock was cut")
            try:
                return self._sock.recv_into(b)
            except TimeoutError:  # one slice ended, not the wait
                if time.monotonic() >= deadline:
                    raise

    def close(self) -> None:
        if not self.closed:
            try:
                self._held.close()
            finally:
                super().close()


def _sliced_response(
    sock: socket.socket, *args: Any, cancel: Cancel | None, wait_s: float, **kwargs: Any
) -> http.client.HTTPResponse:
    """``http.client``'s response on ``sock``, reading through :class:`_SlicedReads`; made
    by the connection in place of its ``response_class`` (:func:`post`)."""
    import http.client

    response = http.client.HTTPResponse(sock, *args, **kwargs)
    response.fp = io.BufferedReader(_SlicedReads(response.fp, sock, cancel, wait_s))
    return response


def _shut(sock: socket.socket | None) -> None:
    """Shut ``sock`` down both ways: a read blocked on it in another thread returns at once.
    The plain socket's shutdown, also for a TLS socket: ``SSLSocket.shutdown`` drops its TLS
    layer first, and a write in between would go out unencrypted."""
    if sock is not None:
        with contextlib.suppress(OSError, ValueError):
            socket.socket.shutdown(sock, socket.SHUT_RDWR)


class UpstreamUnreachable(OSError):
    """Bedrock could not be reached (DNS, connect, TLS, a proxy), or its answer's head never
    came: its words never quote a header."""


class UpstreamBroken(OSError):
    """Bedrock's answer broke off before its end: a chunked body cut, the connection reset."""


@dataclass
class Response:
    """An open response from Bedrock: its status, headers, and the body to read."""

    status: int
    headers: dict[str, str]
    raw: http.client.HTTPResponse
    connection: http.client.HTTPConnection
    sock: socket.socket | None = field(default=None, repr=False)
    """The request's socket, kept: ``http.client`` lets go of it once a response will close the
    connection, and :meth:`close` must still shut it down."""

    def read(self) -> bytes:
        """The whole body; :class:`UpstreamBroken` when it broke off."""
        import http.client

        try:
            return self.raw.read()
        except (OSError, http.client.HTTPException) as exc:
            words = f"Amazon Bedrock's answer broke off ({type(exc).__name__})"
            raise UpstreamBroken(words) from None
        finally:
            self.close()

    def close(self) -> None:
        """End the response at once: its socket shut down first, so a read in another thread
        returns rather than holding the close."""
        _shut(self.sock)
        try:
            self.raw.close()
        finally:
            self.connection.close()


def _connection(endpoint: str) -> http.client.HTTPConnection:
    import http.client

    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    if parts.scheme == "http":
        return http.client.HTTPConnection(host, parts.port or 80, timeout=CONNECT_TIMEOUT_S)
    proxy = tls.https_proxy(host)
    if proxy is None:
        return http.client.HTTPSConnection(
            host, parts.port or 443, timeout=CONNECT_TIMEOUT_S, context=tls.ssl_context()
        )
    proxy_host, proxy_port, user, password = tls.proxy_endpoint(proxy)
    connection = http.client.HTTPSConnection(
        proxy_host, proxy_port, timeout=CONNECT_TIMEOUT_S, context=tls.ssl_context()
    )
    headers = {}
    if user or password:
        pair = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
        headers["Proxy-Authorization"] = f"Basic {pair}"
    connection.set_tunnel(host, parts.port or 443, headers=headers)
    return connection


def post(
    endpoint: str,
    path: str,
    body: dict[str, Any],
    key: str,
    *,
    accept: str = "application/json",
    read_timeout: float = READ_TIMEOUT_S,
    cancel: Cancel | None = None,
) -> Response:
    """POST ``body`` (JSON) to ``endpoint`` + ``path`` with ``key`` as a bearer token; the open
    response, whatever its status. :class:`UpstreamUnreachable` when no response came, or
    ``cancel`` was set first."""
    import http.client

    payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": accept,
        "Authorization": f"Bearer {key}",
        "Content-Length": str(len(payload)),
        "User-Agent": "rlx-bedrock-bridge",
    }
    connection: http.client.HTTPConnection | None = None
    try:
        connection = _connection(endpoint)
        connection.connect()
        sock = connection.sock
        if cancel is not None and not cancel.keep_socket(sock):
            raise UpstreamUnreachable("Claude Code hung up before Amazon Bedrock answered")
        if sock is not None:
            sock.settimeout(read_timeout)
        connection.request("POST", path, body=payload, headers=headers)
        if sock is not None:  # sent: from here every wait on Bedrock is sliced
            sock.settimeout(READ_SLICE_S)
            sliced = functools.partial(_sliced_response, cancel=cancel, wait_s=read_timeout)
            connection.response_class = sliced  # type: ignore[assignment]  # called, not subclassed
        raw = connection.getresponse()
    except UpstreamUnreachable:
        if connection is not None:
            connection.close()
        raise
    except (OSError, http.client.HTTPException) as exc:
        if connection is not None:
            connection.close()
        raise UpstreamUnreachable(_unreachable_words(exc)) from None
    found = {name.lower(): value for name, value in raw.getheaders()}
    return Response(raw.status, found, raw, connection, sock)


def _unreachable_words(exc: BaseException) -> str:
    """What went wrong reaching Bedrock, by its kind: never the exception's own text, which an
    HTTP client may build from a header."""
    if tls.cert_failure(exc):
        return f"Amazon Bedrock's certificate did not verify: {tls.CERT_FIX}"
    if isinstance(exc, TimeoutError):
        return "Amazon Bedrock did not answer in time"
    if isinstance(exc, tls.ProxyURLError):
        return f"the HTTPS proxy cannot be used: {tls.PROXY_FIX}"
    return f"Amazon Bedrock could not be reached ({type(exc).__name__})"
