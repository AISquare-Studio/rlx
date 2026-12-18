"""After a network outage rlx's agents get the network back (NR1).

The owner's outage: the router refused every name lookup for hours, and macOS's resolver kept
the API's empty answer as a negative cache entry, renewed with a longer life each time, for up
to about 75 minutes after the network was back. Every agent's turn failed with ``ENOTFOUND``
(then with no route to the only address left), nothing retried them, and nothing said why or
what clears it. A reboot did.

These pin the fix: the check that tells ``offline`` from ``stale`` from ``ok``
(``core.netcheck``), which failures are the network's, the words each state says (the row, the
app's toast, the doctor's row), the flush a person may run (never an agent, never a test: a
stand-in records the command), one board line for an agent's repeated network failures, the
tick that checks only while an agent waits on the network and at most every 30 s, and the one
"continue" typed into each such agent once the API can be found, never into a dialog or over a
draft, never after a newer hook (``services.net_back``). Then the service's part and the menu
bar's one item, and the app's palette and toast.
"""

from __future__ import annotations

import ast
import re
import socket
import threading
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.cli.ui import app as ui_app
from aisquare.core import netcheck
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, FleetAgentStatus, TeamSession
from aisquare.services import delivery, diagnostics, needs, net_back, service_host, tray
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.delivery import TellResult
from tests.test_ui_shell import seed

SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"

#: The four failures the owner's agents wrote in the outage: Claude Code's own words.
ENOTFOUND = (
    "server_error",
    "API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)",
)
INCIDENT = [
    "server_error: API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)",
    "server_error: API Error: Connection refused — a firewall or proxy may be blocking it "
    "(ECONNREFUSED)",
    "server_error: API Error: No internet route — check your connection or VPN (EHOSTUNREACH)",
    "server_error: API Error: Connection lost mid-response. The response above may be incomplete.",
]
NOT_THE_NETWORK = [
    "rate_limit: You've hit your session limit · resets 12:30am (America/Toronto)",
    "authentication_failed: OAuth token has expired. Please obtain a new token.",
    "billing_error: Credit balance is too low",
    "server_error: Overloaded",
    "authentication_failed: Connection refused (ECONNREFUSED)",  # the account's, whatever it says
]

V4 = (socket.AF_INET, "192.0.2.10")
V6 = (socket.AF_INET6, "2001:db8::10")
CONTROL = (socket.AF_INET, "198.51.100.7")


def _lookup(table: dict[str, Sequence[tuple[int, str]]]) -> Any:
    def lookup(host: str) -> list[tuple[int, str]]:
        if host not in table:
            raise socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided")
        return list(table[host])

    return lookup


# --- the check --------------------------------------------------------------------------------


def test_the_outage_s_shape_is_stale_not_offline() -> None:
    """The API answers only with an IPv6 address this Mac has no route to (its IPv4 entry is
    the remembered "not found"), while the control names resolve: ``stale``."""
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
    """In an outage ``getaddrinfo`` can wait for many seconds: each lookup is cut off at its
    bound, and the check answers ``offline`` in about three of them, never raising."""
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


def test_the_suite_looks_up_no_real_name() -> None:
    """``no_real_dns``: the system's own lookup refuses in every test, so the check, asked with
    no stand-ins, reads offline, and asks nothing of this machine's resolver."""
    with pytest.raises(OSError, match="no_real_dns"):
        netcheck._system_lookup(netcheck.API_HOST)
    assert netcheck.api_dns_state(seconds=1.0) == netcheck.OFFLINE


# --- which failures are the network's -----------------------------------------------------------


@pytest.mark.parametrize("failure", INCIDENT)
def test_the_outage_s_failures_are_the_network_s(failure: str) -> None:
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
        assert "Flush DNS (asks for your password), or turn Wi-Fi off and on." in stale
        assert stale.endswith("Press F1 and choose Flush DNS.")
    elif platform == "win32":
        assert stale.endswith("Flush DNS, or turn Wi-Fi off and on. Press F1 and choose Flush DNS.")
    else:
        assert "Press F1" not in stale and "Flush DNS" not in stale, "no flush offered there"
    for words in (offline, stale, back):
        _plain(words)


