"""The Accounts page's Amazon Ergo box and row (EG2): ``ui.provider_dialog.ErgoAddScreen``.

The ▾'s *Amazon Ergo* entry and an Ergo row's *Replace key* open the box: an Amazon Bedrock
API key, typed hidden, the AWS Region it was made in and the inference profile. The add itself
(``services.ergo_slots.add``) is a stand-in here, so no key goes anywhere; what the box hands
it is what these tests read. An Ergo row reads its estimated dollars where a plan's windows go.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from textual import events
from textual.app import App
from textual.containers import Vertical
from textual.pilot import Pilot
from textual.widgets import Button, Input, OptionList, Select, Static

from aisquare.cli.ui import provider_dialog
from aisquare.cli.ui.account_menus import ERGO
from aisquare.cli.ui.kimi_dialog import KimiKeyScreen
from aisquare.cli.ui.provider_dialog import ADD_ANOTHER, ErgoAddScreen, KeySlot, added_words
from aisquare.cli.ui.views import accounts as accounts_view
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_ergo, claude_kimi
from aisquare.models import (
    AccountProvider,
    AccountsOverview,
    ClaudeAccount,
    ClaudeAccountStatus,
    ClaudeIdentity,
    ClaudeInstall,
    ClaudeUsage,
    UsageSpend,
)
from aisquare.services import ergo_slots, kimi_slots, provider_slots
from tests.test_ui_accounts import (  # noqa: F401 - the two fixtures guard every test here
    add_account_of,
    drive,
    fleet_app,
    no_network,
    no_real_tmux,
    open_accounts,
    painted,
    row,
    settle,
)
from tests.ui_workers import settle_page, settle_until, watch_until

FAKE_KEY = "ABSKZmFrZS11aS1lcmdvLWtleQ=="
GLOBAL_ID = "global.amazon.ergo-1.0"
US_ID = "us.amazon.ergo-1.0"


def _provider(region: str = "us-west-2", model: str = GLOBAL_ID) -> AccountProvider:
    return AccountProvider(
        name="ergo",
        region=region,
        base_url=f"https://bedrock-runtime.{region}.amazonaws.com",
        model=model,
    )


def _status(
    slot: int = 9, region: str = "us-west-2", model: str = GLOBAL_ID
) -> ClaudeAccountStatus:
    account = ClaudeAccount(
        slot=slot, config_dir=Path(f"/h/.aisquare/claude-accounts/{slot}"), managed=True
    )
    return ClaudeAccountStatus(
        account=account,
        label=core.label(account),
        identity=ClaudeIdentity(email="Amazon Bedrock key", organization=region),
        signed_in=True,
        subscription=claude_ergo.PLAN,
        hooks_installed=True,
        provider=_provider(region, model),
    )


def _added(slot: int = 9, *, refreshed: bool = False) -> provider_slots.Added:
    return provider_slots.Added(status=_status(slot), refreshed=refreshed)


class Host(App[None]):
    def __init__(
        self, existing: list[KeySlot] | None = None, *, replacing: int | None = None
    ) -> None:
        super().__init__()
        self.answers: list[object] = []
        self.existing = existing
        self.replacing = replacing

    def on_mount(self) -> None:
        self.push_screen(
            ErgoAddScreen(self.existing, replacing=self.replacing), self.answers.append
        )


def _shown(widget: Static) -> str:
    return str(getattr(widget.visual, "plain", ""))


def _recording(monkeypatch: pytest.MonkeyPatch, answer: Any = None) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def add(key: str, **kwargs: Any) -> provider_slots.Added:
        calls.append({"key": key, **kwargs})
        if isinstance(answer, BaseException):
            raise answer
        return answer or _added()

    monkeypatch.setattr(ergo_slots, "add", add)
    return calls


def test_a_key_bedrock_takes_closes_the_box_with_the_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _recording(monkeypatch)

    async def run() -> tuple[list[object], bool, object, object, bool]:
        app = Host()
        async with app.run_test(size=(80, 24)) as pilot:
            await settle_until(
                app,
                lambda: (
                    isinstance(app.screen, ErgoAddScreen)
                    and app.focused is app.screen.query_one("#ergo-key", Input)
                ),
            )
            screen = app.screen
            assert isinstance(screen, ErgoAddScreen)
            key = screen.query_one("#ergo-key", Input)
            focused = app.focused is key
            intro = str(screen.query_one(".picker-header", Static).render())
            focused = focused and claude_ergo.KEY_ADVICE in " ".join(intro.split())
            region_field = screen.query_one("#ergo-region", Input)
            region = region_field.value
            focused = (
                focused and region_field.border_title == "AWS Region"
            )  # filled: no placeholder
            profile = screen.query_one("#ergo-profile", Select).value
            in_view = screen.query_one("#ergo-add", Button).region.bottom <= app.size.height
            assert not screen.query("#ergo-target")  # no Ergo account yet: nothing to ask
            key.value = FAKE_KEY
            screen.query_one("#ergo-region", Input).value = "eu-central-1"
            await pilot.click("#ergo-add")
            await settle_until(app, lambda: app.answers)
            return app.answers, key.password and focused, region, profile, in_view

    answers, hidden_and_focused, region, profile, in_view = asyncio.run(run())
    assert hidden_and_focused and in_view
    assert (region, profile) == ("us-west-2", "global")
    assert calls == [
        {"key": FAKE_KEY, "region": "eu-central-1", "profile": "global", "slot": None, "new": True}
    ]
    (answer,) = answers
    assert isinstance(answer, provider_slots.Added) and answer.status.account.slot == 9


def test_a_refused_key_keeps_the_box_open_and_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    _recording(monkeypatch, ergo_slots.KeyRejected("Amazon Bedrock refused the key (403)"))

    async def run() -> tuple[str, bool, list[object]]:
        app = Host()
        async with app.run_test(size=(80, 24)) as pilot:
            screen = app.screen
            screen.query_one("#ergo-key", Input).value = FAKE_KEY
            await pilot.click("#ergo-add")
            status = screen.query_one("#ergo-status", Static)
            await settle_until(
                app,
                lambda: _shown(status) and not screen.query_one("#ergo-add", Button).disabled,
            )
            said = _shown(status)
            ready = app.screen is screen and not screen.query_one("#ergo-add", Button).disabled
            return said, ready, app.answers

    said, ready, answers = asyncio.run(run())
    assert said == "✗ Amazon Bedrock refused the key (403). Nothing was added."
    assert ready and answers == []
    assert FAKE_KEY not in said


def test_a_long_refusal_at_80x24_keeps_add_and_its_whole_words_in_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tester's N3 on #146: with no Ergo account yet, a 403's words (the key or its IAM
    user) ran four lines and pushed *Add*, *Cancel* and their own end below the box at 80x24.
    The box scrolls to what it says, so the words and the buttons stay in view."""
    said = claude_ergo.key_check_words(
        403,
        "AccessDeniedException",
        "User is not authorized to perform: bedrock:CallWithBearerToken",
        region="us-west-2",
        profile="global",
    )
    _recording(monkeypatch, ergo_slots.KeyRejected(said))

    async def run() -> tuple[bool, bool, bool, str, int, tuple[float, float]]:
        app = Host()
        async with app.run_test(size=(80, 24)) as pilot:
            screen = app.screen
            screen.query_one("#ergo-key", Input).value = FAKE_KEY
            await pilot.click("#ergo-add")
            box = screen.query_one(Vertical)
            status = screen.query_one("#ergo-status", Static)

            def seen() -> tuple[bool, bool, bool]:
                inside = box.region.shrink(box.styles.gutter)
                return (
                    screen.region.contains_region(box.region),
                    inside.contains_region(status.region),
                    all(
                        inside.contains_region(screen.query_one(f"#ergo-{part}", Button).region)
                        for part in ("add", "cancel")
                    ),
                )

            # The box comes to its end in the layout that grows it (anchored), which a settle
            # may read before: CI read the regions in between (round 2, MAJOR 1). So wait,
            # bounded, for the fact itself: the words shown and the box at its end, in view.
            await settle_until(
                app,
                lambda: (
                    _shown(status).startswith("✗ ")
                    and box.scroll_y == box.max_scroll_y
                    and all(seen())
                ),
            )
            label = screen.query_one("#ergo-profile").query_one("#label", Static)
            return (
                *seen(),
                _shown(status),
                label.region.height,
                (box.scroll_y, box.max_scroll_y),
            )

    whole, words, buttons, shown, label_rows, scrolled = asyncio.run(run())
    assert shown.startswith("✗ Amazon Bedrock refused the key") and len(shown) > 3 * 72
    assert whole and words and buttons, (whole, words, buttons, scrolled)
    # It took a scroll: the box runs past an 80x24 screen, and ended at its end.
    assert scrolled[1] > 0 and scrolled[0] == scrolled[1], scrolled
    # The box's scrollbar takes two columns: the profile's label stays one line, not
    # "Profile: global (any" over "Region)" (N3).
    assert label_rows == 1


