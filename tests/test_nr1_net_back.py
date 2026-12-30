"""After a network outage rlx's agents get the network back (NR1).

While a network refuses name lookups, a resolver can keep an API's empty answer as a negative
cache entry for a while after the network is back. Every turn of an agent whose API is that
name fails with ``ENOTFOUND`` meanwhile; before this, nothing retried those agents, and nothing
said why or what clears it.

These pin the fix: the check that tells ``offline`` from ``stale`` from ``ok`` (and skips a
host a proxy looks up), which failures are the network's, the words each state says (the row,
the app's toast, the doctor's row), the flush a person may run (never an agent, never a test: a
stand-in records the command), one board line for an agent's repeated network failures, the
tick that checks each waiting agent's own API host at most every 30 s while one waits or an
outage is open, and the one "continue" typed into each such agent once its API can be found
on a check newer than its failure: never into a dialog or over a draft, never after a newer
hook, never twice (``services.net_back``). Then the service's part, the menu bar's one item,
and the app's palette and toast.
"""

from __future__ import annotations

import ast
import json
import re
import socket
import threading
import time
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Self

import pytest
from rich.cells import cell_len

from aisquare.cli.ui import app as ui_app
from aisquare.core import claude_accounts as accounts_core
from aisquare.core import netcheck
from aisquare.core import store as store_module
from aisquare.core.agent_adapters import claude_provider
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, FleetAgentStatus, LaunchSpec, TeamSession
from aisquare.services import delivery, diagnostics, needs, net_back, service_host, tray
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.delivery import TellResult
from tests.test_ui_shell import seed

SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"

#: Claude Code's own words for a request that never reached the API.
ENOTFOUND = (
    "server_error",
    "API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)",
)
NETWORK_FAILURES = [
    "server_error: API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)",
    "server_error: API Error: Connection refused — a firewall or proxy may be blocking it "
    "(ECONNREFUSED)",
    "server_error: API Error: No internet route — check your connection or VPN (EHOSTUNREACH)",
    "server_error: API Error: Connection lost mid-response. The response above may be incomplete.",
    "server_error: API Error: Connection lost before a response was produced. Try again.",
    "server_error: API Error: Unable to connect to API. Check your internet connection",
]
NOT_THE_NETWORK = [
    "rate_limit: You've hit your session limit · resets 12:30am (America/Toronto)",
    "authentication_failed: OAuth token has expired. Please obtain a new token.",
    "billing_error: Credit balance is too low",
    "server_error: Overloaded",
    "authentication_failed: Connection refused (ECONNREFUSED)",  # the account's, whatever it says
    "server_error: API Error: Unable to connect to API: SSL certificate has expired.",  # its TLS
    # A name found and no answer: a slow API, or a gateway that holds it (not ruled in, 13019).
    "server_error: Request timed out. If the API is slow to answer, or a proxy or gateway holds "
    "responses, set API_TIMEOUT_MS above 6000.",
]

V4 = (socket.AF_INET, "192.0.2.10")
V6 = (socket.AF_INET6, "2001:db8::10")
CONTROL = (socket.AF_INET, "198.51.100.7")
PROXY = "http://proxy.invalid:3128"
BEDROCK = "bedrock-runtime.us-west-2.amazonaws.com"


def _lookup(table: dict[str, Sequence[tuple[int, str]]]) -> Any:
    def lookup(host: str) -> list[tuple[int, str]]:
        if host not in table:
            raise socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided")
        return list(table[host])

    return lookup


# --- the check --------------------------------------------------------------------------------


def test_an_api_remembered_as_not_found_is_stale_not_offline() -> None:
    """The API answers only with an IPv6 address this computer has no route to, or not at all,
    while the control names resolve: ``stale``."""
    lookup = _lookup({netcheck.API_HOST: [V6], "github.com": [CONTROL], "apple.com": [CONTROL]})
    assert netcheck.api_dns_state(lookup=lookup, route=lambda *_: False) == netcheck.STALE
    no_api = _lookup({"github.com": [CONTROL]})  # the API not found at all, github.com found
    assert netcheck.api_dns_state(lookup=no_api, route=lambda *_: False) == netcheck.STALE


def test_nothing_found_or_eai_again_is_offline_not_stale() -> None:
    assert netcheck.api_dns_state(lookup=_lookup({}), route=lambda *_: True) == netcheck.OFFLINE

    def again(host: str) -> list[tuple[int, str]]:
        raise socket.gaierror(socket.EAI_AGAIN, "temporary failure in name resolution")

    assert netcheck.api_dns_state(lookup=again, route=lambda *_: True) == netcheck.OFFLINE


def test_an_ipv4_address_or_a_routable_ipv6_one_is_ok() -> None:
    routes: list[tuple[int, str]] = []

    def route(family: int, address: str) -> bool:
        routes.append((family, address))
        return True

    assert netcheck.api_dns_state(lookup=_lookup({netcheck.API_HOST: [V4]}), route=route) == "ok"
    assert routes == [], "an IPv4 address needs no route test"
    six = _lookup({netcheck.API_HOST: [V6]})
    assert netcheck.api_dns_state(lookup=six, route=route) == netcheck.OK
    assert routes == [V6]


def test_a_resolver_that_hangs_is_bounded() -> None:
    """``getaddrinfo`` can wait for many seconds while the network is down: each lookup is cut
    off at its bound, and the check answers ``offline`` in about three of them, never raising."""
    release = threading.Event()

    def hangs(host: str) -> list[tuple[int, str]]:
        release.wait(30)
        return [V4]

    began = time.monotonic()
    try:
        state = netcheck.api_dns_state(lookup=hangs, route=lambda *_: True, seconds=0.2)
    finally:
        release.set()
    assert state == netcheck.OFFLINE
    assert time.monotonic() - began < 5.0


def test_behind_a_proxy_nothing_is_looked_up_or_judged() -> None:
    """A proxy looks the API's name up itself: what this computer's resolver says of it means
    nothing, so the check says ``proxied`` and asks the resolver nothing."""
    asked: list[str] = []

    def lookup(host: str) -> list[tuple[int, str]]:
        asked.append(host)
        return []

    proxied = netcheck.api_dns_state(lookup=lookup, proxy=lambda host: PROXY)
    assert proxied == netcheck.PROXIED and asked == []
    assert ui_app.net_toast(netcheck.PROXIED) is None, "no toast for what rlx does not judge"


def test_the_suite_looks_up_no_real_name() -> None:
    """``no_real_dns``: the system's own lookup refuses in every test, so the check, asked with
    no stand-ins, reads offline, and asks nothing of this machine's resolver; and no proxy of
    this machine's applies."""
    with pytest.raises(OSError, match="no_real_dns"):
        netcheck._system_lookup(netcheck.API_HOST)
    assert netcheck._proxy_for(netcheck.API_HOST) is None
    assert netcheck.api_dns_state(seconds=1.0) == netcheck.OFFLINE


# --- which failures are the network's -----------------------------------------------------------


@pytest.mark.parametrize("failure", NETWORK_FAILURES)
def test_a_request_that_never_reached_the_api_is_the_network_s(failure: str) -> None:
    assert netcheck.network_failure(failure)


@pytest.mark.parametrize("failure", NOT_THE_NETWORK)
def test_a_limit_a_login_credit_or_an_overload_is_not(failure: str) -> None:
    assert not netcheck.network_failure(failure)


# --- the words ----------------------------------------------------------------------------------

_CONFIG_KEY = re.compile(r"\[[a-z_]+\]|\b[a-z]+_[a-z_]+\s*=")
_ISO_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


def _plain(words: str) -> None:
    assert not _CONFIG_KEY.search(words), words
    assert not _ISO_STAMP.search(words), words


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_each_state_s_toast(platform: str) -> None:
    offline = ui_app.net_toast(netcheck.OFFLINE, platform)
    stale = ui_app.net_toast(netcheck.STALE, platform)
    back = ui_app.net_toast(netcheck.OK, platform)
    assert offline == "Offline. Your agents will pick up when the network is back."
    assert back == "The network is back."
    assert stale is not None
    assert stale.startswith("You're back online, but ")
    assert "remembers api.anthropic.com as 'not found' from the outage" in stale
    if platform == "darwin":
        assert "your Mac" in stale and "up to 75 minutes" in stale
        assert stale.endswith(
            "Press F1 and choose Flush DNS (it asks for your password), or turn Wi-Fi off and on."
        )
        assert stale.count("Flush DNS") == 1, "named once"
    elif platform == "win32":
        assert stale.endswith("Press F1 and choose Flush DNS, or turn Wi-Fi off and on.")
        assert stale.count("Flush DNS") == 1, "named once"
    else:
        assert "Press F1" not in stale and "Flush DNS" not in stale, "no flush offered there"
    for words in (offline, stale, back):
        _plain(words)
    kimi = ui_app.net_toast(netcheck.STALE, platform, "api.kimi.ai")
    assert kimi is not None and "remembers api.kimi.ai as 'not found'" in kimi


def _status(failure: str, net: str | None) -> FleetAgentStatus:
    agent = FleetAgent(
        id="agt_x", project_id="prj_x", label="coder-1", role="coder", pane_id="%1",
        cwd=Path("/w"), created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )  # fmt: skip
    return FleetAgentStatus(agent=agent, state="waiting", turn_failed=failure, net=net)


@pytest.mark.parametrize(
    ("net", "need", "said"),
    [
        (netcheck.OFFLINE, None, "coder-1 waits for the network"),
        (netcheck.STALE, needs.FAILED, "coder-1 can't find the API: flush DNS"),
        (netcheck.OK, needs.FAILED, "coder-1's turn failed: open it to retry"),
        (netcheck.PROXIED, needs.FAILED, "coder-1's turn failed: open it to retry"),
        (netcheck.UNKNOWN, needs.FAILED, "coder-1's turn failed: open it to retry"),
        (None, needs.FAILED, "coder-1's turn failed: open it to retry"),
    ],
)
def test_what_a_network_failure_s_need_and_words_are(
    net: str | None, need: str | None, said: str
) -> None:
    """Offline, rlx picks the agent up by itself: no need of the person's (its row says it
    waits). Stale, the flush is the person's; behind a proxy, for a host rlx does not know, and
    once the network is back, a turn to retry."""
    status = _status(NETWORK_FAILURES[0], net)
    assert needs.agent_need(status) == need
    assert needs.failed_turn_said("coder-1", NETWORK_FAILURES[0], net=net) == said
    _plain(said)
    # Any other failure is a need, and says what it always said, whatever the check found.
    for found in (netcheck.OFFLINE, netcheck.STALE):
        other = _status("authentication_failed: OAuth token has expired.", found)
        assert needs.agent_need(other) == needs.FAILED
        assert (
            needs.agent_said(other, needs.FAILED) == "coder-1's login expired: open it to sign in"
        )


def test_each_network_row_fits_the_lane() -> None:
    """Each lane sentence of a turn that failed on the network, at a 10-character label, is at
    most the lane's 48 cells (``test_needs_model``): offline's (the row's words, no need),
    stale's, and the one once rlx gave up sending its continue."""
    label = "abcdefghij"
    said = {
        net: needs.failed_turn_said(label, NETWORK_FAILURES[0], net=net)
        for net in (netcheck.OFFLINE, netcheck.STALE, netcheck.UNSENT)
    }
    assert said[netcheck.UNSENT] == f"{label}: open it and press Enter to continue"
    for words in said.values():
        assert cell_len(words) <= 48, (words, cell_len(words))


@pytest.mark.parametrize(
    ("table", "proxied", "status", "detail"),
    [
        ({netcheck.API_HOST: [V4]}, False, "ok", "api.anthropic.com is found"),
        ({}, False, "warn", "no name could be found"),
        (
            {"github.com": [CONTROL]},
            False,
            "warn",
            "still remembers api.anthropic.com as not found",
        ),
        ({}, True, "ok", "skipped: requests to api.anthropic.com go through a proxy"),
    ],
)
def test_the_doctor_s_row_says_the_state(
    monkeypatch: pytest.MonkeyPatch,
    table: dict[str, Any],
    proxied: bool,
    status: str,
    detail: str,
) -> None:
    monkeypatch.setattr(netcheck, "_system_lookup", _lookup(table))
    monkeypatch.setattr(
        netcheck, "_proxy_for", lambda host, environ=None: PROXY if proxied else None
    )
    row = diagnostics._check_api_dns()
    assert row.name == "api-dns"
    assert row.status.value == status
    assert detail in row.detail
    _plain(row.detail)
    if status == "warn" and "remembers" in row.detail:
        assert row.ui_fix == "Turn Wi-Fi off and on, so it forgets", "asq's says no command"
        assert row.fix is not None and "turn wi-fi off and on" in row.fix.lower()


