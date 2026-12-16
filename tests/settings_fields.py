"""What the App settings tests do where they pressed *Save* or *Reload* (M5: there is
neither): leave every text field, which keeps each one changed (a switch or a pick is kept at
its own change); leave the page and open it again, which re-reads the file."""

from __future__ import annotations

import asyncio
from typing import Any

from textual.dom import DOMNode
from textual.pilot import Pilot
from textual.widget import Widget

from aisquare.cli.ui.save_model import CommitInput
from tests.ui_workers import settle_page, settle_until

HANDLED_S = 10.0
"""Seconds a page may take to handle the Hide or the Show it was sent (:func:`reopen`)."""


def leave_fields(node: DOMNode) -> None:
    """Every text field under ``node`` left, as a person leaves it: each one changed is kept."""
    for field in node.query(CommitInput):
        field.commit()


async def reopen(pilot: Pilot[Any], page: Widget) -> None:
    """``page`` left and opened again, as a person switches away and back to it.

    The page re-reads the file in its ``on_show`` (``AppSettingsView``), and Textual sends the
    Show with the layout that shows the page again. So each step is waited for on the page
    itself: laid out hidden and its Hide handled, then laid out shown and its Show handled.
    A settle alone could return before that layout: it goes a bounded number of rounds, not
    a time, and when a loaded runner's screen lays the page out late, the rounds run out
    first. The page was then read before it had re-read the file (``('warn', ...)`` for
    ``('switch', ...)``: windows-py3.12 CI 48281016642, and once under ``-n 3``)."""
    app = pilot.app
    page.display = False
    await settle_until(app, lambda: not page.region)
    await handled(page)
    page.display = True
    await settle_until(app, lambda: bool(page.region))
    await handled(page)
    await settle_page(app)  # what the re-read started: its workers, the role bindings' rows


async def handled(node: DOMNode) -> None:
    """Wait until ``node`` has handled every message queued on it so far, a Hide or a Show
    sent with the layout among them: a callback queued behind them runs once they have."""
    done = asyncio.Event()
    assert node.call_later(done.set), f"{node!r} takes no messages"
    try:
        await asyncio.wait_for(done.wait(), HANDLED_S)
    except TimeoutError:
        raise AssertionError(f"{node!r} handled nothing in {HANDLED_S} s") from None