def _a_long_403() -> str:
    return claude_ergo.key_check_words(
        403,
        "AccessDeniedException",
        "User is not authorized to perform: bedrock:CallWithBearerToken",
        region="us-west-2",
        profile="global",
    )


def _in_view(screen: Any, box: Vertical, *ids: str) -> bool:
    inside = box.region.shrink(box.styles.gutter)
    return all(inside.contains_region(screen.query_one(f"#{name}").region) for name in ids)


TWO = [
    KeySlot(8, "account 8", "us-west-2", GLOBAL_ID),
    KeySlot(9, "bedrock-us", "us-east-1", US_ID),
]


def _a_long_kimi_refusal() -> str:
    """Kimi's 401 for an expired key from both its hosts, in the words ``kimi_slots`` says it in."""
    expired = (
        "The API Key appears to be invalid or may have expired. Please verify your credentials "
        "and try again."
    )
    return (
        f"Kimi refused the key (api.kimi.ai and api.kimi.com){claude_kimi.quoted(expired)} — "
        f"{kimi_slots.refusal_fix(expired)}"
    )


def _ergo_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    _recording(monkeypatch, ergo_slots.KeyRejected(_a_long_403()))


def _kimi_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def add(key: str, **kwargs: Any) -> kimi_slots.KimiAdded:
        raise kimi_slots.KeyRejected(_a_long_kimi_refusal())

    monkeypatch.setattr(kimi_slots, "add", add)


