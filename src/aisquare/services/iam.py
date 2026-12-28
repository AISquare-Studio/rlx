"""The AISquare identity provider, spoken with the standard library.

This is the ONE module that talks to the sign-in service and the ONE reader of the
``iam_*`` credential keys (``tests/test_iam_single_reader.py`` pins both).
Everything else asks it for a session or a token and never touches the file.

It is a standards client, not an AISquare-specific one. The sign-in service has an address
of its own, its OpenID issuer (:func:`sign_in_for`); the API keeps its address, which stays
the name of the environment. It reads the issuer's OpenID discovery document and follows
the endpoints it advertises, signs in with the RFC 8628 device grant and asks for a token
for each service of the environment (RFC 8707), knows who signed in from the ``id_token``
of the first answer (OpenID Connect Core 1.0) and signs out through RFC 7009 revocation.

Every network import lives inside a function. ``cli/root.py`` imports the
auth service at module scope, and the CLI's import-cost ratchet
(``tests/test_import_cost_of_the_integration.py``) asserts that ``ssl`` and
``http`` are not in the base import closure.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

from aisquare.core import credentials, paths
from aisquare.core import program as prog
from aisquare.core.config import load_config
from aisquare.core.version import __version__

CLIENT_ID = "rlx"
"""The client every sign-in starts as: the server sends the person to its own ``/rlx`` page."""
FALLBACK_CLIENT_ID = "aisquare-cli"
"""The client of every session stored before 0.10.1: 0.7.0 to 0.10.0 recorded it, and such a
session is revoked as it. No sign-in starts as it any more: the sign-in service has no such
program, and a second start costs one more of the starts it allows each hour."""
SCOPE = "openid profile email"
"""Who you are: the scopes of every sign-in. A service is not a scope: each is one
``resource`` (RFC 8707), from the environment's :attr:`SignIn.services`."""
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
ID_TOKEN_LEEWAY_SECONDS = 300
"""How far this machine's clock may be behind the sign-in service's before an ``id_token``
reads as out of date."""
DEVICE_NAME_LIMIT = 64
"""The longest machine name the sign-in service takes, on one line."""
ENDS_SOON_DAYS = 2
"""From how many days before its end a sign-in says that it ends, where its end is known: the
sign-in service says it in its token answer (:func:`sign_in_end`), and rlx guesses none."""
REFRESH_MARGIN_SECONDS = 60
"""How long before its end an access token is renewed, so that no call goes out with one
that ends on the way."""
REFRESH_TRIES = 3
"""How often a refresh is sent again at once when its answer did not arrive. The server
turned the pair already, and the same refresh token, sent again at once, gets it."""
REFRESH_LOCK_WAIT_S = 35.0
"""How long one rlx waits for another that is renewing the sign-in: its tries, with time."""

TOKEN_ENV_VAR = "AISQUARE_TOKEN"
API_URL_ENV_VAR = "AISQUARE_API_URL"
ISSUER_ENV_VAR = "AISQUARE_ISSUER"
"""The sign-in service's address, ahead of the one the table of environments names: for an
environment it names none for, or a stack of your own."""

HTTP_TIMEOUT_SECONDS = 10.0
DISCOVERY_TTL_SECONDS = 24 * 3600
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

# The credential keys, all strings, merged into ~/.rlx/accounts/aisquare/credentials by
# core.credentials.store. Read here and nowhere else.
KEY_API_URL = "iam_api_url"
KEY_TOKEN = "iam_token"
KEY_EXPIRES_AT = "iam_token_expires_at"
KEY_SCOPE = "iam_scope"
KEY_SUB = "iam_sub"
KEY_EMAIL = "iam_email"
KEY_NAME = "iam_name"
KEY_CLIENT_ID = "iam_client_id"
KEY_ISSUER = "iam_issuer"
KEY_REFRESH_TOKEN = "iam_refresh_token"
KEY_SIGN_IN_ENDS_AT = "iam_sign_in_ends_at"
KEY_ENVIRONMENT = "iam_environment"
"""The API's address, the name of the environment, as a sign-in from 0.10.7 on keeps it.
Up to 0.10.6 it was :data:`KEY_API_URL`, and an rlx of then still running reads that, with
:data:`KEY_TOKEN`, and would send this sign-in's token to the old address. So a sign-in now
keeps it here, and drops the old key in the same write: that rlx finds no sign-in."""
KEY_TOKEN_PRINT = "iam_token_print"
"""A print of the token the keys from 0.10.7 on were written with (:func:`_token_print`):
the issuer, the refresh token, the end of the sign-in and the environment's new key. An
rlx of 0.10.6 that signs in after this one replaces only the keys it knows, and would leave
these beside a token they were not written for; read beside another token, none is read."""
CREDENTIAL_KEYS = (
    KEY_ENVIRONMENT,
    KEY_REFRESH_TOKEN,
    KEY_SIGN_IN_ENDS_AT,
    KEY_API_URL,
    KEY_TOKEN,
    KEY_EXPIRES_AT,
    KEY_SCOPE,
    KEY_SUB,
    KEY_EMAIL,
    KEY_NAME,
    KEY_CLIENT_ID,
    KEY_ISSUER,
    KEY_TOKEN_PRINT,
)


