"""The deployments rlx knows: the API host a session belongs to and the endpoints beside it.

One table, read by the sign-in (``services.iam``) and by the choice of where a project's
traces go (``services.destinations``). It lived in the second until the sign-in needed it
too; ``core`` is where both can read it without importing each other.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Environment:
    """One deployment: the API host a session belongs to and the tracing endpoints beside it.

    ``proxy_url`` is the hosted ``claude_code`` proxy as the cutover runbook
    records it (the public ``:9443`` listener in front of the proxy's 9090);
    ``None`` where none is recorded, in which case the target keeps whatever
    proxy it has and ``explainability doctor --live`` says so.

    ``issuer`` is the sign-in service's address, its OpenID issuer, which is on a host of its
    own; ``None`` where none is recorded, in which case the API is its own sign-in service, at
    ``{api_url}/o``, as every one was before the sign-in moved. ``services`` are the
    ``resource`` values a sign-in asks a token for (RFC 8707), one for each service rlx calls
    with it, and ``scopes`` the scopes it asks for beyond ``openid profile email``. A service
    goes into the list only once the sign-in service serves it there: one it does not serve
    stops every sign-in (``invalid_target``).
    """

    name: str
    api_hosts: tuple[str, ...]
    gateway_url: str
    proxy_url: str | None
    dashboard_url: str
    issuer: str | None = None
    services: tuple[str, ...] = ()
    scopes: tuple[str, ...] = ()


#: Measured 2026-09-13 from AISquare-Explainability-SDK ``docs/DEPLOYMENT.md``
#: (gateway hosts: "those three URLs are the complete list"), this repo's
#: ``docs/runbooks/explainability-prod-cutover.md`` (proxy listeners) and
#: ``docs/plans/aisquare-login.md`` §2 (API hosts per environment). ``dev``
#: keeps the legacy dotted staging gateway name on purpose — that IS its host.
#: So is its proxy: a proxy ships to the one gateway it was started with, and
#: each deployment's is the one beside its gateway. The runbook recorded the
#: dotted ``:9443`` as staging's, from before that box became dev (the SDK's
#: ``deploy-dev.yml``), and ``stg`` sent staging's model traffic and key to
#: dev's gateway; staging's own answered at its gateway's host on 2026-09-25
#: (final review of #203, EX4).
ENVIRONMENTS: tuple[Environment, ...] = (
    Environment(
        name="prod",
        api_hosts=("api.aisquare.studio",),
        gateway_url="https://explainability-api.aisquare.studio",
        proxy_url="https://explainability-api.aisquare.studio:9443",
        dashboard_url="https://x.aisquare.studio",
    ),
    Environment(
        name="stg",
        api_hosts=("stg-api.aisquare.studio",),
        gateway_url="https://stg-explainability-api.aisquare.studio",
        proxy_url="https://stg-explainability-api.aisquare.studio:9443",
        dashboard_url="https://stg-x.aisquare.studio",
    ),
    Environment(
        name="dev",
        api_hosts=("studio-api-dev.aisquare.com",),
        gateway_url="https://stg-explainability.api.aisquare.studio",
        proxy_url="https://stg-explainability.api.aisquare.studio:9443",
        dashboard_url="https://dev-x.aisquare.com",
    ),
    Environment(
        name="local",
        api_hosts=("localhost", "127.0.0.1"),
        gateway_url="http://localhost:8000",
        proxy_url="http://127.0.0.1:9090",
        dashboard_url="http://localhost:3005",
    ),
)


def environment_for(api_url: str) -> Environment | None:
    """The deployment an API URL belongs to, or ``None`` for a host this table does not know.

    Matched on the host alone: the scheme and a port are how a local stack is
    reached, not which deployment it is. An unknown host is not an error here —
    :func:`environment_name` still yields a target name for it — it only means
    no gateway or proxy can be filled in, and ``use`` says so.
    """
    host = (urlsplit(api_url).hostname or "").lower()
    for environment in ENVIRONMENTS:
        if host in environment.api_hosts:
            return environment
    return None


def environment_name(api_url: str) -> str:
    """The target name for a session's API: the deployment's, else its bare host."""
    known = environment_for(api_url)
    if known is not None:
        return known.name
    return (urlsplit(api_url).hostname or api_url).lower()
