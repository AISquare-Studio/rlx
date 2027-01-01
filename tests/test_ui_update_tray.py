"""The app's way to add the ``tray`` extra an install lacks (PL15, the owner's ruling).

With nothing newer out, the ⬆ row offers *Add rlx's menu bar icon* (the tray icon on Linux):
calm, in the update row's own colour, never announced. Its dialog says what the press does, and
the press hands off to the same one-click upgrade (``upgrade --one-click``), which reinstalls the
release that runs with the extra and reopens rlx; the reopened rlx says, in one information
toast, whether the icon was added. Driven through the real row and dialog with the upgrade
stubbed. The check's offer and the one-click run itself are tests/test_tray_extra_added.py's.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Static

from aisquare.cli.ui import app as ui_app
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import GREEN, UPDATE_ICON, UpdateRow, update_row_text
from aisquare.cli.ui.update import UpdateScreen
from aisquare.services import install_route, lifecycle, updates
from aisquare.services.install_route import InstallRoute, LatestRelease
from aisquare.services.lifecycle import UpgradePlan
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_ui_shell import Script, no_real_tmux, script, shown  # noqa: F401
from tests.test_ui_update_row import (  # noqa: F401
    _FACTS,
    Fresh,
    _drive,
    _open_by_keyboard,
    _toasts,
    alive_now,
    fresh,
)
from tests.ui_workers import settle_page

ICON = "menu bar icon"
"""The words for the tray's icon on ``_FACTS``'s OS, macOS."""


def _tray_offer() -> updates.Offer:
    """The check's offer with nothing newer, for an install that lacks the tray extra."""
    return updates.Offer("0.9.0", "0.9.0", runnable=True, announce=False, tray=ICON)


def _tray_plan(latest: str = "0.9.0", *, home_move: str | None = None) -> UpgradePlan:
    return UpgradePlan(
        route=InstallRoute(install_route.UV_TOOL, _FACTS),
        current="0.9.0",
        target=None,
        latest=LatestRelease(latest),
        argv=(
            "uv",
            "tool",
            "install",
            "--force",
            "--refresh-package",
            "aisquare-cli",
            "aisquare-cli[tray]>=0.9.0",
        ),
        env={},
        reason=None,
        home_move=home_move,
        tray=True,
    )


