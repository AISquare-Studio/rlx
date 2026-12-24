"""The Accounts page's Kimi box (``cli.ui.kimi_dialog``): *+ Add account*'s ▾, Kimi Code, and a
Kimi row's *Replace key* (#106; *+ Add Kimi account* before).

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
from rich.style import Style
from textual.app import App
from textual.color import Color
from textual.geometry import Region
from textual.widgets import Button, Input, Select, Static

from aisquare.cli.ui.account_menus import KIMI_KEY
from aisquare.cli.ui.kimi_dialog import (
    ADD_ANOTHER,
    FIND_REGION,
    KimiAddScreen,
    KimiSlot,
    added_words,
    kimi_slots_listed,
)
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.models import AccountProvider, ClaudeAccount, ClaudeAccountStatus
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import kimi_slots
from tests.test_ui_accounts import (  # noqa: F401 - the two fixtures guard every test here
    add_account_of,
    drive,
    no_network,
    no_real_tmux,
    open_accounts,
    settle,
)
from tests.ui_workers import settle_page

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
    def __init__(
        self, existing: list[KimiSlot] | None = None, *, replacing: int | None = None
    ) -> None:
        super().__init__()
        self.answers: list[object] = []
        self.existing = existing
        self.replacing = replacing

    def on_mount(self) -> None:
        box = KimiAddScreen(self.existing, replacing=self.replacing)
        self.push_screen(box, self.answers.append)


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
            assert not screen.query("#kimi-target")  # no Kimi account yet: nothing to ask
            screen.query_one("#kimi-model", Select).value = "k3.1-pro[1m]"
            field.value = FAKE_KEY
            await pilot.click("#kimi-add")
            await settle_page(app)
            return app.answers

    answers = asyncio.run(run())
    assert calls == [
        {"key": FAKE_KEY, "region": None, "model": "k3.1-pro[1m]", "slot": None, "new": True}
    ]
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
            await settle_page(app)
            said = _shown(screen.query_one("#kimi-status", Static))
            still = app.screen is screen
            enabled = not screen.query_one("#kimi-add", Button).disabled
            return said, still and enabled, app.answers

    said, open_and_ready, answers = asyncio.run(run())
    assert "Kimi refused the key" in said and "Nothing was added" in said
    assert FAKE_KEY not in said
    assert open_and_ready and answers == []


def test_a_plan_without_kimi_code_keeps_the_box_open_and_says_the_plan_never_a_new_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kimi took the key and said the plan has no Kimi Code (task #2, A3): the box says so in the
    service's words, in the refusal's ink, with the plan's fix and never a new key's, and stays
    open on what was typed."""
    words = "Your current subscription does not have access to Kimi Code right now."
    plan = f'{claude_kimi.PLAN_REFUSED} (api.kimi.ai): Kimi said "{words}" — {claude_kimi.PLAN_FIX}'

    def add(key: str, **kwargs: Any) -> kimi_slots.KimiAdded:
        raise kimi_slots.NoKimiCode(plan)

    monkeypatch.setattr(kimi_slots, "add", add)

    async def run() -> tuple[str, bool, bool, list[object]]:
        app = Host()
        async with app.run_test() as pilot:
            screen = app.screen
            assert isinstance(screen, KimiAddScreen)
            screen.query_one("#kimi-key", Input).value = FAKE_KEY
            await pilot.click("#kimi-add")
            await settle_page(app)
            status = screen.query_one("#kimi-status", Static)
            still = app.screen is screen
            enabled = not screen.query_one("#kimi-add", Button).disabled
            return _shown(status), status.has_class("-refused"), still and enabled, app.answers

    said, refused_ink, open_and_ready, answers = asyncio.run(run())
    assert said.endswith(f"{plan}. Nothing was added."), said
    assert refused_ink
    for wrong in ("refused the key", "re-add", "new key", "Replace key"):
        assert wrong not in said, (wrong, said)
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


