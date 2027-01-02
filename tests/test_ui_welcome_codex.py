"""Welcome's step 2 and 3 for Codex, driven headless through Textual's Pilot.

The page with every seam scripted (``tests.test_ui_welcome.Machine``) in each state a
Codex-only or both-agents machine can be in: installed or not, signed in or not,
connected or not, hooks switched off, the trust step pending, and the choice between
two installed agents. One test runs the real shell for what only it does: *Sign in*
opens the Accounts page with ``codex login`` started on the manager's account. Each
behaviour's control is the other state, or Claude Code's page unchanged.
"""

from __future__ import annotations

import dataclasses
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import AccountsSelected
from aisquare.cli.ui.views import welcome
from aisquare.cli.ui.views.accounts import AccountsView
from aisquare.cli.ui.views.welcome import MANAGER_UP, WelcomeView, agent_button, claude_text
from aisquare.core import claude_accounts as accounts_core
from aisquare.core.agent_adapters import codex as codex_adapter
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters import kimi as kimi_adapter
from aisquare.models import FleetAgentStatus
from aisquare.services import first_run
from aisquare.services.first_run import ClaudeState
from aisquare.services.onboarding import FixResult
from tests.test_ui_welcome import (  # noqa: F401  (fixtures: pytest finds them by name here)
    MISSING,
    READY,
    Host,
    Machine,
    _ready_machine,
    card,
    first_candidate,
    fleet_rows,
    hosted,
    in_shell,
    no_real_tmux,
    pick,
    press,
    scripted,
    visible,
)
from tests.ui_workers import settle_page, settle_until

HOME = Path("/home/dev/.codex")
CODEX_MISSING = ClaudeState(wanted="codex", source="default", agent="codex", home=HOME)
CODEX_PAGE = get_adapter("codex").install_page
CLAUDE_PAGE = get_adapter("claude-code").install_page
CODEX_UNHOOKED = dataclasses.replace(
    CODEX_MISSING,
    binary="/opt/bin/codex",
    version="0.162.1",
    signed_in=True,
    account="0 · plain codex",
    account_slot=0,
    installed=("codex",),
    inferred=True,
)
CODEX_PENDING = dataclasses.replace(CODEX_UNHOOKED, connected=True, trust_pending=True)
CODEX_TRUSTED = dataclasses.replace(CODEX_PENDING, trust_pending=False)
BOTH = dataclasses.replace(READY, installed=("claude-code", "codex"), choosable=True)
NEITHER = dataclasses.replace(MISSING, choosable=True)


def _step_two(page: WelcomeView) -> tuple[str, str]:
    return card(page, "claude-title"), card(page, "claude-status")


async def _look(pilot: Pilot[None], page: WelcomeView, host: Host) -> tuple[str, str]:
    return _step_two(page)


# --------------------------------------------------------------------------- the four facts


def test_a_codex_only_machine_shows_codex_its_version_sign_in_hooks_and_trust_step() -> None:
    title, text = hosted(Machine(claude=[CODEX_PENDING]), _look)
    assert title.startswith("2  Codex") and "✓" in title
    assert "✓ Codex 0.162.1 · /opt/bin/codex" in text
    assert "signed in (0 · plain codex)" in text
    assert "✓ connected" in text and str(HOME) in text
    assert "/hooks" in text and "trust them" in text
    assert "Claude Code" not in title + text
    # Control: once a hook ran, the trust line is gone and the rest stands.
    _title, trusted = hosted(Machine(claude=[CODEX_TRUSTED]), _look)
    assert "/hooks" not in trusted and "✓ connected" in trusted


def test_the_hooks_home_is_named_in_full_as_this_platform_spells_it() -> None:
    """On the Windows runner the account home sat under the user's folder and step 2 named
    it ``~/AppData/.../codex-accounts/2``, a spelling neither cmd nor Explorer takes; it is
    named in full, as the binary and a hooks-off config.toml are, wherever it lives."""
    home = Path.home() / ".rlx" / "accounts" / "codex" / "2"
    for state in (CODEX_UNHOOKED, CODEX_TRUSTED):
        text = claude_text(dataclasses.replace(state, home=home), platform=sys.platform).plain
        assert f" in {home}" in text and "~" not in text, text


def test_codex_missing_links_its_install_page_and_check_again() -> None:
    async def go(pilot: Pilot[None], page: WelcomeView, host: Host) -> tuple[str, bool, bool]:
        return (
            card(page, "claude-status"),
            visible(page, "claude-check"),
            visible(page, "fleet-manager"),
        )

    text, check, start = hosted(Machine(claude=[CODEX_MISSING]), go)
    assert "Codex is not installed" in text
    assert CODEX_PAGE in text and codex_adapter.INSTALL_COMMAND not in text  # a page (R13, Q1)
    assert CLAUDE_PAGE not in text  # Claude Code's install is not offered
    assert check and not start