def test_the_doctor_asks_only_when_live(monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the doctor itself: no lookup and no row without ``--live``; the row with it."""
    asked: list[str] = []

    def lookup(host: str) -> list[tuple[int, str]]:
        asked.append(host)
        return [V4]

    monkeypatch.setattr(netcheck, "_system_lookup", lookup)
    assert "api-dns" not in [row.name for row in diagnostics.doctor(live=False)]
    assert asked == []
    rows = [row for row in diagnostics.doctor(live=True) if row.name == "api-dns"]
    assert [row.detail for row in rows] == ["api.anthropic.com is found"]
    assert netcheck.API_HOST in asked


# --- the flush: people only ---------------------------------------------------------------------


class Recorder:
    """The flush's stand-in runner: records the command, runs nothing."""

    def __init__(self, status: int = 0, output: str = "") -> None:
        self.ran: list[list[str]] = []
        self.status, self.output = status, output

    def __call__(self, argv: Sequence[str]) -> tuple[int, str]:
        self.ran.append(list(argv))
        return self.status, self.output


MAC_ARGV = [
    "osascript",
    "-e",
    'do shell script "dscacheutil -flushcache; killall -HUP mDNSResponder" with prompt '
    "\"rlx wants to flush your Mac's DNS cache, which still remembers your agents' API as not "
    'found." with administrator privileges',
]


def test_the_mac_flush_is_the_system_s_own_password_prompt() -> None:
    run = Recorder()
    flushed = netcheck.flush_dns(platform="darwin", env={}, run=run)
    assert run.ran == [MAC_ARGV]
    assert flushed == netcheck.Flushed(True, "DNS flushed.")


def test_windows_flushes_with_ipconfig_and_linux_has_words_only() -> None:
    run = Recorder()
    assert netcheck.flush_dns(platform="win32", env={}, run=run).ok
    assert run.ran == [["ipconfig", "/flushdns"]]
    linux = netcheck.flush_dns(platform="linux", env={}, run=run)
    assert not linux.ok and run.ran == [["ipconfig", "/flushdns"]], "nothing ran on Linux"
    assert not netcheck.can_flush("linux") and netcheck.can_flush("darwin")
    assert netcheck.can_flush("win32")


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_an_agent_rlx_runs_is_refused_the_flush(platform: str) -> None:
    run = Recorder()
    flushed = netcheck.flush_dns(platform=platform, env={"AISQUARE_FLEET_AGENT": "agt_1"}, run=run)
    assert flushed == netcheck.Flushed(False, netcheck.AGENT_REFUSED)
    assert run.ran == []


def test_a_cancelled_password_prompt_flushes_nothing_and_says_so() -> None:
    run = Recorder(1, "execution error: User canceled. (-128)")
    assert netcheck.flush_dns(platform="darwin", env={}, run=run) == netcheck.Flushed(
        False, netcheck.CANCELLED
    )


def test_the_suite_flushes_nothing() -> None:
    """``no_real_dns``: the flush's one seam refuses in every test that does not hand it a
    stand-in: never ``osascript``, ``dscacheutil``, ``killall`` or ``ipconfig`` for real."""
    with pytest.raises(RuntimeError, match="no_real_dns"):
        netcheck.flush_dns(platform="darwin", env={})


_FLUSH_NAMES = {"flush_dns", "_run_flush", "flush_argv", "action_flush_dns", "_flush_dns"}
_FLUSH_HOMES = {
    "core/netcheck.py",  # where it is
    "services/tray.py",  # the menu bar's Flush DNS…
    "cli/ui/app.py",  # the app's command palette
    "core/spawn.py",  # its seam's ruling, by name
}


def _names_used(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.update(name for name in _FLUSH_NAMES if name in node.value)
    return found


def test_only_the_app_and_the_menu_bar_reach_the_flush() -> None:
    """No CLI command and no board command reaches the flush: of every module rlx ships, only
    the app (its command palette), the menu bar and the flush's own module name it. An agent
    has no path to it, and one that ran either is refused (above)."""
    reach = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if _names_used(path) & _FLUSH_NAMES
    }
    assert reach == _FLUSH_HOMES, reach ^ _FLUSH_HOMES
    cli = {path for path in reach if path.startswith("cli/") and path != "cli/ui/app.py"}
    assert cli == set(), "a CLI command reaches the flush"


# --- the store: agents, sessions and their failures -----------------------------------------------


@pytest.fixture
def board(tmp_path: Path) -> Iterator[str]:
    (project,) = seed(tmp_path, ("prj_nr1", "nr1", "nr1-otter"))
    yield project.id


AHEAD = timedelta(days=1)
"""How far :func:`clock` starts ahead of the store's own clock. The store stamps a session's last
hook from the real time, and a failure older than that hook is not waited on: a lead of two
seconds was used up by a slow runner between the fixture and the hook, and the test then saw an
agent that had moved on."""


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """One clock for the tick and the hooks (``net_back._now``, ``team._now``), moved by the
    test: ``clock[0]``. It starts :data:`AHEAD` of the store's own, so a failure the hooks
    write is newer than its session's last hook, as the fleet's rule reads it."""
    now = [datetime.now(UTC) + AHEAD]
    monkeypatch.setattr(net_back, "_now", lambda: now[0])
    monkeypatch.setattr(team_service, "_now", lambda: now[0])
    return now


def _agent(
    project_id: str,
    n: int,
    *,
    state: str = "waiting",
    agent: str | None = None,
    slot: int | None = None,
    spec: LaunchSpec | None = None,
) -> str:
    """``coder-<n>``: a live row and its session, ``state``; its session id. ``agent``, ``slot``
    and ``spec``: the row's agent, account slot and launch record (where its API is)."""
    now = datetime.now(UTC)
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id=f"ses_nr1_{n}", project_id=project_id, role="coder", label=f"coder-{n}",
                started_at=now - timedelta(minutes=30), last_seen_at=now - timedelta(minutes=5),
                state=state,
            )
        )  # fmt: skip
        store.upsert_fleet_agent(
            FleetAgent(
                id=f"agt_nr1_{n}", project_id=project_id, label=f"coder-{n}", role="coder",
                pane_id=f"%{n}", session_id=f"ses_nr1_{n}", cwd=Path("/w"),
                created_at=now - timedelta(minutes=30), agent=agent, account_slot=slot,
                launch_spec=spec,
            )
        )  # fmt: skip
    return f"ses_nr1_{n}"


def _row(session_id: str) -> FleetAgent:
    with store_session() as store:
        row = store.fleet_agent_for_session(session_id)
    assert row is not None
    return row


def _fails(session_id: str, error: str = ENOTFOUND[0], message: str = ENOTFOUND[1]) -> None:
    team_service.hook_stop_failure(session_id, error=error, message=message, details=None)


def _lines(project_id: str) -> list[tuple[int, str]]:
    with store_session() as store:
        events = store.events_since(project_id, 0)
    return [(event.seq or 0, event.text) for event in events if event.kind == "turn_failed"]


def _mark(session_id: str) -> team_service.NetWait | None:
    with store_session() as store:
        return team_service.NetWait.loads(store.get_meta(team_service.NET_WAIT + session_id))


def _record() -> net_back.NetRecord | None:
    with store_session() as store:
        return net_back.read_net_record(store)


# --- one line for an agent's repeated network failures --------------------------------------------


def test_repeated_network_failures_fold_into_one_line_with_a_count(
    board: str, clock: list[datetime]
) -> None:
    session = _agent(board, 1)
    for _ in range(3):
        _fails(session)
        clock[0] += timedelta(minutes=10)
    [(seq, text)] = _lines(board)
    assert text == f"{ENOTFOUND[0]}: {ENOTFOUND[1]} (3 times)"
    assert _mark(session) == team_service.NetWait(seq, 3)
    with store_session() as store:
        waiting = net_back.waiting_on_the_network(store)
    assert [one.agent.label for one in waiting] == ["coder-1"], "the fleet's rule still finds it"


def test_a_failure_an_hour_after_the_last_starts_a_new_line(
    board: str, clock: list[datetime]
) -> None:
    session = _agent(board, 1)
    _fails(session)
    clock[0] += team_service.NET_FOLD_WINDOW - timedelta(seconds=1)
    _fails(session)
    clock[0] += team_service.NET_FOLD_WINDOW
    _fails(session)
    lines = _lines(board)
    assert [text for _, text in lines] == [
        f"{ENOTFOUND[0]}: {ENOTFOUND[1]} (2 times)",
        f"{ENOTFOUND[0]}: {ENOTFOUND[1]}",
    ]
    assert _mark(session) == team_service.NetWait(lines[1][0])


def test_a_good_turn_or_another_failure_starts_a_new_line(board: str) -> None:
    session = _agent(board, 1)
    _fails(session)
    team_service.hook_stop(session, None)  # a turn ended well
    assert _mark(session) is None
    _fails(session)
    _fails(session, "server_error", "Overloaded")  # not the network's: its own line, no mark
    assert _mark(session) is None
    _fails(session)
    texts = [text for _, text in _lines(board)]
    assert texts == [
        f"{ENOTFOUND[0]}: {ENOTFOUND[1]}",
        f"{ENOTFOUND[0]}: {ENOTFOUND[1]}",
        "server_error: Overloaded",
        f"{ENOTFOUND[0]}: {ENOTFOUND[1]}",
    ]


def test_an_ended_agent_s_mark_is_removed(board: str) -> None:
    session = _agent(board, 1)
    _fails(session)
    assert _mark(session) is not None
    with store_session() as store:
        store.upsert_fleet_agent(_row(session).model_copy(update={"ended_at": datetime.now(UTC)}))
    with store_session() as store:
        assert net_back.waiting_on_the_network(store) == []
    assert _mark(session) is None


# --- whose API: each agent by its own host --------------------------------------------------------


def _kimi_slot(region: str = "china") -> int:
    """A managed Claude Code slot backed by Kimi Code in ``region``, as slot creation leaves its
    marker (no key: where its requests go is all that is read here)."""
    account = accounts_core.create_account()
    marker = account.config_dir / accounts_core.MARKER
    data = json.loads(marker.read_text(encoding="utf-8"))
    data[claude_provider.MARKER_FIELD] = claude_provider.marker_record(
        region, claude_provider.DEFAULT_MODEL
    )
    marker.write_text(json.dumps(data), encoding="utf-8")
    assert claude_provider.is_kimi(account)
    return account.slot


def test_each_agent_s_api_host_is_its_own(board: str) -> None:
    kimi = _kimi_slot("china")
    ergo = LaunchSpec(binary="claude", provider="ergo@us-west-2/global")
    own = LaunchSpec(binary="claude", provider="anthropic")
    gone = LaunchSpec(binary="claude", provider="kimi")
    gone_global = LaunchSpec(binary="claude", provider="kimi@global")
    hosts = {
        "anthropic": _agent(board, 1),
        "kimi slot": _agent(board, 2, slot=kimi),
        "ran on anthropic": _agent(board, 3, slot=kimi, spec=own),
        "ergo record": _agent(board, 4, spec=ergo),
        "another agent": _agent(board, 5, agent="codex"),
        "kimi record, slot gone": _agent(board, 6, spec=gone),
        "kimi@global record, slot gone": _agent(board, 7, spec=gone_global),
    }
    found = {name: net_back.api_host(_row(session)) for name, session in hosts.items()}
    assert found == {
        "anthropic": netcheck.API_HOST,
        "kimi slot": "api.kimi.com",
        "ran on anthropic": netcheck.API_HOST,
        "ergo record": BEDROCK,
        "another agent": None,
        "kimi record, slot gone": None,
        "kimi@global record, slot gone": "api.kimi.ai",  # its record names its region
    }