@pytest.mark.parametrize("theme", ["textual-dark", "textual-light"])
def test_the_boxs_refusal_is_in_the_themes_own_error_ink(
    monkeypatch: pytest.MonkeyPatch, theme: str
) -> None:
    """K1R of #824, MINOR 7: the box's refusals were a hard-coded ``bold red``, the same on every
    theme. Now each is drawn in the theme's ``$text-error``, not bold; and what follows a
    refusal (the check under way) leaves that ink."""
    asked: list[str] = []
    monkeypatch.setattr(kimi_slots, "add", lambda key, **kw: asked.append(key))

    def painted(status: Static) -> list[tuple[str, Style]]:
        strips = status.render_lines(Region(0, 0, status.size.width, status.size.height))
        return [
            (segment.text, segment.style)
            for strip in strips
            for segment in strip
            if segment.text.strip() and segment.style is not None
        ]

    async def run() -> tuple[list[tuple[str, Style]], str, list[tuple[str, Style]]]:
        app = Host()
        async with app.run_test() as pilot:
            app.theme = theme
            await pilot.pause()
            await pilot.click("#kimi-add")  # no key yet: refused
            await pilot.pause()
            status = app.screen.query_one("#kimi-status", Static)
            refused = painted(status)
            ink = app.get_css_variables()["text-error"]
            screen = app.screen
            assert isinstance(screen, KimiAddScreen)
            screen._say("Checking the key with Kimi…")  # what an add says next
            await pilot.pause()
            return refused, ink, painted(status)

    refused, ink, checking = asyncio.run(run())

    assert asked == [] and "Paste the key" in "".join(text for text, _ in refused), refused
    want = Color.parse(ink)
    for text, style in refused:
        assert not style.bold, (text, style)
        assert style.color is not None, (text, style)
        assert style.color.get_truecolor() == (want.r, want.g, want.b), (text, style, ink)
    assert "Checking the key" in "".join(text for text, _ in checking), checking
    assert all(
        style.color is None or style.color.get_truecolor() != (want.r, want.g, want.b)
        for _, style in checking
    ), checking


def test_the_pages_line_for_an_added_and_a_refreshed_slot() -> None:
    """The kind as the add menu names it, its beta mark on it (reviewer-fu2, round 1, NIT 6):
    ``Kimi Code key (beta)`` beside native Kimi Code (KM1)."""
    kind = claude_provider.KIMI_ROW.shown
    assert added_words(_added(8)) == f"✓ added {kind} account 8 (global · k3.1-pro)"
    refreshed = added_words(_added(8, refreshed=True))
    assert refreshed.startswith(f"✓ replaced the key of {kind} account 8"), refreshed


def test_the_accounts_page_opens_it_from_the_add_menus_kimi_entry() -> None:
    """#106: one *+ Add account*, its ▾ listing Kimi Code; no button of Kimi's own."""

    async def run(pilot: Any) -> tuple[bool, bool]:
        view = await open_accounts(pilot)
        own_button = bool(view.query("#claude-add-kimi"))
        await add_account_of(pilot, KIMI_KEY)
        return own_button, isinstance(pilot.app.screen, KimiAddScreen)

    assert drive(run) == (False, True)


def test_replace_key_opens_the_box_on_that_account_with_its_pins_and_sends_its_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Kimi row's *Replace key* (#106) opens the box chosen on that account: its region and
    model shown, the key field focused, and the key sent for that slot."""
    calls: list[dict[str, Any]] = []

    def add(key: str, **kwargs: Any) -> kimi_slots.KimiAdded:
        calls.append(kwargs)
        return _added(9, refreshed=True)

    monkeypatch.setattr(kimi_slots, "add", add)

    async def run() -> tuple[object, object, object, bool]:
        app = Host(TWO, replacing=9)
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.screen
            chosen = (
                screen.query_one("#kimi-target", Select).value,
                screen.query_one("#kimi-region", Select).value,
                screen.query_one("#kimi-model", Select).value,
            )
            key = screen.query_one("#kimi-key", Input)
            focused = app.focused is key
            key.value = FAKE_KEY
            await pilot.click("#kimi-add")
            await settle_page(app)
            return (*chosen, focused)

    assert asyncio.run(run()) == ("9", "china", "k3.1-pro[1m]", True)
    assert calls == [{"region": "china", "model": "k3.1-pro[1m]", "slot": "9", "new": False}]


# --------------------------------------------------------------------- while a Kimi account exists

TWO = [
    KimiSlot(8, "account 8", "global", "k3.1-pro"),
    KimiSlot(9, "kimi-b", "china", "k3.1-pro[1m]"),
]


def test_with_kimi_accounts_the_box_asks_what_the_key_is_for_in_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R1 S3: the box could not add a second Kimi account, said `--slot` and `--new`, and with
    one Kimi account replaced its key while it said the key went to "the new account"."""
    calls: list[dict[str, Any]] = []

    def add(key: str, **kwargs: Any) -> kimi_slots.KimiAdded:
        calls.append(kwargs)
        return _added(10)

    monkeypatch.setattr(kimi_slots, "add", add)

    async def run() -> tuple[list[str], str, str]:
        app = Host(TWO)
        async with app.run_test() as pilot:
            screen = app.screen
            target = screen.query_one("#kimi-target", Select)
            offered = [str(prompt) for prompt, _value in target._options if _value != Select.NULL]
            screen.query_one("#kimi-key", Input).value = FAKE_KEY
            await pilot.click("#kimi-add")  # nothing chosen: nothing done
            await pilot.pause()
            unchosen = _shown(screen.query_one("#kimi-status", Static))
            intro = " ".join(_shown(w) for w in screen.query(".picker-header").results(Static))
            # The box, its question and an error line fit an 80x24 terminal, *Add* in view.
            assert screen.query_one("#kimi-add", Button).region.bottom <= app.size.height
            target.value = ADD_ANOTHER
            add_button = screen.query_one("#kimi-add", Button)
            while add_button.has_class("-active"):  # a click during the last one's press
                await pilot.pause(0.05)  # effect is dropped by the Button, by design
            await pilot.click("#kimi-add")
            await settle_page(app)
            return offered, unchosen, intro

    offered, unchosen, intro = asyncio.run(run())
    assert offered == [
        "Replace the key of account 8 · global · k3.1-pro",
        "Replace the key of account 9 (kimi-b) · china · k3.1-pro[1m]",
        "Add another Kimi account",
    ]
    assert "Choose what this key is for first" in unchosen and "--" not in unchosen
    assert "new account" not in intro and "--" not in intro
    assert calls == [
        {"region": None, "model": claude_provider.DEFAULT_MODEL, "slot": None, "new": True}
    ]


