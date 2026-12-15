"""One line for every agent's accounts under *Settings* (task #9, 2).

The owner, on their first run with three agents' accounts (2026-12-15): "we should just combine
into accounts simple and if we can add icons for each type for further bifurcation that would
be nice otherwise based on space just combine all into a single [n] accounts number". The
sidebar drew a line an agent, ``● Claude: 6 accounts · 80% left`` over ``● Codex: 1 account``
over ``● Kimi: 0 accounts``.

And the manager's rule for it (board 17376): never blend two agents' quotas into one
percentage, so each agent's figure is shown with its mark where it fits, else the count alone.

Here the line is read off the screen's composited frame, at 80x24 and 120x40, in the sidebar's
own 28 cells. Its words at every other width are ``tests/test_ui_settings_hub.py``'s.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from textual.content import Content
from textual.pilot import Pilot
from textual.style import Style

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import StatusLine, headroom_dot
from aisquare.core import claude_accounts as core
from aisquare.core.config import load_config, save_config
from aisquare.models import AccountsOverview, ClaudeAccount, ClaudeAccountStatus, HeadroomSummary
from tests.test_ui_accounts import _overview, _status
from tests.test_ui_settings_hub import _codex
from tests.test_ui_shell import to_the_sidebar
from tests.test_ui_sidebar_counts_kimi_code_accounts import painted
from tests.ui_workers import settle_page, settle_until

SIZES = [(80, 24), (120, 40)]
KIMI = "kimi"


def _kimi(slot: int, *, signed_in: bool = True) -> ClaudeAccountStatus:
    """A Kimi Code slot's row in the frame."""
    status = _status(slot, "owner@kimi.example", signed_in=signed_in, managed=True)
    home = Path("/h/.aisquare/kimi-accounts") / str(slot)
    account = status.account.model_copy(update={"agent": KIMI, "config_dir": home})
    return status.model_copy(update={"account": account, "label": core.label(account)})


def _three_agents(*, kimi_signed_out: bool = False) -> AccountsOverview:
    """Six Claude Code accounts, one Codex account and two Kimi Code accounts."""
    return _overview(
        *[_status(slot, f"{slot}@example.com") for slot in range(1, 7)],
        _codex(7, "me@example.com"),
        _kimi(8),
        _kimi(9, signed_in=not kimi_signed_out),
    )


ROOM = {
    core.AGENT: HeadroomSummary(level="good", percent_left=80.0, usable=6),
    "codex": HeadroomSummary(level="low", percent_left=10.0, usable=1),
    KIMI: HeadroomSummary(level="good", percent_left=97.0, usable=2),
}
"""Each agent's accounts as its own read answers. Their mean over the nine accounts is 76 %,
which no line here may say: it is nobody's room."""

Shown = tuple[list[str], int, str, str]
"""The line as painted, the cells it has, its hover, and its dot's colour."""


def _drive(
    size: tuple[int, int],
    overview: AccountsOverview,
    room: Mapping[str, HeadroomSummary] = ROOM,
) -> Shown:
    """The line with ``overview``'s accounts, each agent's read answering ``room``'s."""
    agents = {status.account.agent for status in overview.accounts}

    def reader(accounts: Sequence[ClaudeAccount] | None) -> HeadroomSummary:
        assert accounts, "one read an agent, over its own accounts"
        return room[accounts[0].agent]

    async def go(pilot: Pilot[None]) -> Shown:
        app = pilot.app
        assert isinstance(app, FleetApp)
        await settle_until(app, lambda: len(app.sidebar.more_headroom) == len(agents) - 1)
        await to_the_sidebar(app)
        await settle_page(app)
        line = app.query_one(StatusLine)
        drawn = line.render()
        assert isinstance(drawn, Content)
        first = next(span.style for span in drawn.spans if span.start == 0)
        # The frame's own colour of the dot, as the band's is written (``#ff5f00``).
        assert isinstance(first, Style) and first.foreground is not None, first
        dot = first.foreground.hex.lower()
        return painted(app), line.content_size.width, str(line.tooltip), dot

    async def run() -> Shown:
        app = FleetApp(
            refresh_seconds=3600,
            doctor=lambda: [],
            accounts=lambda: overview,
            headroom=reader,
            headroom_seconds=3600,
        )
        async with app.run_test(size=size) as pilot:
            await settle_page(app)
            return await go(pilot)

    return asyncio.run(run())