def test_with_neither_installed_both_install_pages_are_linked() -> None:
    title, text = hosted(Machine(claude=[NEITHER]), _look)
    assert title.startswith("2  Coding agent")
    assert "No coding agent is installed. Install Claude Code, Codex or Kimi Code, as" in text
    assert text.index("Claude Code:") < text.index(CLAUDE_PAGE)
    assert text.index("Codex:") < text.index(CODEX_PAGE)
    assert accounts_core.INSTALL_COMMAND not in text and codex_adapter.INSTALL_COMMAND not in text
    # Control: Claude Code chosen by name (not choosable) links its own page only.
    _title, claude_only = hosted(Machine(claude=[MISSING]), _look)
    assert CODEX_PAGE not in claude_only


def test_a_pick_made_before_codex_is_connected_starts_once_connect_lands(tmp_path: Path) -> None:
    """ON1: the pick's start waits for Codex's hooks, not for its trust step (answered in the
    manager's pane, ``/hooks``): Connect lands, and the manager starts by itself."""
    machine, project = _ready_machine(tmp_path, claude=[CODEX_UNHOOKED])
    machine.connect_answer = FixResult(fix=first_run.connect_fix(), returncode=0)

    async def go(pilot: Pilot[None], page: WelcomeView, host: Host) -> list[Any]:
        await pick(pilot, page)
        before = list(machine.starts)
        machine.claude = [CODEX_PENDING]  # connected: its hooks wait for the trust step
        await press(pilot, page, "claude-connect")
        return [before, list(machine.starts), card(page, "claude-status")]

    before, after, text = hosted(machine, go)
    assert before == [], "the pick waits for the hooks"
    assert after == [(project.id, True, 0)], "not for the trust step"
    assert [state.agent for state in machine.connected_states if state] == ["codex"]
    assert "✓ connected" in text


def test_over_ssh_codex_starts_from_there_and_step_three_says_nothing_of_the_keychain(
    tmp_path: Path,
) -> None:
    """ON1 over SSH on a Mac: Codex's login is a file in its home, not a Keychain item, so
    the fleet starts it from an SSH login as at the Mac, and step 3 says nothing of it; for
    Claude Code it does (control)."""

    async def go(pilot: Pilot[None], page: WelcomeView, host: Host) -> str:
        return card(page, "fleet-status")

    codex, _ = _ready_machine(tmp_path, claude=[CODEX_TRUSTED], over_ssh=True)
    assert "SSH" not in hosted(codex, go)
    claude, _ = _ready_machine(tmp_path, over_ssh=True)
    assert "over SSH" in hosted(claude, go), "control: Claude Code's login is in the Keychain"


def test_hooks_switched_off_are_named_instead_of_offering_connect() -> None:
    switch = f"`hooks = false` under [features] in {HOME / 'config.toml'}"
    off = dataclasses.replace(CODEX_UNHOOKED, switch=switch)

    async def go(pilot: Pilot[None], page: WelcomeView, host: Host) -> tuple[str, bool]:
        return card(page, "claude-status"), visible(page, "claude-connect")

    text, connect = hosted(Machine(claude=[off]), go)
    assert switch in text and "Connect cannot change that" in text and not connect
    assert hosted(Machine(claude=[CODEX_UNHOOKED]), go)[1]  # control: missing hooks connect


def test_sign_in_asks_for_the_managers_account_and_opens_accounts_on_it() -> None:
    unsigned = dataclasses.replace(CODEX_PENDING, signed_in=False)
    machine = Machine(claude=[unsigned], sign_in_slot=0)

    async def go(pilot: Pilot[None], page: WelcomeView, host: Host) -> tuple[str, list[Any]]:
        text = card(page, "claude-status")
        await press(pilot, page, "claude-sign-in")
        return text, list(host.received)

    text, received = hosted(machine, go)
    assert "not signed in (0 · plain codex)" in text
    assert "Sign in opens Codex's sign-in on the Accounts page" in text  # no command (R13)
    assert [state.agent for state in machine.sign_ins] == ["codex"]
    opened = [m for m in received if isinstance(m, AccountsSelected)]
    assert len(opened) == 1 and opened[0].sign_in == 0
    # Claude Code's Sign in opens its own login on the manager's account too (Q7), where it
    # opened the page alone.
    claude = dataclasses.replace(READY, signed_in=False)
    plain = Machine(claude=[claude], sign_in_slot=1)
    claude_text, claude_received = hosted(plain, go)
    assert [state.agent for state in plain.sign_ins] == [claude.agent]
    assert [m.sign_in for m in claude_received if isinstance(m, AccountsSelected)] == [1]
    assert "Sign in opens Claude Code's sign-in on the Accounts page" in claude_text


# --------------------------------------------------------------------------- the choice