def _status(failure: str, net: str | None) -> FleetAgentStatus:
    agent = FleetAgent(
        id="agt_x", project_id="prj_x", label="coder-1", role="coder", pane_id="%1",
        cwd=Path("/w"), created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )  # fmt: skip
    return FleetAgentStatus(agent=agent, state="waiting", turn_failed=failure, net=net)


@pytest.mark.parametrize(
    ("net", "said"),
    [
        (netcheck.OFFLINE, "coder-1 waits for the network"),
        (netcheck.STALE, "coder-1 can't find the API: flush DNS"),
        (netcheck.OK, "coder-1's turn failed: open it to retry"),
        (None, "coder-1's turn failed: open it to retry"),
    ],
)
def test_the_row_says_what_holds_a_network_failure(net: str | None, said: str) -> None:
    status = _status(INCIDENT[0], net)
    assert needs.agent_need(status) == needs.FAILED
    assert needs.agent_said(status, needs.FAILED) == said
    _plain(said)
    # Any other failure says what it always said, whatever the network check found.
    other = _status("authentication_failed: OAuth token has expired.", netcheck.STALE)
    assert needs.agent_said(other, needs.FAILED) == "coder-1's login expired: open it to sign in"


@pytest.mark.parametrize(
    ("table", "status", "detail"),
    [
        ({netcheck.API_HOST: [V4]}, "ok", "api.anthropic.com is found"),
        ({}, "warn", "no name could be found"),
        ({"github.com": [CONTROL]}, "warn", "still remembers api.anthropic.com as not found"),
    ],
)
def test_the_doctor_s_row_says_the_state(
    monkeypatch: pytest.MonkeyPatch, table: dict[str, Any], status: str, detail: str
) -> None:
    monkeypatch.setattr(netcheck, "_system_lookup", _lookup(table))
    row = diagnostics._check_api_dns()
    assert row.name == "api-dns"
    assert row.status.value == status
    assert detail in row.detail
    _plain(row.detail)
    if status == "warn" and "remembers" in row.detail:
        assert row.ui_fix == "Turn Wi-Fi off and on, so it forgets", "asq's says no command"
        assert row.fix is not None and "turn wi-fi off and on" in row.fix.lower()


def test_the_doctor_asks_only_when_live(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def lookup(host: str) -> list[tuple[int, str]]:
        asked.append(host)
        return [V4]

    monkeypatch.setattr(netcheck, "_system_lookup", lookup)
    assert diagnostics._live_only(False, diagnostics._check_api_dns) == []
    assert asked == []
    assert [row.name for row in diagnostics._live_only(True, diagnostics._check_api_dns)] == [
        "api-dns"
    ]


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
    "\"rlx wants to flush your Mac's DNS cache, which still remembers api.anthropic.com as not "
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


def test_an_agent_rlx_runs_is_refused_the_flush() -> None:
    run = Recorder()
    flushed = netcheck.flush_dns(platform="darwin", env={"AISQUARE_FLEET_AGENT": "agt_1"}, run=run)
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


def _agent(project_id: str, n: int, *, state: str = "waiting") -> str:
    """``coder-<n>``: a live row and its session, ``state``; its session id."""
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
                created_at=now - timedelta(minutes=30),
            )
        )  # fmt: skip
    return f"ses_nr1_{n}"


def _fails(session_id: str, error: str = ENOTFOUND[0], message: str = ENOTFOUND[1]) -> None:
    team_service.hook_stop_failure(session_id, error=error, message=message, details=None)


def _lines(project_id: str) -> list[tuple[int, str]]:
    with store_session() as store:
        events = store.events_since(project_id, 0)
    return [(event.seq or 0, event.text) for event in events if event.kind == "turn_failed"]


def _mark(session_id: str) -> team_service.NetWait | None:
    with store_session() as store:
        return team_service.NetWait.loads(store.get_meta(team_service.NET_WAIT + session_id))


# --- one line for an agent's repeated network failures --------------------------------------------