@pytest.mark.parametrize("size", SIZES)
def test_two_agents_accounts_are_one_line_each_with_its_own_count_and_figure(
    size: tuple[int, int],
) -> None:
    """One row, where there were two: Claude Code's six accounts and their own room left,
    Codex's one and its own, each under its agent's mark. The sidebar's 28 cells hold both."""
    overview = _overview(
        *[_status(slot, f"{slot}@example.com") for slot in range(1, 7)],
        _codex(7, "me@example.com"),
    )
    rows, cells, hover, dot = _drive(size, overview)
    assert cells == 28, "the premise: the sidebar's own width"
    assert rows == ["● Accounts: ✻6 80% >_1 10%"], rows
    assert hover == (
        "Claude Code: 6 accounts, 80% left · Codex: 1 account, 10% left. Click to open Accounts."
    )
    assert dot == headroom_dot(ROOM["codex"])[1], "the band of the least room left: Codex's"


@pytest.mark.parametrize("size", SIZES)
def test_three_agents_figures_do_not_fit_so_the_line_says_each_agents_count_alone(
    size: tuple[int, int],
) -> None:
    """The owner's machine: three agents' figures need 33 cells and the sidebar has 28. The
    line never falls back on one figure for all nine accounts (76 %, nobody's room): it says
    each agent's count under its mark, and the hover says each agent's figure in words."""
    rows, cells, hover, dot = _drive(size, _three_agents())
    assert cells == 28, "the premise: the sidebar's own width"
    assert rows == ["● Accounts: ✻6 >_1 ⬢2"], rows
    assert "%" not in rows[0] and "76" not in hover
    assert hover == (
        "Claude Code: 6 accounts, 80% left · Codex: 1 account, 10% left · "
        "Kimi Code: 2 accounts, 97% left. Click to open Accounts."
    )
    assert dot == headroom_dot(ROOM["codex"])[1], "the band of the least room left: Codex's"


@pytest.mark.parametrize("size", SIZES)
def test_a_login_due_keeps_its_warning_beside_the_counts(size: tuple[int, int]) -> None:
    """The ``⚠`` is never what gives way. Nine: the read counts what it is asked, and the
    signed-out slot is the ⚠."""
    rows, _cells, _hover, _dot = _drive(size, _three_agents(kimi_signed_out=True))
    assert rows == ["● Accounts: ✻6 >_1 ⬢2 ⚠"], rows


@pytest.mark.parametrize("size", SIZES)
def test_an_old_figure_is_drawn_as_one_beside_its_agents_count(size: tuple[int, int]) -> None:
    """Kimi Code's two accounts counted on their last reading (their tokens have expired, and
    only their next session renews them): ``~97%``, beside Claude Code's live figure."""
    overview = _overview(
        *[_status(slot, f"{slot}@example.com") for slot in range(1, 7)], _kimi(8), _kimi(9)
    )
    room = {**ROOM, KIMI: ROOM[KIMI].model_copy(update={"stale": 2})}
    rows, _cells, hover, _dot = _drive(size, overview, room)
    assert rows == ["● Accounts: ✻6 80% ⬢2 ~97%"], rows
    assert "Kimi Code: 2 accounts, about 97% left when last read" in hover, hover


@pytest.mark.parametrize("size", SIZES)
def test_with_agent_marks_off_the_line_says_the_one_count(
    size: tuple[int, int], fake_home: Path
) -> None:
    """Display ▸ *Agent marks* off (``[ui] show_agent_marks``) takes the marks off the line as
    it takes them off the agents' rows, and a figure with no mark beside it would be nobody's:
    "a single [n] accounts number"."""
    config = load_config()
    config.ui.show_agent_marks = False
    save_config(config)
    rows, _cells, _hover, _dot = _drive(size, _three_agents())
    assert rows == ["● Accounts: 9"], rows
