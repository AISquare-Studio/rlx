"""Whether this computer can find an agent's API again after a network outage (NR1).

While a network refuses name lookups, macOS's resolver can keep a lookup that came back empty
as a negative cache entry, and each further empty answer keeps it for longer, up to about 75
minutes. A name asked for often during an outage can then stay "not found" after the network
is back, while names cached as found keep working: every turn of an agent whose API is that
name fails, and a DNS flush, Wi-Fi off and on or a reboot clears it.

This module is the pure half: what is a network failure (:func:`network_failure`), the check
(:func:`api_dns_state`: ``ok``, ``offline`` or ``stale`` for one API host, or ``proxied``
where a proxy looks the name up and no local answer says anything), the words each state says,
and the flush a person may run (:func:`flush_argv`, :func:`flush_dns`). Who runs the check and
picks the agents back up is ``services.net_back``'s. Everything here is stdlib, for the tray's
process, which loads no config's models.

The check asks the system resolver only, as Claude Code does: no packet to the LAN (no Local
Network prompt) and no third-party DNS server. Its route test is a UDP ``connect()``, which
sends no packet: it fails at once when the computer has no route to the address.

Known limits:

- A ``NO_PROXY`` entry with a trailing dot (``api.anthropic.com.``) takes the host out of
  Claude Code's proxy (measured on 2.1.353) but not out of :func:`agents_proxy`'s, which then
  says ``proxied`` of an agent that goes direct, and rlx never continues it (a follow-up, from
  the review of NR1's round 4).
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

API_HOST: Final = "api.anthropic.com"
"""Where Claude Code's requests go, and rlx's usage reads."""
CONTROL_HOSTS: Final = ("github.com", "apple.com")
"""Two names any working network finds: one of them found while the API is not is the API
remembered as not found (``stale``); neither found is ``offline``."""
LOOKUP_SECONDS: Final = 5.0
"""How long one lookup may take before it counts as not found: a resolver that hangs in an
outage holds no caller longer."""

NetState = Literal["ok", "offline", "stale", "proxied"]
OK: Final = "ok"
OFFLINE: Final = "offline"
STALE: Final = "stale"
PROXIED: Final = "proxied"
"""Not checked: requests to the host go through a proxy (:func:`agents_proxy`), which looks the
name up itself, so what this computer's resolver says of it means nothing."""
STATES: Final = (OK, OFFLINE, STALE, PROXIED)
SETTLED: Final = (OK, PROXIED)
"""The states nothing waits out: the API is found, or rlx cannot judge it (a proxy's)."""
UNKNOWN: Final = "unknown"
"""What a row says of a network failure whose API host rlx does not know (``net_back.api_host``):
never checked, and never continued by rlx; the person retries it."""
SENDING: Final = "sending"
"""What a row says while rlx's continue sits in the agent's box, its Enter not through yet
(``net_back.continue_agent``): rlx presses it once the pane answers, so it is no need yet."""
UNSENT: Final = "unsent"
"""What a row says once rlx gave up sending its continue, which still sits in the agent's box:
the person opens the agent and presses Enter."""

Address = tuple[int, str]
"""An address a lookup found: its family (``socket.AF_INET`` or ``AF_INET6``) and the text."""
Lookup = Callable[[str], Sequence[Address]]
Route = Callable[[int, str], bool]

# --- which failures are the network's -----------------------------------------------------------