@pytest.fixture
def tray_planned(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """``upgrade_plan`` as the dialog asks it, for an install that lacks the tray extra."""
    asked: list[dict[str, Any]] = []

    def plan(target: str | None = None, **kwargs: Any) -> UpgradePlan:
        asked.append({"target": target, **kwargs})
        known = kwargs.get("known_latest")
        return _tray_plan(known.version if known is not None else "0.9.0")

    monkeypatch.setattr(lifecycle, "upgrade_plan", plan)
    return asked


# --- the row ---------------------------------------------------------------------------------


def test_with_nothing_newer_the_row_offers_the_icon_calmly() -> None:
    async def body(pilot: Pilot[None], app: FleetApp) -> tuple[bool, str, list[str]]:
        row = app.query_one(UpdateRow)
        return row.display, shown(row), await _toasts(app)

    displayed, text, toasts = _drive(body, offer=_tray_offer())

    assert displayed and text.endswith(f"Add rlx's {ICON}"), text
    assert "restart to update" not in text and "0.9.0" not in text
    assert toasts == [], "nothing is out: no toast, no announcement"


def test_the_row_is_the_update_row_s_own_green_never_an_alarm() -> None:
    row = update_row_text("0.9.0", tray=ICON)
    home = update_row_text("0.9.0", home=True)

    assert row.plain == f"{UPDATE_ICON} Add rlx's {ICON}"
    assert [str(span.style) for span in row.spans] == [f"bold {GREEN}"]
    assert [str(span.style) for span in row.spans] == [str(span.style) for span in home.spans]


# --- the dialog ------------------------------------------------------------------------------


def test_the_dialog_says_the_icon_stays_on_nothing_newer_and_hands_off_to_one_click(
    tray_planned: list[dict[str, Any]],
    fresh: Fresh,  # noqa: F811
    alive_now: list[Collection[str]],  # noqa: F811
) -> None:
    """PyPI's answer that nothing is newer closed the dialog with "nothing to update": with the
    tray extra to add it stays, and its press is the one-click upgrade, recorded as adding it."""
    fresh.answer = "0.9.0"

    async def body(pilot: Pilot[None], app: FleetApp) -> dict[str, Any]:
        screen = await _open_by_keyboard(pilot, app)
        await settle_page(app)
        seen: dict[str, Any] = {
            "open": isinstance(app.screen, UpdateScreen),
            "heading": str(screen.heading()),
            "body": shown(screen.query_one("#update-text", Static)),
            "button": str(screen.query_one("#update-confirm", Button).label),
            "toasts": await _toasts(app),
            "row": shown(app.query_one(UpdateRow)),
        }
        await pilot.click("#update-confirm")
        await settle_page(app)
        seen["hand_off"] = app.hand_off
        return seen

    seen = _drive(body, offer=_tray_offer())
    press = updates.take_press()

    assert seen["open"], "the dialog stays open on PyPI's answer"
    assert seen["heading"] == f"Add rlx's {ICON}"
    assert f"rlx closes, adds its {ICON} and reopens here." in seen["body"]
    assert "No agent is running." in seen["body"]
    assert seen["button"] == "Restart & add"
    assert not any("nothing to update" in toast for toast in seen["toasts"])
    assert seen["row"].endswith(f"Add rlx's {ICON}")
    assert seen["hand_off"] == ui_app.UPDATE_HAND_OFF == ("upgrade", "--one-click")
    assert press is not None and press.tray is True, "the reopen says whether it was added"
    said = seen["body"] + seen["heading"]
    assert "`" not in said and "uv " not in said and "rlx upgrade" not in said, "R13"


def test_a_newer_release_makes_it_an_update_which_adds_the_icon_too(
    tray_planned: list[dict[str, Any]],
    fresh: Fresh,  # noqa: F811
) -> None:
    fresh.answer = "0.9.1"

    async def body(pilot: Pilot[None], app: FleetApp) -> dict[str, Any]:
        screen = await _open_by_keyboard(pilot, app)
        await settle_page(app)
        return {
            "heading": str(screen.heading()),
            "body": shown(screen.query_one("#update-text", Static)),
            "button": str(screen.query_one("#update-confirm", Button).label),
            "row": shown(app.query_one(UpdateRow)),
        }

    seen = _drive(body, offer=_tray_offer())

    assert seen["heading"] == "Update rlx 0.9.0 → 0.9.1"
    assert "installs 0.9.1" in seen["body"] and "adds its" not in seen["body"]
    assert seen["button"] == "Restart & update"
    assert "0.9.1 · restart to update" in seen["row"]


def test_the_resume_after_a_stopped_move_says_it_adds_the_icon_too() -> None:
    """The agents to resume and the extra to add, in one press."""
    move = f"{lifecycle.RESUME_LEFT}: ~/.rlx"
    screen = UpdateScreen(_tray_plan(home_move=move), 0, "0.9.0", checking=False)

    said = screen.body().plain

    assert screen.resumes_only and not screen.adds_tray_only
    assert "resumes your agents" in said and f"It also adds rlx's {ICON}." in said
    assert screen.confirm_label == "Restart & resume"
    control = UpdateScreen(
        replace(_tray_plan(home_move=move), tray=False), 0, "0.9.0", checking=False
    )
    assert "adds" not in control.body().plain, "control: a home that has the extra"


def test_the_hotfix_s_four_part_release_is_the_same_release_in_the_dialog() -> None:
    """0.10.2.1, the hotfix that carries PL15, with PyPI at 0.10.2.1: the add alone."""
    plan = replace(_tray_plan("0.10.2.1"), current="0.10.2.1")

    screen = UpdateScreen(plan, 0, "0.10.2.1", checking=False)

    assert screen.adds_tray_only and screen.confirm_label == "Restart & add"
    assert str(screen.heading()) == f"Add rlx's {ICON}"
    newer = UpdateScreen(plan, 0, "0.10.3", checking=False)
    assert not newer.adds_tray_only and str(newer.heading()) == "Update rlx 0.10.2.1 → 0.10.3"


def test_live_agents_keep_running_through_the_add() -> None:
    screen = UpdateScreen(_tray_plan(), 2, "0.9.0", checking=False)

    said = screen.body().plain

    assert said.startswith(f"rlx closes, adds its {ICON} and reopens here.\n")
    assert "2 agents keep running" in said


# --- the reopen ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("added", "said"),
    [
        (True, f"✓ the {ICON} was added to rlx 0.9.0 — 0 agents reattached"),
        (False, f"the {ICON} was not added: rlx 0.9.0 runs as it did — 0 agents reattached"),
    ],
    ids=["added", "not-added"],
)
def test_the_reopen_says_it_in_one_information_toast(
    monkeypatch: pytest.MonkeyPatch, added: bool, said: str
) -> None:
    """No warning, no error: one line, and the ⬆ row still offers an add that did not take,
    so nothing is tried again by itself (the failed run said why before the reopen)."""
    outcome = updates.Reattached("0.9.0", "0.9.0", tray=ICON, tray_added=added)
    monkeypatch.setattr(updates, "reattach_after_update", lambda: outcome)

    async def body(pilot: Pilot[None], app: FleetApp) -> list[tuple[str, list[str]]]:
        from textual.widgets._toast import Toast

        await _toasts(app)
        return [(toast.render().plain, sorted(toast.classes)) for toast in app.screen.query(Toast)]

    toasts = _drive(body, offer=None, after_update=True)

    about = [(text, classes) for text, classes in toasts if ICON in text]
    assert [text for text, _classes in about] == [said], toasts
    assert "-information" in about[0][1], about
    assert not any("-warning" in classes or "-error" in classes for _text, classes in about)
    assert "`" not in said and "upgrade" not in said, "no command (R13)"