def test_repeated_network_failures_fold_into_one_line_with_a_count(board: str) -> None:
    session = _agent(board, 1)
    for _ in range(3):
        _fails(session)
    [(seq, text)] = _lines(board)
    assert text == f"{ENOTFOUND[0]}: {ENOTFOUND[1]} (3 times)"
    assert _mark(session) == team_service.NetWait(seq, 3)
    with store_session() as store:
        waiting = net_back.waiting_on_the_network(store)
    assert [one.agent.label for one in waiting] == ["coder-1"], "the fleet's rule still finds it"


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


# --- the tick: only while an agent waits on the network, at most every 30 s -----------------------


class Counting:
    """A stand-in check: how many times it was asked, answering ``states`` in turn."""

    def __init__(self, *states: str) -> None:
        self.states = list(states) or [netcheck.OFFLINE]
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        return self.states[min(self.calls, len(self.states)) - 1]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """``net_back``'s clock, moved by the test: ``clock[0]``."""
    now = [datetime.now(UTC)]
    monkeypatch.setattr(net_back, "_now", lambda: now[0])
    return now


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


def test_an_outage_is_checked_at_most_every_30_s_and_no_more_once_it_ends(
    board: str, clock: list[datetime]
) -> None:
    session = _agent(board, 1)
    _fails(session)
    check = Counting(netcheck.OFFLINE, netcheck.STALE)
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
    # The agent's next turn ends well: the outage is over for rlx, and nothing is checked.
    team_service.hook_stop(session, None)
    for _ in range(10):
        clock[0] += timedelta(seconds=31)
        over = net_back.tick_net_back(check=check, pick_up=_no_typing)
    assert check.calls == 2
    assert over.record is not None and not over.record.open and not over.record.stale


# --- the continue: once per failed turn, never into a dialog or over a draft, never after a hook --


class Panes:
    """Stand-ins for the fleet's two seams: what each pane would refuse, and the lines typed."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.refusal: dict[str, str | None] = {}
        self.typed: list[tuple[str, str]] = []
        self.takes = True
        monkeypatch.setattr(fleet_service, "quiet_prompt_refusal", self.refuses)
        monkeypatch.setattr(fleet_service, "type_line", self.type_line)

    def refuses(self, agent: FleetAgent) -> str | None:
        return self.refusal.get(agent.label)

    def type_line(self, agent: FleetAgent, text: str, *, acked: Any) -> delivery.Delivered:
        if not self.takes:
            told = TellResult("no", "a draft appeared")
            return delivery.Delivered(told, None, 0, refused="a draft appeared")
        self.typed.append((agent.label, text))
        with store_session() as store:  # its UserPromptSubmit: a turn starts on it
            store.touch_session(agent.session_id or "", state="working")
        return delivery.Delivered(TellResult("yes", "typed"), True, 1)


def _notices(project_id: str) -> list[str]:
    with store_session() as store:
        return [e.text for e in store.events_since(project_id, 0) if e.kind == "notice"]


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


def test_a_dialog_on_screen_holds_the_line_until_it_is_gone(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    panes = Panes(monkeypatch)
    _fails(_agent(board, 1))
    panes.refusal["coder-1"] = "a permission prompt is showing"
    check = Counting(netcheck.OK)
    for _ in range(3):
        net_back.tick_net_back(check=check)
        clock[0] += timedelta(seconds=5)
    assert panes.typed == []
    panes.refusal["coder-1"] = None
    net_back.tick_net_back(check=check)
    assert panes.typed == [("coder-1", netcheck.CONTINUE_LINE)]


def test_a_draft_that_appears_as_it_types_gives_the_continue_back(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    panes = Panes(monkeypatch)
    session = _agent(board, 1)
    _fails(session)
    panes.takes = False
    assert net_back.tick_net_back(check=Counting(netcheck.OK)).told == []
    assert _mark(session) == team_service.NetWait(_lines(board)[0][0]), "given back, untouched"
    panes.takes = True
    clock[0] += timedelta(seconds=5)
    assert net_back.tick_net_back(check=Counting(netcheck.OK)).told == ["coder-1"]


def test_a_newer_hook_cancels_the_continue(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person typed into ``coder-1`` before the network came back: its prompt's hook is
    newer than the failure, and nothing is typed over what it does now."""
    panes = Panes(monkeypatch)
    session = _agent(board, 1)
    _fails(session)
    with store_session() as store:
        [failed] = [e for e in store.events_since(board, 0) if e.kind == "turn_failed"]
        row = store.get_session(session)
        assert row is not None
        # A hook since the failure, stamped a second after it: never a tie on Windows' clock.
        later = failed.created_at + timedelta(seconds=1)
        store.upsert_session(row.model_copy(update={"last_seen_at": later, "state": "waiting"}))
    assert net_back.tick_net_back(check=Counting(netcheck.OK)).told == []
    assert panes.typed == []


