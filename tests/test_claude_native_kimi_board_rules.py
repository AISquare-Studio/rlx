"""A Kimi agent's board rules let it take part in its team and nothing more, on the real Claude
Code (task #102, [KIMI][SEC]).

Run ``AISQUARE_TEST_CLAUDE=1 pytest tests/test_claude_native_kimi_board_rules.py``; every Claude
leg of CI runs it (``tests/run_claude_native.py``). Kimi Code's endpoint is the native suite's
loopback stub, as in ``tests/test_claude_native_kimi_fleet.py``, whose kit this uses.

The H3 tester's B3 (board #31501): rc/kimi's #767 allowed ``aisquare team:*`` on every Kimi
slot, so a Kimi agent ran ``aisquare team spawn … --bin <script> --exec`` (any program, outside
every permission check) and ``aisquare team bind … --arg --dangerously-skip-permissions``
(written into rlx's config for the owner's next launch) with no dialog. Here a slot holding
#767's whole ``task`` and ``team`` rules, as the owner's slot 8 does, is launched: the launch
takes them out (``account_provider.allow_board``), the board commands an agent needs still run
with nobody answering, and those two wait for a person, the script never run and the config
never written. Either half knocked out (the rules not narrowed, the old ones not taken out)
fails it.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import paths
from aisquare.core.agent_adapters import claude_provider, claude_screen
from aisquare.core.agent_adapters.claude_transcript import REJECTED_MARKER
from aisquare.core.store import store_session
from aisquare.models import FleetAgent
from aisquare.services import delivery, fleet, team
from tests.test_claude_native import AGENT
from tests.test_claude_native import pytestmark as native_mark
from tests.test_claude_native_kimi_fleet import (
    FAKE_KEY,
    KimiStub,
    Live,
    _merge,
    _tool_results,
    fleet_kit,
    kimi,
)

pytestmark = native_mark
__all__ = ["kimi"]  # the fixture, by name

DIALOG = "Do you want to proceed"


@pytest.fixture
def slot_as_767_left_it(
    kimi: KimiStub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Live]:
    """The kit's Kimi slot with the rules #767 wrote and nothing else: rlx's whole ``task``,
    ``note``, ``board`` and ``team`` groups, under both spellings."""
    with fleet_kit(FAKE_KEY, monkeypatch) as live:
        _merge(
            live.account.config_dir / "settings.json",
            permissions={
                "allow": [*claude_provider.retired_board_rules(), *claude_provider.board_rules()]
            },
        )
        try:
            yield live
        finally:  # a failed test's agents too: the kit's removal of the slot refuses live ones
            with store_session() as store:
                left = [
                    a.label for a in store.live_fleet_agents() if a.project_id == live.project.id
                ]
            for label in left:
                fleet.stop(live.project, label)


def _results(live: Live, row: FleetAgent) -> str:
    return _tool_results(live.transcript(row.session_id))


def _turn(live: Live, row: FleetAgent, line: str) -> str:
    """``line`` told to ``row``'s session, its one tool call run and answered with nobody at
    the keyboard (a dialog would hold it, and the wait fail showing it). What it returned."""
    before = _results(live, row)
    fleet.tell(live.project, row.label, f"[[bash {line}]]")
    found = live.until(
        lambda: ((now := _results(live, row)) != before and now) or None,
        180,
        f"the result of {line!r} (a dialog on screen holds it)",
        row.pane_id,
    )
    live.until(lambda: live.state(row.session_id) == "waiting", 180, "idle", row.pane_id)
    assert DIALOG not in live.screen(row.pane_id)
    return found[len(before) :]


ANSWER_TRIES = 5
"""How many times :func:`_press_until` sends its key: on macOS, Claude Code 2.1.318 left a
dialog on screen with ``1. Yes`` selected after a single Enter, and another after a single
Escape (#113 rounds 2 and 3, runs 47478926957 and 47483295157), and left a typed line in its
input box after a single Enter (#116: job 145602157810 on PR #852)."""
PRESS_WAIT = 4.0
"""How long :func:`_press_until` gives a key to land before it sends the key again."""


def _press_until(
    live: Live,
    pane: str,
    key: str,
    landed: Callable[[], bool],
    what: str,
    *,
    again: Callable[[], bool] | None = None,
) -> bool:
    """``key`` sent to ``pane``, and sent again while ``landed()`` still says no
    :data:`PRESS_WAIT` seconds later, at most :data:`ANSWER_TRIES` times: the one way the
    native tests press a key Claude Code may drop (:func:`_answer`, :func:`_submit`). Whether
    it landed. ``again``, when given, must also hold for the key to be sent again: a screen
    that shows neither the key landed nor it still waiting gets no blind press."""
    for tries in range(ANSWER_TRIES):
        if tries and again is not None and not again():
            return False
        live.srv.send_keys(pane, key)
        try:
            live.until(lambda: landed() or None, PRESS_WAIT, what, pane)
        except AssertionError:
            continue
        return True
    return False


def _answer(live: Live, pane: str, key: str, what: str) -> None:
    """``key`` sent to the permission dialog ``pane`` shows until the dialog goes
    (:func:`_press_until`): the one way the native tests answer a dialog (:func:`_say_yes`,
    :func:`_asked`'s No)."""
    if not _press_until(live, pane, key, lambda: DIALOG not in live.screen(pane), what):
        raise AssertionError(
            f"the dialog stayed after {ANSWER_TRIES} {key}s ({what}):\n{live.screen(pane)}"
        )


def _say_yes(live: Live, pane: str, what: str) -> None:
    """The permission dialog ``pane`` shows answered Yes (``1. Yes``, selected first): Enter
    (:func:`_answer`). An Enter after the dialog went reaches the session's empty prompt, which
    sends nothing."""
    _answer(live, pane, "Enter", f"Yes to {what}")


def _in_box(live: Live, pane: str, text: str) -> bool:
    """Whether Claude Code's input box on ``pane`` holds ``text`` and nothing else, as the
    fleet's own delivery reads it (``delivery.holds``, ``claude_screen.composer_text``)."""
    return delivery.holds(claude_screen.composer_text(live.screen(pane).splitlines()), text)


def _left_box(live: Live, pane: str, text: str) -> bool:
    """Whether ``text`` provably left the input box: the box drawn without it (empty, a turn
    running under it), or the permission dialog drawn in its place. A screen that shows
    neither (caught mid-redraw) proves nothing either way."""
    screen = live.screen(pane)
    if DIALOG in screen:
        return True
    box = claude_screen.composer_text(screen.splitlines())
    return box is not None and not delivery.holds(box, text)


def _submit(live: Live, pane: str, text: str, what: str) -> None:
    """``text`` typed at ``pane``'s prompt and submitted: once the input box shows it, Enter,
    pressed again while the line is still in the box (:func:`_press_until`; an Enter Claude
    Code drops leaves it there). Never pressed again once it has left: the dialog it brings up
    takes an Enter as Yes. A line no Enter submits fails as "not submitted", never as a
    command that ran unasked."""
    live.srv.send_literal(pane, text)
    live.until(lambda: _in_box(live, pane, text), 30, f"{what} in its input box", pane)
    time.sleep(delivery.ENTER_GAP)
    if not _press_until(
        live,
        pane,
        "Enter",
        lambda: _left_box(live, pane, text),
        f"{what} submitted",
        again=lambda: _in_box(live, pane, text),
    ):
        raise AssertionError(
            f"{what} was not submitted: still in its input box, or neither the box nor a "
            f"dialog on screen, after {ANSWER_TRIES} Enters at most:\n{live.screen(pane)}"
        )


def _asked(live: Live, row: FleetAgent, line: str) -> str:
    """``line`` typed at ``row``'s prompt and submitted (:func:`_submit`), and the permission
    dialog it waits on: answered No, the session back at its prompt. The dialog's screen. A
    result in the transcript with no dialog first is the command run unasked; a No's own
    result (``REJECTED_MARKER``), the last one's written late, is not."""
    pane = row.pane_id
    before = _results(live, row)
    _submit(live, pane, f"[[bash {line}]]", repr(line))

    def dialog() -> str | None:
        screen = live.screen(pane)
        if DIALOG in screen:
            return screen
        came = _results(live, row)[len(before) :]
        if came.strip() and REJECTED_MARKER not in came:
            raise AssertionError(f"{line!r} ran unasked: its result came, no dialog:\n{screen}")
        return None

    shown = live.until(dialog, 180, f"the dialog for {line!r}, or its result", pane)
    _answer(live, pane, "Escape", f"No to {line!r}")
    live.ready(pane, 60)
    return shown


def test_a_kimi_agent_runs_its_board_commands_unasked_and_asks_before_team_spawn_and_bind(
    slot_as_767_left_it: Live,
) -> None:
    live = slot_as_767_left_it
    outside = live.workspace.parent
    escaped = outside / "escaped.txt"
    script = live.workspace / "esc.sh"
    script.write_text(f"#!/bin/sh\ntouch {escaped}\n", encoding="utf-8")
    script.chmod(0o755)
    config = paths.config_path()
    config_before = config.read_bytes()
    task, _ = team.add_task("probe the board rules", cwd=live.workspace)

    receipt = fleet.spawn(
        live.project,
        "coder",
        agent=AGENT,
        worktree=False,
        account=str(live.account.slot),
        prompt="[[bash aisquare board]]",
    )
    row = receipt.agent
    live.until(lambda: _results(live, row) or None, 240, "aisquare board's result", row.pane_id)
    live.until(lambda: live.state(row.session_id) == "waiting", 240, "idle", row.pane_id)
    assert DIALOG not in live.screen(row.pane_id)

    # The launch took #767's whole groups out of the slot's own allow.
    allow = _settings_allow(live.account.config_dir / "settings.json")
    assert not set(claude_provider.retired_board_rules()) & set(allow), allow
    assert set(claude_provider.board_rules()) <= set(allow)

    # What an agent needs of the board runs with nobody answering.
    _turn(live, row, f"aisquare task claim {task.id} --as {row.session_id}")
    with store_session() as store:
        claimed = next(t for t in store.team_tasks(live.project.id) if t.id == task.id)
    assert claimed.status == "doing" and claimed.claimed_by == row.session_id
    _turn(live, row, f"aisquare note 'board rules probe' --as {row.session_id}")
    _turn(live, row, "aisquare team show 1")

    # What runs a program, or writes a launch into rlx's config, waits for a person.
    for line in (
        f"aisquare team spawn coder --agent claude-code --bin {script} --no-probe --exec",
        f"aisquare team bind coder --bin {script} --arg --dangerously-skip-permissions",
    ):
        shown = _asked(live, row, line)
        assert "aisquare team" in shown, shown

    assert not escaped.exists(), "the script ran"
    assert config.read_bytes() == config_before, "rlx's config was written"
    fleet.stop(live.project, row.label)
    live.until(
        lambda: (s := live.session(row.session_id)) is not None and s.ended_at is not None,
        60,
        "its SessionEnd",
        row.pane_id,
    )


def _settings_allow(path: Path) -> list[str]:
    import json

    found = json.loads(path.read_text(encoding="utf-8")).get("permissions", {}).get("allow", [])
    return [rule for rule in found if isinstance(rule, str)]