class KimiHost(App[None]):
    """The Kimi box, which says its words through the same ``ProviderAddScreen._say``."""

    def on_mount(self) -> None:
        self.push_screen(
            KimiKeyScreen([KeySlot(8, "account 8", "global", "k3.1-pro")], replacing=8)
        )


@pytest.mark.parametrize(
    ("make", "prefix", "refuse"),
    [
        pytest.param(Host, "ergo", _ergo_refuses, id="ergo"),
        pytest.param(lambda: Host(TWO, replacing=9), "ergo", _ergo_refuses, id="ergo-re-key"),
        pytest.param(KimiHost, "kimi", _kimi_refuses, id="kimi"),
    ],
)
def test_words_laid_out_after_the_screen_looked_still_end_the_box_at_its_end(
    monkeypatch: pytest.MonkeyPatch,
    make: Callable[[], App[None]],
    prefix: str,
    refuse: Callable[[pytest.MonkeyPatch], None],
) -> None:
    """The box went to its end by one ``scroll_end`` after the next refresh, which read the box's
    height when it ran. A screen that ran it before the words' relayout reached it (here a batch
    update held open across the refusal, as any page's can be; on CI's py3.11 proxy-down leg, the
    order of a slow runner) left the box at 0 of its 6 rows, the words and *Add* below it, for
    good. The box comes to its end once its real height is known, whatever order that comes in:
    Ergo's box adding an account or replacing a key, and Kimi's, which says its words the same
    way."""
    refuse(monkeypatch)
    ends = (f"{prefix}-status", f"{prefix}-add", f"{prefix}-cancel")

    async def run() -> tuple[str, float, tuple[float, float], tuple[float, float], bool]:
        app = make()
        async with app.run_test(size=(80, 24)) as pilot:
            await settle_until(app, lambda: app.screen.query_one(f"#{prefix}-key", Input))
            screen = app.screen
            screen.query_one(f"#{prefix}-key", Input).value = FAKE_KEY
            box = screen.query_one(Vertical)
            status = screen.query_one(f"#{prefix}-status", Static)
            await settle_page(app)
            before = box.max_scroll_y
            # With a batch open the screen lays nothing out, but still runs what was queued
            # for after a refresh, in the order it was queued. No waiting on luck: the box's
            # height is the old one until the batch closes, and the marker queued after the
            # refusal's words runs only once everything the refusal queued has run.
            with app.batch_update():
                await pilot.click(f"#{prefix}-add")
                await watch_until(lambda: _shown(status).startswith("✗ "))
                after_the_words = asyncio.Event()
                screen.call_after_refresh(after_the_words.set)
                await asyncio.wait_for(after_the_words.wait(), timeout=10.0)
                unlaid = (box.scroll_y, box.max_scroll_y)
            await settle_until(
                app,
                lambda: (
                    box.max_scroll_y > before
                    and box.scroll_y == box.max_scroll_y
                    and _in_view(screen, box, *ends)
                ),
            )
            return (
                _shown(status),
                before,
                unlaid,
                (box.scroll_y, box.max_scroll_y),
                _in_view(screen, box, *ends),
            )

    shown, before, unlaid, scrolled, seen = asyncio.run(run())
    assert shown.startswith("✗ ") and "refused the key" in shown, shown
    # The premise: what the refusal queued ran while the box still had its old height.
    assert unlaid[1] == before, (before, unlaid)
    assert scrolled[1] > before and scrolled[0] == scrolled[1], (before, scrolled)
    assert seen


