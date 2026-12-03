"""In a named home, the Accounts page's *Log in* on the plain login says it is the computer's.

The hub's ruling on #90 (RB2's flagged item): a named home shares the machine's plain
``~/.claude`` and ``~/.codex`` logins unless ``CLAUDE_CONFIG_DIR`` or ``CODEX_HOME`` points
elsewhere, a known limit in 0.10.2 (docs/home-layout.md). Its *Log in* says so, in rlx's
words (R13). The words themselves, and Welcome's *Sign in*, are pinned in
``tests/test_named_home_connect.py``. This file holds the page, on the Accounts page's own
harness.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.pilot import Pilot
from textual.widgets import Button

from aisquare.cli.ui.views.doctor import names_a_command
from aisquare.core import claude_accounts as core
from aisquare.core import paths
from tests.test_ui_accounts import (  # noqa: F401 — `no_real_tmux`, `no_network`: autouse
    _overview,
    _status,
    drive,
    fleet_app,
    no_network,
    no_real_tmux,
    open_accounts,
    row,
    settle,
)

SHARED = " — this signs Claude Code in for this whole computer, shared with your other rlx homes"


def _plain_tooltip() -> str:
    """The plain account's *Log in* tooltip, its folder the machine's own ``~/.claude``."""
    status = _status(1, "me@example.com")
    plain = status.account.model_copy(update={"config_dir": core.launched_home(core.AGENT, {})})
    managed = _status(2, "two@example.com")

    async def read(pilot: Pilot[None]) -> str:
        view = await open_accounts(pilot)
        await settle(fleet_app(pilot))
        login = row(view, 1).query_one("#account-login-1", Button)
        assert SHARED not in str(row(view, 2).query_one("#account-login-2", Button).tooltip)
        return str(login.tooltip)

    return drive(read, overview=_overview(status.model_copy(update={"account": plain}), managed))


def test_a_named_homes_log_in_on_the_plain_login_says_it_signs_in_the_whole_computer() -> None:
    tooltip = _plain_tooltip()

    assert tooltip.endswith(SHARED), tooltip
    assert not names_a_command(tooltip)


def test_the_default_homes_log_in_says_nothing_new(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(Path.home() / paths.HOME_NAME))

    assert SHARED not in _plain_tooltip()