def test_with_both_installed_the_pick_is_offered_and_saved_as_the_default() -> None:
    machine = Machine(claude=[BOTH], after_choice=[CODEX_TRUSTED])

    async def go(pilot: Pilot[None], page: WelcomeView, host: Host) -> tuple[Any, ...]:
        before = card(page, "agent-choice-note"), visible(page, agent_button("codex"))
        claude_offered = visible(page, agent_button("claude-code"))
        await press(pilot, page, agent_button("codex"))
        await settle_page(host)
        after = _step_two(page)
        return (*before, claude_offered, *after, visible(page, agent_button("claude-code")))

    note, codex_offered, claude_offered, title, text, offered_after = hosted(machine, go)
    assert "Claude Code and Codex are both installed" in note
    assert codex_offered and claude_offered  # nothing saved yet: either pick is saved
    assert machine.chosen == ["codex"]
    assert title.startswith("2  Codex") and "✓ Codex 0.162.1" in text
    assert not offered_after  # CODEX_TRUSTED: the only agent installed, nothing to pick


def test_one_agent_installed_offers_no_choice() -> None:
    async def go(pilot: Pilot[None], page: WelcomeView, host: Host) -> tuple[bool, bool]:
        return visible(page, agent_button("codex")), visible(page, agent_button("claude-code"))

    assert hosted(Machine(claude=[CODEX_TRUSTED]), go) == (False, False)
    assert hosted(Machine(claude=[READY]), go) == (False, False)


# --------------------------------------------------------------------------- step 3


def test_step_three_names_codex_and_its_hooks_review(tmp_path: Path) -> None:
    machine, _ = _ready_machine(tmp_path, claude=[CODEX_PENDING])

    async def go(pilot: Pilot[None], page: WelcomeView, host: Host) -> str:
        return card(page, "fleet-status")

    text = hosted(machine, go)
    assert "Codex asks once whether you trust this folder" in text
    assert "/hooks" in text and "Claude Code" not in text
    trusted, _ = _ready_machine(tmp_path, claude=[CODEX_TRUSTED])
    assert "/hooks" not in hosted(trusted, go)


@pytest.mark.parametrize("agent", ["kimi", "codex"])
def test_step_three_names_no_trust_question_an_agent_does_not_ask(
    agent: str, tmp_path: Path
) -> None:
    """Every launch of ours tells Kimi Code its folder is trusted (``launches_trusted``), so it
    asks nothing. Welcome said it asks once, and after the start told the user to answer that
    question, for as long as the wait on it ran: until their first message, 30 minutes at most.
    Codex, which does ask, is the control."""
    kimi = dataclasses.replace(
        CODEX_TRUSTED,
        wanted="kimi",
        agent="kimi",
        home=Path("/home/dev/.kimi-code"),
        binary="/opt/bin/kimi",
        version="2.9.0",
        installed=("kimi",),
    )
    state = kimi if agent == "kimi" else CODEX_TRUSTED
    unanswered = threading.Event()
    machine, _ = _ready_machine(tmp_path, claude=[state], trust=unanswered)

    async def go(pilot: Pilot[None], page: WelcomeView, host: Host) -> tuple[str, str, bool]:
        before = card(page, "fleet-status")
        first_candidate(page).press()  # the pick, the wait on the answer left open
        await settle_until(
            host, lambda: MANAGER_UP in card(page, "fleet-status"), group=welcome.WORKER_GROUP
        )
        seen = before, card(page, "fleet-status"), page.holds_the_sharing_ask()
        unanswered.set()
        await settle_page(host)
        return seen

    before, after, held = hosted(machine, go)
    asks = agent == "codex"
    assert kimi_adapter.LAUNCH_ENV["KIMI_CODE_TRUST_WORKSPACE"] == "1", "what makes it so"
    assert "Pick a repo and its manager starts" in before, before
    assert ("asks once whether you trust this folder" in before) is asks, before
    assert ("question about trusting this folder" in after) is asks, after
    assert "tell it what to build" in after and held is asks, after
    assert bool(machine.waited) is asks, "nobody waits on a question that is not asked"


# --------------------------------------------------------------------------- in the shell


def test_the_shell_opens_accounts_with_codex_login_started_on_that_slot(
    fleet_rows: dict[str, list[FleetAgentStatus]],  # noqa: F811 — pytest resolves fixtures by NAME
    scripted: Callable[[Machine], None],  # noqa: F811 — pytest resolves fixtures by NAME
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine, _ = _ready_machine(
        tmp_path, claude=[dataclasses.replace(CODEX_PENDING, signed_in=False)], sign_in_slot=0
    )
    scripted(machine)
    begun: list[int | None] = []
    monkeypatch.setattr(
        AccountsView, "begin_claude_sign_in", lambda self, slot, **_k: begun.append(slot)
    )

    async def go(pilot: Pilot[None], app: FleetApp, page: WelcomeView) -> str:
        await press(pilot, page, "claude-sign-in")
        await settle_page(app)
        return str(app.content.current)

    assert in_shell(machine, go) == "accounts"
    assert begun == [0]