@pytest.mark.parametrize(
    ("recorded", "host"),
    [
        ("kimi@china", "api.kimi.com"),
        ("kimi@global", "api.kimi.ai"),
        ("kimi@nowhere", None),
        ("kimi", None),
        ("ergo@eu-west-1/us", "bedrock-runtime.eu-west-1.amazonaws.com"),
        ("ergo@us-west-2/global", BEDROCK),
        ("ergo@not-a-region/global", None),
        ("ergo", None),
        ("another@global", None),
    ],
)
def test_a_record_alone_places_its_host_by_its_provider_s_row(
    recorded: str, host: str | None, board: str
) -> None:
    """A session whose slot no longer says where it runs is placed by its record alone, through
    its provider's row (``claude_provider.Provider.base_url``), so no shared code decides by a
    provider's name: Kimi's region, Ergo's Region, each place rlx does not know, and a
    provider with no row."""
    spec = LaunchSpec(binary="claude", provider=recorded)
    assert net_back.api_host(_row(_agent(board, 1, spec=spec))) == host


def test_the_row_says_its_own_host_s_state_or_why_rlx_won_t_retry_it(board: str) -> None:
    stamp = datetime.now(UTC)
    record = net_back.NetRecord(
        "ep",
        netcheck.OFFLINE,
        stamp,
        hosts={
            netcheck.API_HOST: net_back.HostCheck(netcheck.OFFLINE, stamp),
            BEDROCK: net_back.HostCheck(netcheck.PROXIED, stamp),
        },
    )
    ergo = LaunchSpec(binary="claude", provider="ergo@us-west-2/global")
    rows = {
        "coder-1": _row(_agent(board, 1)),
        "coder-2": _row(_agent(board, 2, spec=ergo)),
        "coder-3": _row(_agent(board, 3, agent="codex")),
    }
    said = {
        label: fleet_service._with_net(
            FleetAgentStatus(agent=row, state="waiting"),
            NETWORK_FAILURES[0],
            net_back.NetRead(record),
        )
        for label, row in rows.items()
    }
    assert {label: (s.net, s.detail) for label, s in said.items()} == {
        "coder-1": (netcheck.OFFLINE, "waits for the network"),
        "coder-2": (netcheck.PROXIED, "rlx doesn't check the network behind a proxy"),
        "coder-3": (netcheck.UNKNOWN, "rlx doesn't know its API's address, so it won't retry it"),
    }
    assert [label for label, s in said.items() if needs.agent_need(s) is None] == ["coder-1"]
    for words in (s.detail for s in said.values()):
        assert words is not None
        _plain(words)
    over = fleet_service._with_net(
        FleetAgentStatus(agent=rows["coder-1"], state="waiting"),
        NETWORK_FAILURES[0],
        net_back.NetRead(net_back.NetRecord("ep", netcheck.OK, stamp, open=False)),
    )
    assert (over.net, over.detail) == (None, None), "the outage is over: a turn to retry"


# --- the tick: only while an agent waits or an outage is open, at most every 30 s ----------------


class Counting:
    """A stand-in check: the hosts it was asked, answering ``states`` in turn (``per_host``: a
    host's own answer, over them)."""

    def __init__(self, *states: str, per_host: dict[str, str] | None = None) -> None:
        self.states = list(states) or [netcheck.OFFLINE]
        self.per_host = per_host or {}
        self.asked: list[str] = []

    @property
    def calls(self) -> int:
        return len(self.asked)

    def __call__(self, host: str) -> str:
        self.asked.append(host)
        if host in self.per_host:
            return self.per_host[host]
        return self.states[min(self.calls, len(self.states)) - 1]


def _no_typing(one: net_back.Waiting) -> bool:
    raise AssertionError(f"nothing is typed into {one.agent.label} here")


def test_no_check_while_no_agent_waits_on_the_network(board: str, clock: list[datetime]) -> None:
    _agent(board, 1)
    _fails(_agent(board, 2), "server_error", "Overloaded")  # a failure, not the network's
    check = Counting()
    for _ in range(20):
        assert net_back.tick_net_back(check=check, pick_up=_no_typing).waiting == 0
        clock[0] += timedelta(seconds=31)
    assert check.calls == 0
    assert _record() is None


def test_an_outage_is_checked_at_most_every_30_s_and_no_more_once_it_ends(
    board: str, clock: list[datetime]
) -> None:
    session = _agent(board, 1)
    _fails(session)
    check = Counting(netcheck.OFFLINE, netcheck.STALE, netcheck.OK)
    first = net_back.tick_net_back(check=check, pick_up=_no_typing)
    assert (first.waiting, first.checked, check.calls) == (1, True, 1)
    assert first.record is not None and first.record.state == netcheck.OFFLINE
    for _ in range(5):  # the service ticks every 5 s
        clock[0] += timedelta(seconds=5)
        net_back.tick_net_back(check=check, pick_up=_no_typing)
    assert check.calls == 1, "not again within 30 s"
    clock[0] += timedelta(seconds=6)
    again = net_back.tick_net_back(check=check, pick_up=_no_typing)
    assert check.calls == 2 and again.record is not None and again.record.stale
    # The agent's next turn ends well, and no other agent fails on its host: the host leaves the
    # outage, which ends with no check more, and without a word of the network being back (no
    # check of rlx's found it).
    team_service.hook_stop(session, None)
    for _ in range(10):
        clock[0] += timedelta(seconds=31)
        over = net_back.tick_net_back(check=check, pick_up=_no_typing)
    assert check.calls == 2
    assert over.record is not None and not over.record.open
    assert over.record.state is None and not over.record.hosts


def test_after_a_retry_by_hand_the_check_goes_on_until_the_api_is_found(
    board: str, clock: list[datetime]
) -> None:
    """The stale toast says to turn Wi-Fi off and on. The person does, and retries the agent by
    hand: it works, so no agent waits, but the outage is still open as stale. The check goes on
    every 30 s until it finds the API (the menu bar's item and the palette's go, and the app
    says it is back), and the outage ends at the agent's good turn."""
    session = _agent(board, 1)
    _fails(session)
    check = Counting(netcheck.STALE, netcheck.STALE, netcheck.OK)
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    with store_session() as store:
        store.touch_session(session, state="working")  # the retry by hand
    for _ in range(6):
        clock[0] += timedelta(seconds=10)
        ticked = net_back.tick_net_back(check=check, pick_up=_no_typing)
        assert ticked.waiting == 0
    assert check.calls == 3, "every 30 s, with nobody waiting"
    record = _record()
    assert record is not None and record.open and record.state == netcheck.OK
    assert not record.stale
    team_service.hook_stop(session, None)
    clock[0] += timedelta(seconds=5)
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    over = _record()
    assert over is not None and not over.open and over.state == netcheck.OK
    assert check.calls == 3


def test_a_good_turn_while_stale_ends_the_outage_without_saying_it_is_back(
    board: str, clock: list[datetime]
) -> None:
    """The check still says stale, but the agent's retry by hand went through (a resolver or a
    proxy only the agent has, a connection that outlived the drop), and no other agent fails on
    its host. The host leaves the outage, which ends with no check more: no Flush DNS once it
    worked, and no "back", which only a check of rlx's own says (the app says it on ``ok``)."""
    session = _agent(board, 1)
    _fails(session)
    check = Counting(netcheck.STALE)
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    team_service.hook_stop(session, None)  # its retry by hand went through: no mark
    left = _record()
    assert left is not None and netcheck.API_HOST not in left.hosts
    assert left.state is None and not left.stale, "no Flush DNS once it worked"
    for _ in range(5):
        clock[0] += timedelta(seconds=31)
        net_back.tick_net_back(check=check, pick_up=_no_typing)
    over = _record()
    assert over is not None and not over.open and over.state != netcheck.OK
    assert check.calls == 1, "nothing once it is over"