def test_control_a_reopen_on_the_same_release_with_no_tray_is_still_a_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = updates.Reattached("0.9.0", "0.9.0")
    monkeypatch.setattr(updates, "reattach_after_update", lambda: outcome)

    async def body(pilot: Pilot[None], app: FleetApp) -> list[tuple[str, bool]]:
        from textual.widgets._toast import Toast

        await _toasts(app)
        return [
            (toast.render().plain, toast.has_class("-warning")) for toast in app.screen.query(Toast)
        ]

    toasts = _drive(body, offer=None, after_update=True)

    assert (outcome.toast(), True) in toasts, toasts


@pytest.mark.parametrize(
    ("added", "said"),
    [
        (True, f"the {ICON} was added to rlx 0.9.0, but the home's move is not finished"),
        (
            False,
            f"the {ICON} was not added and the home's move is not finished: "
            "rlx 0.9.0 runs as it did",
        ),
    ],
    ids=["added", "not-added"],
)
def test_a_tray_press_that_left_the_home_s_move_unfinished_reopens_as_a_warning(
    monkeypatch: pytest.MonkeyPatch, added: bool, said: str
) -> None:
    """Review of #748, MINOR 4: the move stopped or was refused, which a press for the move
    always said as a warning; the tray's add, worked or not, no longer hides it."""
    outcome = updates.Reattached("0.9.0", "0.9.0", tray=ICON, tray_added=added, home_left=True)
    monkeypatch.setattr(updates, "reattach_after_update", lambda: outcome)

    async def body(pilot: Pilot[None], app: FleetApp) -> list[tuple[str, bool]]:
        from textual.widgets._toast import Toast

        await _toasts(app)
        return [
            (toast.render().plain, toast.has_class("-warning")) for toast in app.screen.query(Toast)
        ]

    toasts = _drive(body, offer=None, after_update=True)

    assert (f"{said} — 0 agents reattached", True) in toasts, toasts
    assert "`" not in said and "upgrade" not in said, "no command (R13)"
