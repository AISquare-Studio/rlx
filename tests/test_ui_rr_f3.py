"""F3 in rlx: the rail's second door, live while ``[experimental] rr`` is on (``cli.ui.app``).

The rail over rlx is the same rail as ``rlx rr`` (``tests/test_ui_rr.py``): the same rows, its
own keys, and none of rlx's under it. Made-up projects and people.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from textual.command import CommandPalette

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.rr import RailScreen
from aisquare.core import experimental
from tests.test_ui_rr import _plain, _run, _scene, _until


def _fleet() -> FleetApp:
    return FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=None)


def test_rr_and_f3_open_the_same_rail(monkeypatch: pytest.MonkeyPatch) -> None:
    _scene()
    alone: list[str] = []

    async def look(pilot: Any) -> None:
        await pilot.press("1")
        alone.extend(_plain(pilot.app))

    _run((100, 30), look)
    monkeypatch.setenv(experimental.RR_ENV, "1")

    async def door(pilot: Any) -> None:
        await pilot.press("f3")
        await _until(pilot, lambda: isinstance(pilot.app.screen, RailScreen))
        await _until(pilot, lambda: pilot.app.screen.model.read_at is not None)
        await pilot.press("1")
        await pilot.pause()
        assert _plain(pilot.app)[:-1] == alone[:-1], "the same rows, but the key line's q"
        assert _plain(pilot.app)[-1].rstrip().endswith("q back")

    _run((100, 30), door, _fleet)
    assert alone[-1].rstrip().endswith("Esc back · q quit")


def test_escape_returns_to_the_view_below(monkeypatch: pytest.MonkeyPatch) -> None:
    _scene()
    monkeypatch.setenv(experimental.RR_ENV, "1")

    async def door(pilot: Any) -> None:
        below = pilot.app.screen
        await pilot.press("f3")
        await _until(pilot, lambda: isinstance(pilot.app.screen, RailScreen))
        await pilot.press("question_mark", "escape")
        assert isinstance(pilot.app.screen, RailScreen), "the first Esc closes the help"
        await pilot.press("escape")
        await _until(pilot, lambda: pilot.app.screen is below)
        await pilot.press("f3")
        await _until(pilot, lambda: isinstance(pilot.app.screen, RailScreen))
        await pilot.press("q")
        await _until(pilot, lambda: pilot.app.screen is below)
        assert pilot.app.is_running, "q in the rail over rlx goes back, and rlx runs on"

    _run((100, 30), door, _fleet)


def test_f3_does_nothing_while_the_switch_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(experimental.RR_ENV, "0")

    async def door(pilot: Any) -> None:
        await pilot.press("f3")
        await pilot.pause()
        assert not isinstance(pilot.app.screen, RailScreen)

    _run((100, 30), door, _fleet)


def test_app_keys_and_f1_do_nothing_in_the_rail(monkeypatch: pytest.MonkeyPatch) -> None:
    _scene()
    monkeypatch.setenv(experimental.RR_ENV, "1")

    async def door(pilot: Any) -> None:
        await pilot.press("f3")
        await _until(pilot, lambda: isinstance(pilot.app.screen, RailScreen))
        await _until(pilot, lambda: pilot.app.screen.model.read_at is not None)
        await pilot.pause()
        before = _plain(pilot.app)
        for key in ("x", "R", "plus", "a", "w", "f1", "ctrl+p"):
            await pilot.press(key)
            await pilot.pause()
            assert isinstance(pilot.app.screen, RailScreen), key
        assert not pilot.app.query(CommandPalette)
        assert _plain(pilot.app) == before, "no key of rlx's acted under the rail"

    _run((80, 24), door, _fleet)


def test_f3_opens_the_project_in_view(monkeypatch: pytest.MonkeyPatch) -> None:
    ids = _scene()
    monkeypatch.setenv(experimental.RR_ENV, "1")

    async def door(pilot: Any) -> None:
        pilot.app.doctor_scope = ids["design"]
        await pilot.press("f3")
        await _until(pilot, lambda: isinstance(pilot.app.screen, RailScreen))
        await _until(pilot, lambda: _plain(pilot.app)[0].startswith("rlx / rr / design"))
        await pilot.press("escape")
        pilot.app.doctor_scope = ids["docs"]
        await pilot.press("f3")
        await _until(pilot, lambda: _plain(pilot.app)[0].startswith("rlx / rr / docs"))
        assert pilot.app.screen.model.open_id == ids["docs"], "the second door, the second view"

    _run((100, 30), door, _fleet)


def test_f3_shows_places_under_a_marked_question(monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the real door: F3 in rlx, a question marked, and the rows under it name the
    asker's pane and the close from a shell, never a command to type (R13)."""
    _scene()
    monkeypatch.setenv(experimental.RR_ENV, "1")

    async def door(pilot: Any) -> None:
        await pilot.press("f3")
        await _until(pilot, lambda: isinstance(pilot.app.screen, RailScreen))
        await _until(pilot, lambda: pilot.app.screen.model.read_at is not None)
        await pilot.press("1")
        await pilot.pause()
        rows = _plain(pilot.app)
        middle = [row.split("│")[1].strip() if row.count("│") > 1 else "" for row in rows]
        k = next(i for i, row in enumerate(middle) if row.startswith(">◆ Which of the two"))
        assert middle[k + 1].startswith("design-coder")
        assert middle[k + 2] == "to answer: in design-coder's pane"
        assert re.fullmatch(r"then: close \d+, from a shell", middle[k + 3])
        assert not [row for row in rows if re.search(r"\brlx (note|pending|rr)\b", row)]

    _run((100, 30), door, _fleet)