def test_a_line_that_keeps_failing_is_told_three_times_at_most(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A block the check cannot see (a firewall's) fails every continue again: each new failure
    folds into the line and gets one continue, three at most, then the row asks the person."""
    panes = Panes(monkeypatch)
    session = _agent(board, 1)
    _fails(session)
    check = Counting(netcheck.OK)
    for _ in range(6):
        net_back.tick_net_back(check=check)
        _fails(session)  # the continue's turn fails as well
        clock[0] += timedelta(seconds=31)
    assert len(panes.typed) == net_back.TRIES_PER_LINE == 3
    [(_, text)] = _lines(board)
    assert text.endswith("(7 times)")


# --- the service and the menu bar ---------------------------------------------------------------


def test_the_service_hosts_the_tick_and_writes_its_state(tmp_path: Path) -> None:
    assert any(isinstance(part, service_host.NetPart) for part in service_host.default_parts())
    record = net_back.NetRecord("ep1", netcheck.STALE, datetime.now(UTC))
    part = service_host.NetPart(
        tick=lambda: net_back.Ticked(waiting=2, record=record), start=lambda run: run()
    )
    part.tick_part()
    health = part.tick_part()
    assert health.extra == {"dns": netcheck.STALE, "waiting": 2}
    assert health.detail == "2 agents wait on the network: the API is remembered as not found"
    host = service_host.ServiceHost([part], status_path=tmp_path / "status.json")
    host.tick_parts()
    summary = tray.summary_of(host.status_record())
    assert summary.dns_stale


def _flush_rows(summary: tray.Summary, platform: str = "darwin") -> list[tray.MenuItem]:
    shown = tray.Tray(platform=platform, read_status=lambda: None)
    items = tray.menu_items(
        summary,
        ask_in_menu=platform != "darwin",
        flush_dns=summary.dns_stale and netcheck.can_flush(shown.platform),
    )
    return [item for item in items if item.action == tray.FLUSH_DNS]


def test_the_menu_bar_has_one_flush_item_only_while_stale() -> None:
    assert _flush_rows(tray.Summary(running=True)) == []
    for state in (netcheck.OFFLINE, netcheck.OK, None):
        record = {"parts": {"net": {"state": "ok", "dns": state}}}
        assert _flush_rows(tray.summary_of(record)) == []
    stale = tray.summary_of({"parts": {"net": {"state": "ok", "dns": "stale"}}})
    assert [item.label for item in _flush_rows(stale)] == ["Flush DNS…"]
    assert _flush_rows(stale, "linux") == [], "no flush rlx knows there"


def test_the_menu_bar_flush_runs_off_its_thread_and_says_what_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = Recorder()
    monkeypatch.setattr(netcheck, "_run_flush", run)
    monkeypatch.setattr(netcheck, "_system_lookup", _lookup({"github.com": [CONTROL]}))
    started: list[Any] = []
    shown = tray.Tray(platform="darwin", read_status=lambda: None, in_a_thread=started.append)
    shown.act(tray.FLUSH_DNS)
    assert run.ran == [] and len(started) == 1, "handed to a thread, not run on the menu's"
    started[0]()
    assert run.ran == [MAC_ARGV]
    assert (
        shown.error
        == "DNS flushed, but your Mac still can't find api.anthropic.com. Turn Wi-Fi off and on."
    )
    monkeypatch.setattr(netcheck, "_system_lookup", _lookup({netcheck.API_HOST: [V4]}))
    shown.flush_dns()
    assert shown.error is None
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", "agt_1")
    shown.flush_dns()
    assert shown.error == netcheck.AGENT_REFUSED and len(run.ran) == 2
