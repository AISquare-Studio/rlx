"""The bridge's one way out: an HTTPS request to Amazon Bedrock with the slot's key.

**Where a request may go.** Only to Bedrock's runtime endpoint for the slot's region
(``https://bedrock-runtime.<region>.amazonaws.com``), or to a loopback ``http://`` endpoint
(the fake Bedrock the tests run). :func:`checked_endpoint` refuses anything else, so a
``config.json`` someone edited cannot send the key to another host.

**TLS** is rlx's one verified context (``core.tls.ssl_context``), and an ``HTTPS_PROXY`` the
machine names is honoured (``NO_PROXY`` too) through a ``CONNECT`` tunnel, as urllib does.

**The key** goes in one header, ``Authorization: Bearer <key>`` (a Bedrock API key), on the
connection to Bedrock alone. No error raised here quotes a header.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlsplit

from aisquare.core import tls

if TYPE_CHECKING:
    import http.client

REGION: Final = re.compile(r"^[a-z]{2}(?:-gov)?-[a-z]+-\d{1,2}$")
"""An AWS region name: ``us-east-1``, ``eu-west-3``, ``us-gov-west-1``."""

CONNECT_TIMEOUT_S: Final = 30.0
READ_TIMEOUT_S: Final = 600.0
"""How long a read from Bedrock may wait: a reasoning model can think a long while before its
first token, and Claude Code's own request timeout is ten minutes."""


class EndpointRefused(ValueError):
    """An endpoint the key may not be sent to."""


def endpoint_for(region: str) -> str:
    """Bedrock's runtime endpoint for ``region``."""
    if not REGION.match(region):
        raise EndpointRefused(f"{region!r} is not an AWS region name")
    return f"https://bedrock-runtime.{region}.amazonaws.com"


def _loopback(host: str | None) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


def checked_endpoint(endpoint: str, region: str) -> str:
    """``endpoint`` when the key may go there: Bedrock's own for ``region``, or loopback
    ``http://`` (the tests' fake Bedrock). :class:`EndpointRefused` otherwise."""
    parts = urlsplit(endpoint)
    if parts.scheme == "https" and endpoint.rstrip("/") == endpoint_for(region):
        return endpoint.rstrip("/")
    if parts.scheme == "http" and _loopback(parts.hostname) and parts.path in ("", "/"):
        return endpoint.rstrip("/")
    raise EndpointRefused(
        f"the bridge sends the slot's key only to Amazon Bedrock in {region}, not to "
        f"{parts.hostname or endpoint!r}"
    )


@dataclass
class Response:
    """An open response from Bedrock: its status, headers, and the body to read."""

    status: int
    headers: dict[str, str]
    raw: http.client.HTTPResponse
    connection: http.client.HTTPConnection

    def read(self) -> bytes:
        try:
            return self.raw.read()
        finally:
            self.close()

    def close(self) -> None:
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


class UpstreamUnreachable(OSError):
    """Bedrock could not be reached (DNS, connect, TLS, a proxy): its words never quote a
    header."""


def post(
    endpoint: str,
    path: str,
    body: dict[str, Any],
    key: str,
    *,
    accept: str = "application/json",
    read_timeout: float = READ_TIMEOUT_S,
) -> Response:
    """POST ``body`` (JSON) to ``endpoint`` + ``path`` with ``key`` as a bearer token; the open
    response, whatever its status. :class:`UpstreamUnreachable` when no response came."""
    import http.client

    connection = _connection(endpoint)
    payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": accept,
        "Authorization": f"Bearer {key}",
        "Content-Length": str(len(payload)),
        "User-Agent": "rlx-bedrock-bridge",
    }
    try:
        connection.connect()
        if connection.sock is not None:
            connection.sock.settimeout(read_timeout)
        connection.request("POST", path, body=payload, headers=headers)
        raw = connection.getresponse()
    except (OSError, http.client.HTTPException) as exc:
        connection.close()
        raise UpstreamUnreachable(_unreachable_words(exc)) from None
    found = {name.lower(): value for name, value in raw.getheaders()}
    return Response(raw.status, found, raw, connection)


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