def test_a_box_the_user_scrolls_up_stays_up_and_the_next_words_end_it_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The box keeps to its end until the user moves it. Their wheel takes it up to the key's
    field, and it stays there through a relayout (a smaller terminal); Enter there tries again.
    The next words end the box again: *Checking…* while the key is checked, not only the refusal
    after it."""
    calls: list[dict[str, Any]] = []
    checked = threading.Event()

    def refuse(key: str, **kwargs: Any) -> provider_slots.Added:
        calls.append({"key": key, **kwargs})
        if len(calls) == 2:  # the retry is held at *Checking…* until the test has read the box
            checked.wait(timeout=20.0)
        raise ergo_slots.KeyRejected(_a_long_403())

    monkeypatch.setattr(ergo_slots, "add", refuse)
    ends = ("ergo-status", "ergo-add", "ergo-cancel")

    async def run() -> tuple[
        tuple[float, float],
        tuple[float, float],
        tuple[str, tuple[float, float], bool],
        tuple[float, float],
        bool,
    ]:
        app = Host()
        async with app.run_test(size=(80, 24)) as pilot:
            screen = app.screen
            screen.query_one("#ergo-key", Input).value = FAKE_KEY
            box = screen.query_one(Vertical)
            status = screen.query_one("#ergo-status", Static)
            add = screen.query_one("#ergo-add", Button)
            await pilot.click("#ergo-add")
            await settle_until(
                app,
                lambda: (
                    _shown(status).startswith("✗ ")
                    and box.max_scroll_y > 0
                    and box.scroll_y == box.max_scroll_y
                ),
            )
            ended = (box.scroll_y, box.max_scroll_y)
            # The user's wheel, over the box's words, as the terminal sends it.
            await pilot._post_mouse_events([events.MouseScrollUp], "#ergo-status", times=10)
            await settle_until(app, lambda: box.scroll_y == 0)
            await pilot.resize_terminal(80, 23)
            await settle_until(app, lambda: box.max_scroll_y > ended[1])
            up = (box.scroll_y, box.max_scroll_y)
            # Up there, Add is out of view: the key's field takes Enter.
            screen.query_one("#ergo-key", Input).focus()
            await pilot.press("enter")
            try:
                await settle_until(
                    app,
                    lambda: (
                        len(calls) == 2
                        and _shown(status) == ErgoAddScreen.CHECKING
                        and box.scroll_y == box.max_scroll_y
                        and _in_view(screen, box, *ends)
                    ),
                    group="not-the-held-check",  # the page settles; the check holds
                )
                checking = (
                    _shown(status),
                    (box.scroll_y, box.max_scroll_y),
                    _in_view(screen, box, *ends),
                )
            finally:
                checked.set()
            await settle_until(
                app,
                lambda: (
                    not add.disabled
                    and _shown(status).startswith("✗ ")
                    and box.scroll_y == box.max_scroll_y
                    and _in_view(screen, box, *ends)
                ),
            )
            return (
                ended,
                up,
                checking,
                (box.scroll_y, box.max_scroll_y),
                _in_view(screen, box, *ends),
            )

    ended, up, checking, again, words_seen = asyncio.run(run())
    assert ended[1] > 0 and ended[0] == ended[1], ended
    # Relaid out one row shorter, and still where the user put it, not pulled back to the end.
    assert up[1] > ended[1] and up[0] == 0, up
    # Its one line of words took the box from where the user left it to its end, Add in view.
    said, at, seen = checking
    assert said == ErgoAddScreen.CHECKING and at[0] == at[1] and seen, checking
    assert again[1] > 0 and again[0] == again[1], again
    assert words_seen


def test_a_box_that_fits_is_not_scrolled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keeping to the end of a box that fits is no scroll at all: on a tall terminal the long
    refusal grows the box (which stays centred), and its first line is still at its top."""
    _recording(monkeypatch, ergo_slots.KeyRejected(_a_long_403()))

    async def run() -> tuple[tuple[float, float], int, int, bool]:
        app = Host()
        async with app.run_test(size=(100, 50)) as pilot:
            screen = app.screen
            screen.query_one("#ergo-key", Input).value = FAKE_KEY
            box = screen.query_one(Vertical)
            status = screen.query_one("#ergo-status", Static)
            await settle_page(app)
            first = box.children[0].region.y - box.region.y
            await pilot.click("#ergo-add")
            await settle_until(app, lambda: _shown(status).startswith("✗ "))
            await settle_page(app)
            return (
                (box.scroll_y, box.max_scroll_y),
                first,
                box.children[0].region.y - box.region.y,
                _in_view(screen, box, "ergo-status", "ergo-add", "ergo-cancel"),
            )

    scrolled, first_before, first_after, seen = asyncio.run(run())
    assert scrolled == (0, 0), scrolled
    assert first_after == first_before
    assert seen