NETWORK_CODES: Final = (
    "ENOTFOUND",
    "EAI_AGAIN",
    "ECONNREFUSED",
    "EHOSTUNREACH",
    "ENETUNREACH",
    "ETIMEDOUT",
    "ECONNRESET",
)
"""The error codes Claude Code names when a request never reached the API."""
NETWORK_WORDS: Final = (
    "Can't reach the API server",
    "No internet route",
    "Connection lost mid-response",
    "Connection lost before a response",
    "Connection refused",
    "Connection error",
    "Unable to connect to API. Check your internet connection",
)
"""What Claude Code says of the same, where a code may be missing."""
TIMED_OUT_WORDS: Final = ("Request timed out",)
"""What Claude Code says of a request the API did not answer in time (2.1.353). It is the
network's only while rlx's own check of the agent's API host fails at that moment: a link that
stays up with nothing behind it (a captive Wi-Fi, a dead line behind the router) times out
rather than failing. With the API's name found it is a slow API, which no continue helps
(``team.hook_stop_failure``, ``net_back.found_down``)."""
FOUND_DOWN: Final = "(rlx's check found the network down)"
"""What a timed-out turn's line ends with once rlx's own check found the network down then: that
line is the network's (:func:`network_failure`) wherever it is read, on the board and in the
rows."""
_CODES = re.compile(r"\b(?:" + "|".join(NETWORK_CODES) + r")\b")
_WORDS = re.compile(
    "|".join(re.escape(words) for words in (*NETWORK_WORDS, FOUND_DOWN)), re.IGNORECASE
)
_TIMED_OUT = re.compile("|".join(re.escape(words) for words in TIMED_OUT_WORDS), re.IGNORECASE)
_NOT_THE_NETWORK = re.compile(
    r"rate_limit|auth|login|unauthori[sz]ed|credential|billing|credit|payment", re.IGNORECASE
)
"""An error kind that is the account's, whatever its message says: a usage limit, a login, the
credit."""


def network_failure(failure: str) -> bool:
    """Whether ``failure``, a ``turn_failed`` line (``<error>: <message>``), says the request
    never reached the API or lost it on the way: the network's, which comes back by itself.
    A usage limit, an expired login, credit run out and an overloaded API are not; a request
    that timed out is only once rlx's own check found the network down (:data:`FOUND_DOWN`)."""
    error, _, message = failure.partition(":")
    if _NOT_THE_NETWORK.search(error):
        return False
    return bool(_CODES.search(message) or _WORDS.search(message))


def timed_out(failure: str) -> bool:
    """Whether ``failure``, a ``turn_failed`` line, says the API did not answer in time
    (:data:`TIMED_OUT_WORDS`) and is not the account's: the network's only on rlx's own check
    (:data:`FOUND_DOWN`)."""
    error, _, message = failure.partition(":")
    return not _NOT_THE_NETWORK.search(error) and bool(_TIMED_OUT.search(message))


# --- the check ------------------------------------------------------------------------------------


def _system_lookup(host: str) -> list[Address]:
    """``host``'s addresses from the system resolver, as Claude Code finds them; the suite
    replaces this (``tests/conftest.py::no_real_dns``)."""
    found = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [(family, str(sockaddr[0])) for family, _type, _proto, _name, sockaddr in found]


def _system_route(family: int, address: str) -> bool:
    """Whether this computer has a route to ``address``: a UDP ``connect()``, which sends no
    packet and fails at once without one. The suite replaces this (``no_real_dns``)."""
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.connect((address, 443))
    except OSError:
        return False
    return True


PROXY_VARIABLES: Final = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY")
"""The variables an agent's API requests take their proxy from, the first one set, each in either
case: Claude Code 2.1.353 sent a turn's requests through the proxy any one of them named alone
(measured; review of NR1, round 3). ``NO_PROXY`` takes a host out of it (:func:`_no_proxy`)."""
PROXY_NAMES: Final = tuple(
    name for each in (*PROXY_VARIABLES, "NO_PROXY") for name in (each.lower(), each)
)
"""Every name :func:`agents_proxy` reads, in either case."""


