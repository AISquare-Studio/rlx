"""The Accounts page's plan cell for a Kimi Code CLI login on a workspace (#5; M2 of #968's review).

A Kimi Code CLI login's row says its tier and, under it, the workspace it is on (``Free`` /
``Personal``, ``Ultra`` / ``Acme Studio``): the row is two lines tall and the plan column ten
cells wide, so a workspace wider than that ends in ``…`` and the plan cell's tooltip says both
whole, with the login's lack of Kimi Code and its fix where it has none. Drawn by the suite's own
``FleetApp`` harness, at 80x24 and 140x44: no network, no real ``kimi``.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.views import accounts as accounts_view
from aisquare.core import claude_accounts as core
from aisquare.models import (
    AccountsOverview,
    ClaudeAccount,
    ClaudeAccountStatus,
    ClaudeIdentity,
    ClaudeInstall,
    ClaudeUsage,
    PlanRefusal,
    UsageCause,
)
from aisquare.services import claude_accounts as accounts_service
from tests.test_ui_accounts import (  # noqa: F401 - the two fixtures guard every test here
    _status,
    no_network,
    no_real_tmux,
    open_accounts,
    painted,
    row,
    settle,
)
from tests.test_ui_accounts_every_agent import INSTALLS, NOW, _reading, _window
from tests.ui_workers import settle_until

KIMI = "kimi"
WHY = "it is on your personal workspace, whose plan is Free"
FIX = (
    "switch the login to your Business workspace Acme Studio Research: run `rlx accounts "
    "workspace 5`, then in Kimi Code type /workspace, pick Acme Studio Research, then leave it "
    "with /exit"
)
WIDE = "Acme Studio Research"
"""A Business workspace's name wider than the plan column's ten cells, as most real ones are."""


def _native(
    slot: int, email: str, plan: str, workspace: str, refused: PlanRefusal | None = None
) -> ClaudeAccountStatus:
    """A Kimi Code CLI slot as ``describe`` reads one once ``/me`` and ``/workspaces`` said."""
    account = ClaudeAccount(
        slot=slot, agent=KIMI, config_dir=Path(f"/h/.aisquare/kimi-accounts/{slot}"), managed=True
    )
    return ClaudeAccountStatus(
        account=account,
        label=core.label(account),
        identity=ClaudeIdentity(email=email),
        signed_in=True,
        subscription=plan,
        workspace=workspace,
        refused=refused,
        hooks_installed=True,
    )


WRONG = _native(
    5, "dev@example.test", "Free", "Personal", PlanRefusal(short="no Kimi Code", why=WHY, fix=FIX)
)
RIGHT = _native(6, "seat@example.test", "Ultra", WIDE)
READINGS: dict[tuple[str, int], ClaudeUsage] = {
    (core.AGENT, 1): _reading(_window("session", 0.12, timedelta(hours=3))),
    (KIMI, 5): ClaudeUsage(
        available=False,
        reason=f"no Kimi Code: {WHY}",
        cause=UsageCause.plan_refused,
        fix=FIX,
        fetched_at=NOW,
    ),
    (KIMI, 6): _reading(_window("session", 0.2, timedelta(hours=2))),
}
OVERVIEW = AccountsOverview(
    claude=INSTALLS[core.AGENT],
    accounts=[_status(1, "me@example.com"), WRONG, RIGHT],
    installs={**INSTALLS, KIMI: ClaudeInstall(installed=True, binary="/opt/bin/kimi")},
)


@pytest.fixture(autouse=True)
def readings(no_network: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    no_network["usage"] = lambda account: READINGS[(account.agent, account.slot)]
    monkeypatch.setattr(accounts_service, "_now", lambda: NOW)


def test_the_plan_cell_is_the_tier_over_the_workspace_and_its_tooltip_says_both_whole() -> None:
    assert accounts_view.workspace_plan_cell("Ultra", WIDE).plain == f"Ultra\n{WIDE}"
    assert accounts_view.workspace_plan_cell(None, "Personal").plain == "—\nPersonal"
    assert accounts_view.plan_tooltip(RIGHT) == f"Ultra · workspace {WIDE}"
    assert accounts_view.plan_tooltip(WRONG) == (
        f"Free · workspace Personal\nno Kimi Code: {WHY}\nfix: {FIX}"
    )
    assert accounts_view.plan_tooltip(_status(1, "me@example.com")) is None  # its cell says all


@pytest.mark.parametrize("size", [(80, 24), (140, 44)])
def test_the_page_draws_each_logins_tier_and_workspace_and_says_which_has_no_kimi_code(
    size: tuple[int, int],
) -> None:
    """Each Kimi Code CLI row's plan cell, as the screen draws it: the tier, the workspace under
    it, a wide one cut to the column with ``…``. Hovered, the cell says both whole; the row
    with no Kimi Code says why and the fix there and on its name, and in place of its usage it
    says so in the page's words for the cause, whose tooltip has the fix."""

    async def run() -> dict[str, Any]:
        app = FleetApp(refresh_seconds=3600, doctor=list, accounts=lambda: OVERVIEW)
        async with app.run_test(size=size) as pilot:
            await settle(app)
            view = await open_accounts(pilot)
            await settle_until(app, lambda: painted(view, 1, 5, 6))
            await pilot.wait_for_scheduled_animations()

            def drawn(slot: int, key: str) -> list[str]:
                cell = row(view, slot).cell(key)
                return [cell.render_line(n).text.rstrip() for n in range(cell.size.height)]

            return {
                "wrong": drawn(5, "plan"),
                "right": drawn(6, "plan"),
                "claude": drawn(1, "plan"),
                "wrong_tip": str(row(view, 5).cell("plan").tooltip or ""),
                "right_tip": str(row(view, 6).cell("plan").tooltip or ""),
                "name_tip": str(row(view, 5).cell("name").tooltip or ""),
                "problem": drawn(5, accounts_view.PROBLEM_COLUMN.key)[0],
                "problem_tip": str(row(view, 5).cell(accounts_view.PROBLEM_COLUMN.key).tooltip),
            }

    seen = asyncio.run(run())

    assert seen["wrong"][:2] == ["Free", "Personal"], seen
    assert seen["right"][:2] == ["Ultra", "Acme Stud…"], seen
    assert seen["claude"][0] == "max 5x", seen
    assert seen["right_tip"] == f"Ultra · workspace {WIDE}"
    assert seen["wrong_tip"] == f"Free · workspace Personal\nno Kimi Code: {WHY}\nfix: {FIX}"
    assert f" · Free · workspace Personal\nno Kimi Code: {WHY}\nfix: {FIX}" in seen["name_tip"]
    # Whole: no row has a month window here, so the cell is 27 cells wide (problem_width).
    assert seen["problem"] == "! Kimi plan lacks Kimi Code", seen
    assert WHY in seen["problem_tip"] and FIX in " ".join(seen["problem_tip"].split()), seen