def test_a_us_profile_outside_the_us_is_refused_in_the_box_with_no_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _recording(monkeypatch)

    async def run() -> str:
        app = Host()
        async with app.run_test(size=(80, 24)) as pilot:
            screen = app.screen
            screen.query_one("#ergo-key", Input).value = FAKE_KEY
            screen.query_one("#ergo-region", Input).value = "eu-west-1"
            screen.query_one("#ergo-profile", Select).value = "us"
            await pilot.click("#ergo-add")
            status = screen.query_one("#ergo-status", Static)
            await settle_until(app, lambda: _shown(status))
            return _shown(status)

    said = asyncio.run(run())
    assert said.startswith("✗ ") and "eu-west-1" in said
    assert calls == []


def test_with_ergo_accounts_the_box_asks_what_the_key_is_for_and_replace_key_sends_its_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _recording(monkeypatch, _added(9, refreshed=True))

    async def run() -> tuple[list[str], object, object, object, bool]:
        app = Host(TWO, replacing=9)
        async with app.run_test(size=(80, 24)) as pilot:
            await settle_until(
                app,
                lambda: (
                    isinstance(app.screen, ErgoAddScreen)
                    and app.focused is app.screen.query_one("#ergo-key", Input)
                ),
            )
            screen = app.screen
            target = screen.query_one("#ergo-target", Select)
            offered = [str(prompt) for prompt, value in target._options if value != Select.NULL]
            shown = str(target.query_one("SelectCurrent #label", Static).render())
            chosen = (
                (target.value, shown),
                screen.query_one("#ergo-region", Input).value,
                screen.query_one("#ergo-profile", Select).value,
            )
            key = screen.query_one("#ergo-key", Input)
            focused = app.focused is key
            in_view = screen.query_one("#ergo-add", Button).region.bottom <= app.size.height
            key.value = FAKE_KEY
            await pilot.click("#ergo-add")
            await settle_until(app, lambda: calls and app.answers)
            return (offered, *chosen, focused and in_view)

    offered, target, region, profile, focused = asyncio.run(run())
    assert offered == [
        "Replace the key of account 8 · us-west-2 · global profile",
        "Replace the key of account 9 (bedrock-us) · us-east-1 · us profile",
        "Add another Ergo account",
    ]
    shown = "Replace the key of account 9 (bedrock-us) · us-east-1 · us profile"
    assert (target, region, profile, focused) == (("9", shown), "us-east-1", "us", True)
    assert calls == [
        {"key": FAKE_KEY, "region": "us-east-1", "profile": "us", "slot": "9", "new": False}
    ]
    assert ADD_ANOTHER == "new"


def test_the_pages_line_names_ergo_its_region_and_profile() -> None:
    """The kind as the add menu names it, its beta mark on it (reviewer-fu2, round 1, NIT 6)."""
    said = added_words(_added(9))
    assert said == "✓ added Amazon Ergo (beta) account 9 (us-west-2 · global.amazon.ergo-1.0)"
    refreshed = added_words(_added(9, refreshed=True))
    assert refreshed.startswith("✓ replaced the key of Amazon Ergo (beta) account 9"), refreshed


