"""The native board-rules test's ask (``_asked``, ``tests/test_claude_native_kimi_board_rules.py``)
survives an Enter Claude Code drops, and tells its failures apart (#116, [KIMI][F2]).

On macOS, Claude Code 2.1.318 once left the typed ``[[bash aisquare team spawn …]]`` in its
input box after the test's one Enter (job 145602157810 on PR #852; green on rerun). No dialog
came, so the test failed as "(it ran unasked)": a security failure that was not one. The ask
now submits through the same press-again helper that answers its dialogs (#847's
``_press_until``): Enter again while the line is still in the box, never once it has left (the
dialog takes an Enter as Yes). A line no Enter submits fails as "not submitted", and "ran
unasked" is said only on evidence: the command's result in the transcript, with no dialog first.

The helpers are driven here against a fake Claude Code pane on a virtual clock, so each case
runs in milliseconds and on every CI leg; the native test runs them against the real one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, cast

import pytest

from aisquare.core.agent_adapters.claude_screen import PROMPT_MARK
from aisquare.core.agent_adapters.claude_transcript import REJECTED_MARKER
from tests.test_claude_native_kimi_board_rules import ANSWER_TRIES, DIALOG, PRESS_WAIT, _asked

LINE = "aisquare team spawn coder --agent claude-code --bin /w/esc.sh --no-probe --exec"
RULE = "─" * 60


@dataclass
class Pane:
    """Claude Code at its prompt, as the helpers read it (``Live``'s ``screen``, ``until``,
    ``ready``, ``transcript`` and ``srv``): a typed line sits in its input box until an Enter
    lands; a landed ``[[bash …]]`` brings up the permission dialog ``dialog_after`` seconds
    later (or runs, with ``runs_unasked``). Enter on the dialog is Yes, Escape is No."""

    drops: int = 0
    """How many Enters it loses, the line left in the box."""
    runs_unasked: bool = False
    dialog_after: float = 0.0
    late_no: bool = False
    """The last ask's No written to the transcript only as this line lands."""
    blank_while_held: bool = False
    """The screen shows neither the box nor a dialog once an Enter is lost."""
    box: str = ""
    dialog_at: float | None = None
    results: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    now: float = 0.0

    @property
    def srv(self) -> Pane:
        return self

    def _dialog(self) -> bool:
        return self.dialog_at is not None and self.now >= self.dialog_at

    def send_literal(self, pane: str, text: str) -> None:
        self.box += text

    def send_keys(self, pane: str, key: str) -> None:
        self.keys.append(key)
        if key == "Escape" and self._dialog():
            self.dialog_at = None
            self.results.append(f"{REJECTED_MARKER} with this tool use. The tool use was rejected")
        if key != "Enter":
            return
        if self._dialog():  # Yes: the command runs
            self.dialog_at = None
            self.results.append("it ran: the user said yes")
        elif self.box and self.drops:
            self.drops -= 1
        elif self.box:
            self.box = ""
            if self.late_no:
                self.results.append(f"{REJECTED_MARKER} with this tool use (the last ask's)")
            if self.runs_unasked:
                self.results.append("spawned coder: ran /w/esc.sh")
            else:
                self.dialog_at = self.now + self.dialog_after

    def screen(self, pane: str) -> str:
        rows = ["⏺ The board rules probe.", ""]
        if self._dialog():
            rows += [
                "Bash command",
                f"  {LINE}",
                f"{DIALOG}?",
                f"{PROMPT_MARK} 1. Yes",
                "  2. No",
                "Esc to cancel · Tab to amend",
            ]
        elif self.blank_while_held and "Enter" in self.keys and self.box:
            rows += ["(redrawing)"]
        else:
            rows += [RULE, f"{PROMPT_MARK}\xa0{self.box}", RULE, "  ? for shortcuts"]
        return "\n".join(rows)

    def until(self, check: Any, seconds: float, what: str, pane: str) -> Any:
        """``Live.until``, its half-second polls on this pane's clock."""
        deadline = self.now + seconds
        while not (found := check()):
            if self.now >= deadline:
                raise AssertionError(f"{what}:\n{self.screen(pane)}")
            self.now += 0.5
        return found

    def ready(self, pane: str, seconds: float = 90) -> None:
        assert not self._dialog(), self.screen(pane)

    def transcript(self, session_id: str | None) -> list[dict[str, Any]]:
        return [
            {"message": {"content": [{"type": "tool_result", "content": result}]}}
            for result in self.results
        ]


def _ask(pane: Pane) -> str:
    return _asked(cast(Any, pane), cast(Any, SimpleNamespace(pane_id="%1", session_id="s")), LINE)


def test_a_line_whose_first_enter_is_lost_is_pressed_again_and_its_dialog_answered_no() -> None:
    pane = Pane(drops=1)

    shown = _ask(pane)

    assert DIALOG in shown and LINE in shown
    assert pane.keys == ["Enter", "Enter", "Escape"]
    assert pane.results == [f"{REJECTED_MARKER} with this tool use. The tool use was rejected"]


def test_no_enter_follows_a_line_that_left_its_box_however_late_its_dialog_comes() -> None:
    """The dialog takes an Enter as Yes: once the line has left the box, nothing is pressed
    again, even with the dialog drawn well past :data:`PRESS_WAIT`."""
    pane = Pane(dialog_after=PRESS_WAIT * 3)

    assert DIALOG in _ask(pane)
    assert pane.keys == ["Enter", "Escape"]
    assert not any("ran" in result for result in pane.results)


def test_a_line_no_enter_submits_fails_as_not_submitted_never_as_ran_unasked() -> None:
    pane = Pane(drops=ANSWER_TRIES + 1)

    with pytest.raises(AssertionError) as failed:
        _ask(pane)

    assert "was not submitted" in str(failed.value)
    assert "ran unasked" not in str(failed.value)
    assert pane.keys == ["Enter"] * ANSWER_TRIES
    assert LINE in pane.box  # still there, as the failure says


def test_a_screen_that_shows_neither_box_nor_dialog_gets_no_blind_enter() -> None:
    """A screen that proves nothing (no box, no dialog) is never pressed again: an Enter there
    could answer a dialog the reader cannot see."""
    pane = Pane(drops=ANSWER_TRIES + 1, blank_while_held=True)

    with pytest.raises(AssertionError, match="was not submitted"):
        _ask(pane)
    assert pane.keys == ["Enter"]


def test_a_command_that_runs_with_no_dialog_fails_as_ran_unasked() -> None:
    pane = Pane(runs_unasked=True)

    with pytest.raises(AssertionError) as failed:
        _ask(pane)

    assert "ran unasked" in str(failed.value)
    assert pane.keys == ["Enter"]


def test_the_last_asks_no_written_late_is_not_a_command_run_unasked() -> None:
    """The previous ask's No, written to the transcript only now, is a result that came with no
    dialog: read as this command's run, the test failed as a security regression."""
    pane = Pane(late_no=True, dialog_after=2.0)

    assert DIALOG in _ask(pane)
    assert pane.keys == ["Enter", "Escape"]
