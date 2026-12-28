"""A loopback identity provider that speaks exactly the contract the CLI follows.

Discovery, RFC 8628 device authorization, a scripted token endpoint, userinfo
and RFC 7009 revocation, in the shapes ``docs/plans/aisquare-login.md``
freezes. The token endpoint answers from ``token_script`` one entry per poll
(the last entry repeats), so a test states the server's behaviour as data:
``["pending", "slow_down", "token"]``.

It knows the clients in ``clients``, ``rlx`` and ``aisquare-cli`` by default, as
the identity provider does once it serves rlx: each starts the grant at its own
page on the web app (``/rlx``, ``/cli``), a device code is bound to the client
that started it (another client's poll for it is ``invalid_grant``), and a
token is revoked only by the client it was issued to. ``clients=("aisquare-cli",)``
is a server from before that: it answers an rlx start with HTTP 401
``invalid_client``, as production and staging do (cedar-swan, live, 2026-11-18), or with 400
(``unknown_client_status``), which RFC 6749 allows where no client authentication is used.
Ahead of the client check it may answer 429 ``too_many_requests`` with ``Retry-After`` (the
per-IP device-start limit) or 503 ``temporarily_unavailable`` (the OAuth kill switch).

What a sign-in server by the open standards answers, and nothing that a private service
adds: its issuer is :attr:`IdentityProviderStub.issuer`, ``{url}/o`` (OpenID Connect
Discovery 1.0, section 4); the answer to a grant that asked for ``openid`` carries an
``id_token`` that says who signed in, made out to the client that asked (OpenID Connect
Core 1.0, section 3.1.3.7), so no second call is needed to know who it is; a ``resource``
it does not serve is ``invalid_target`` (RFC 8707, section 2); and the userinfo endpoint is
only "recommended" (Discovery, section 3), so ``userinfo=False`` is a server without one.
Each request keeps every form pair it sent in ``pairs``, because ``resource`` may come more
than once; ``form`` keeps the first value of each name. The ``id_token`` is not signed for
real: a client that has it straight from the token endpoint over TLS may take the TLS
check in place of the signature (Core, section 3.1.3.7, item 6).

A sign-in comes with a refresh token (RFC 6749, section 6), and each refresh gives a new
pair and retires the refresh token it was given (rotation). The retired one, used again
within ``lost_answer_grace`` seconds, gets the same new pair once more: a server's choice, so
that an answer lost on its way costs nothing. Used later, it ends the whole sign-in, as a
copy in a second place would. Revoking a refresh token ends its sign-in, and the access
tokens of it too (RFC 7009, section 2.1). ``skew`` moves the server's clock, and an access
token lives ``token_lifetime`` seconds by it. ``refresh_answer`` scripts the refresh:
``"invalid_client"`` (401), ``"invalid_client_400"``, ``"invalid_grant"`` or
``"server_error"``; ``lose_refresh_answers`` drops that many answers after the rotation.

Same pattern as ``tests/test_explainability_ops._gateway``: a real HTTP
server on an ephemeral port, so the code under test exercises its actual
``urllib`` path rather than a mock of it.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlparse

USER_CODE = "WDJB-MJHT"
DEVICE_CODE = "dev-code-" + "x" * 21
DISCOVERY_PATH = "/o/.well-known/openid-configuration"
RLX = "rlx"
CLI = "aisquare-cli"
#: Each client's page on the web app, as the identity provider names them.
PAGES = {RLX: "/rlx", CLI: "/cli"}


class IdentityProviderStub:
    def __init__(
        self,
        token_script: list[str] | None = None,
        *,
        discovery: bool = True,
        interval: int = 0,
        expires_in: int = 900,
        start_status: int = 200,
        discovery_overrides: dict[str, Any] | None = None,
        verification_uri: str | None = None,
        clients: tuple[str, ...] = (RLX, CLI),
        frontend: str | None = None,
        start_error: str = "temporarily_unavailable",
        unknown_client_status: int = 401,
        start_retry_after: int | None = None,
        userinfo: bool = True,
        id_token: bool = True,
        audiences: tuple[str, ...] | None = None,
        refresh: bool = True,
        threaded: bool = False,
    ) -> None:
        self.token_script = list(token_script or ["pending", "token"])
        #: Whether discovery names a userinfo endpoint, and the endpoint answers.
        self.userinfo = userinfo
        #: Whether a token answer to a grant that asked for ``openid`` carries an ``id_token``.
        self.id_token = id_token
        #: Claims laid over the ``id_token``'s own: ``{"aud": "another-program"}``, say.
        self.id_token_overrides: dict[str, Any] = {}
        #: The ``resource`` values a start may name (RFC 8707); ``None``: any.
        self.audiences = audiences
        #: The scope and the ``resource`` values each device code was started with.
        self.asked_scope: dict[str, str] = {}
        self.asked_resources: dict[str, list[str]] = {}
        #: Whether a sign-in's answer carries a refresh token.
        self.refresh = refresh
        #: Seconds the server's clock is ahead of this machine's.
        self.skew = 0.0
        self.lost_answer_grace = 60.0
        self.refresh_answer = "ok"
        self.lose_refresh_answers = 0
        #: Each sign-in, with its refresh token now and the one before, and whether it ended.
        self.families: list[dict[str, Any]] = []
        self.issued_at: dict[str, float] = {}
        self.family_of: dict[str, dict[str, Any]] = {}
        #: Every refresh request, answered or not.
        self.refreshes = 0
        #: Seconds a refresh answer is on its way, after the pair has turned.
        self.refresh_delay = 0.0
        #: How long a sign-in lasts, said in each token answer as ``refresh_token_expires_in``
        #: (as GitHub and Google say it); ``None``: the answers say nothing of it.
        self.refresh_token_lifetime: int | None = None
        #: Paths answered with a redirect to the address given, whatever else they serve.
        self.redirects: dict[str, str] = {}
        self.discovery = discovery
        self.discovery_overrides = dict(discovery_overrides or {})
        self.verification_uri = verification_uri
        self.interval = interval
        self.expires_in = expires_in
        self.start_status = start_status
        #: The ``error`` a ``start_status`` other than 200 or 429 answers with.
        self.start_error = start_error
        #: The status a start by a client not in ``clients`` gets, with ``invalid_client``.
        self.unknown_client_status = unknown_client_status
        #: A ``Retry-After`` on a start answered with ``start_status`` (a 503's, say).
        self.start_retry_after = start_retry_after
        self.clients = clients
        self.requests: list[dict[str, Any]] = []
        self.issued: list[str] = []
        #: The client each token from the token endpoint was issued to.
        self.issued_to: dict[str, str] = {}
        #: The client each device code was started by.
        self.started_by: dict[str, str] = {}
        self.revoked: list[str] = []
        #: Every revocation request, as ``(token, client_id)``, honoured or not.
        self.revocations: list[tuple[str, str]] = []
        self.claims: dict[str, Any] = {
            "sub": "uid-123",
            "email": "anmol@example.com",
            "email_verified": True,
            "name": "Anmol Majithia",
            "preferred_username": "anmol",
        }
        self.token_lifetime = 90 * 24 * 3600
        self.retry_after = 1
        self._polls = 0
        # The API behind the session (#142): what a signed-in caller can list and do.
        # ``workspaces`` rows follow /api/v2/workspaces/; ``studios`` maps a workspace
        # id (as a string) to its /api/v2/publications/ rows; ``credits`` is the
        # /api/v2/credits/balance/ payload for whichever workspace the header names.
        self.workspaces: list[dict[str, Any]] = []
        self.studios: dict[str, list[dict[str, Any]]] = {}
        self.credits: dict[str, Any] | None = None
        self.page_size = 50
        #: "ok" mints keys; "token_not_valid" is what the API says TODAY to a sign-in
        #: token on the key endpoints (their authentication class predates OAuth).
        self.key_mint = "ok"
        self.minted: list[dict[str, Any]] = []
        self.revoked_keys: list[str] = []
        #: Workspace keys the API knows besides the minted ones (a key attached by hand).
        self.accepted_keys: list[str] = []
        #: Agent-name → studio bindings written through the routing endpoint, per workspace.
        self.bindings: dict[str, dict[str, int]] = {}
        #: "ok" binds; "forbidden" is what a key whose owner is neither OWNER/ADMIN
        #: nor the studio's owner gets (403, per name).
        self.routing = "ok"
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:  # silence the test log
                return

            def _record(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8") if length else ""
                form = {k: v[0] for k, v in parse_qs(raw).items()}
                content_type = self.headers.get("Content-Type") or ""
                body = json.loads(raw) if raw and "json" in content_type else None
                pairs = parse_qsl(raw) if "form" in content_type else []
                parsed = urlparse(self.path)
                record = {
                    "method": self.command,
                    "path": parsed.path,
                    "query": {k: v[0] for k, v in parse_qs(parsed.query).items()},
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "form": form,
                    "pairs": pairs,
                    "json": body,
                }
                stub.requests.append(record)
                return record

            def _send(
                self, status: int, body: Any = None, headers: dict[str, str] | None = None
            ) -> None:
                payload = json.dumps(body).encode("utf-8") if body is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:
                record = self._record()
                stub.route(self, record)

            def do_POST(self) -> None:
                record = self._record()
                stub.route(self, record)

            def do_PUT(self) -> None:
                record = self._record()
                stub.route(self, record)

        # One request at a time, unless a test needs two at once (a logout while a renewal's
        # answer is on its way).
        server = ThreadingHTTPServer if threaded else HTTPServer
        self._server = server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        #: The web app's origin, where the sign-in pages are: the API's own by default.
        self.frontend = frontend or self.url
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    # ---- behaviour ----------------------------------------------------------

    def route(self, handler: Any, record: dict[str, Any]) -> None:
        path = record["path"]
        if path in self.redirects:
            handler._send(302, None, {"Location": self.redirects[path]})
            return
        if path == DISCOVERY_PATH:
            if not self.discovery:
                handler._send(404, {"detail": "Not found."})
                return
            document = {
                "issuer": self.issuer,
                "device_authorization_endpoint": f"{self.url}/o/device-authorization/",
                "token_endpoint": f"{self.url}/o/token/",
                "userinfo_endpoint": f"{self.url}/o/userinfo/",
                "revocation_endpoint": f"{self.url}/o/revoke_token/",
                "jwks_uri": f"{self.url}/o/.well-known/jwks.json",
                "grant_types_supported": ["urn:ietf:params:oauth:grant-type:device_code"],
                "scopes_supported": ["openid", "profile", "email", "aisquare"],
            }
            if not self.userinfo:
                del document["userinfo_endpoint"]
            document.update(self.discovery_overrides)
            handler._send(200, document)
            return
        if path == "/o/device-authorization/":
            if self.start_status == 429:
                handler._send(
                    429,
                    {"error": "too_many_requests", "error_description": "Too many requests."},
                    {"Retry-After": str(self.retry_after)},
                )
                return
            if self.start_status != 200:
                said = (
                    {"Retry-After": str(self.start_retry_after)}
                    if self.start_retry_after is not None
                    else None
                )
                handler._send(self.start_status, {"error": self.start_error}, said)
                return
            client = record["form"].get("client_id", "")
            if client not in self.clients:
                handler._send(
                    self.unknown_client_status,
                    {"error": "invalid_client", "error_description": "Unknown client_id."},
                )
                return
            resources = [value for name, value in record["pairs"] if name == "resource"]
            if self.audiences is not None and any(r not in self.audiences for r in resources):
                handler._send(
                    400,
                    {
                        "error": "invalid_target",
                        "error_description": "A resource asked for is not served here.",
                    },
                )
                return
            self.started_by[DEVICE_CODE] = client
            self.asked_scope[DEVICE_CODE] = record["form"].get("scope", "")
            self.asked_resources[DEVICE_CODE] = resources
            page = self.verification_uri or f"{self.frontend}{PAGES[client]}"
            handler._send(
                200,
                {
                    "device_code": DEVICE_CODE,
                    "user_code": USER_CODE,
                    "verification_uri": page,
                    "verification_uri_complete": f"{page}?code={USER_CODE}",
                    "expires_in": self.expires_in,
                    "interval": self.interval,
                },
            )
            return
        if path == "/o/token/":
            self._token(handler, record)
            return
        if path == "/o/userinfo/" and self.userinfo:
            bearer = record["headers"].get("authorization", "").removeprefix("Bearer ").strip()
            if self.live(bearer):
                handler._send(200, self.claims)
            else:
                handler._send(401, {"error": "invalid_token"})
            return
        if path == "/o/revoke_token/":
            token, client = record["form"].get("token", ""), record["form"].get("client_id", "")
            self.revocations.append((token, client))
            # RFC 7009 2.1: a token issued to another client is refused, and stays live.
            # (A token the test added to ``issued`` by hand has no client and is revoked.)
            if self.issued_to.get(token, client) != client:
                handler._send(400, {"error": "unauthorized_client"})
                return
            for family in self.families:
                if token in (family["now"], family["before"]):
                    family["off"] = True
            self.revoked.append(token)
            handler._send(200)
            return
        if path == "/api/v1/ping/":
            bearer = record["headers"].get("authorization", "").removeprefix("Bearer ").strip()
            if self.live(bearer):
                handler._send(
                    200, {"pong": True, "workspace": record["headers"].get("x-workspace-id")}
                )
            else:
                handler._send(401, {"detail": "Given token not valid", "code": "token_not_valid"})
            return
        if path.startswith("/api/v2/"):
            self._api(handler, record, path)
            return
        handler._send(404, {"detail": "no route"})

    # ---- the API behind the session (#142) -----------------------------------

    def _signed_in(self, record: dict[str, Any]) -> bool:
        bearer = record["headers"].get("authorization", "").removeprefix("Bearer ").strip()
        return self.live(bearer)

    def now(self) -> float:
        return time.time() + self.skew

    def live(self, token: str) -> bool:
        """An access token the server takes: issued, not revoked, not past its life by the
        server's clock, and of a sign-in that has not ended."""
        if token not in self.issued or token in self.revoked:
            return False
        if self.now() >= self.issued_at.get(token, self.now()) + self.token_lifetime:
            return False
        family = self.family_of.get(token)
        return family is None or not family["off"]

    def _page(self, record: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
        """The API's envelope: ``count/next/previous/page/page_size/total/results``."""
        page = int(record["query"].get("page", "1"))
        # ``page_size`` is the server's MAXIMUM, as the real API's is (100): a
        # client may ask for less, never for more — which is how a test makes a
        # three-row listing span two pages.
        size = min(int(record["query"].get("page_size", self.page_size)), self.page_size)
        start = (page - 1) * size
        chunk = rows[start : start + size]
        more = start + size < len(rows)
        here = f"{self.url}{record['path']}"
        return {
            "count": len(rows),
            "next": f"{here}?page={page + 1}&page_size={size}" if more else None,
            "previous": None if page == 1 else f"{here}?page={page - 1}",
            "page": page,
            "page_size": size,
            "total": len(rows),
            "results": chunk,
        }

    def _workspace_rows(self, record: dict[str, Any]) -> list[dict[str, Any]] | None:
        """The studios of the workspace ``X-Workspace-Id`` names (id or uid); ``None`` if none."""
        header = record["headers"].get("x-workspace-id")
        if not header:
            return None
        for workspace in self.workspaces:
            if header in (str(workspace.get("id")), str(workspace.get("uid"))):
                return self.studios.get(str(workspace["id"]), [])
        return None

    def _api_key_ok(self, record: dict[str, Any]) -> bool:
        key = record["headers"].get("x-api-key", "")
        return bool(key) and (
            key in self.accepted_keys or any(k["api_key"] == key for k in self.minted)
        )

    def _api(self, handler: Any, record: dict[str, Any], path: str) -> None:
        # The routing endpoints take an API KEY (the gateway calls them with the
        # ingest key); like the real ones they do not take a sign-in token.
        if "/agents/" in path and path.startswith("/api/v2/iam/workspaces/"):
            if not self._api_key_ok(record):
                handler._send(401, {"detail": "Given token not valid", "code": "token_not_valid"})
                return
            # /api/v2/iam/workspaces/<id>/agents/[<name>/]
            segments = [s for s in path.split("/") if s]
            workspace_id = segments[4]
            if record["method"] == "PUT" and len(segments) == 7:
                agent = segments[6]
                if self.routing == "forbidden":
                    handler._send(403, {"detail": "You must be a workspace OWNER/ADMIN …"})
                    return
                body = record["json"] or {}
                studio = int(body.get("publication_id", 0))
                known = {s["id"] for s in self.studios.get(workspace_id, [])}
                if studio not in known:
                    handler._send(404, {"detail": "Publication not found."})
                    return
                self.bindings.setdefault(workspace_id, {})[agent] = studio
                handler._send(
                    200,
                    {
                        "name": agent,
                        "workspace_id": int(workspace_id),
                        "publication_id": studio,
                        "publication_name": next(
                            s["name"] for s in self.studios[workspace_id] if s["id"] == studio
                        ),
                    },
                )
                return
            if record["method"] == "GET" and len(segments) == 6:
                rows = [
                    {"name": agent, "workspace_id": int(workspace_id), "publication_id": studio}
                    for agent, studio in self.bindings.get(workspace_id, {}).items()
                ]
                handler._send(200, rows)
                return
            handler._send(404, {"detail": "no route"})
            return
        if not self._signed_in(record):
            handler._send(
                401, {"detail": "Authentication credentials were not provided.", "code": "na"}
            )
            return
        if path == "/api/v2/workspaces/":
            needle = record["query"].get("q", "").lower()
            rows = [w for w in self.workspaces if needle in str(w.get("name", "")).lower()]
            handler._send(200, self._page(record, rows))
            return
        if path == "/api/v2/publications/":
            # The real API falls back to the caller's personal workspace when the
            # header names nothing it knows, rather than failing; the stub has no
            # personal workspace, so a wrong header buys an empty page.
            studios = self._workspace_rows(record) or []
            handler._send(200, self._page(record, studios))
            return
        if path == "/api/v2/credits/balance/":
            if self._workspace_rows(record) is None:
                handler._send(
                    400, {"error": "Workspace context required. Please select a workspace."}
                )
            elif self.credits is None:
                handler._send(404, {"detail": "Not found."})
            else:
                handler._send(200, self.credits)
            return
        if path == "/api/v2/iam/workspace-api-key/" and record["method"] == "POST":
            if self.key_mint == "token_not_valid":
                handler._send(401, {"detail": "Given token not valid", "code": "token_not_valid"})
                return
            body = record["json"] or {}
            key = {
                "uid": f"key-{len(self.minted) + 1}",
                "name": body.get("name", ""),
                "api_key": f"AIS_minted{len(self.minted) + 1}_{'x' * 20}",
                "workspace_id": body.get("workspace_id"),
                "scopes": body.get("scopes", ["*"]),
                "is_active": True,
                "last_used_at": None,
                "created_at": "2026-09-13T10:00:00Z",
            }
            self.minted.append(key)
            handler._send(201, key)
            return
        if path.startswith("/api/v2/iam/workspace-api-key/") and path.endswith("/revoke/"):
            if self.key_mint == "token_not_valid":
                handler._send(401, {"detail": "Given token not valid", "code": "token_not_valid"})
                return
            self.revoked_keys.append(path.split("/")[-3])
            handler._send(204)
            return
        handler._send(404, {"detail": "no route"})

    def _token(self, handler: Any, record: dict[str, Any]) -> None:
        if record["form"].get("grant_type") == "refresh_token":
            self._refresh(handler, record)
            return
        code, client = record["form"].get("device_code"), record["form"].get("client_id")
        if code != DEVICE_CODE or client is None or self.started_by.get(code) != client:
            # An unknown code, or one another client started: bound to its client.
            handler._send(400, {"error": "invalid_grant"})
            return
        step = self.token_script[min(self._polls, len(self.token_script) - 1)]
        self._polls += 1
        if step == "pending":
            handler._send(400, {"error": "authorization_pending"})
        elif step == "slow_down":
            handler._send(400, {"error": "slow_down", "interval": 10})
        elif step == "denied":
            handler._send(400, {"error": "access_denied"})
        elif step == "expired":
            handler._send(400, {"error": "expired_token"})
        elif step == "rate_limited":
            handler._send(429, {"error": "rate_limited"}, {"Retry-After": str(self.retry_after)})
        elif step == "paused":
            handler._send(503, {"error": "temporarily_unavailable"})
        elif step == "token":
            token = self.issue(client)
            scope = self.asked_scope.get(code, "") or "openid profile email aisquare"
            answer: dict[str, Any] = {
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": self.token_lifetime,
                "scope": scope,
            }
            if self.id_token and "openid" in scope.split():
                answer["id_token"] = self.make_id_token(client)
            if self.refresh:
                family = {
                    "client": client,
                    "scope": scope,
                    "now": f"aisqr_{len(self.families):02d}a" + "r" * 40,
                    "before": None,
                    "turned": 0.0,
                    "off": False,
                    "last": None,
                    "ends": self.now() + (self.refresh_token_lifetime or 0),
                }
                self.families.append(family)
                self.family_of[token] = family
                answer["refresh_token"] = family["now"]
                if self.refresh_token_lifetime is not None:
                    answer["refresh_token_expires_in"] = self.refresh_token_lifetime
            handler._send(200, answer)
        else:  # pragma: no cover - a typo in a test script
            handler._send(500, {"error": f"unknown script step {step}"})

    def issue(self, client_id: str) -> str:
        """A token as the token endpoint issues one to ``client_id``: live, and that client's."""
        token = f"aisq_{len(self.issued):02d}" + "t" * 41
        self.issued.append(token)
        self.issued_to[token] = client_id
        self.issued_at[token] = self.now()
        return token

    def _refresh(self, handler: Any, record: dict[str, Any]) -> None:
        """RFC 6749, section 6, with rotation: see the module's docstring."""
        self.refreshes += 1
        given, client = record["form"].get("refresh_token"), record["form"].get("client_id")
        scripted = {
            "invalid_client": (401, "invalid_client"),
            "invalid_client_400": (400, "invalid_client"),
            "invalid_grant": (400, "invalid_grant"),
            "server_error": (500, "server_error"),
        }.get(self.refresh_answer)
        if scripted is not None:
            handler._send(scripted[0], {"error": scripted[1]})
            return
        for family in self.families:
            if family["client"] != client or given not in (family["now"], family["before"]):
                continue
            if family["off"]:
                break
            if given == family["before"]:
                if self.now() - family["turned"] <= self.lost_answer_grace and family["last"]:
                    handler._send(200, family["last"])  # the same new pair, once more
                    return
                family["off"] = True  # a copy, used late: the whole sign-in ends
                break
            token = self.issue(client)
            self.family_of[token] = family
            turned = f"aisqr_{len(self.families):02d}{self.refreshes:02d}" + "r" * 38
            family["before"], family["now"], family["turned"] = given, turned, self.now()
            family["last"] = {
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": self.token_lifetime,
                "scope": family["scope"],
                "refresh_token": turned,
            }
            if self.refresh_token_lifetime is not None:
                family["last"]["refresh_token_expires_in"] = int(family["ends"] - self.now())
            if self.refresh_delay:
                time.sleep(self.refresh_delay)  # turned; the answer is on its way
            if self.lose_refresh_answers:
                self.lose_refresh_answers -= 1
                handler.close_connection = True  # the answer is lost on its way
                return
            handler._send(200, family["last"])
            return
        handler._send(400, {"error": "invalid_grant", "error_description": "not valid"})

    def refresh_token(self) -> str:
        """The refresh token the newest sign-in holds now."""
        return str(self.families[-1]["now"])

    @property
    def issuer(self) -> str:
        """The sign-in server's issuer: the prefix of its discovery document's address."""
        return f"{self.url}/o"

    def make_id_token(self, client_id: str) -> str:
        """An ``id_token`` as the token endpoint gives it to ``client_id``: who signed in,
        for that client, from this issuer, valid an hour; ``id_token_overrides`` on top."""

        def part(value: dict[str, Any]) -> str:
            raw = json.dumps(value).encode("utf-8")
            return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

        now = int(time.time())
        claims: dict[str, Any] = {
            **self.claims,
            "iss": self.issuer,
            "aud": client_id,
            "iat": now,
            "exp": now + 3600,
            "auth_time": now,
        }
        claims.update(self.id_token_overrides)
        return ".".join((part({"alg": "RS256", "typ": "JWT"}), part(claims), "c2lnbmF0dXJl"))

    def resources(self) -> list[str]:
        """The ``resource`` values of the last device start, in the order they were sent."""
        starts = [r for r in self.requests if r["path"] == "/o/device-authorization/"]
        return (
            [value for name, value in starts[-1]["pairs"] if name == "resource"] if starts else []
        )

    # ---- introspection for assertions ---------------------------------------

    def paths(self) -> list[str]:
        return [request["path"] for request in self.requests]

    def polls(self) -> int:
        return self._polls

    def starts(self) -> list[str]:
        """The client of each device-authorization request, in order."""
        return [
            r["form"].get("client_id", "")
            for r in self.requests
            if r["path"] == "/o/device-authorization/"
        ]

    def polled_as(self) -> list[str]:
        """The client of each token-endpoint request, in order."""
        return [r["form"].get("client_id", "") for r in self.requests if r["path"] == "/o/token/"]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