def test_a_good_turn_of_one_agent_never_continues_another_still_failing(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two agents on one host: ``coder-1`` works on (a connection that outlived the drop) and
    ends turn after turn well, ``coder-2`` cannot find the API, and neither can rlx's check.
    ``coder-1``'s turns type nothing into ``coder-2``, use none of its tries, and leave the
    outage open with its Flush DNS. When the network is really back, rlx's own check finds it
    and ``coder-2`` is continued, once."""
    panes = Panes(monkeypatch)
    works, fails = _agent(board, 1), _agent(board, 2)
    _fails(fails)
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.STALE)
    net_back.tick_net_back(check=check)
    for _ in range(net_back.TRIES_PER_LINE + 2):
        clock[0] += timedelta(seconds=5)
        team_service.hook_stop(works, None)
        still = _record()
        assert still is not None and still.stale, "Flush DNS stays offered"
        for _ in range(6):
            clock[0] += timedelta(seconds=5)
            assert net_back.tick_net_back(check=check).told == []
    mark, still = _mark(fails), _record()
    assert panes.typed == []
    assert mark is not None and (mark.told, mark.tries) == (0, 0), "no try used"
    assert still is not None and still.stale and check.calls > net_back.TRIES_PER_LINE

    check.per_host[netcheck.API_HOST] = netcheck.OK  # the network is really back
    clock[0] += timedelta(seconds=31)
    assert net_back.tick_net_back(check=check).told == ["coder-2"]
    team_service.hook_stop(fails, None)  # its continue's turn ends well
    for _ in range(3):
        clock[0] += timedelta(seconds=31)
        assert net_back.tick_net_back(check=check).told == []
    over = _record()
    assert panes.typed == [("coder-2", netcheck.CONTINUE_LINE)]
    assert over is not None and not over.open and over.state == netcheck.OK


@pytest.mark.parametrize("other", ["retried by hand", "past its tries"])
def test_a_good_turn_leaves_the_outage_open_while_another_s_failure_stands(
    board: str, clock: list[datetime], other: str
) -> None:
    """The other agent need not be waiting for rlx: a person may be retrying it, or rlx may have
    used up its tries. Its Flush DNS stays offered and the check goes on until that agent's own
    turn ends well."""
    works, fails = _agent(board, 1), _agent(board, 2)
    _fails(fails)
    mark = _mark(fails)
    assert mark is not None
    with store_session() as store:
        if other == "retried by hand":
            store.touch_session(fails, state="working")
        else:
            spent = replace(mark, told=mark.count, tries=net_back.TRIES_PER_LINE)
            store.set_meta(team_service.NET_WAIT + fails, spent.dumps())
        stamp = clock[0]
        stale = {netcheck.API_HOST: net_back.HostCheck(netcheck.STALE, stamp)}
        record = net_back.NetRecord("ep", netcheck.STALE, stamp, hosts=stale)
        store.set_meta(net_back.STATE_KEY, record.dumps())
    check = Counting(netcheck.STALE)
    for turn in range(1, 4):
        clock[0] += timedelta(seconds=31)
        team_service.hook_stop(works, None)
        net_back.tick_net_back(check=check, pick_up=_no_typing)
        still = _record()
        assert still is not None and still.stale and check.calls == turn
    team_service.hook_stop(fails, None)  # its own turn went through: nobody fails on it now
    clock[0] += timedelta(seconds=5)
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    over = _record()
    assert over is not None and not over.open and over.state is None
    assert check.calls == 3


@pytest.mark.parametrize("ended", ["its row", "its session"])
def test_an_ended_agent_s_failure_does_not_hold_a_good_turn_back(
    board: str, clock: list[datetime], ended: str
) -> None:
    """A mark no tick has tidied yet, of an agent that ended: nobody is left failing on the
    host, so a good turn counts it as found."""
    works, gone = _agent(board, 1), _agent(board, 2)
    _fails(gone)
    net_back.tick_net_back(check=Counting(netcheck.STALE), pick_up=_no_typing)
    with store_session() as store:
        if ended == "its row":
            store.end_fleet_agent(_row(gone).id, ended_by="stopped")
        else:
            store.end_session(gone)
    assert _mark(gone) is not None
    team_service.hook_stop(works, None)
    left = _record()
    assert left is not None and netcheck.API_HOST not in left.hosts


def test_a_failure_on_another_host_does_not_hold_a_good_turn_back(
    board: str, clock: list[datetime]
) -> None:
    """``coder-1`` still fails on the Anthropic API when the Kimi agent's retry ends well: the
    Kimi host counts as found, and the Anthropic API stays as rlx's check says."""
    kimi = _agent(board, 2, slot=_kimi_slot())
    _fails(_agent(board, 1))
    _fails(kimi)
    net_back.tick_net_back(check=Counting(netcheck.STALE), pick_up=_no_typing)
    team_service.hook_stop(kimi, None)
    left = _record()
    assert left is not None and left.stale
    states = {host: seen.state for host, seen in left.hosts.items()}
    assert states == {netcheck.API_HOST: netcheck.STALE}, "the Kimi host left the outage"


def test_a_failing_agent_whose_host_cannot_be_read_holds_a_good_turn_back(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``coder-2``'s turn failed on the network, and its slot cannot be read for a moment: it
    may be on the same host, so ``coder-1``'s good turn takes nothing out of the outage."""
    works, fails = _agent(board, 1), _agent(board, 2)
    _fails(fails)
    net_back.tick_net_back(check=Counting(netcheck.STALE), pick_up=_no_typing)
    real = net_back.api_host

    def unreadable(agent: FleetAgent) -> str | None:
        if agent.label == "coder-2":
            raise RuntimeError("its slot does not read")
        return real(agent)

    monkeypatch.setattr(net_back, "api_host", unreadable)
    team_service.hook_stop(works, None)
    still = _record()
    assert still is not None and still.stale and netcheck.API_HOST in still.hosts


def test_an_agent_that_fails_during_another_s_good_turn_is_not_continued_on_it(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``coder-2`` fails just after ``coder-1``'s good turn looked for other failures, and before
    it takes the host out of the outage: nothing is typed on that. rlx's own next check, once it
    says ok, continues ``coder-2``."""
    panes = Panes(monkeypatch)
    works, fails = _agent(board, 1), _agent(board, 2)
    _fails(works)
    check = Counting(netcheck.STALE, netcheck.OK)
    net_back.tick_net_back(check=check)
    real = net_back._failing_on

    def racing(store: Any, host: str) -> bool:
        found = real(store, host)
        _fails(fails)
        clock[0] += timedelta(seconds=1)
        return found

    monkeypatch.setattr(net_back, "_failing_on", racing)
    team_service.hook_stop(works, None)
    left = _record()
    assert left is not None and netcheck.API_HOST not in left.hosts, "the race"
    assert _mark(fails) is not None
    clock[0] += timedelta(seconds=5)
    assert net_back.tick_net_back(check=check).told == []
    assert check.calls == 1 and panes.typed == []
    clock[0] += timedelta(seconds=31)
    assert net_back.tick_net_back(check=check).told == ["coder-2"]
    assert check.calls == 2 and panes.typed == [("coder-2", netcheck.CONTINUE_LINE)]


def test_a_good_turn_counts_only_for_its_own_host(board: str, clock: list[datetime]) -> None:
    """A Kimi agent's good turn says nothing of the Anthropic API's name: that host stays
    stale, and its agent keeps waiting."""
    one = _agent(board, 1)
    _fails(one)
    kimi = _agent(board, 2, slot=_kimi_slot())
    check = Counting(netcheck.STALE)
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    team_service.hook_stop(kimi, None)
    still = _record()
    assert still is not None and still.stale
    assert still.hosts[netcheck.API_HOST].state == netcheck.STALE


def test_two_tickers_at_once_check_once(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two apps and no service: each reads the outage, and the other ticks in between its read
    and its claim. The claim is a compare-and-set: one checks, at the first check (no record
    yet) and at a later one."""
    _fails(_agent(board, 1))
    check = Counting(netcheck.OFFLINE)
    real = net_back.waiting_on_the_network
    raced: list[int] = []

    def racing(store: Any, marks: Any = None) -> list[net_back.Waiting]:
        if len(raced) < 2 and len(raced) % 2 == 0:
            raced.append(1)
            net_back.tick_net_back(check=check, pick_up=_no_typing)  # the other ticker
            raced.append(1)
        return real(store, marks)

    monkeypatch.setattr(net_back, "waiting_on_the_network", racing)
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    assert check.calls == 1, "the first claim (no record yet) is taken once"
    clock[0] += timedelta(seconds=31)
    raced.clear()
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    assert check.calls == 2, "a later claim is taken once"


def test_a_flush_that_answered_wins_over_an_older_check_still_running(
    board: str, clock: list[datetime]
) -> None:
    _fails(_agent(board, 1))
    told: list[str] = []
    net_back.tick_net_back(check=Counting(netcheck.STALE), pick_up=_no_typing)
    clock[0] += timedelta(seconds=31)

    def slow(host: str) -> str:  # a person's flush answers while this check runs
        net_back.check_after_flush(check=lambda _host: netcheck.OK)
        return netcheck.STALE

    def pick(one: net_back.Waiting) -> bool:
        told.append(one.agent.label)
        return True

    ticked = net_back.tick_net_back(check=slow, pick_up=pick)
    record = _record()
    assert record is not None and record.state == netcheck.OK, "the flush's answer stands"
    assert ticked.record == record and told == ["coder-1"]


def test_each_agent_is_checked_by_its_own_host(board: str, clock: list[datetime]) -> None:
    """``coder-1`` runs on the Anthropic API, ``coder-2`` on an Ergo slot's Bedrock Region
    (through its bridge), ``coder-3`` on an agent whose API rlx does not know. Bedrock is found
    while the Anthropic API is remembered as not found: only ``coder-2`` is told, and
    ``coder-3``'s host is never checked."""
    ergo = LaunchSpec(binary="claude", provider="ergo@us-west-2/global")
    for session in (_agent(board, 1), _agent(board, 2, spec=ergo), _agent(board, 3, agent="codex")):
        _fails(session)
    clock[0] += timedelta(seconds=1)
    check = Counting(per_host={netcheck.API_HOST: netcheck.STALE, BEDROCK: netcheck.OK})
    told: list[str] = []

    def pick(one: net_back.Waiting) -> bool:
        told.append(one.agent.label)
        return True

    ticked = net_back.tick_net_back(check=check, pick_up=pick)
    assert sorted(check.asked) == [netcheck.API_HOST, BEDROCK]
    assert told == ["coder-2"] and ticked.waiting == 3
    record = _record()
    assert record is not None and record.stale and record.stale_host == netcheck.API_HOST


def test_behind_a_proxy_no_agent_is_continued_and_the_outage_settles(
    board: str, clock: list[datetime]
) -> None:
    session = _agent(board, 1)
    _fails(session)
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.PROXIED)
    ticked = net_back.tick_net_back(check=check, pick_up=_no_typing)
    assert ticked.record is not None and ticked.record.state == netcheck.PROXIED
    assert ticked.said() == "1 agent waits on the network: behind a proxy, not checked"
    team_service.hook_stop(session, None)
    clock[0] += timedelta(seconds=5)
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    over = _record()
    assert over is not None and not over.open and check.calls == 1


# --- the continue: once per failed turn, never into a dialog or over a draft, never after a hook --


class ServiceStopped(BaseException):
    """The service stopped mid-typing (its restart): nothing below it catches this."""


class Panes:
    """Stand-ins for the fleet's two seams: what each pane would refuse, and the lines typed
    (``pasted``: whether the typing could paste, ``False`` for an Enter on the line already in
    the box). ``result`` says how a typing ends (``yes``, ``no``, ``unsent``, ``maybe``);
    ``in_box``: a ``no`` that left the line in the box; ``starts_turn``: a ``yes`` starts a turn
    on it, as its prompt's hook does; ``stops_at_the_enter``: the next typing stops the service
    (:class:`ServiceStopped`) once the line is pasted. Both seams are asked with rlx's own
    continue words, none of them ever a paste chip (``chips=False``). ``boxes``: what each
    pane's box shows to a read that types nothing (``None``: it cannot be read).
    ``tests/test_nr1_continue_in_the_box.py`` drives the real ones over a fake tmux."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.refusal: dict[str, str | None] = {}
        self.typed: list[tuple[str, str]] = []
        self.pasted: list[bool] = []
        self.result = "yes"
        self.in_box = False
        self.starts_turn = True
        self.stops_at_the_enter = False
        self.boxes: dict[str, str | None] = {}
        monkeypatch.setattr(fleet_service, "quiet_prompt_refusal", self.refuses)
        monkeypatch.setattr(fleet_service, "box_text_of", lambda a: self.boxes.get(a.label))
        monkeypatch.setattr(fleet_service, "type_line", self.type_line)

    def refuses(
        self, agent: FleetAgent, *, ours: tuple[str, ...] = (), chips: bool = True
    ) -> str | None:
        assert ours == netcheck.CONTINUE_TEXTS and chips is False
        return self.refusal.get(agent.label)

    def type_line(
        self,
        agent: FleetAgent,
        text: str,
        *,
        acked: Any,
        ours: tuple[str, ...] = (),
        paste: bool = True,
        chips: bool = True,
    ) -> delivery.Delivered:
        assert ours == netcheck.CONTINUE_TEXTS and chips is False, "a chip is never rlx's line"
        if self.stops_at_the_enter:
            self.stops_at_the_enter = False
            raise ServiceStopped
        self.typed.append((agent.label, text))
        self.pasted.append(paste)
        if self.result != "yes":
            told = TellResult(self.result, self.result)  # type: ignore[arg-type]
            return delivery.Delivered(told, None, 0, refused="a draft", in_box=self.in_box)
        if self.starts_turn:
            with store_session() as store:  # its UserPromptSubmit: a turn starts on it
                store.touch_session(agent.session_id or "", state="working")
        return delivery.Delivered(TellResult("yes", "typed"), True, 1)


def _notices(project_id: str) -> list[str]:
    with store_session() as store:
        return [e.text for e in store.events_since(project_id, 0) if e.kind == "notice"]


def test_a_slow_setup_leaves_the_failure_newer_than_the_session_s_last_hook(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """:func:`clock` on a slow runner: the store stamps the session's hook ten minutes after the
    fixture read the time. The failure is still the newer of the two, and the agent is told."""

    class Later(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return super().now(tz) + timedelta(minutes=10)

    monkeypatch.setattr(store_module, "datetime", Later)
    panes = Panes(monkeypatch)
    one = _agent(board, 1)
    _fails(one)
    with store_session() as store:
        session = store.get_session(one)
    assert session is not None and session.last_seen_at > datetime.now(UTC) + timedelta(minutes=9)
    clock[0] += timedelta(seconds=5)
    assert net_back.tick_net_back(check=Counting(netcheck.OK)).told == ["coder-1"]
    assert panes.typed == [("coder-1", netcheck.CONTINUE_LINE)]


def test_only_the_agent_left_waiting_on_the_network_is_told_and_only_once(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three agents: ``coder-1`` waits on ENOTFOUND, ``coder-2`` on a usage limit, ``coder-3``
    works. Once the API is found, only ``coder-1`` gets the line, once, and the board says so."""
    panes = Panes(monkeypatch)
    one = _agent(board, 1)
    _fails(one)
    _fails(_agent(board, 2), "rate_limit", "You've hit your session limit · resets 12:30am")
    _agent(board, 3, state="working")
    check = Counting(netcheck.STALE, netcheck.OK)
    net_back.tick_net_back(check=check)
    assert panes.typed == [], "nothing typed while the API is remembered as not found"
    clock[0] += timedelta(seconds=31)
    back = net_back.tick_net_back(check=check)
    assert back.told == ["coder-1"]
    assert panes.typed == [("coder-1", netcheck.CONTINUE_LINE)]
    assert netcheck.CONTINUE_LINE == "The network is back. Continue where you left off."
    assert _notices(board) == [
        "coder-1: the network is back, so rlx told it to continue where it left off."
    ]
    for _ in range(4):
        clock[0] += timedelta(seconds=31)
        net_back.tick_net_back(check=check)
    assert len(panes.typed) == 1, "once per failed turn"


def test_an_ok_older_than_the_failure_is_not_trusted(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``coder-1`` is picked up on an ok check; ``coder-2`` fails 10 s after it. That check says
    nothing of ``coder-2``'s failure: it waits for the next one, 30 s after the first."""
    panes = Panes(monkeypatch)
    _fails(_agent(board, 1))
    two = _agent(board, 2)
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.OK)
    assert net_back.tick_net_back(check=check).told == ["coder-1"]
    clock[0] += timedelta(seconds=10)
    _fails(two)
    clock[0] += timedelta(seconds=1)
    assert net_back.tick_net_back(check=check).told == []
    assert check.calls == 1
    clock[0] += timedelta(seconds=20)
    assert net_back.tick_net_back(check=check).told == ["coder-2"]
    assert check.calls == 2
    assert [label for label, _ in panes.typed] == ["coder-1", "coder-2"]


def test_a_dialog_on_screen_holds_the_line_until_it_is_gone(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    panes = Panes(monkeypatch)
    _fails(_agent(board, 1))
    clock[0] += timedelta(seconds=1)
    panes.refusal["coder-1"] = "a permission prompt is showing"
    check = Counting(netcheck.OK)
    for _ in range(3):
        net_back.tick_net_back(check=check)
        clock[0] += timedelta(seconds=5)
    assert panes.typed == []
    panes.refusal["coder-1"] = None
    net_back.tick_net_back(check=check)
    assert panes.typed == [("coder-1", netcheck.CONTINUE_LINE)]


@pytest.mark.parametrize(
    ("result", "in_box", "typings", "said", "mark"),
    [
        ("no", False, [True] * 5, [], (0, 0, False)),
        ("no", True, [True], [net_back.BESIDE_SAID], (1, 3, True)),
        (
            "unsent",
            False,
            [True, False, False],
            [net_back.UNSENT_SAID, net_back.STUCK_SAID],
            (1, 3, True),
        ),
        (
            "maybe",
            False,
            [True, False, False],
            [net_back.MAYBE_SAID, net_back.STUCK_SAID],
            (1, 3, True),
        ),
        ("yes", False, [True], [net_back.TOLD_SAID], (1, 1, False)),
    ],
)
def test_each_typing_result(
    board: str,
    clock: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
    result: str,
    in_box: bool,
    typings: list[bool],
    said: list[str],
    mark: tuple[int, int, bool],
) -> None:
    """Only a ``no`` that typed nothing gives the continue back, for the next tick. A ``maybe``
    (tmux may still type it) and an ``unsent`` line keep it taken, and the board says so: each
    next tick presses its Enter (never pasting: ``False``) until the tries run out, then the
    board says to open the agent and press Enter. A line that went in beside a person's text
    is theirs at once. Each typing's ``paste``, in order."""
    panes = Panes(monkeypatch)
    panes.result, panes.in_box, panes.starts_turn = result, in_box, False
    session = _agent(board, 1)
    _fails(session)
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.OK)
    for _ in range(5):
        net_back.tick_net_back(check=check)
        clock[0] += timedelta(seconds=31)
    [(seq, _)] = _lines(board)
    told, tries, boxed = mark
    assert _mark(session) == team_service.NetWait(seq, 1, told, tries, boxed)
    assert panes.pasted == typings
    assert _notices(board) == [one.format(label="coder-1") for one in said]
    for words in _notices(board):
        _plain(words)


def test_a_newer_hook_cancels_the_continue(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person typed into ``coder-1`` before the network came back: its prompt's hook is
    newer than the failure, and nothing is typed over what it does now."""
    panes = Panes(monkeypatch)
    session = _agent(board, 1)
    _fails(session)
    _hook_since(board, session)
    clock[0] += timedelta(seconds=1)
    assert net_back.tick_net_back(check=Counting(netcheck.OK)).told == []
    assert panes.typed == []


def _hook_since(board: str, session: str) -> None:
    """A hook of ``session``'s since its failure, stamped a second after it (never a tie on
    Windows' clock), its state ``waiting`` again."""
    with store_session() as store:
        [failed] = [e for e in store.events_since(board, 0) if e.kind == "turn_failed"]
        row = store.get_session(session)
        assert row is not None
        later = failed.created_at + timedelta(seconds=1)
        store.upsert_session(row.model_copy(update={"last_seen_at": later, "state": "waiting"}))


def test_an_agent_that_moves_on_between_the_look_and_the_typing_gets_nothing(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second look, right before the typing: the person typed into ``coder-1`` while rlx
    asked its pane whether it was quiet."""
    panes = Panes(monkeypatch)
    session = _agent(board, 1)
    _fails(session)
    clock[0] += timedelta(seconds=1)

    def moves_on(
        agent: FleetAgent, *, ours: tuple[str, ...] = (), chips: bool = True
    ) -> str | None:
        _hook_since(board, session)
        return None

    monkeypatch.setattr(fleet_service, "quiet_prompt_refusal", moves_on)
    assert net_back.tick_net_back(check=Counting(netcheck.OK)).told == []
    assert panes.typed == []
    assert _mark(session) == team_service.NetWait(_lines(board)[0][0]), "never taken"


def test_a_continue_that_started_no_turn_is_not_typed_again(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once per failed turn: the pane took the line, and no turn has shown yet (the agent still
    reads ``waiting``). Nothing is typed again, and with nothing left to type, no check runs
    for it on a healthy network: the outage is over."""
    panes = Panes(monkeypatch)
    panes.starts_turn = False
    _fails(_agent(board, 1))
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.OK)
    for _ in range(4):
        net_back.tick_net_back(check=check)
        clock[0] += timedelta(seconds=31)
    assert check.calls == 1 and len(panes.typed) == 1
    over = _record()
    assert over is not None and not over.open


def test_two_tickers_type_one_continue(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two tickers hold the same read of ``coder-1``: the continue is taken by compare-and-set,
    and the second finds it taken."""
    panes = Panes(monkeypatch)
    panes.starts_turn = False
    session = _agent(board, 1)
    _fails(session)
    with store_session() as store:
        [one] = net_back.waiting_on_the_network(store)
    assert net_back.continue_agent(one) is True
    assert net_back.continue_agent(one) is False
    assert len(panes.typed) == 1


def test_a_line_that_keeps_failing_is_told_three_times_at_most(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A block the check cannot see (a firewall's) fails every continue again: each new failure
    folds into the line and gets one continue, three at most, then the row asks the person."""
    panes = Panes(monkeypatch)
    session = _agent(board, 1)
    _fails(session)
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.OK)
    for _ in range(6):
        net_back.tick_net_back(check=check)
        _fails(session)  # the continue's turn fails as well
        clock[0] += timedelta(seconds=31)
    assert len(panes.typed) == net_back.TRIES_PER_LINE == 3
    [(_, text)] = _lines(board)
    assert text.endswith("(7 times)")
    # Past its tries it is the person's: on a healthy network it keeps no check running.
    checked = check.calls
    for _ in range(120):  # an hour of the service's ticks
        clock[0] += timedelta(seconds=30)
        net_back.tick_net_back(check=check)
    assert check.calls == checked
    over = _record()
    assert over is not None and not over.open


CHIPS = {
    "[Pasted text #1 +42 lines]": "\n".join(["line"] * 43),
    "[Pasted text #3]": "x" * (delivery._CHIP_OVER + 1),
}
"""What Claude Code shows in its box for a person's long paste, in place of its text, and a
text the other callers' rule reads it as (``delivery.holds``: its line breaks the chip's, or
one line longer than ``_CHIP_OVER`` for a chip that says no lines)."""


@pytest.mark.parametrize("chip", sorted(CHIPS))
def test_a_paste_chip_is_never_rlx_s_continue(chip: str) -> None:
    """rlx's continue is one short line, which no agent folds into a chip: a chip in the box is
    a person's own paste. Since GS1 the other callers' rule (``chips=True``) reads a Claude Code
    chip only as a long text, so not as this line either; ``chips=False`` still refuses a chip
    that rule reads as its text, and Codex's fold of the line's own length, which it reads as
    the line."""
    line = netcheck.CONTINUE_LINE
    assert len(line) < 80 and "\n" not in line
    assert not delivery.holds(chip, line, chips=False)
    assert not delivery.holds(f"{chip} ", line, chips=False)
    assert not delivery.holds(chip, line), "GS1's rule: a chip is no short line either"
    long = CHIPS[chip]
    assert delivery.holds(chip, long), "the premise: the other callers' rule reads it as this"
    assert not delivery.holds(chip, long, chips=False), "never one of rlx's words"
    folded = f"[Pasted Content {len(line)} chars]"
    assert delivery.holds(folded, line), "the premise: Codex's fold is read by its length"
    assert not delivery.holds(folded, line, chips=False), "Codex's either"
    assert delivery.holds(line, line, chips=False), "rlx's own line still is"


def test_a_held_line_in_the_box_is_the_person_s_after_a_minute_and_theirs_at_once_beside_text(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """rlx's continue sits in ``coder-1``'s box (``maybe``). A dialog then holds its Enter: rlx
    keeps waiting, its row saying it sends it, for :data:`net_back.HOLD_SECONDS` from the first
    look that found it so, however often it looks (the app's tick, every 2 s, here), then it is
    the person's (board and row). ``coder-2``'s box gets a person's text beside rlx's line:
    theirs at once."""
    panes = Panes(monkeypatch)
    panes.result, panes.starts_turn = "maybe", False
    one, two = _agent(board, 1), _agent(board, 2)
    _fails(one)
    _fails(two)
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.OK)
    net_back.tick_net_back(check=check)
    assert [label for label, _ in panes.typed] == ["coder-1", "coder-2"]
    panes.refusal["coder-1"] = "a permission prompt is showing"
    panes.refusal["coder-2"] = delivery.DRAFT_REFUSED
    panes.boxes["coder-2"] = f"{netcheck.CONTINUE_LINE} and then run the tests"
    assert net_back.HOLD_SECONDS == 60
    for _ in range(30):  # the first look, and 58 s of the app's looks after it
        clock[0] += timedelta(seconds=2)
        net_back.tick_net_back(check=check)
    maybe = net_back.MAYBE_SAID
    beside = net_back.DRAFT_SAID.format(label="coder-2")
    assert _notices(board) == [maybe.format(label="coder-1"), maybe.format(label="coder-2"), beside]
    assert "open coder-2, and press Enter once the box says what you want sent" in beside
    read = _read()
    assert net_back.row_net(_row(one), read) == (netcheck.SENDING, netcheck.SENDING_DETAIL)
    assert net_back.row_net(_row(two), read) == (netcheck.UNSENT, netcheck.UNSENT_DETAIL)
    clock[0] += timedelta(seconds=2)
    net_back.tick_net_back(check=check)
    assert _notices(board)[-1] == net_back.STUCK_SAID.format(label="coder-1")
    assert net_back.row_net(_row(one), _read()) == (netcheck.UNSENT, netcheck.UNSENT_DETAIL)
    for _ in range(20):
        clock[0] += timedelta(seconds=5)
        net_back.tick_net_back(check=check)
    assert len(_notices(board)) == 4, "each said once"
    assert len(panes.typed) == 2, "nothing typed or pressed after"


def _read() -> net_back.NetRead:
    with store_session() as store:
        return net_back.read_net(store)


@pytest.mark.parametrize("pasted", [True, False], ids=["pasted", "not-pasted"])
def test_a_service_stopped_between_the_paste_and_the_enter_is_picked_up_next_tick(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch, pasted: bool
) -> None:
    """The service stops (its restart) inside the typing. The mark was taken ``boxed`` before
    the paste, and when: no tick takes it while its typer may still be typing
    (:data:`net_back.TYPING_SECONDS`), then the next one presses the Enter on rlx's line,
    pasting nothing; where the paste never landed, the typing finds the box empty and says the
    line never arrived."""
    panes = Panes(monkeypatch)
    panes.stops_at_the_enter = True
    session = _agent(board, 1)
    _fails(session)
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.OK)
    with pytest.raises(ServiceStopped):
        net_back.tick_net_back(check=check)
    [(seq, _)] = _lines(board)
    taken = team_service.NetWait(seq, 1, 1, 1, True, taken_at=clock[0])
    assert _mark(session) == taken, "taken boxed, and when"
    assert net_back.row_net(_row(session), _read())[0] == netcheck.SENDING
    if not pasted:
        panes.result = "no"
        monkeypatch.setattr(fleet_service, "type_line", _empty_box(panes.type_line))
    for _ in range(int(net_back.TYPING_SECONDS // 5) - 1):
        clock[0] += timedelta(seconds=5)
        net_back.tick_net_back(check=check)
    assert panes.pasted == [] and _notices(board) == [], "its typer's, meanwhile"
    assert _mark(session) == taken
    clock[0] += timedelta(seconds=5)
    net_back.tick_net_back(check=check)
    assert panes.pasted == [False], "an Enter on the line in the box, never a second paste"
    said = net_back.TOLD_SAID if pasted else net_back.LOST_SAID
    assert _notices(board) == [said.format(label="coder-1")]
    assert _mark(session) == team_service.NetWait(seq, 1, 1, 2, False), "sent, or lost: not boxed"


def _empty_box(typing: Any) -> Any:
    """``typing`` where the box holds none of rlx's words: ``paste=False`` types nothing."""

    def empty(agent: FleetAgent, text: str, **kw: Any) -> delivery.Delivered:
        typing(agent, text, **kw)
        why = delivery.NOT_IN_BOX
        return delivery.Delivered(TellResult("no", why), None, 0, refused=why)

    return empty


def test_a_given_up_line_the_person_cleared_stops_asking_them_to_press_enter(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """rlx gave up on its line in ``coder-1``'s box (its tries spent): the row says to open it
    and press Enter. The person clears the box instead: on the next tick the row says the turn
    failed, as before rlx typed. A box still holding text, or one tmux will not show, is left."""
    session = _agent(board, 1)
    _fails(session)
    [(seq, _)] = _lines(board)
    with store_session() as store:
        given_up = team_service.NetWait(seq, 1, 1, net_back.TRIES_PER_LINE, True)
        store.set_meta(team_service.NET_WAIT + session, given_up.dumps())
    shown: list[str | None] = [netcheck.CONTINUE_LINE]
    monkeypatch.setattr(fleet_service, "box_text_of", lambda agent: shown[0])
    for box in (netcheck.CONTINUE_LINE, "and then run the tests", None):
        shown[0] = box
        clock[0] += timedelta(seconds=5)
        net_back.tick_net_back(check=Counting(netcheck.OK), pick_up=_no_typing)
        assert _mark(session) == given_up, box
        assert net_back.row_net(_row(session), _read())[0] == netcheck.UNSENT
    shown[0] = ""
    clock[0] += timedelta(seconds=5)
    net_back.tick_net_back(check=Counting(netcheck.OK), pick_up=_no_typing)
    assert _mark(session) == replace(given_up, boxed=False)
    assert net_back.row_net(_row(session), _read())[0] != netcheck.UNSENT


def test_a_host_no_live_agent_uses_is_dropped_and_the_outage_ends(
    board: str, clock: list[datetime]
) -> None:
    """A Kimi agent fails on the network and its row ends while its API is still not found (its
    slot removed, say). Nobody else uses that host: it is dropped at the next check, the outage
    ends, and nothing is checked again, so a later outage is a new one."""
    kimi = _agent(board, 1, slot=_kimi_slot())
    _fails(kimi)
    host = net_back.api_host(_row(kimi))
    assert host is not None and host != netcheck.API_HOST
    check = Counting(per_host={host: netcheck.STALE})
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    first = _record()
    assert first is not None and first.stale
    with store_session() as store:
        store.end_fleet_agent(_row(kimi).id, ended_by="stopped")
    for _ in range(20):
        clock[0] += timedelta(seconds=31)
        net_back.tick_net_back(check=check, pick_up=_no_typing)
    over = _record()
    assert over is not None and not over.open and host not in over.hosts
    assert check.calls == 1 and not over.stale


def test_a_host_a_live_agent_uses_stays_while_it_is_not_found(
    board: str, clock: list[datetime]
) -> None:
    """The control: the person retried that agent by hand, and it is still live on the host.
    The host stays, and is checked every 30 s until found."""
    kimi = _agent(board, 1, slot=_kimi_slot())
    _fails(kimi)
    host = net_back.api_host(_row(kimi))
    assert host is not None
    check = Counting(per_host={host: netcheck.STALE})
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    with store_session() as store:
        store.touch_session(kimi, state="working")
    for _ in range(4):
        clock[0] += timedelta(seconds=31)
        net_back.tick_net_back(check=check, pick_up=_no_typing)
    still = _record()
    assert still is not None and still.open and still.stale and check.calls == 5


def test_a_proxy_set_only_in_the_system_s_settings_is_not_the_agent_s(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Claude Code reads only the proxy variables. A proxy set only in macOS's (or Windows')
    own network settings is rlx's own requests' (``tls.https_proxy``) but not the agent's: its
    API's name is still judged. A variable is, and ``NO_PROXY`` takes a host out of it."""
    import urllib.request

    from aisquare.core import tls

    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY",
                 "all_proxy", "NO_PROXY", "no_proxy"):  # fmt: skip
        monkeypatch.delenv(name, raising=False)
    real = urllib.request.getproxies, urllib.request.proxy_bypass
    system = {"https": PROXY}  # the system's own settings, as urllib reads them on a Mac
    monkeypatch.setattr(urllib.request, "getproxies", lambda: system)
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: False)
    assert tls.https_proxy(netcheck.API_HOST) == PROXY, "the premise: rlx's own would use it"
    assert netcheck.agents_proxy(netcheck.API_HOST) is None
    monkeypatch.setattr(urllib.request, "getproxies", real[0])
    monkeypatch.setattr(urllib.request, "proxy_bypass", real[1])
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    assert netcheck.agents_proxy(netcheck.API_HOST) == PROXY
    monkeypatch.setenv("NO_PROXY", "anthropic.com")
    assert netcheck.agents_proxy(netcheck.API_HOST) is None
    assert netcheck.agents_proxy("api.kimi.ai") == PROXY


_PROXY_NAMES = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY",
                "all_proxy", "NO_PROXY", "no_proxy")  # fmt: skip


@pytest.mark.parametrize(
    "name", ["HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"]
)
def test_any_of_claude_code_s_three_proxy_variables_is_the_agent_s(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Claude Code's API requests went through the proxy any one of ``HTTPS_PROXY``,
    ``HTTP_PROXY`` or ``ALL_PROXY`` named alone, in either case, with ``NO_PROXY`` over them
    (measured on 2.1.353; tester-nr1b's round 3 finding 3, which caught ``ALL_PROXY``)."""
    for each in _PROXY_NAMES:
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setenv(name, PROXY)
    assert netcheck.agents_proxy(netcheck.API_HOST) == PROXY
    assert netcheck.agents_proxy(netcheck.API_HOST, {name: PROXY}) == PROXY
    assert netcheck.agents_proxy(netcheck.API_HOST, {name: "  "}) is None, "set to nothing"
    monkeypatch.setenv("NO_PROXY", netcheck.API_HOST)
    assert netcheck.agents_proxy(netcheck.API_HOST) is None


@pytest.mark.parametrize(
    ("entries", "direct"),
    [
        ("api.anthropic.com", True),
        ("localhost api.anthropic.com", True),  # apart by a space
        ("localhost,  api.anthropic.com", True),
        ("api.anthropic.com:443", True),  # the API's port
        ("api.anthropic.com:8443", False),  # another's
        ("*.anthropic.com", True),
        (".anthropic.com", True),
        ("anthropic.com", True),
        ("thropic.com", False),  # not a domain it is in
        ("API.Anthropic.COM", True),
        ("*", True),
        ("example.com,localhost", False),
        ("", False),
    ],
)
def test_no_proxy_reads_as_claude_code_reads_it(entries: str, direct: bool) -> None:
    """Each ``NO_PROXY`` here was measured on Claude Code 2.1.353 in front of a proxy that logs
    each request: the turn went direct (its error the name's) or through the proxy (its error
    the proxy's). rlx says the same, so it never says ``proxied`` of an agent that goes direct,
    which it would then never continue (tester-nr1b's round 3 finding 3)."""
    for name in ("NO_PROXY", "no_proxy"):
        environ = {"HTTPS_PROXY": PROXY, name: entries}
        assert netcheck.agents_proxy(netcheck.API_HOST, environ) == (None if direct else PROXY)


_REAL_PROXY_FOR = netcheck._proxy_for  # read at import, before the suite's stand-in replaces it


def test_the_tick_s_check_reads_the_proxy_of_the_agents_windows_not_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tick runs in the service, whose environment (launchd's) is not the agents': their
    windows inherit the fleet server's. A proxy there is theirs, one only in rlx's own is not;
    when no server answers, rlx's own is the one a server it starts would take (tester-nr1b's
    round 3 finding 3)."""
    from aisquare.core.tmux import TmuxError
    from aisquare.services import fleet as fleet_service

    for name in _PROXY_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(netcheck, "_proxy_for", _REAL_PROXY_FOR)
    listed: list[str | None] = [f"PATH=/bin\nHTTPS_PROXY={PROXY}\n-NO_PROXY\n"]
    asked: list[tuple[str, ...]] = []

    class Server:
        def run(self, *args: str) -> str:
            asked.append(args)
            if listed[0] is None:
                raise TmuxError("no server running on /private/tmp/x")
            return listed[0]

    monkeypatch.setattr(fleet_service, "server", lambda config=None: Server())
    assert net_back._check_host(netcheck.API_HOST) == netcheck.PROXIED
    assert asked == [("show-environment", "-g")], "one ask"
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    listed[0] = f"PATH=/bin\nHTTPS_PROXY={PROXY}\nNO_PROXY=localhost api.anthropic.com\n"
    assert net_back._check_host(netcheck.API_HOST) != netcheck.PROXIED, "theirs says direct"
    listed[0] = "PATH=/bin\n"
    assert net_back._check_host(netcheck.API_HOST) != netcheck.PROXIED, "rlx's own is not theirs"
    listed[0] = None
    assert net_back._check_host(netcheck.API_HOST) == netcheck.PROXIED, "no server: rlx's own"


# --- round 4: the reviewer's (14486) ------------------------------------------------------------


@pytest.mark.parametrize("result", ["yes", "maybe"])
def test_a_second_ticker_leaves_a_continue_another_is_typing(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch, result: str
) -> None:
    """Two apps and no service: while one types ``coder-1``'s continue (between taking it and
    its paste, or after its Enter while it waits for the turn), the other ticks. It is the
    first's alone: the second presses nothing and says nothing, never that it never arrived.
    Once that typing is over, a ``maybe`` line's Enter is the next tick's, as before."""
    panes = Panes(monkeypatch)
    panes.result, panes.starts_turn = result, False
    session = _agent(board, 1)
    _fails(session)
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.OK)
    real = panes.type_line
    other: list[net_back.Ticked] = []

    def with_another_ticker(agent: FleetAgent, text: str, **kw: Any) -> delivery.Delivered:
        if not other:
            other.append(net_back.Ticked())
            clock[0] += timedelta(seconds=2)  # the other app's tick, 2 s on
            other[0] = net_back.tick_net_back(check=check)
        return real(agent, text, **kw)

    monkeypatch.setattr(fleet_service, "type_line", with_another_ticker)
    told = net_back.tick_net_back(check=check).told
    assert told == (["coder-1"] if result == "yes" else []) and other[0].told == []
    assert panes.pasted == [True], "typed once, by the first"
    said = net_back.TOLD_SAID if result == "yes" else net_back.MAYBE_SAID
    assert _notices(board) == [said.format(label="coder-1")]
    mark = _mark(session)
    assert mark is not None and mark.taken_at is None, "its typing is over"
    if result == "maybe":
        clock[0] += timedelta(seconds=5)
        net_back.tick_net_back(check=check)
        assert panes.pasted == [True, False], "its Enter, on the next tick"


def test_a_continue_stays_its_typer_s_past_the_typing_s_own_schedule() -> None:
    schedule = delivery.RENDER_WAIT + sum(delivery.RE_PRESS) + delivery.LAST_WAIT
    assert schedule + 30 <= net_back.TYPING_SECONDS, "a minute's typing, and slow tmux calls"


@pytest.mark.parametrize("left", ["esc", "restarted"])
def test_an_outage_found_again_ends_even_if_a_retried_turn_never_does(
    board: str, clock: list[datetime], left: str
) -> None:
    """The person retries ``coder-1`` by hand and presses Esc (no Stop hook), or it is
    restarted on the same session and sits idle: its failure stands, and it is not at its
    prompt on it. Once the API is found, the outage stays open for
    :data:`net_back.SETTLED_HOLD_SECONDS` (a retry that fails again within it is the same
    outage), then ends: no outage stays open for good, and the next one is a new one."""
    session = _agent(board, 1)
    _fails(session)
    check = Counting(netcheck.STALE, netcheck.OK)
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    with store_session() as store:
        if left == "esc":
            store.touch_session(session, state="working")
        else:
            row = store.get_session(session)
            assert row is not None
            later = clock[0] + timedelta(seconds=1)
            store.upsert_session(row.model_copy(update={"last_seen_at": later, "state": "waiting"}))
    clock[0] += timedelta(seconds=31)
    found = net_back.tick_net_back(check=check, pick_up=_no_typing)
    assert found.waiting == 0 and found.record is not None and found.record.state == netcheck.OK
    found_at, hold = clock[0], timedelta(seconds=net_back.SETTLED_HOLD_SECONDS)
    while clock[0] + timedelta(seconds=30) < found_at + hold:
        clock[0] += timedelta(seconds=30)
        net_back.tick_net_back(check=check, pick_up=_no_typing)
        still = _record()
        assert still is not None and still.open, clock[0] - found_at
    clock[0] = found_at + hold
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    over = _record()
    assert over is not None and not over.open and over.state == netcheck.OK
    assert check.calls == 2


def test_a_host_read_that_fails_drops_nothing(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person retried ``coder-1`` by hand while its API is still remembered as not found:
    nobody waits, and the check goes on. At one check its slot cannot be read: no host is then
    known to be unused, so none is dropped, and the stale host (and its Flush DNS) stays."""
    session = _agent(board, 1)
    _fails(session)
    check = Counting(netcheck.STALE)
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    with store_session() as store:
        store.touch_session(session, state="working")
    real = net_back.api_host

    def unreadable(agent: FleetAgent) -> str | None:
        raise RuntimeError("its slot does not read")

    monkeypatch.setattr(net_back, "api_host", unreadable)
    clock[0] += timedelta(seconds=31)
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    still = _record()
    assert still is not None and still.open and still.stale and check.calls == 2
    monkeypatch.setattr(net_back, "api_host", real)
    clock[0] += timedelta(seconds=31)
    net_back.tick_net_back(check=check, pick_up=_no_typing)
    assert check.calls == 3


@pytest.mark.parametrize("box", ["and then run the tests", sorted(CHIPS)[0]], ids=["text", "chip"])
def test_a_line_that_never_arrived_beside_a_person_s_text_is_theirs_to_retry(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch, box: str
) -> None:
    """rlx typed ``coder-1``'s continue (``maybe``), but its paste never arrived: the box holds
    only the person's own text. rlx sends nothing, and neither the board nor the row says its
    line is in the box: it never arrived, and the turn is theirs to retry. The control,
    ``coder-2``: rlx's line beside their text is theirs to send, with an Enter."""
    panes = Panes(monkeypatch)
    panes.result, panes.starts_turn = "maybe", False
    one, two = _agent(board, 1), _agent(board, 2)
    _fails(one)
    _fails(two)
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.OK)
    net_back.tick_net_back(check=check)
    panes.refusal["coder-1"] = panes.refusal["coder-2"] = delivery.DRAFT_REFUSED
    panes.boxes["coder-1"] = box
    panes.boxes["coder-2"] = f"{netcheck.CONTINUE_LINE} {box}"
    for _ in range(5):
        clock[0] += timedelta(seconds=5)
        net_back.tick_net_back(check=check)
    maybe = net_back.MAYBE_SAID
    assert _notices(board) == [
        maybe.format(label="coder-1"),
        maybe.format(label="coder-2"),
        net_back.LOST_DRAFT_SAID.format(label="coder-1"),
        net_back.DRAFT_SAID.format(label="coder-2"),
    ]
    _plain(net_back.LOST_DRAFT_SAID.format(label="coder-1"))
    read = _read()
    assert net_back.row_net(_row(one), read) == (None, None), "the outage over: turn failed, retry"
    over = _record()
    assert over is not None and not over.open, "nobody left for rlx to continue"
    assert net_back.row_net(_row(two), read) == (netcheck.UNSENT, netcheck.UNSENT_DETAIL)
    assert len(panes.typed) == 2, "nothing typed or pressed after"


def test_a_line_in_the_box_while_the_network_drops_again_says_what_its_check_says(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """rlx's continue sits in ``coder-1``'s box (``maybe``), and the network drops again before
    its Enter: the row says what its host's check says (offline: it waits, no need; stale: the
    flush is the person's), not that rlx is sending it, and nothing is pressed. Found again, it
    is sending, and its Enter is pressed."""
    panes = Panes(monkeypatch)
    panes.result, panes.starts_turn = "maybe", False
    session = _agent(board, 1)
    _fails(session)
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.OK, netcheck.OFFLINE, netcheck.STALE, netcheck.OK)
    net_back.tick_net_back(check=check)
    assert net_back.row_net(_row(session), _read()) == (netcheck.SENDING, netcheck.SENDING_DETAIL)
    for row in ((netcheck.OFFLINE, netcheck.WAITS_DETAIL), (netcheck.STALE, None)):
        clock[0] += timedelta(seconds=31)
        net_back.tick_net_back(check=check)
        assert net_back.row_net(_row(session), _read()) == row
        assert panes.pasted == [True], "no Enter while it is not found"
    panes.result = "yes"
    clock[0] += timedelta(seconds=31)
    assert net_back.tick_net_back(check=check).told == ["coder-1"]
    assert panes.pasted == [True, False]


# --- the reviewer's test gaps (13475) -----------------------------------------------------------


def test_a_new_failure_clears_a_line_left_in_the_box_and_gets_its_own_continue(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """rlx's continue is in the box (``maybe``), and the agent's turn fails on the network again
    (the person sent it): the line went. The new failure, folded into the line, clears ``boxed``,
    and the next continue is typed, not an Enter looked for on the old one."""
    panes = Panes(monkeypatch)
    panes.result, panes.starts_turn = "maybe", False
    session = _agent(board, 1)
    _fails(session)
    clock[0] += timedelta(seconds=1)
    check = Counting(netcheck.OK)
    net_back.tick_net_back(check=check)
    marked = _mark(session)
    assert marked is not None and marked.boxed
    _fails(session)
    folded = _mark(session)
    assert folded is not None and not folded.boxed
    assert folded.held_since is None and folded.taken_at is None
    assert (folded.count, folded.told, folded.tries) == (2, 1, 1)
    panes.result = "yes"
    clock[0] += timedelta(seconds=31)
    net_back.tick_net_back(check=check)
    assert panes.pasted == [True, True], "typed again for the new failure"


def test_a_failure_folded_during_the_typing_wins_over_the_typing_s_mark(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark the typing leaves is kept by compare-and-set: a failure that lands while rlx
    types (its turn failed again) wins, and its line gets a continue of its own."""
    panes = Panes(monkeypatch)
    panes.result, panes.in_box, panes.starts_turn = "no", True, False
    session = _agent(board, 1)
    _fails(session)
    clock[0] += timedelta(seconds=1)
    real = panes.type_line

    def fails_meanwhile(agent: FleetAgent, text: str, **kw: Any) -> delivery.Delivered:
        _fails(session)
        return real(agent, text, **kw)

    monkeypatch.setattr(fleet_service, "type_line", fails_meanwhile)
    net_back.tick_net_back(check=Counting(netcheck.OK))
    [(seq, _)] = _lines(board)
    assert _mark(session) == team_service.NetWait(seq, 2, 1, 1), "the fold's, not the typing's"


def test_one_agent_whose_host_cannot_be_read_does_not_hold_up_the_others(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    panes = Panes(monkeypatch)
    one, two = _agent(board, 1), _agent(board, 2)
    _fails(one)
    _fails(two)
    clock[0] += timedelta(seconds=1)
    real = net_back.api_host

    def unreadable(agent: FleetAgent) -> str | None:
        if agent.label == "coder-2":
            raise RuntimeError("its slot does not read")
        return real(agent)

    monkeypatch.setattr(net_back, "api_host", unreadable)
    assert net_back.tick_net_back(check=Counting(netcheck.OK)).told == ["coder-1"]
    assert panes.typed == [("coder-1", netcheck.CONTINUE_LINE)]


def test_one_host_whose_check_fails_does_not_hold_up_the_others(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    panes = Panes(monkeypatch)
    anthropic, kimi = _agent(board, 1), _agent(board, 2, slot=_kimi_slot())
    _fails(anthropic)
    _fails(kimi)
    clock[0] += timedelta(seconds=1)
    kimi_host = net_back.api_host(_row(kimi))

    def check(host: str) -> str:
        if host == kimi_host:
            raise OSError("the resolver failed")
        return netcheck.OK

    assert net_back.tick_net_back(check=check).told == ["coder-1"]
    record = _record()
    assert record is not None and set(record.hosts) == {netcheck.API_HOST}
    assert [label for label, _ in panes.typed] == ["coder-1"]


def test_the_app_s_flush_checks_every_host_of_the_outage(board: str) -> None:
    """The app's *Flush DNS* checks again each host the outage holds, not only the Anthropic
    API's (the menu bar's is checked in its own test), and names the one still not found."""
    now = datetime.now(UTC)
    hosts = {
        netcheck.API_HOST: net_back.HostCheck(netcheck.STALE, now),
        "api.kimi.ai": net_back.HostCheck(netcheck.STALE, now),
    }
    record = net_back.NetRecord("ep1", netcheck.STALE, now, True, hosts)
    with store_session() as store:
        store.set_meta(net_back.STATE_KEY, record.dumps())
    check = Counting(per_host={netcheck.API_HOST: netcheck.OK, "api.kimi.ai": netcheck.STALE})
    found = net_back.check_after_flush(check)
    assert sorted(check.asked) == [netcheck.API_HOST, "api.kimi.ai"]
    assert found == net_back.FlushCheck(netcheck.STALE, "api.kimi.ai")


def test_a_flush_whose_outage_ended_meanwhile_writes_nothing_into_the_next(board: str) -> None:
    """While the flush's check ran, the outage it read ended and a new one began: its answers
    are said, and the new outage is left as its own checks found it."""
    now = datetime.now(UTC)
    old = net_back.NetRecord(
        "ep1",
        netcheck.STALE,
        now,
        True,
        {netcheck.API_HOST: net_back.HostCheck(netcheck.STALE, now)},
    )
    new = net_back.NetRecord(
        "ep2",
        netcheck.OFFLINE,
        now,
        True,
        {netcheck.API_HOST: net_back.HostCheck(netcheck.OFFLINE, now)},
    )
    with store_session() as store:
        store.set_meta(net_back.STATE_KEY, old.dumps())

    def check(host: str) -> str:
        with store_session() as store:  # the tick, meanwhile
            store.set_meta(net_back.STATE_KEY, new.dumps())
        return netcheck.OK

    assert net_back.check_after_flush(check) == net_back.FlushCheck(netcheck.OK, netcheck.API_HOST)
    assert _record() == new


def test_an_ergo_session_is_judged_by_the_region_it_ran_in(
    board: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session that ran on Ergo in us-west-2, whose slot now sends to eu-west-1: its requests
    went to us-west-2's Bedrock, and that is the host it waits on."""
    from types import SimpleNamespace

    from aisquare.services import account_provider

    moved = SimpleNamespace(
        provider=SimpleNamespace(key="ergo@eu-west-1/global"),
        host="bedrock-runtime.eu-west-1.amazonaws.com",
    )
    monkeypatch.setattr(account_provider, "of_slot", lambda harness, slot: moved)
    ran = LaunchSpec(binary="claude", provider="ergo@us-west-2/global")
    same = LaunchSpec(binary="claude", provider="ergo@eu-west-1/global")
    assert net_back.api_host(_row(_agent(board, 1, slot=5, spec=ran))) == BEDROCK
    assert net_back.api_host(_row(_agent(board, 2, slot=5, spec=same))) == moved.host


def test_an_outage_s_one_state_offline_first_then_stale_ok_and_a_proxy() -> None:
    now = datetime.now(UTC)

    def one(*states: str) -> str | None:
        hosts = {f"h{n}": net_back.HostCheck(state, now) for n, state in enumerate(states)}
        return net_back.headline(hosts)

    assert one(netcheck.STALE, netcheck.OFFLINE) == netcheck.OFFLINE
    assert one(netcheck.OK, netcheck.STALE) == netcheck.STALE
    assert one(netcheck.PROXIED, netcheck.OK) == netcheck.OK
    assert one(netcheck.PROXIED) == netcheck.PROXIED
    assert one() is None


def test_a_row_s_own_detail_is_kept_over_the_network_s(board: str) -> None:
    """A row that already says something (a pause, a hand-over) keeps it; one that says nothing
    gets the network's words."""
    session = _agent(board, 1)
    now = datetime.now(UTC)
    hosts = {netcheck.API_HOST: net_back.HostCheck(netcheck.OFFLINE, now)}
    read = net_back.NetRead(net_back.NetRecord("ep1", netcheck.OFFLINE, now, True, hosts))
    failure = ENOTFOUND[1]
    plain = FleetAgentStatus(agent=_row(session), state="waiting")
    said = FleetAgentStatus(agent=_row(session), state="waiting", detail="paused by you")
    assert fleet_service._with_net(plain, failure, read).detail == netcheck.WAITS_DETAIL
    assert fleet_service._with_net(said, failure, read).detail == "paused by you"


def test_a_flush_behind_a_proxy_says_the_network_is_back() -> None:
    """Behind a proxy rlx judges nothing: a flush then says it is back, as for ``ok``, not that
    the name is still not found."""
    for platform in ("darwin", "win32"):
        said = netcheck.after_flush_said(netcheck.PROXIED, platform)
        assert said == "DNS flushed. The network is back."


def test_an_ok_taken_at_the_failure_s_own_instant_is_not_trusted(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A check stamped at the very time of the failure says nothing of what came after it:
    only a newer one picks the agent up."""
    panes = Panes(monkeypatch)
    session = _agent(board, 1)
    _fails(session)
    with store_session() as store:
        [failed] = [e for e in store.events_since(board, 0) if e.kind == "turn_failed"]
        hosts = {netcheck.API_HOST: net_back.HostCheck(netcheck.OK, failed.created_at)}
        tie = net_back.NetRecord("ep1", netcheck.OK, clock[0], True, hosts)
        store.set_meta(net_back.STATE_KEY, tie.dumps())
    net_back.tick_net_back(check=Counting(netcheck.OK))  # not due: the record is this instant's
    assert panes.typed == []
    clock[0] += timedelta(seconds=31)
    assert net_back.tick_net_back(check=Counting(netcheck.OK)).told == ["coder-1"]


# --- the service and the menu bar ---------------------------------------------------------------


def test_the_service_hosts_the_tick_and_writes_its_state(tmp_path: Path) -> None:
    assert any(isinstance(part, service_host.NetPart) for part in service_host.default_parts())
    stamp = datetime.now(UTC)
    record = net_back.NetRecord(
        "ep1",
        netcheck.STALE,
        stamp,
        hosts={"api.kimi.ai": net_back.HostCheck(netcheck.STALE, stamp)},
    )
    ticks = [net_back.Ticked(waiting=2, record=record)]
    part = service_host.NetPart(tick=lambda: ticks[0], start=lambda run: run())
    part.tick_part()
    health = part.tick_part()
    assert health.extra == {"dns": netcheck.STALE, "host": "api.kimi.ai", "waiting": 2}
    assert health.detail == "2 agents wait on the network: the API is remembered as not found"
    host = service_host.ServiceHost([part], status_path=tmp_path / "status.json")
    host.tick_parts()
    summary = tray.summary_of(host.status_record())
    assert summary.dns_stale and summary.dns_host == "api.kimi.ai"
    # The outage ends: the status says no state, and the menu bar's item goes.
    ticks[0] = net_back.Ticked(record=replace_open(record, netcheck.OK))
    part.tick_part()
    assert part.tick_part().extra == {"dns": None, "host": None, "waiting": 0}
    after = service_host.ServiceHost([part], status_path=tmp_path / "after.json")
    after.tick_parts()
    assert tray.summary_of(after.status_record()).dns_stale is False


def replace_open(record: net_back.NetRecord, state: str) -> net_back.NetRecord:
    stamp = datetime.now(UTC)
    found = {host: net_back.HostCheck(state, stamp) for host in record.hosts}
    return net_back.NetRecord(record.episode, state, stamp, open=False, hosts=found)


def _status_record(dns: str | None, host: str | None = None) -> dict[str, Any]:
    return {"parts": {"net": {"state": "ok", "dns": dns, "host": host}}}


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_the_menu_bar_has_one_flush_item_only_while_stale(platform: str) -> None:
    """``Tray.items``, as the menu bar builds its menu from the service's status."""

    def flush_rows(record: dict[str, Any] | None) -> list[str]:
        shown = tray.Tray(platform=platform, read_status=lambda: record)
        return [item.label for item in shown.items() if item.action == tray.FLUSH_DNS]

    assert flush_rows(None) == []
    for state in (netcheck.OFFLINE, netcheck.OK, netcheck.PROXIED, None):
        assert flush_rows(_status_record(state)) == []
    expected = ["Flush DNS…"] if platform != "linux" else []
    assert flush_rows(_status_record(netcheck.STALE, netcheck.API_HOST)) == expected


def test_the_menu_bar_flush_runs_off_its_thread_and_says_what_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = Recorder()
    monkeypatch.setattr(netcheck, "_run_flush", run)
    monkeypatch.setattr(netcheck, "_system_lookup", _lookup({"github.com": [CONTROL]}))
    started: list[Any] = []
    status = _status_record(netcheck.STALE, "api.kimi.ai")
    shown = tray.Tray(platform="darwin", read_status=lambda: status, in_a_thread=started.append)
    shown.act(tray.FLUSH_DNS)
    assert run.ran == [] and len(started) == 1, "handed to a thread, not run on the menu's"
    started[0]()
    assert run.ran == [MAC_ARGV]
    assert (
        shown.error
        == "DNS flushed, but your Mac still can't find api.kimi.ai. Turn Wi-Fi off and on."
    ), "the host the outage remembers is the one checked again"
    monkeypatch.setattr(netcheck, "_system_lookup", _lookup({"api.kimi.ai": [V4]}))
    shown.flush_dns()
    assert shown.error is None
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", "agt_1")
    shown.flush_dns()
    assert shown.error == netcheck.AGENT_REFUSED and len(run.ran) == 2


# --- round 5: a request that timed out (the manager's ruling on tester-nr1b's 15066) ------------

TIMED_OUT = (
    "server_error",
    "Request timed out. If the API is slow to answer, or a proxy or gateway holds responses, "
    "set API_TIMEOUT_MS above 6000.",
)


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (f"{TIMED_OUT[0]}: {TIMED_OUT[1]}", True),
        ("server_error: API Error: request timed out", True),
        ("authentication_failed: Request timed out.", False),  # the account's, whatever it says
        (NETWORK_FAILURES[0], False),
        ("server_error: Overloaded", False),
    ],
)
def test_which_lines_say_a_request_timed_out(failure: str, said: bool) -> None:
    assert netcheck.timed_out(failure) is said
    assert not netcheck.network_failure(failure) or failure == NETWORK_FAILURES[0]
    if said:
        assert netcheck.network_failure(f"{failure} {netcheck.FOUND_DOWN}")


@pytest.mark.parametrize("found", [netcheck.OFFLINE, netcheck.STALE])
def test_a_turn_that_timed_out_while_rlx_s_check_fails_is_the_network_s_and_continued_once_back(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    """A link that stays up with nothing behind it (a captive Wi-Fi, a dead line behind the
    router): the API hangs, the turn ends "Request timed out", and rlx's own check of its API's
    host fails at that moment. It is the network's: its line says rlx found the network down,
    its row says what the check says, and once rlx's check finds the API it is continued, once
    (tester-nr1b's 15066, A; without it the agent was never continued)."""
    panes = Panes(monkeypatch)
    check = Counting(found)
    monkeypatch.setattr(net_back, "_check_host", check)
    session = _agent(board, 1)
    _fails(session, *TIMED_OUT)
    assert check.asked == [netcheck.API_HOST], "the hook's own check, at that moment"
    line = _lines(board)[-1][1]
    assert line == f"{TIMED_OUT[0]}: {TIMED_OUT[1]} {netcheck.FOUND_DOWN}"
    assert _mark(session) is not None
    clock[0] += timedelta(seconds=1)
    assert net_back.tick_net_back().told == []
    with store_session() as store:
        read = net_back.read_net(store)
    plain = FleetAgentStatus(agent=_row(session), state="waiting")
    assert fleet_service._with_net(plain, line, read).net == found
    said = {netcheck.OFFLINE: "coder-1 waits for the network",
            netcheck.STALE: "coder-1 can't find the API: flush DNS"}  # fmt: skip
    assert needs.failed_turn_said("coder-1", line, net=found) == said[found]

    check.states = [netcheck.OK]  # the network is really back
    clock[0] += timedelta(seconds=31)
    assert net_back.tick_net_back().told == ["coder-1"]
    for _ in range(3):
        clock[0] += timedelta(seconds=31)
        assert net_back.tick_net_back().told == []
    assert panes.typed == [("coder-1", netcheck.CONTINUE_LINE)]


@pytest.mark.parametrize("found", [netcheck.OK, netcheck.PROXIED])
def test_a_turn_that_timed_out_while_rlx_s_check_finds_the_api_is_not_the_network_s(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    """With the API's name found, a request that timed out is a slow API or a gateway holding
    it, which no continue helps; behind a proxy rlx judges nothing. Not the network's: no mark,
    no outage and nothing typed, its line is Claude Code's alone, and its row says the turn
    failed. A slow API is never an outage."""
    check = Counting(found)
    monkeypatch.setattr(net_back, "_check_host", check)
    session = _agent(board, 1)
    _fails(session, *TIMED_OUT)
    line = _lines(board)[-1][1]
    assert line == f"{TIMED_OUT[0]}: {TIMED_OUT[1]}"
    assert _mark(session) is None
    for _ in range(3):
        clock[0] += timedelta(seconds=31)
        assert net_back.tick_net_back(pick_up=_no_typing).told == []
    record = _record()
    assert check.calls == 1 and (record is None or not record.open)
    assert (
        needs.failed_turn_said("coder-1", line, net=None)
        == "coder-1's turn failed: open it to retry"
    )


def test_a_timed_out_turn_rlx_cannot_check_is_not_the_network_s(
    board: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent whose API host rlx does not know (not Claude Code) is not checked, nor is one
    with no live row, nor an error that is the account's: none is the network's."""
    check = Counting(netcheck.OFFLINE)
    monkeypatch.setattr(net_back, "_check_host", check)
    other = _agent(board, 1, agent="codex")
    _fails(other, *TIMED_OUT)
    gone = _agent(board, 2)
    with store_session() as store:
        store.end_fleet_agent(_row(gone).id, ended_by="stopped")
    _fails(gone, *TIMED_OUT)
    account = _agent(board, 3)
    _fails(account, "authentication_failed", "Request timed out.")
    assert check.asked == []
    assert [_mark(each) for each in (other, gone, account)] == [None, None, None]
    assert not any(netcheck.FOUND_DOWN in line for _, line in _lines(board))


# --- round 6: the Stop hook's imports stay the CLI's while no outage is open -----------------


@pytest.mark.parametrize(
    "outage", ["none", "closed", "unreadable", "not a record", "open", "open, no flag"]
)
def test_a_good_turn_hands_nothing_to_net_back_while_no_outage_is_open(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch, outage: str
) -> None:
    """The Stop hook runs at every turn's end: while no outage is open it reads the record's
    ``open`` flag in ``team`` and neither imports nor asks ``net_back``, so the hook loads
    nothing beyond the CLI (``tests/test_remote_stays_off_the_hook_path.py``; tester-nr1b's
    15711). An open record, or one written before it had the flag, still hears of the turn."""
    asked: list[str] = []
    monkeypatch.setattr(
        net_back, "found_by_a_turn", lambda _store, session_id: asked.append(session_id)
    )
    works = _agent(board, 1)
    stamp = clock[0]
    stale = {netcheck.API_HOST: net_back.HostCheck(netcheck.STALE, stamp)}
    raw = {
        "none": None,
        "closed": net_back.NetRecord("ep", None, stamp, open=False).dumps(),
        "unreadable": "{not json",
        "not a record": json.dumps(["ep"]),
        "open": net_back.NetRecord("ep", netcheck.STALE, stamp, hosts=stale).dumps(),
        "open, no flag": json.dumps({"episode": "ep"}),
    }[outage]
    assert net_back.STATE_KEY == team_service.NET_STATE == "net-state"
    if raw is not None:
        with store_session() as store:
            store.set_meta(net_back.STATE_KEY, raw)
    team_service.hook_stop(works, None)
    assert asked == ([works] if outage.startswith("open") else [])
