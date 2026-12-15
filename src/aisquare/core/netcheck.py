"""Whether this computer can find the Anthropic API again after a network outage (NR1).

After an outage in which the router refused every name lookup, every agent rlx ran stayed
stuck long after the rest of the Mac was back: macOS's resolver keeps a lookup that came back
empty as a negative cache entry, and each empty answer while the entry stands doubles how long
it is kept, up to about 75 minutes. The API's IPv4 entry was renewed late in the outage, so
Claude Code went on failing with ``ENOTFOUND`` (then with an IPv6-only answer the Mac had no
route for) while a browser, whose names were cached as found, worked. A reboot, a DNS flush or
Wi-Fi off and on clears it; nothing in rlx did, and nothing said so.

This module is the pure half: what is a network failure (:func:`network_failure`), the check
(:func:`api_dns_state`: ``ok``, ``offline`` or ``stale``), the words each state says, and the
flush a person may run (:func:`flush_argv`, :func:`flush_dns`). Who runs the check and picks
the agents back up is ``services.net_back``'s. Everything here is stdlib, for the tray's
process, which loads no config's models.

The check asks the system resolver only, as Claude Code does: no packet to the LAN (no Local
Network prompt) and no third-party DNS server. Its route test is a UDP ``connect()``, which
sends no packet: it fails at once when the computer has no route to the address.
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

NetState = Literal["ok", "offline", "stale"]
OK: Final = "ok"
OFFLINE: Final = "offline"
STALE: Final = "stale"
STATES: Final = (OK, OFFLINE, STALE)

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
    "Connection refused",
    "Connection error",
)
"""What Claude Code says of the same, where a code may be missing."""
_CODES = re.compile(r"\b(?:" + "|".join(NETWORK_CODES) + r")\b")
_WORDS = re.compile("|".join(re.escape(words) for words in NETWORK_WORDS), re.IGNORECASE)
_NOT_THE_NETWORK = re.compile(
    r"rate_limit|auth|login|unauthori[sz]ed|credential|billing|credit|payment", re.IGNORECASE
)
"""An error kind that is the account's, whatever its message says: a usage limit, a login, the
credit."""


def network_failure(failure: str) -> bool:
    """Whether ``failure``, a ``turn_failed`` line (``<error>: <message>``), says the request
    never reached the API or lost it on the way: the network's, which comes back by itself.
    A usage limit, an expired login, credit run out and an overloaded API are not."""
    error, _, message = failure.partition(":")
    if _NOT_THE_NETWORK.search(error):
        return False
    return bool(_CODES.search(message) or _WORDS.search(message))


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
) -> NetState:
    """Whether the API can be found from here: :data:`OK` when it has an IPv4 address, or an
    IPv6 address this computer can route; :data:`STALE` when it cannot, but a control name is
    found (the outage is over and the resolver still remembers the API as not found);
    :data:`OFFLINE` when nothing is found. Each lookup is bounded by ``seconds``; never raises.
    """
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
FLUSH_LABEL: Final = "Flush DNS"


def computer(platform: str = sys.platform) -> str:
    """What the words call this computer."""
    if platform == "darwin":
        return "your Mac"
    if platform == "win32":
        return "Windows"
    return "this computer"


def stale_said(platform: str = sys.platform) -> str:
    """What the app's toast says while the API is remembered as not found: what happened, and
    what clears it here."""
    what = (
        f"You're back online, but {computer(platform)} still remembers {API_HOST} as "
        "'not found' from the outage"
    )
    if platform == "darwin":
        return (
            f"{what}, and keeps that for up to 75 minutes. {FLUSH_LABEL} (asks for your "
            "password), or turn Wi-Fi off and on."
        )
    if platform == "win32":
        return f"{what}. {FLUSH_LABEL}, or turn Wi-Fi off and on."
    return f"{what}. Turn Wi-Fi off and on, or flush its DNS cache."


def said(state: str, platform: str = sys.platform) -> str | None:
    """The app's toast for ``state``: :data:`OFFLINE_SAID`, :func:`stale_said` or
    :data:`BACK_SAID`; ``None`` for a state it does not know."""
    if state == OFFLINE:
        return OFFLINE_SAID
    if state == STALE:
        return stale_said(platform)
    if state == OK:
        return BACK_SAID
    return None


def flush_command(platform: str = sys.platform) -> str | None:
    """What a person types in a terminal to flush the DNS cache (``rlx doctor``'s fix); ``None``
    where rlx knows none."""
    if platform == "darwin":
        return "sudo dscacheutil -flushcache; sudo killall -HUP mDNSResponder"
    if platform == "win32":
        return "ipconfig /flushdns"
    return None


# --- the flush (people only) ----------------------------------------------------------------------

FLUSH_PROMPT: Final = (
    f"rlx wants to flush your Mac's DNS cache, which still remembers {API_HOST} as not found."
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


def after_flush_said(state: str, platform: str = sys.platform) -> str:
    """What is said once a flush ran and the check ran again."""
    if state == OK:
        return f"DNS flushed. {BACK_SAID}"
    if state == OFFLINE:
        return f"DNS flushed. {OFFLINE_SAID}"
    return (
        f"DNS flushed, but {computer(platform)} still can't find {API_HOST}. Turn Wi-Fi off and on."
    )