def agents_proxy(host: str, environ: Mapping[str, str] | None = None) -> str | None:
    """The proxy an agent's requests to ``host`` go through, or ``None`` for direct: the proxy
    variables of ``environ`` (this process's when ``None``) alone, as Claude Code reads them for
    its API (:data:`PROXY_VARIABLES`, with ``NO_PROXY`` over them). A proxy set only in the
    system's own network settings (macOS's, Windows') is not its: ``urlopen``, and so
    ``core.tls.https_proxy`` for rlx's own requests, would use it, while the agent goes direct
    and its API's name is this computer's to find (review of NR1, round 2)."""
    source = os.environ if environ is None else environ
    for name in PROXY_VARIABLES:
        proxy = source.get(name.lower(), "").strip() or source.get(name, "").strip()
        if proxy:
            break
    else:
        return None
    if _no_proxy(host, source.get("no_proxy", "").strip() or source.get("NO_PROXY", "")):
        return None
    return proxy


def _no_proxy(host: str, entries: str) -> bool:
    """Whether ``NO_PROXY``'s ``entries`` take ``host``, on the API's port (443), out of the
    proxy, as Claude Code 2.1.353 reads them (measured): entries apart by commas or spaces, ``*``
    for every host; an entry is the host or a domain it is in, bare or after a ``.`` or ``*.``
    (``anthropic.com``, ``.anthropic.com``, ``*.anthropic.com``; never ``thropic.com``), and one
    with a port is for that port alone. Python's own reading (``urllib``'s ``proxy_bypass``)
    takes commas only, and none of ``*.``, a port or a space between."""
    name = host.lower().rstrip(".")
    for entry in re.split(r"[\s,]+", entries.strip().lower()):
        if entry == "*":
            return True
        domain, colon, port = entry.rpartition(":")
        if colon and port.isdigit():
            if port != "443":
                continue
            entry = domain
        entry = entry.removeprefix("*.").lstrip(".")
        if entry and (name == entry or name.endswith(f".{entry}")):
            return True
    return False


def _proxy_for(host: str, environ: Callable[[], Mapping[str, str]] | None = None) -> str | None:
    """:func:`agents_proxy` in the environment ``environ`` gives (this process's when ``None``),
    ``None`` when it cannot be read. The suite replaces this (``tests/conftest.py::no_real_dns``),
    so ``environ`` is never asked there."""
    try:
        return agents_proxy(host, None if environ is None else environ())
    except Exception:  # a proxy setting that does not read is no proxy to judge by
        return None


def _bounded(lookup: Lookup, host: str, seconds: float) -> list[Address]:
    """``lookup(host)`` in a thread of its own, at most ``seconds``: empty when it fails or
    outlives them (the thread is a daemon, and ends with its lookup)."""
    found: list[Address] = []

    def run() -> None:
        try:
            found.extend(lookup(host))
        except Exception:  # any failure is "not found": the check never raises
            return

    worker = threading.Thread(target=run, name="rlx-netcheck", daemon=True)
    worker.start()
    worker.join(seconds)
    return [] if worker.is_alive() else list(found)


