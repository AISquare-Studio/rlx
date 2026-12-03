"""The Accounts page's *+ Add Kimi account* (``cli.ui.kimi_dialog``).

The box takes the key hidden, the region and the model, and hands them to
``services.kimi_slots.add`` off the UI thread (scripted here: no key goes anywhere). A key
Kimi refuses keeps the box open with the refusal; a key it takes closes it with the slot,
and the page says so and reads its accounts again.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from textual.app import App
from textual.widgets import Button, Input, Select, Static

from aisquare.cli.ui.kimi_dialog import FIND_REGION, KimiAddScreen, added_words
from aisquare.models import AccountProvider, ClaudeAccount, ClaudeAccountStatus
from aisquare.services import kimi_slots
from tests.test_ui_accounts import (  # noqa: F401 - the two fixtures guard every test here
    drive,
    no_network,
    no_real_tmux,
    open_accounts,
    settle,
)

FAKE_KEY = "sk-kimi-test-ui-0000-fake"


def _added(slot: int = 8, *, refreshed: bool = False) -> kimi_slots.KimiAdded:
    account = ClaudeAccount(slot=slot, config_dir=Path(f"/x/{slot}"), managed=True)
    status = ClaudeAccountStatus(
        account=account,
        label=f"account {slot}",
        signed_in=True,
        hooks_installed=True,
        provider=AccountProvider(
            name="kimi", region="global", base_url="https://api.kimi.ai/coding/", model="k3.1-pro"
        ),
    )
    return kimi_slots.KimiAdded(status=status, refreshed=refreshed)


class Host(App[None]):
    def __init__(self) -> None:
        super().__init__()
        self.answers: list[object] = []

    def on_mount(self) -> None:
        self.push_screen(KimiAddScreen(), self.answers.append)


def _shown(widget: Static) -> str:
    return str(getattr(widget.visual, "plain", ""))


def test_a_key_kimi_takes_closes_the_box_with_the_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def add(key: str, **kwargs: Any) -> kimi_slots.KimiAdded:
        calls.append({"key": key, **kwargs})
        return _added()

    monkeypatch.setattr(kimi_slots, "add", add)

    async def run() -> list[object]:
        app = Host()
        async with app.run_test() as pilot:
            screen = app.screen
            assert isinstance(screen, KimiAddScreen)
            field = screen.query_one("#kimi-key", Input)
            assert field.password  # typed hidden
            assert screen.query_one("#kimi-region", Select).value == FIND_REGION
            screen.query_one("#kimi-model", Select).value = "k3.1-pro[1m]"
            field.value = FAKE_KEY
            await pilot.click("#kimi-add")
            await app.workers.wait_for_complete()
            await pilot.pause()
            return app.answers

    answers = asyncio.run(run())
    assert calls == [{"key": FAKE_KEY, "region": None, "model": "k3.1-pro[1m]"}]
    (answer,) = answers
    assert isinstance(answer, kimi_slots.KimiAdded) and answer.status.account.slot == 8


def test_a_key_kimi_refuses_keeps_the_box_open_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def add(key: str, **kwargs: Any) -> kimi_slots.KimiAdded:
        raise kimi_slots.KeyRejected("Kimi refused the key (api.kimi.ai)")

    monkeypatch.setattr(kimi_slots, "add", add)

    async def run() -> tuple[str, bool, list[object]]:
        app = Host()
        async with app.run_test() as pilot:
            screen = app.screen
            assert isinstance(screen, KimiAddScreen)
            screen.query_one("#kimi-region", Select).value = "china"
            screen.query_one("#kimi-key", Input).value = FAKE_KEY
            await pilot.click("#kimi-add")
            await app.workers.wait_for_complete()
            await pilot.pause()
            said = _shown(screen.query_one("#kimi-status", Static))
            still = app.screen is screen
            enabled = not screen.query_one("#kimi-add", Button).disabled
            return said, still and enabled, app.answers

    said, open_and_ready, answers = asyncio.run(run())
    assert "Kimi refused the key" in said and "Nothing was added" in said
    assert FAKE_KEY not in said
    assert open_and_ready and answers == []


def test_an_empty_key_asks_kimi_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(kimi_slots, "add", lambda key, **kw: asked.append(key))

    async def run() -> str:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.click("#kimi-add")
            await pilot.pause()
            return _shown(app.screen.query_one("#kimi-status", Static))

    assert "Paste the key" in asyncio.run(run())
    assert asked == []


def test_the_pages_line_for_an_added_and_a_refreshed_slot() -> None:
    assert added_words(_added(8)) == "✓ added Kimi account 8 (global · k3.1-pro)"
    assert added_words(_added(8, refreshed=True)).startswith("✓ replaced the key of Kimi account 8")


def test_the_accounts_page_offers_it_beside_the_claude_add() -> None:
    async def run(pilot: Any) -> bool:
        view = await open_accounts(pilot)
        button = view.query_one("#claude-add-kimi", Button)
        button.scroll_visible(animate=False, immediate=True)
        await pilot.pause()
        button.press()
        await settle(pilot.app)
        return isinstance(pilot.app.screen, KimiAddScreen)

    assert drive(run)
