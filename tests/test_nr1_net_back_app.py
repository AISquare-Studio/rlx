"""The app during a network outage (NR1): what the lane says of an agent whose turn failed on the
network, the toast once per state of an outage, and *Flush DNS* in the command palette only
while the Mac still remembers the API as not found.

Read for real, as ``test_session_failures_need_you`` reads a failed turn: the store as the hooks
write it, the fleet's own listing over a fake tmux server, and the app's board on top. The
outage's state is the record the network tick keeps (``net_back.NetRecord``); the tick itself
is a stand-in here (``tests/test_nr1_net_back.py`` drives the real one), and nothing looks up a
name or flushes anything (``tests/conftest.py::no_real_dns``).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from textual.pilot import Pilot

from aisquare.cli.ui.app import FleetApp
from aisquare.core import netcheck
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services import net_back
from aisquare.services import team as team_service
from tests.test_session_failures_need_you import (
    CODER_SESSION,
    _again,
    _lane,
    alpha,
    now,
    script,
)
from tests.test_session_failures_need_you import no_real_tmux as _no_real_tmux
from tests.test_the_bell_says_what_needs_you import _alphas_board
from tests.test_ui_shell import drive, fleet_app, refreshed, settle
from tests.test_ui_tick_budget import TMUX_ONLY

#: Re-exported so pytest collects them here (``test_session_failures_need_you``'s own).
no_real_tmux = _no_real_tmux
__all__ = ["alpha", "now", "script"]

V4 = (2, "192.0.2.10")  # socket.AF_INET


def _outage(state: str | None, *, episode: str = "ep1", open: bool = True) -> None:
    """The network tick's record, as it keeps it (``net_back.STATE_KEY``)."""
    record = net_back.NetRecord(episode, state, datetime.now(UTC), open)
    with store_session() as store:
        store.set_meta(net_back.STATE_KEY, record.dumps())


def _enotfound() -> None:
    """``coder-1``'s turn fails as the owner's agents' did in the outage."""
    team_service.hook_stop_failure(
        CODER_SESSION,
        error="server_error",
        message="API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)",
        details=None,
    )


@pytest.fixture
def ticks(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The app's own network tick (no service hosts it in a test), counted, not run."""
    ran: list[int] = []
    monkeypatch.setattr(net_back, "tick_net_back", lambda **_kwargs: ran.append(1))
    return ran


def _toasts(app: FleetApp) -> list[str]:
    return [str(note.message) for note in app._notifications]


def _palette(app: FleetApp) -> list[str]:
    return [command.title for command in app.get_system_commands(app.screen)]


@TMUX_ONLY
def test_the_lane_says_offline_then_flush_dns_then_retry(
    alpha: ProjectInfo, ticks: list[int]
) -> None:
    async def go(pilot: Pilot[None]) -> list[list[str]]:
        panel = await _alphas_board(pilot)
        seen: list[list[str]] = []
        _enotfound()
        await _again(pilot, panel)
        seen.append(_lane(panel))  # no check yet: what any failed turn says
        for state in (netcheck.OFFLINE, netcheck.STALE, netcheck.OK):
            _outage(state)
            await _again(pilot, panel)
            seen.append(_lane(panel))
        return seen

    seen = drive(go)
    assert seen == [
        ["1  ❗ coder-1's turn failed: open it to retry"],
        ["1  ❗ coder-1 waits for the network"],
        ["1  ❗ coder-1 can't find the API: flush DNS"],
        ["1  ❗ coder-1's turn failed: open it to retry"],
    ]
    assert ticks, "with no service, the app ticks the network itself while a turn failed on it"


@TMUX_ONLY
def test_each_state_is_toasted_once_and_flush_dns_shows_only_while_stale(
    alpha: ProjectInfo, ticks: list[int]
) -> None:
    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        seen: dict[str, Any] = {"before": _palette(app)}
        for state in (netcheck.OFFLINE, netcheck.OFFLINE, netcheck.STALE, netcheck.STALE):
            _outage(state)
            await refreshed(app)
        seen["stale"] = (_toasts(app), _palette(app))
        _outage(netcheck.OK, open=False)  # back: the agents picked up, the outage over
        await refreshed(app)
        await refreshed(app)
        seen["back"] = (_toasts(app), _palette(app))
        _outage(netcheck.OK, episode="ep2", open=False)  # one never said to be down
        await refreshed(app)
        seen["quiet"] = _toasts(app)
        return seen

    seen = drive(go)
    flush = [netcheck.FLUSH_LABEL] if netcheck.can_flush() else []
    assert netcheck.FLUSH_LABEL not in seen["before"]
    toasts, palette = seen["stale"]
    stale = toasts[1]
    assert toasts == [netcheck.OFFLINE_SAID, stale], "each state once"
    assert stale.startswith("You're back online, but ")
    assert [title for title in palette if title == netcheck.FLUSH_LABEL] == flush
    toasts, palette = seen["back"]
    assert toasts[2:] == [netcheck.BACK_SAID]
    assert netcheck.FLUSH_LABEL not in palette
    assert seen["quiet"] == seen["back"][0], "no 'back' for an outage never said"


class Recorder:
    """The flush's stand-in runner: records the command, runs nothing."""

    def __init__(self) -> None:
        self.ran: list[list[str]] = []

    def __call__(self, argv: Sequence[str]) -> tuple[int, str]:
        self.ran.append(list(argv))
        return 0, ""


@TMUX_ONLY
@pytest.mark.skipif(not netcheck.can_flush(), reason="rlx offers no flush on this platform")
def test_the_palette_s_flush_runs_checks_again_and_picks_up_sooner(
    alpha: ProjectInfo, ticks: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Recorder()
    monkeypatch.setattr(netcheck, "_run_flush", run)
    monkeypatch.setattr(
        netcheck, "_system_lookup", lambda host: [V4] if host == netcheck.API_HOST else []
    )

    async def go(pilot: Pilot[None]) -> list[str]:
        app = fleet_app(pilot)
        _outage(netcheck.STALE)
        await refreshed(app)
        app.action_flush_dns()
        await settle(app)
        await refreshed(app)
        return _toasts(app)

    toasts = drive(go)
    assert len(run.ran) == 1 and run.ran[0] == netcheck.flush_argv()
    assert toasts[-1] == "DNS flushed. The network is back.", toasts
    assert netcheck.BACK_SAID not in toasts, "said once, by the flush"
    with store_session() as store:
        record = net_back.read_net_record(store)
    assert record is not None and record.state == netcheck.OK, "kept, for the next tick"