class IamError(Exception):
    """A failure with a stable machine-readable code and a sentence for a person."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        detail: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail
        self.retry_after = retry_after


@dataclass(frozen=True)
class HttpResult:
    """One HTTP exchange. Error statuses are results, not exceptions."""

    status: int
    body: Any
    headers: dict[str, str]

    def retry_after(self, default: int = 30) -> int:
        said = self.said_retry_after()
        return default if said is None else said

    def said_retry_after(self) -> int | None:
        """The ``Retry-After`` the server sent, in whole seconds (at least one), or ``None``
        where it sent none, or none in seconds."""
        raw = self.headers.get("retry-after") or self.headers.get("Retry-After") or ""
        try:
            return max(1, int(raw))
        except ValueError:
            return None

    @property
    def error(self) -> str | None:
        if isinstance(self.body, dict):
            value = self.body.get("error")
            return str(value) if value is not None else None
        return None


@dataclass(frozen=True)
class Endpoints:
    """What discovery told us. URLs are absolute, and each is on the issuer's own origin.

    ``userinfo`` and ``revocation`` are ``None`` where the document names none: OpenID
    Connect Discovery only recommends the first, and RFC 8414 makes the second optional.
    """

    issuer: str
    device_authorization: str
    token: str
    userinfo: str | None
    revocation: str | None


@dataclass(frozen=True)
class SignIn:
    """Where an environment signs people in, and what a sign-in there asks for."""

    issuer: str
    """The sign-in service's address: its OpenID issuer, the prefix of its discovery
    document's address."""
    services: tuple[str, ...] = ()
    """The ``resource`` values the token is asked for (RFC 8707), one for each service."""
    scopes: tuple[str, ...] = ()
    """The scopes asked for beyond :data:`SCOPE`."""

    @property
    def scope(self) -> str:
        return " ".join((*SCOPE.split(), *(s for s in self.scopes if s not in SCOPE.split())))


@dataclass(frozen=True)
class DeviceAuthorization:
    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_in: int
    interval: int
    client_id: str
    """The client that started the grant. The server binds the device code to it, so every
    poll is made as this client, and the session it ends in is stored as this client's."""


@dataclass(frozen=True)
class PollOutcome:
    """One poll of the token endpoint, classified for the caller's loop."""

    kind: str  # token | pending | slow_down | denied | expired | rate_limited | paused
    token: dict[str, Any] | None = None
    interval: int | None = None
    retry_after: int | None = None


@dataclass(frozen=True)
class Session:
    """The stored (or environment-provided) sign-in."""

    api_url: str
    token: str
    source: str  # file | env
    expires_at: datetime | None = None
    scope: str = ""
    sub: str = ""
    email: str = ""
    name: str = ""
    unrestricted: bool = False
    """True on the session ``store_session`` returns when the credentials file could NOT be
    restricted to this account. A surface that cannot see stderr (the fleet UI, where Textual
    captures it) says so from this flag. A session read back from disk leaves it False."""
    client_id: str = FALLBACK_CLIENT_ID
    """The client the token was issued to, and the one that revokes it. A stored session
    that does not say is ``aisquare-cli``'s, as every session before 0.10.1 was.
    ``AISQUARE_TOKEN``'s does not say either, and nothing here revokes it."""
    issuer: str = ""
    """The sign-in service that issued the token, and the only one it is ever sent back to
    (:attr:`issued_by`). ``AISQUARE_TOKEN``'s is not known, and nothing here sends it back."""
    refresh_token: str = ""
    """What renews the access token (RFC 6749, section 6), each time for a new pair. Empty
    for ``AISQUARE_TOKEN``, a pasted token and a sign-in from before 0.10.7."""
    sign_in_ends_at: datetime | None = None
    """When the sign-in ends, however often its token is renewed, as the sign-in service said
    it (:func:`sign_in_end`). ``None`` where it said nothing: rlx guesses no end."""

    @property
    def ends_at(self) -> datetime | None:
        """When this sign-in ends: the end the sign-in service said, for one that renews
        itself (``None`` where it said none), else when its token ends."""
        if self.refresh_token:
            return self.sign_in_ends_at
        return self.expires_at

    @property
    def issued_by(self) -> str:
        """The issuer of this session's token. One that does not say was made at its API's
        own ``/o``, as every sign-in before the move was: a token is never handed to a sign-in
        service that did not issue it."""
        return self.issuer or default_issuer(self.api_url)

    def expires_in_days(self, now: datetime | None = None) -> int | None:
        """Whole days to :attr:`ends_at`, rounded: one that ends in 47 hours ends in 2."""
        end = self.ends_at
        if end is None:
            return None
        current = now or _now()
        return max(0, round((end - current).total_seconds() / 86400))

    def as_json(self) -> dict[str, Any]:
        end = self.ends_at
        return {
            "user": {"sub": self.sub, "email": self.email, "name": self.name},
            "api_url": self.api_url,
            "expires_at": end.isoformat() if end else None,
            "source": self.source,
        }


def _now() -> datetime:
    """This machine's clock, in one place, for the tests that move it."""
    return datetime.now(UTC)


def ends_soon_line(session: Session) -> str | None:
    """The line to say when a sign-in that renews itself ends within :data:`ENDS_SOON_DAYS`,
    where the sign-in service said when it ends."""
    days = session.expires_in_days()
    if not session.refresh_token or days is None or days > ENDS_SOON_DAYS:
        return None
    when = "today" if days == 0 else f"in {days} day{'' if days == 1 else 's'}"
    return f"Your sign-in ends {when}." + prog.shell_advice(
        f" Then sign in again: {prog.word()} login."
    )


# --------------------------------------------------------------------------- URLs


def resolve_api_url(explicit: str | None = None) -> str:
    """``--api-url``, then ``AISQUARE_API_URL``, then ``config.toml``. Validated."""
    raw = explicit or os.environ.get(API_URL_ENV_VAR) or load_config().api_url
    return _https_url(raw, "api_url_not_https")


def _https_url(raw: str, code: str) -> str:
    """``raw`` without a trailing slash, when credentials may go there: https, or plain http
    to the loopback. Anything else is refused with ``code``."""
    url = raw.strip().rstrip("/")
    parsed = urlparse(url)
    loopback = parsed.scheme == "http" and (parsed.hostname or "") in LOOPBACK_HOSTS
    if parsed.scheme != "https" and not loopback:
        raise IamError(
            code,
            f"Refusing to send credentials over plain http to {url}. "
            "Use https, or localhost for development.",
        )
    if not parsed.hostname:
        raise IamError(code, f"{url} is not a URL.")
    return url


def default_issuer(api_url: str) -> str:
    """The sign-in service of an API the table names none for: the API itself, at ``/o``,
    where every sign-in was made before the sign-in had an address of its own."""
    return f"{api_url.rstrip('/')}/o"