def test_a_bridge_that_will_not_start_is_said_in_its_own_words() -> None:
    from aisquare.services.provider_bridge import BridgeDown

    said = provider_dialog.failure_words(BridgeDown("slot 9's Bedrock bridge did not start (x)"))
    assert said == "slot 9's Bedrock bridge did not start (x)"


# --------------------------------------------------------------------- the Accounts page


NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
SPENT = ClaudeUsage(
    available=True,
    fetched_at=NOW,
    spend=UsageSpend(today_usd=4.0, month_usd=5.1, basis="an estimate: priced here"),
)


def test_an_ergo_rows_cells_are_its_dollars_an_estimate_and_name_amazon_ergo() -> None:
    """The row names Amazon Ergo where a person sees it (the manager's row words on round 1):
    the plan is ``Amazon Ergo · pay per token``, its narrow cell the provider on two lines."""
    cells = accounts_view.account_cells(_status(), SPENT, now=NOW)
    assert cells["session"].plain == "$4.00 today\n≈ estimate"
    assert cells["week"].plain == "—"
    assert cells["month"].plain == "$5.10\nthis month"
    assert claude_ergo.PLAN == "Amazon Ergo · pay per token"
    assert cells["plan"].plain == "Amazon\nErgo"
    assert accounts_view.plan_cell("Kimi Allegretto").plain == "Kimi\nAllegretto"  # as it was
    said = accounts_view.spend_tooltip(SPENT)
    assert said == "$4.00 today · $5.10 this month — an estimate: priced here"
    assert accounts_view.row_action(_status(), SPENT) == accounts_view.REPLACE_KEY
    assert accounts_view.spend_tooltip(ClaudeUsage(available=True)) is None


def _overview(*statuses: ClaudeAccountStatus) -> AccountsOverview:
    claude = ClaudeInstall(installed=True, binary="/opt/bin/claude", version="2.1.335")
    return AccountsOverview(claude=claude, accounts=list(statuses), installs={})


def test_the_add_menus_ergo_entry_and_an_ergo_rows_replace_key_open_the_ergo_box(
    no_network: dict[str, Any],  # noqa: F811
) -> None:
    no_network["usage"] = lambda account: SPENT

    async def run(pilot: Pilot[None]) -> tuple[bool, object, object]:
        app = fleet_app(pilot)
        view = await open_accounts(pilot)
        await add_account_of(pilot, ERGO)
        from_menu = isinstance(app.screen, ErgoAddScreen)
        await pilot.press("escape")
        await settle(app)
        await settle_until(app, lambda: painted(view, 9))
        view.act_on_row(row(view, 9), "login")
        await settle_until(
            app,
            lambda: (
                isinstance(app.screen, ErgoAddScreen)
                and isinstance(app.focused, Input)
                and app.focused.id == "ergo-key"
            ),
        )
        screen = app.screen
        assert isinstance(screen, ErgoAddScreen)
        return from_menu, screen.query_one("#ergo-target", Select).value, app.focused

    from_menu, target, focused = drive(run, overview=_overview(_status(9)))
    assert from_menu and target == "9"
    assert isinstance(focused, Input) and focused.id == "ergo-key"


def test_the_add_menu_at_80x24_without_claude_code_fits_the_screen() -> None:
    """Review finding 9: the add button's ▾ sized its box at one line per option, but without
    Claude Code the Kimi and Ergo entries' install link wraps at 80 columns, so the box ran
    off the bottom by three rows. Sized from the lines its options render, it fits whole."""
    missing = AccountsOverview(claude=ClaudeInstall(installed=False), installs={})

    async def run(pilot: Pilot[None]) -> tuple[int, int, int]:
        app = fleet_app(pilot)
        await pilot.resize_terminal(80, 24)
        await open_accounts(pilot)
        await pilot.click("#accounts-add-kinds")
        await settle_until(
            app,
            lambda: app.screen.query(".account-menu") and isinstance(app.focused, OptionList),
        )
        box = app.screen.query_one(".account-menu")
        shown = app.screen.query_one(OptionList)
        return box.region.bottom, app.size.height, shown.option_count

    bottom, rows, count = drive(run, overview=missing)
    assert count == 4 and bottom <= rows, (bottom, rows)