def test_choosing_an_account_shows_its_pins_and_a_change_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def add(key: str, **kwargs: Any) -> kimi_slots.KimiAdded:
        calls.append(kwargs)
        return _added(9, refreshed=True)

    monkeypatch.setattr(kimi_slots, "add", add)

    async def run() -> tuple[object, object]:
        app = Host(TWO)
        async with app.run_test() as pilot:
            screen = app.screen
            screen.query_one("#kimi-target", Select).value = "9"
            await pilot.pause()
            shown = (
                screen.query_one("#kimi-region", Select).value,
                screen.query_one("#kimi-model", Select).value,
            )
            screen.query_one("#kimi-model", Select).value = claude_provider.DEFAULT_MODEL
            screen.query_one("#kimi-key", Input).value = FAKE_KEY
            await pilot.click("#kimi-add")
            await settle_page(app)
            return shown

    assert asyncio.run(run()) == ("china", "k3.1-pro[1m]")
    assert calls == [
        {"region": "china", "model": claude_provider.DEFAULT_MODEL, "slot": "9", "new": False}
    ]


def test_re_keying_an_account_from_the_box_keeps_its_region_and_1m_pin(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1 S2, through the service: the box sent its Model select's default, and a slot pinned
    at the 1M model was ``k3.1-pro`` after a re-key from the page."""
    from tests.test_kimi_slots import CHINA, OTHER_KEY, Kimi, _installed
    from tests.test_kimi_slots import FAKE_KEY as FIRST_KEY

    _installed(monkeypatch)
    monkeypatch.setattr(accounts_service, "http_get", Kimi(takes={CHINA: FIRST_KEY}))
    account = kimi_slots.add(FIRST_KEY, model="k3.1-pro[1m]").status.account
    monkeypatch.setattr(accounts_service, "http_get", Kimi(takes={CHINA: OTHER_KEY}))

    async def run() -> list[object]:
        app = Host()  # the Kimi accounts read from disk, as before the page's first overview
        async with app.run_test() as pilot:
            screen = app.screen
            screen.query_one("#kimi-target", Select).value = str(account.slot)
            await pilot.pause()
            screen.query_one("#kimi-key", Input).value = OTHER_KEY
            await pilot.click("#kimi-add")
            await settle_page(app)
            return app.answers

    (answer,) = asyncio.run(run())
    assert isinstance(answer, kimi_slots.KimiAdded) and answer.refreshed
    found = claude_provider.provider_of(account)
    assert found is not None and (found.region, found.model) == ("china", "k3.1-pro[1m]")
    assert (account.config_dir / claude_provider.KEY_FILE).read_text() == OTHER_KEY + "\n"


def test_the_page_hands_the_box_its_kimi_rows() -> None:
    kimi = _added(8).status
    plain = ClaudeAccountStatus(
        account=ClaudeAccount(slot=3, config_dir=Path("/x/3"), managed=True), label="account 3"
    )
    assert kimi_slots_listed([plain, kimi]) == [KimiSlot(8, "account 8", "global", "k3.1-pro")]


def test_the_pages_line_says_what_was_not_done_beside_the_add() -> None:
    added = kimi_slots.KimiAdded(
        status=_added(8).status, refreshed=False, notes=("the permissions were not merged",)
    )
    assert added_words(added).endswith(" — the permissions were not merged")