def sign_in_for(api_url: str) -> SignIn:
    """Where the environment of ``api_url`` signs people in, and what a sign-in asks for.

    The address is ``AISQUARE_ISSUER``, else the one the table of environments records for
    the API's host (``core.environments``), else the API's own (:func:`default_issuer`).
    The services and scopes are always the table's: a sign-in service that does not serve
    one refuses the whole sign-in, so only the table, which is reviewed with the code, says
    which. Validated as :func:`resolve_api_url` validates the API's address.
    """
    from aisquare.core.environments import environment_for

    environment = environment_for(api_url)
    named = os.environ.get(ISSUER_ENV_VAR, "").strip()
    raw = named or (environment.issuer if environment else None) or default_issuer(api_url)
    return SignIn(
        issuer=_https_url(raw, "issuer_not_https"),
        services=environment.services if environment else (),
        scopes=environment.scopes if environment else (),
    )


def user_agent() -> str:
    import platform

    return f"aisquare-cli/{__version__} ({platform.system()}; {platform.machine()})"


def device_name() -> str:
    """This machine's name as the sign-in service shows it: one line of printable signs, at
    most :data:`DEVICE_NAME_LIMIT` of them."""
    import socket

    name = "".join(sign for sign in socket.gethostname() if sign.isprintable()).strip()
    return name[: DEVICE_NAME_LIMIT - 1] or "rlx"


# --------------------------------------------------------------------------- HTTP


def _http(
    method: str,
    url: str,
    *,
    form: dict[str, str] | list[tuple[str, str]] | None = None,
    json_body: Any | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = HTTP_TIMEOUT_SECONDS,
    follow_redirects: bool = True,
) -> HttpResult:
    """One request. HTTP error statuses come back as results; transport errors raise.

    ``follow_redirects=False`` is for a request that carries a bearer token to an endpoint
    that must answer where it is asked (:func:`post_json`): a redirect is then a result
    (``status`` 3xx), never followed, so the token cannot be sent on to another origin.

    The provider's own endpoints take form bodies (RFC 8628); the API behind the
    session takes JSON — ``json_body`` is for those (#142), and the two are
    exclusive by construction: a call names one shape. A form is a dict, or a list of
    pairs where a name comes more than once (``resource``, RFC 8707).

    A transport error is ``IamError("unreachable")`` whatever layer raised it.
    ``http.client`` raises its own ``HTTPException`` subclasses, which are not
    ``OSError``s: ``IncompleteRead`` for a body shorter than its Content-Length,
    ``LineTooLong`` for a header past its limit. They escaped this function, and
    every caller that tolerates an unreachable server catches ``IamError``
    alone: one truncated answer to ``logout``'s revoke of a minted key ended
    the loop over them, and the keys after it stayed on disk after the sign-out
    (review of the accounts stack's fold, round 1, F2). An error STATUS whose
    body is cut short keeps its status, with what arrived of the body — the
    status is the answer, the body its detail — as the explainability root
    post reads one (rc/fixes' ccf4ac8).

    A success status whose body will not read is still ``unreachable``, so every
    caller that tolerates one is unchanged, but it is not SAID as one: the server
    answered, and may have done what was asked — a minted key exists whose uid
    never arrived, which nothing here can revoke — so "Could not reach" was
    wrong, and invited a retry that mints another (review of the accounts
    stack's fold, round 2, F3).
    """
    from http.client import HTTPException, IncompleteRead
    from urllib.error import HTTPError, URLError
    from urllib.request import Request

    from aisquare.core import tls

    def urlopen(request: Any, *, timeout: float) -> Any:
        if follow_redirects:
            return tls.urlopen(request, timeout=timeout)
        return tls.urlopen_without_redirects(request, timeout=timeout)

    if form is not None and json_body is not None:
        raise ValueError("a request has one body shape: form or JSON, not both")
    data = urlencode(form).encode("utf-8") if form is not None else None
    request_headers = {"Accept": "application/json", "User-Agent": user_agent()}
    if data is not None:
        request_headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request_headers.update(headers or {})
    request = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            try:
                raw = response.read()
            except (HTTPException, OSError) as exc:
                landed = "" if method == "GET" else "; the request may have been carried out"
                raise IamError(
                    "unreachable",
                    f"{url} answered HTTP {response.status}, but the answer was cut short "
                    f"({exc!r}){landed}.",
                    detail=str(exc),
                ) from exc
            return HttpResult(response.status, _parse(raw), dict(response.headers))
    except HTTPError as exc:
        # Read here, inside the handler, where the clause below cannot catch it.
        try:
            raw = exc.read()
        except IncompleteRead as short:
            raw = short.partial
        except (HTTPException, OSError):
            raw = b""
        return HttpResult(exc.code, _parse(raw), dict(exc.headers))
    except (URLError, OSError, TimeoutError, ValueError, HTTPException) as exc:
        raise IamError("unreachable", f"Could not reach {url}: {exc}.", detail=str(exc)) from exc


def _parse(raw: bytes) -> Any:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


# --------------------------------------------------------------------------- discovery


def _discovery_cache_path(issuer: str) -> Path:
    """One file for each issuer: its host, its port and its path, as a file name."""
    parsed = urlparse(issuer)
    host = (parsed.hostname or "unknown").replace(":", "_")
    port = f"-{parsed.port}" if parsed.port else ""
    path = "".join(c if c.isalnum() else "_" for c in parsed.path.strip("/"))
    return paths.oidc_cache_dir() / f"{host}{port}{'_' + path if path else ''}.json"