def api_dns_state(
    *,
    lookup: Lookup | None = None,
    route: Route | None = None,
    seconds: float = LOOKUP_SECONDS,
    host: str = API_HOST,
    controls: Sequence[str] = CONTROL_HOSTS,
    proxy: Callable[[str], str | None] | None = None,
    environ: Callable[[], Mapping[str, str]] | None = None,
) -> NetState:
    """Whether the API at ``host`` can be found from here: :data:`OK` when it has an IPv4
    address, or an IPv6 address this computer can route; :data:`STALE` when it cannot, but a
    control name is found (the outage is over and the resolver still remembers the API as not
    found); :data:`OFFLINE` when nothing is found; :data:`PROXIED`, with nothing looked up, when
    requests to ``host`` go through a proxy (``proxy``, else :func:`_proxy_for` in the
    environment ``environ`` gives: ``net_back`` hands it the agents' windows'). Each lookup is
    bounded by ``seconds``; never raises."""
    if proxy(host) if proxy is not None else _proxy_for(host, environ):
        return PROXIED
    look = lookup or _system_lookup
    routes = route or _system_route
    for family, address in _bounded(look, host, seconds):
        if family == socket.AF_INET:
            return OK
        if family == socket.AF_INET6 and routes(family, address):
            return OK
    found: list[bool] = []
    workers = [
        threading.Thread(
            target=lambda name=name: found.append(bool(_bounded(look, name, seconds))),
            name="rlx-netcheck-control",
            daemon=True,
        )
        for name in controls
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(seconds + 1.0)
    return STALE if any(found) else OFFLINE


# --- the words ------------------------------------------------------------------------------------

OFFLINE_SAID: Final = "Offline. Your agents will pick up when the network is back."
BACK_SAID: Final = "The network is back."
CONTINUE_LINE: Final = "The network is back. Continue where you left off."
"""What an agent left waiting on a network failure is told once the API can be found again
(``services.net_back``)."""
CONTINUE_TEXTS: Final[tuple[str, ...]] = (CONTINUE_LINE,)
"""Every wording rlx has typed as its continue, today's first. A line one of them left in an
agent's box is rlx's, never a person's draft: it is sent with an Enter, never typed again
beside itself (``fleet.quiet_prompt_refusal``'s and the typing's ``ours``, as the nudge's
``prompt_origin.WAKE_TEXTS``). A new wording keeps the ones before it here."""
FLUSH_LABEL: Final = "Flush DNS"
WAITS_DETAIL: Final = "waits for the network"
"""A row's words while the network is down (``FleetAgentStatus.detail``): rlx picks the agent up
by itself once it is back, so it is no need of the person's (``services.needs``)."""
PROXIED_DETAIL: Final = "rlx doesn't check the network behind a proxy"
"""A row's words for a network failure whose requests go through a proxy: rlx does not judge
the network there (:data:`PROXIED`), and does not continue the agent; the person retries it."""
UNKNOWN_DETAIL: Final = "rlx doesn't know its API's address, so it won't retry it"
"""A row's words for a network failure of an agent whose API host rlx does not know
(:data:`UNKNOWN`): it is never continued by rlx."""
SENDING_DETAIL: Final = "rlx is sending its continue"
"""A row's words while rlx's continue sits in its box, and rlx presses its Enter
(:data:`SENDING`)."""
UNSENT_DETAIL: Final = "rlx's continue is in its box: press Enter to send it"
"""A row's words once rlx gave up sending its continue (:data:`UNSENT`)."""


def computer(platform: str = sys.platform) -> str:
    """What the words call this computer."""
    if platform == "darwin":
        return "your Mac"
    if platform == "win32":
        return "Windows"
    return "this computer"


def stale_said(
    platform: str = sys.platform, host: str = API_HOST, *, flush: str = FLUSH_LABEL
) -> str:
    """What the app's toast says while the API at ``host`` is remembered as not found: what
    happened, and what clears it here. ``flush``: how to reach :data:`FLUSH_LABEL` where rlx
    offers it, named once (the app's: ``Press F1 and choose Flush DNS``)."""
    what = (
        f"You're back online, but {computer(platform)} still remembers {host} as "
        "'not found' from the outage"
    )
    if platform == "darwin":
        return (
            f"{what}, and keeps that for up to 75 minutes. {flush} (it asks for your "
            "password), or turn Wi-Fi off and on."
        )
    if platform == "win32":
        return f"{what}. {flush}, or turn Wi-Fi off and on."
    return f"{what}. Turn Wi-Fi off and on, or flush its DNS cache."


def said(
    state: str, platform: str = sys.platform, host: str = API_HOST, *, flush: str = FLUSH_LABEL
) -> str | None:
    """The app's toast for ``state``: :data:`OFFLINE_SAID`, :func:`stale_said` (naming
    ``host``, and ``flush`` as the way to the flush) or :data:`BACK_SAID`; ``None`` for
    :data:`PROXIED`, which rlx does not judge, and for a state it does not know."""
    if state == OFFLINE:
        return OFFLINE_SAID
    if state == STALE:
        return stale_said(platform, host, flush=flush)
    if state == OK:
        return BACK_SAID
    return None


# --- the flush (people only) ----------------------------------------------------------------------

FLUSH_PROMPT: Final = (
    "rlx wants to flush your Mac's DNS cache, which still remembers your agents' API as not found."
)
"""What macOS's password prompt says above its own line."""
_MAC_FLUSH: Final = "dscacheutil -flushcache; killall -HUP mDNSResponder"
FLUSH_SECONDS: Final = 300.0
"""How long the flush may take, the password prompt included."""

AGENT_ENV: Final = "AISQUARE_FLEET_AGENT"
"""Set in every agent rlx runs (``core.orchestrator.FLEET_AGENT_ENV_VAR``), and never in the
app or the menu bar: the flush is refused under it."""
AGENT_REFUSED: Final = "Flush DNS is for people: rlx doesn't let an agent flush the DNS cache."
CANCELLED: Final = "Nothing was flushed: the password prompt was cancelled."


def can_flush(platform: str = sys.platform) -> bool:
    """Whether rlx offers :data:`FLUSH_LABEL` here: macOS and Windows."""
    return flush_argv(platform) is not None


def flush_argv(platform: str = sys.platform) -> list[str] | None:
    """The command that flushes the DNS cache: on macOS ``osascript``'s ``do shell script``
    with administrator privileges, the system's own password prompt; on Windows
    ``ipconfig /flushdns``, which needs no admin. ``None`` elsewhere: words only."""
    if platform == "darwin":
        script = (
            f'do shell script "{_MAC_FLUSH}" with prompt "{FLUSH_PROMPT}" '
            "with administrator privileges"
        )
        return ["osascript", "-e", script]
    if platform == "win32":
        return ["ipconfig", "/flushdns"]
    return None


def _run_flush(argv: Sequence[str]) -> tuple[int, str]:
    """Run the flush (``core.spawn.SEAMS``), with no agent's tracing identity: its exit status
    and what it said. The one place rlx runs it; the suite replaces this
    (``tests/conftest.py::no_real_dns``)."""
    from aisquare.core import spawn

    done = subprocess.run(
        list(argv),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=FLUSH_SECONDS,
        check=False,
        env=spawn.untraced_env(),
    )
    return done.returncode, (done.stderr or done.stdout or "").strip()


@dataclass(frozen=True)
class Flushed:
    """What :func:`flush_dns` did: ``ok`` when the cache was flushed, and the line to say."""

    ok: bool
    said: str


def flush_dns(
    *,
    platform: str = sys.platform,
    env: Mapping[str, str] | None = None,
    run: Callable[[Sequence[str]], tuple[int, str]] | None = None,
) -> Flushed:
    """Flush the DNS cache, for a person (the app's command, the menu bar's item): refused in
    an agent rlx runs (:data:`AGENT_ENV`), and where rlx knows no flush. Blocks until the
    command ends, the password prompt included: run it off the UI's thread. Never raises."""
    if (env if env is not None else os.environ).get(AGENT_ENV, "").strip():
        return Flushed(False, AGENT_REFUSED)
    argv = flush_argv(platform)
    if argv is None:
        return Flushed(False, f"rlx can't flush the DNS cache on {computer(platform)}.")
    try:
        status, output = (run or _run_flush)(argv)
    except (OSError, subprocess.SubprocessError) as exc:
        return Flushed(False, f"The DNS flush didn't run: {exc}")
    if status == 0:
        return Flushed(True, "DNS flushed.")
    if platform == "darwin" and "-128" in output:  # AppleScript's "User canceled."
        return Flushed(False, CANCELLED)
    return Flushed(False, f"The DNS flush failed: {output or f'exit status {status}'}")


def after_flush_said(state: str, platform: str = sys.platform, host: str = API_HOST) -> str:
    """What is said once a flush ran and the check ran again (of ``host``, the one still
    remembered as not found, if any is)."""
    if state in SETTLED:
        return f"DNS flushed. {BACK_SAID}"
    if state == OFFLINE:
        return f"DNS flushed. {OFFLINE_SAID}"
    return f"DNS flushed, but {computer(platform)} still can't find {host}. Turn Wi-Fi off and on."
