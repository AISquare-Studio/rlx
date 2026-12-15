"""The Accounts page's problem tooltip says Kimi's words as text, never as markup.

A row with no usage says why on hover (``problem_tooltip``), and for a Kimi-backed account that
is what Kimi itself said (#958). Textual's tooltip reads a ``str`` as markup, so two things went
wrong (review of #958, item 2):

- the marker that stands where Kimi echoed the key, ``[the key]``, was read as a style tag and
  vanished: the tooltip said ``subscription () has no Kimi Code``;
- Kimi's words holding a closing tag (``[/dev]``) raised ``MarkupError`` on hover, which took
  the whole app down.

The row's other hovers that say words rlx did not write had the same hole: the session cell's,
which says why the newer try of a kept reading failed, and the name's, which says the alias.

So the hover is taken as the mouse takes it, and read back from the tooltip Textual draws. Every
key here is a fake; every request goes to a scripted Kimi.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest
from textual.app import App, ComposeResult
from textual.widgets._tooltip import Tooltip

from aisquare.cli.ui.views import accounts as accounts_view
from aisquare.core.agent_adapters import claude_kimi
from aisquare.models import SESSION_WINDOW, ClaudeAccountStatus, ClaudeUsage, UsageCause
from aisquare.services import claude_accounts as service
from tests.test_kimi_accounts_usage import _kimi_slot
from tests.test_kimi_refusal_reasons import Kimi, _error, _serve
from tests.test_ui_accounts import shown

#: How long the hover may take to show: the tooltip's own delay is 0.3 s, and a loaded Windows
#: runner is slow. Waited on, never slept through.
HOVER_WAIT = 10.0


def _hovered(
    status: ClaudeAccountStatus,
    reading: ClaudeUsage,
    key: str = accounts_view.PROBLEM_COLUMN.key,
) -> str:
    """What the tooltip says once the mouse rests on the row's cell ``key``: its problem cell,
    unless another is named."""

    class Row(App[None]):
        def compose(self) -> ComposeResult:
            # In its table, whose rules give the cells their widths.
            yield accounts_view.AccountsTable(accounts_view.AccountRow(status, id="row"))

    async def hover() -> str:
        app = Row()
        async with app.run_test(size=(200, 10), tooltips=True) as pilot:
            row = app.query_one(accounts_view.AccountRow)
            row.show(status, reading)
            await pilot.pause()
            cell = row.cell(key)
            assert cell.display, f"the row shows no {key} cell to hover"
            await pilot.hover(f"#{cell.id}")
            tooltip = app.screen.get_child_by_type(Tooltip)
            deadline = asyncio.get_running_loop().time() + HOVER_WAIT
            while not tooltip.display and asyncio.get_running_loop().time() < deadline:
                if app._exception is not None:
                    break  # the hover crashed the app: run_test raises it on the way out
                await pilot.pause(0.05)
            assert tooltip.display, "the tooltip never showed"
            return shown(tooltip)

    return asyncio.run(hover())


def test_the_marker_for_an_echoed_key_is_shown_in_the_problem_tooltip(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, key = _kimi_slot("echo"), "sk-kimi-test-echo"  # the slot's own fake key
    body = _error(403, f"Your current subscription ({key}) has no Kimi Code.", "permission_error")
    _serve(monkeypatch, Kimi({"usages": body, "models": body}))
    reading = service.usage(slot, fetch=service.http_get)
    status = service.describe(slot)
    assert claude_kimi.REDACTED in (reading.reason or ""), reading.reason

    said = _hovered(status, reading)

    assert f"subscription ({claude_kimi.REDACTED}) has no Kimi Code" in " ".join(said.split()), said
    assert key not in said, said


@pytest.mark.parametrize(
    "words",
    [
        "Model [/dev] is not on your plan.",
        "Your plan [bold]lacks[/bold] k3.1-pro [/].",
        "Closing [/red] with nothing open, and an odd [ bracket ].",
    ],
    ids=["closing-tag", "style-tags", "unbalanced"],
)
def test_kimis_words_that_look_like_markup_are_shown_as_kimi_said_them(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, words: str
) -> None:
    slot = _kimi_slot("tags")
    body = _error(403, words, "permission_error")
    _serve(monkeypatch, Kimi({"usages": body, "models": body}))
    reading = service.usage(slot, fetch=service.http_get)
    status = service.describe(slot)
    assert words in (reading.reason or ""), reading.reason

    said = _hovered(status, reading)  # never a MarkupError

    assert words in " ".join(said.split()), said


def test_a_kept_readings_hover_says_why_the_newer_try_failed_as_kimi_said_it(
    fake_home: Path,
) -> None:
    """The session cell of a kept reading says the failed try's reason on hover: Kimi's words
    again, with the marker and whatever brackets they hold."""
    slot = _kimi_slot("kept")
    why = (
        f"{claude_kimi.TURNED_AWAY} (HTTP 403): Kimi said "
        f'"Key {claude_kimi.REDACTED} has no [/dev] access."'
    )
    reading = ClaudeUsage(
        available=True,
        session_percent=12.0,
        fetched_at=service._now() - timedelta(minutes=12),
        last_failed_reason=why,
        last_failed_cause=UsageCause.turned_away,
    )

    said = _hovered(service.describe(slot), reading, SESSION_WINDOW)

    assert why in " ".join(said.split()), said


def test_an_alias_that_looks_like_markup_is_shown_whole_in_the_names_hover(
    fake_home: Path,
) -> None:
    """An alias is any name its owner types (``core.ALIAS_HINT``), brackets included."""
    slot = _kimi_slot("named")
    status = service.describe(service.set_alias(str(slot.slot), "work [/dev] [the key]"))

    said = _hovered(status, ClaudeUsage(available=True, session_percent=12.0), "name")

    assert "work [/dev] [the key]" in said, said