def discover(issuer: str, *, refresh: bool = False) -> Endpoints:
    """The endpoints ``{issuer}/.well-known/openid-configuration`` advertises, cached a day.

    ``issuer`` is the sign-in service's address (:attr:`SignIn.issuer`), never the API's: the
    document is at the issuer's own address (OpenID Connect Discovery 1.0, section 4).
    """
    issuer = issuer.rstrip("/")
    cache_file = _discovery_cache_path(issuer)
    if not refresh and cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if time.time() - float(cached.get("fetched_at", 0)) < DISCOVERY_TTL_SECONDS:
                return _endpoints_from(cached["document"], issuer)
        except (OSError, ValueError, KeyError, TypeError, IamError):
            pass  # a damaged cache, or one for another issuer, is refetched, never trusted

    result = _http("GET", f"{issuer}/.well-known/openid-configuration")
    if result.status != 200 or not isinstance(result.body, dict):
        raise IamError(
            "unsupported_server",
            f"{issuer} does not offer device sign-in (no OpenID discovery document).",
            detail=f"HTTP {result.status}",
        )
    endpoints = _endpoints_from(result.body, issuer)
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps({"fetched_at": time.time(), "document": result.body}), encoding="utf-8"
        )
        # The document names where the token goes; nobody else on the machine
        # gets to edit that. (Every URL in it is also re-checked on read.)
        cache_file.chmod(0o600)
    except OSError:
        pass  # the cache is a convenience
    return endpoints


def _endpoints_from(document: dict[str, Any], issuer: str) -> Endpoints:
    """Read the discovery document of ``issuer``, refusing one for another issuer and any
    endpoint off the issuer's origin.

    ``sign_in_for`` only lets https (or loopback http) through; a document, from the server
    or from the on-disk cache, must not be able to point the device code and then the bearer
    somewhere else. Its ``issuer`` must be the address it was asked at (OpenID Connect
    Discovery 1.0, section 4.3), or a server could answer for another.
    """
    said = str(document.get("issuer") or "")
    if said.rstrip("/") != issuer.rstrip("/"):
        raise IamError(
            "unsupported_server",
            f"{issuer} answered as another sign-in service ({said or 'no issuer'}). "
            "Refusing to sign in there.",
        )
    required = ("device_authorization_endpoint", "token_endpoint")
    missing = [key for key in required if not document.get(key)]
    if missing:
        raise IamError(
            "unsupported_server",
            f"{issuer} does not offer device sign-in (discovery lacks {', '.join(missing)}).",
        )
    userinfo, revocation = document.get("userinfo_endpoint"), document.get("revocation_endpoint")
    return Endpoints(
        issuer=issuer,
        device_authorization=_same_origin(document["device_authorization_endpoint"], issuer),
        token=_same_origin(document["token_endpoint"], issuer),
        userinfo=_same_origin(userinfo, issuer) if userinfo else None,
        revocation=_same_origin(revocation, issuer) if revocation else None,
    )


def _safe_scheme(url: str) -> bool:
    parsed = urlparse(url)
    loopback = parsed.scheme == "http" and (parsed.hostname or "") in LOOPBACK_HOSTS
    return bool(parsed.hostname) and (parsed.scheme == "https" or loopback)


def _same_origin(value: Any, issuer: str) -> str:
    """An endpoint credentials will be sent to: https (or loopback) AND the issuer's origin."""
    url = str(value)
    parsed, home = urlparse(url), urlparse(issuer)
    if not _safe_scheme(url) or (parsed.scheme, parsed.netloc.lower()) != (
        home.scheme,
        home.netloc.lower(),
    ):
        raise IamError(
            "unsupported_server",
            f"{issuer} advertises an endpoint on another server ({url}). "
            "Refusing to send credentials there.",
        )
    return url


def _safe_link(value: Any, issuer: str) -> str:
    """A link the person will open: any host, but never plain http off the loopback."""
    url = str(value)
    if not _safe_scheme(url):
        raise IamError(
            "unsupported_server", f"{issuer} sent a sign-in link over plain http ({url}). Refusing."
        )
    return url


# --------------------------------------------------------------------------- device flow


def _in_minutes(seconds: int) -> str:
    """A wait as a person reads it: whole minutes, rounded up, at least one."""
    minutes = max(1, -(-seconds // 60))
    return f"{minutes} minute{'' if minutes == 1 else 's'}"


def _reject_common(result: HttpResult, what: str) -> None:
    """The answers a server may give before it looks at the request: its per-IP rate limit
    (429 ``too_many_requests`` with ``Retry-After``) and its kill switch (503
    ``temporarily_unavailable``), and a server error. Each is said with when to try again, the
    server's ``Retry-After`` where it sent one: a sign-in is the person's to start again, and a
    wait of minutes is not one to sit through in silence (R26a)."""
    if result.status == 429:
        wait = result.retry_after()
        raise IamError(
            "rate_limited",
            f"Too many sign-in attempts from this network. Try again in {_in_minutes(wait)}.",
            retry_after=wait,
        )
    if result.status == 503:
        if result.said_retry_after() is None:
            raise IamError("paused", "Sign-in from rlx is temporarily paused. Try again later.")
        wait = result.retry_after()
        raise IamError(
            "paused",
            f"Sign-in from rlx is temporarily paused. Try again in {_in_minutes(wait)}.",
            retry_after=wait,
        )
    if result.status >= 500:
        raise IamError("unreachable", f"The server could not {what} (HTTP {result.status}).")


def start_device_authorization(
    endpoints: Endpoints, sign_in: SignIn | None = None
) -> DeviceAuthorization:
    """Start the device grant as ``rlx``, for the services and scopes ``sign_in`` names.

    ``sign_in`` is the environment's (:func:`sign_in_for`); without one the grant asks for
    :data:`SCOPE` and names no service. The form carries one ``resource`` for each service
    (RFC 8707) and this machine's name (:func:`device_name`). A server that does not know rlx
    answers ``invalid_client``, and that is said, once: no sign-in starts again as another
    program. One that does not serve a service named answers ``invalid_target``. The two a
    server gives before it looks at the request, its rate limit (429) and its kill switch
    (503), are said with when to try again (:func:`_reject_common`).

    The links come from the response, never from here: the page lives on the web app's
    host, which differs per environment and is neither the API's nor the sign-in's.
    """
    asks = sign_in or SignIn(issuer=endpoints.issuer)
    result = _start_as(endpoints, CLIENT_ID, asks)
    _reject_common(result, "start a sign-in")
    if result.status != 200 or not isinstance(result.body, dict):
        why = {
            "invalid_client": ": it does not know rlx yet. Try again later",
            "invalid_target": ": it does not serve every service this rlx asks for",
        }.get(result.error or "", "")
        raise IamError(
            "unsupported_server",
            f"{endpoints.issuer} refused to start a device sign-in "
            f"({result.error or 'HTTP ' + str(result.status)}){why}.",
        )
    body = result.body
    try:
        return DeviceAuthorization(
            device_code=str(body["device_code"]),
            user_code=str(body["user_code"]),
            verification_uri=_safe_link(body["verification_uri"], endpoints.issuer),
            verification_uri_complete=_safe_link(
                body.get("verification_uri_complete") or body["verification_uri"], endpoints.issuer
            ),
            expires_in=int(body.get("expires_in", 900)),
            interval=int(body.get("interval", 5)),
            client_id=CLIENT_ID,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise IamError(
            "unsupported_server", f"{endpoints.issuer} returned an incomplete device response."
        ) from exc


def _start_as(endpoints: Endpoints, client_id: str, sign_in: SignIn) -> HttpResult:
    form = [("client_id", client_id), ("scope", sign_in.scope), ("device_name", device_name())]
    form += [("resource", service) for service in sign_in.services]
    return _http("POST", endpoints.device_authorization, form=form)


def poll_token(endpoints: Endpoints, grant: DeviceAuthorization) -> PollOutcome:
    """One poll for ``grant``'s token, as the client that started it.

    The server binds a device code to its client, and answers another client's poll for it
    with ``invalid_grant``, which reads here as an expired code.
    """
    result = _http(
        "POST",
        endpoints.token,
        form={
            "grant_type": DEVICE_GRANT,
            "device_code": grant.device_code,
            "client_id": grant.client_id,
        },
    )
    if result.status == 200 and isinstance(result.body, dict) and result.body.get("access_token"):
        return PollOutcome("token", token=result.body)
    if result.status == 429:
        return PollOutcome("rate_limited", retry_after=result.retry_after())
    if result.status == 503:
        return PollOutcome("paused")
    error = result.error or ""
    if error == "authorization_pending":
        return PollOutcome("pending")
    if error == "slow_down":
        interval = result.body.get("interval") if isinstance(result.body, dict) else None
        return PollOutcome("slow_down", interval=int(interval) if interval else None)
    if error == "access_denied":
        return PollOutcome("denied")
    if error in ("expired_token", "invalid_grant"):
        return PollOutcome("expired")
    raise IamError(
        "unsupported_server",
        f"{endpoints.issuer} answered the token request with "
        f"{error or 'HTTP ' + str(result.status)}.",
    )


def who_signed_in(
    endpoints: Endpoints, token_response: dict[str, Any], *, client_id: str = CLIENT_ID
) -> dict[str, Any]:
    """Who the token answer is for: the claims of its ``id_token`` (:func:`id_token_claims`),
    with no second call. A server that sends none is asked at its userinfo endpoint where it
    has one; with neither, nothing can say who signed in, and nothing is stored."""
    id_token = token_response.get("id_token")
    if isinstance(id_token, str) and id_token:
        return id_token_claims(id_token, issuer=endpoints.issuer, client_id=client_id)
    if endpoints.userinfo:
        return fetch_userinfo(endpoints, str(token_response["access_token"]))
    raise IamError(
        "unsupported_server",
        f"{endpoints.issuer} did not say who signed in (no ID token, no userinfo). "
        "Nothing was stored.",
    )


def id_token_claims(
    id_token: str, *, issuer: str, client_id: str, now: float | None = None
) -> dict[str, Any]:
    """The claims of an ``id_token``, checked as OpenID Connect Core 1.0, section 3.1.3.7,
    asks: from ``issuer``, for ``client_id`` (and given to it, where it names who it was
    given to), and not out of date. Anything else is ``invalid_id_token``.

    The signature is not checked. The token came straight from the token endpoint over TLS
    (plain http only to the loopback), and item 6 of that section lets a client take the TLS
    check in place of the signature then. So this reads an ``id_token`` from the token
    endpoint's answer, and from nowhere else.
    """
    import base64

    def refuse(why: str) -> IamError:
        return IamError("invalid_id_token", f"{issuer} sent an ID token {why}. Nothing was stored.")

    parts = id_token.split(".")
    if len(parts) != 3:
        raise refuse("that is not a JSON Web Token")
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (ValueError, UnicodeError) as exc:
        raise refuse("that cannot be read") from exc
    if not isinstance(claims, dict):
        raise refuse("that cannot be read")
    if str(claims.get("iss") or "").rstrip("/") != issuer.rstrip("/"):
        raise refuse(f"from another issuer ({claims.get('iss')})")
    audience = claims.get("aud")
    audiences = [audience] if isinstance(audience, str) else audience
    if not isinstance(audiences, list) or client_id not in audiences:
        raise refuse("for another program")
    if claims.get("azp") not in (None, client_id):
        raise refuse("given to another program")
    expires = claims.get("exp")
    current = time.time() if now is None else now
    if not isinstance(expires, int | float) or expires + ID_TOKEN_LEEWAY_SECONDS < current:
        raise refuse("that is out of date")
    return claims


def fetch_userinfo(endpoints: Endpoints, token: str) -> dict[str, Any]:
    if not endpoints.userinfo:
        raise IamError("unsupported_server", f"{endpoints.issuer} has no userinfo endpoint.")
    result = _http("GET", endpoints.userinfo, headers={"Authorization": f"Bearer {token}"})
    if result.status == 401:
        raise IamError(
            "session_expired",
            "Your AISquare session has expired or was revoked."
            + prog.shell_advice(f" Run {prog.word()} login."),
        )
    _reject_common(result, "identify you")
    if result.status != 200 or not isinstance(result.body, dict):
        raise IamError("unsupported_server", f"{endpoints.issuer} did not return your profile.")
    return result.body


def revoke(endpoints: Endpoints, session: Session) -> bool:
    """RFC 7009, as the client ``session``'s token was issued to: its refresh token where it
    has one, which ends the whole sign-in and its access tokens (section 2.1), else its
    access token.

    ``True`` when the server answered; a network failure is ``False``, and so is a server
    that offers no revocation.
    """
    if not endpoints.revocation:
        return False
    hint = "refresh_token" if session.refresh_token else "access_token"
    form = {
        "token": session.refresh_token or session.token,
        "token_type_hint": hint,
        "client_id": session.client_id,
    }
    try:
        result = _http("POST", endpoints.revocation, form=form)
    except IamError:
        return False
    return 200 <= result.status < 300


# --------------------------------------------------------------------------- the stored session


def stored_session() -> Session | None:
    data = credentials.load_all()
    token = data.get(KEY_TOKEN)
    bound = bool(token) and data.get(KEY_TOKEN_PRINT) == _token_print(token or "")
    # A sign-in from 0.10.7 on keeps the environment under its own key; one from before,
    # under the old one, which is still read.
    api_url = (data.get(KEY_ENVIRONMENT) if bound else None) or data.get(KEY_API_URL)
    if not token or not api_url:
        return None
    return Session(
        api_url=api_url,
        token=token,
        source="file",
        expires_at=_parse_timestamp(data.get(KEY_EXPIRES_AT)),
        scope=data.get(KEY_SCOPE, ""),
        sub=data.get(KEY_SUB, ""),
        email=data.get(KEY_EMAIL, ""),
        name=data.get(KEY_NAME, ""),
        # 0.7.0 to 0.10.0 recorded aisquare-cli and never read it back. A file without
        # the key is read as theirs, which is what it was before this line read it.
        client_id=data.get(KEY_CLIENT_ID) or FALLBACK_CLIENT_ID,
        # Up to 0.10.6 no issuer was recorded: such a sign-in was made at its API's /o
        # (Session.issued_by), and its token goes back there and nowhere else. The keys
        # from 0.10.7 on, beside another token than the one they were written with, are an
        # older rlx's sign-in over this one's: not read.
        issuer=data.get(KEY_ISSUER, "") if bound else "",
        refresh_token=data.get(KEY_REFRESH_TOKEN, "") if bound else "",
        sign_in_ends_at=_parse_timestamp(data.get(KEY_SIGN_IN_ENDS_AT)) if bound else None,
    )


def env_session(api_url: str | None = None) -> Session | None:
    token = os.environ.get(TOKEN_ENV_VAR, "").strip()
    if not token:
        return None
    return Session(api_url=api_url or resolve_api_url(), token=token, source="env")


def current_session(api_url: str | None = None) -> Session | None:
    """The environment token wins, read-only; otherwise the file.

    A stored sign-in from before the move (:func:`from_before_the_move`) is no session to
    use: it raises ``sign_in_moved``, with the one line to say (:func:`moved_line`), so no
    command sends its token to the old address.
    """
    session = env_session(api_url) or stored_session()
    if session is not None and from_before_the_move(session):
        raise IamError("sign_in_moved", moved_line())
    return session


def from_before_the_move(session: Session) -> bool:
    """Whether ``session`` is a sign-in stored before its environment's sign-in moved.

    Told apart by what is stored, never by asking anybody: it was made at its API's own
    ``/o`` (no issuer was recorded, :attr:`Session.issued_by`), and the environment's
    sign-in now has an address of its own (:func:`sign_in_for`). A sign-in made with
    ``AISQUARE_ISSUER`` records that issuer, so it is never taken for one.
    """
    if session.source != "file" or session.issuer:
        return False
    try:
        now_at = sign_in_for(session.api_url).issuer
    except IamError:
        return False  # an address that is refused is said where it is used, not here
    return now_at.rstrip("/") != default_issuer(session.api_url).rstrip("/")


def give_back_from_before_the_move(session: Session) -> str:
    """Give a sign-in from before the move back to the address that issued it (RFC 7009), as
    the program it was issued to: ``"given back"`` when that address took it, ``"refused"``
    when it answered without taking it (a refusal, or a redirect, which is not followed), and
    ``"no answer"`` when nothing came back.

    It is the one call that goes to the old address, so it asks no discovery document first:
    it goes to the revocation path that the API's own ``/o`` served before the move, the one
    0.10.6 fell back to. No redirect is followed: the token goes there and nowhere else.
    """
    form = {
        "token": session.token,
        "token_type_hint": "access_token",
        "client_id": session.client_id,
    }
    try:
        result = _http(
            "POST", f"{session.issued_by}/revoke_token/", form=form, follow_redirects=False
        )
    except IamError:
        return "no answer"
    return "given back" if 200 <= result.status < 300 else "refused"


def moved_line() -> str:
    """What a sign-in from before the move says, from every command."""
    return "AISquare's sign-in has moved." + prog.shell_advice(
        f" Sign in once more: {prog.word()} login"
    )


def signed_in_quietly() -> Session | None:
    """The sign-in when there is one, else ``None`` — for a call that must never cost the command.

    :func:`current_session` raises when the credentials file cannot be read.
    The callers are best-effort revokes of keys the CLI minted, and one that has
    no session to revoke with leaves the key owed, not lost
    (``destinations.revoke_owed``), so an unreadable file is simply no session.
    """
    try:
        return current_session()
    except IamError:
        return None


def store_session(
    *,
    api_url: str,
    token: str,
    expires_in: int | None,
    scope: str,
    claims: dict[str, Any],
    client_id: str,
    issuer: str = "",
    refresh_token: str = "",
    sign_in_ends_at: datetime | None = None,
) -> Session:
    """Store a sign-in as this file's one session, in one write.

    ``issuer`` is the sign-in service that issued ``token``, empty for a token whose issuer
    is not known; ``refresh_token`` renews it, and ``sign_in_ends_at`` is when the sign-in
    ends, as the sign-in service said it. The environment's name goes under
    :data:`KEY_ENVIRONMENT`, and the key an rlx of 0.10.6 reads goes out in the same write.
    """
    expires_at = _now() + timedelta(seconds=int(expires_in)) if expires_in else None
    values = {
        KEY_ENVIRONMENT: api_url,
        KEY_TOKEN: token,
        KEY_EXPIRES_AT: expires_at.isoformat() if expires_at else "",
        KEY_SCOPE: scope,
        KEY_SUB: str(claims.get("sub", "")),
        KEY_EMAIL: str(claims.get("email", "")),
        KEY_NAME: str(claims.get("name", "")),
        # The client the token was issued to, read back to revoke it as that client.
        # Still one session per file: a sign-in as either client replaces the other's.
        KEY_CLIENT_ID: client_id,
        # Where the token goes back to, and the only place it ever goes back to.
        KEY_ISSUER: issuer,
        KEY_REFRESH_TOKEN: refresh_token,
        KEY_SIGN_IN_ENDS_AT: sign_in_ends_at.isoformat() if sign_in_ends_at else "",
        KEY_TOKEN_PRINT: _token_print(token),
    }
    # store() merges only non-empty values. Replace this session's keys first
    # so an unknown expiry or omitted claim cannot survive from the old token —
    # in ONE write, not a `drop` followed by a `store`. That pair rewrote the
    # whole file twice and restricted it twice, which on Windows is four
    # `icacls` subprocesses per sign-in, each with a 15 second timeout, and two
    # separate moments with the token on disk before the DACL was applied.
    _, restricted = credentials.store(**values, replace=CREDENTIAL_KEYS)
    if not restricted:
        # The third secret in this file, and the one that had no report. The API
        # key says so through `lifecycle.initialize` and the serve token through
        # `mcp_server.serve_token`; a session token is no less worth saying out
        # loud, and this is the only place that knows. The returned session
        # carries it too, for the fleet UI, which never sees this line.
        print(f"warning: {unrestricted_warning()}", file=sys.stderr)
    return Session(
        api_url=api_url,
        token=token,
        source="file",
        expires_at=expires_at,
        scope=scope,
        sub=values[KEY_SUB],
        email=values[KEY_EMAIL],
        name=values[KEY_NAME],
        unrestricted=not restricted,
        client_id=client_id,
        issuer=issuer,
        refresh_token=refresh_token,
        sign_in_ends_at=sign_in_ends_at,
    )


def _token_print(token: str) -> str:
    """The first 16 hex signs of the token's SHA-256: enough to tell two tokens apart, and
    nothing to sign in with."""
    import hashlib

    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def unrestricted_warning(*, signed_out: bool = False) -> str:
    """What to say when the credentials file could not be restricted to this account.

    Signed in, what is exposed is the session token just stored; signed out,
    it is what the rewritten file still holds (the API key, the serve token).
    """
    exposed = "the credentials left in it" if signed_out else "your session token"
    return (
        f"could not restrict {paths.credentials_path()} to your account — "
        f"other users on this machine may be able to read {exposed}."
    )


def clear_session() -> bool:
    """Forget the stored session; whether the file left behind is restricted to this account.

    Dropping the session rewrites the file that still holds the API key and
    the serve token, as a new file, and one that could not be restricted is
    worth the same word on stderr that storing them got. The answer is also
    returned, for the fleet UI, which never sees that line (review of the #65
    fold, round 2, F3); ``True`` when there was nothing to rewrite.
    """
    _, restricted = credentials.drop(*CREDENTIAL_KEYS)
    if not restricted:
        print(f"warning: {unrestricted_warning(signed_out=True)}", file=sys.stderr)
    return restricted


def _parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def post_json(
    url: str, body: Any, *, token: str | None = None, timeout: float = HTTP_TIMEOUT_SECONDS
) -> HttpResult:
    """POST ``body`` as JSON to ``url``, as ``token``'s bearer when one is given and anonymously
    when not: for an endpoint that takes both (the usage-sharing one, ``services.usage_share``).
    **No redirect is followed**: a 3xx comes back as the result it is, and the token goes to
    ``url`` and nowhere else.

    The caller resolves ``url`` (``resolve_api_url``, which refuses plain http away from
    loopback) and decides whether ``token`` may go there; error statuses are results, and a
    transport error is ``IamError("unreachable")``, as for every call here."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return _http(
        "POST", url, json_body=body, headers=headers, timeout=timeout, follow_redirects=False
    )


# --------------------------------------------------------------------------- calling the API


def request(
    path: str,
    *,
    method: str = "GET",
    form: dict[str, str] | None = None,
    json_body: Any | None = None,
    workspace: str | None = None,
    api_url: str | None = None,
    tolerate: tuple[int, ...] = (),
    timeout: float = HTTP_TIMEOUT_SECONDS,
) -> HttpResult:
    """Call the AISquare API as the signed-in user, renewing the token when it must.

    A token at its end is renewed before the call, and one the API refuses with a 401 is
    renewed once and the call made again (:func:`refreshed`); only then is a 401 "the
    session is gone". ``AISQUARE_TOKEN`` and a pasted token are never renewed.

    ``tolerate`` names statuses to hand back as results instead of raising:
    a 401 is normally "the session is gone", but an endpoint whose
    authentication class predates the sign-in token answers 401 to a perfectly
    live session, and the caller that knows which endpoint it is talking to is
    the one that can tell the two apart (#142).

    ``workspace`` goes out as ``X-Workspace-Id`` — the API resolves the
    workspace context from that header (an id or a workspace uid) and falls
    back to the user's personal workspace without it, never to an error, so a
    caller that means a particular workspace must always pass it (#142).
    """
    resolved = resolve_api_url(api_url)
    session = current_session(resolved)
    if session is None:
        raise IamError(
            "not_authenticated", "Not signed in." + prog.shell_advice(f" Run {prog.word()} login.")
        )
    if session.source == "file" and session.api_url != resolved:
        raise IamError(
            "api_url_mismatch",
            f"You are signed in to {session.api_url} but this command targets {resolved}."
            + prog.shell_advice(
                f" Run {prog.word()} login --api-url {resolved}, or unset {API_URL_ENV_VAR}."
            ),
        )

    def send(token: str) -> HttpResult:
        headers = {"Authorization": f"Bearer {token}"}
        if workspace:
            headers["X-Workspace-Id"] = workspace
        return _http(
            method,
            f"{resolved}/{path.lstrip('/')}",
            form=form,
            json_body=json_body,
            headers=headers,
            timeout=timeout,
        )

    session = refreshed(session)
    result = send(session.token)
    if result.status == 401 and 401 not in tolerate and session.refresh_token:
        session = refreshed(session, refused=session.token)
        result = send(session.token)
    if result.status in tolerate:
        return result
    if result.status == 401:
        raise IamError(
            "session_expired",
            "Your AISquare session has expired or was revoked."
            + prog.shell_advice(f" Run {prog.word()} login."),
        )
    if result.status == 429:
        raise IamError(
            "rate_limited",
            f"Too many requests. Try again in {max(1, result.retry_after() // 60)} minutes.",
            retry_after=result.retry_after(),
        )
    return result


# --------------------------------------------------------------------------- renewing the token


def sign_in_end(token_response: dict[str, Any]) -> datetime | None:
    """When the sign-in ends, as the sign-in service says it in its token answer:
    ``refresh_token_expires_in``, the name GitHub and Google give it. ``None`` where it says
    nothing: the end of a sign-in is the service's policy, and the client guesses none."""
    seconds = token_response.get("refresh_token_expires_in")
    if isinstance(seconds, int | float) and not isinstance(seconds, bool) and seconds > 0:
        return _now() + timedelta(seconds=float(seconds))
    return None


def ended_line() -> str:
    """What a sign-in that the server ended says: once, with the one command."""
    return "Your sign-in has ended." + prog.shell_advice(f" Sign in again: {prog.word()} login.")


def _stale(session: Session) -> bool:
    """Whether the access token ends within :data:`REFRESH_MARGIN_SECONDS`."""
    end = session.expires_at
    return end is not None and end - timedelta(seconds=REFRESH_MARGIN_SECONDS) <= _now()


def _refresh_lock_path() -> Path:
    """A lock of its own, beside the credentials file's: a slow network must not keep a
    process that stores a key waiting for the file's lock."""
    return paths.credentials_path().with_name("credentials.refresh.lock")


@contextlib.contextmanager
def renewal_lock() -> Iterator[None]:
    """Hold the lock of the sign-in's renewal (:func:`_refresh_lock_path`) for the block.

    A renewal holds it from reading the file again to writing the new pair; a sign-out holds
    it from reading the file to forgetting it, so a renewal cannot write a pair after the
    sign-out forgot the sign-in.
    """
    from aisquare.core.locking import holding

    paths.ensure_home()
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(
                holding(_refresh_lock_path(), wait_s=REFRESH_LOCK_WAIT_S, mode=0o600)
            )
        except TimeoutError as exc:
            raise IamError(
                "try_again",
                "Another rlx is renewing your sign-in and has not finished. "
                "Try again in a minute: you are still signed in.",
            ) from exc
        yield


def refreshed(session: Session, *, refused: str | None = None) -> Session:
    """``session`` with an access token that works: renewed when it is at its end, or when
    it is ``refused``, the token the server just answered 401 to.

    Many rlx processes share the file, and a refresh token is good for one refresh: the
    second use of a retired one ends the whole sign-in. So the renewal takes a lock of its
    own, reads the file again, renews only if the token there is still the old one, and
    writes the new pair in one write. The others wait for the lock and read what it wrote.

    An answer that does not arrive is asked for again at once, :data:`REFRESH_TRIES` times
    in all, with the same refresh token. Only ``invalid_grant`` ends the sign-in, and says
    so once (:func:`ended_line`); ``invalid_client`` is about the program, not the person
    (RFC 6749, section 5.2), and it, a server error or no answer keeps the sign-in, and says
    to try again. A session that cannot be renewed (``AISQUARE_TOKEN``, a pasted token, one
    from before 0.10.7) comes back as it is.
    """
    if session.source != "file" or not session.refresh_token:
        return session
    if refused is None and not _stale(session):
        return session
    with renewal_lock():
        current = stored_session()
        if current is None or not current.refresh_token:
            raise IamError(
                "not_authenticated",
                "Not signed in." + prog.shell_advice(f" Run {prog.word()} login."),
            )
        if current.token != (refused or session.token) and not _stale(current):
            return current  # another rlx renewed it meanwhile
        return _renew(current)


def _renew(current: Session) -> Session:
    """One refresh of ``current``, under the lock :func:`refreshed` holds."""
    keep = "Try again in a minute: you are still signed in." + prog.shell_advice(
        f" If it goes on, run {prog.word()} login."
    )
    try:
        endpoints = discover(current.issued_by)
    except IamError as exc:
        if exc.code != "unreachable":
            raise
        raise IamError(
            "try_again", f"Could not reach AISquare's sign-in to renew it. {keep}"
        ) from exc
    form = {
        "grant_type": "refresh_token",
        "refresh_token": current.refresh_token,
        "client_id": current.client_id,
    }
    result: HttpResult | None = None
    for _ in range(REFRESH_TRIES):
        try:
            result = _http("POST", endpoints.token, form=form)
            break
        except IamError as exc:
            if exc.code != "unreachable":
                raise
    if result is None:
        raise IamError("try_again", f"Could not reach AISquare's sign-in to renew it. {keep}")
    body = result.body if isinstance(result.body, dict) else {}
    if result.status == 200 and body.get("access_token"):
        expires_in = body.get("expires_in")
        return store_session(
            api_url=current.api_url,
            token=str(body["access_token"]),
            expires_in=int(expires_in) if expires_in else None,
            scope=str(body.get("scope") or current.scope),
            claims={"sub": current.sub, "email": current.email, "name": current.name},
            client_id=current.client_id,
            issuer=current.issuer,
            refresh_token=str(body.get("refresh_token") or current.refresh_token),
            sign_in_ends_at=sign_in_end(body) or current.sign_in_ends_at,
        )
    if result.error == "invalid_grant":
        clear_session()
        raise IamError("signed_out", ended_line())
    said = result.error or f"HTTP {result.status}"
    raise IamError("try_again", f"AISquare's sign-in did not renew it ({said}). {keep}")
