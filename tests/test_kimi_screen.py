"""Kimi Code's screen, read (KB3, #112): over the screens measured on 2.9.0
(``tests/fixtures/agent_screens/kimi.json``, by ``tests/capture_kimi_screens.py``).

``tests/test_adapter_contract.py`` holds every adapter's dialogs, prompts and ready screens to
its fixture; here the rest of what a Kimi pane shows: a turn running (moon or Braille spinner,
a retry, a line sent into it) apart from one done (``Worked for …``), its empty prompt apart
from a draft and its command menu, the spinner's words read only above its box, and the
forced upgrade, which holds a spawn's prompt and a ``tell`` (its Enter installs) and reads in
``fleet ls`` as a dialog of its own, as Codex's dialogs do.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from aisquare.core.agent_adapters import get_adapter, kimi_screen
from aisquare.models import FleetAgent
from aisquare.services import fleet as fleet_service

SCREENS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "agent_screens" / "kimi.json").read_text("utf-8")
)
DIALOGS = {shown["what"]: shown for shown in SCREENS["dialogs"]}
OTHERS = {shown["what"]: shown for shown in SCREENS["not_dialogs"]}
UPGRADE = DIALOGS[
    "the forced upgrade before its start, its update check failing, Skip counting down"
]
TRUST = DIALOGS["its folder-trust question, in a person's terminal (no KIMI_CODE_TRUST_WORKSPACE)"]
APPROVAL = DIALOGS["its approval panel for a command (Always Ask)"]
DONE = OTHERS["the turn done: Worked for … · done …"]
WAITING = OTHERS["a turn waiting for the model's first word, 1s in (moon spinner, a tip)"]


def _installing(rows: list[str]) -> list[str]:
    """The forced upgrade where its update check found a release (the network up): its first
    option ``Install update now (<v>)``, chosen, and no error (2.9.0's ``renderLines``)."""
    shown = [row for row in rows if not row.startswith("Failed to check")]
    return [
        "❯ Install update now (2.10.0)" if row == "❯ Retry update" else row  # noqa: RUF001
        for row in shown
    ]


@pytest.mark.parametrize("what", sorted(OTHERS))
def test_a_screen_with_no_dialog_reads_its_prompt_and_its_turn_as_marked(what: str) -> None:
    """Every turn running reads ``working`` (its prompt's box still drawn and empty, as
    Codex's composer is); every finished turn, failure, refusal and signed-out prompt reads
    idle and not working; a draft and a command menu read neither."""
    shown = OTHERS[what]
    working = shown.get("working", False)
    assert kimi_screen.working_on_screen(shown["rows"]) is working
    assert kimi_screen.idle_on_screen(shown["rows"]) is (working or shown.get("ready", False))
    assert kimi_screen.dialog_on_screen(shown["rows"]) is None


@pytest.mark.parametrize("what", sorted(DIALOGS))
def test_a_dialog_of_its_own_is_neither_its_prompt_nor_a_turn(what: str) -> None:
    rows = DIALOGS[what]["rows"]
    assert not kimi_screen.idle_on_screen(rows)
    assert not kimi_screen.working_on_screen(rows)
    assert kimi_screen.SCREEN.modal(rows) == DIALOGS[what]["words"]


def test_a_spinner_counts_only_right_above_its_box() -> None:
    """The transcript may hold a spinner's shape (an answer quoting one): a finished turn with
    such a row above its last answer is not running; the same row where the spinner is drawn,
    just above the box, is."""
    rows = list(DONE["rows"])
    done = next(i for i, row in enumerate(rows) if row.strip().startswith("Worked for"))
    quoted = [*rows[:done], "  🌓 · Tip: a quoted spinner", "", *rows[done:]]
    assert not kimi_screen.working_on_screen(quoted)
    spinning = [*rows[:done], "  🌓 · Tip: a running turn", *rows[done + 1 :]]
    assert kimi_screen.working_on_screen(spinning)


def test_the_approval_panel_is_a_chooser_whose_yes_is_approve_once_and_whose_no_is_esc() -> None:
    prompt = kimi_screen.screen_prompt(APPROVAL["rows"])
    assert prompt is not None
    assert (prompt.shape, prompt.yes_key, prompt.no_key) == ("chooser", "1", "Escape")
    assert (
        prompt.question
        == "Run this command? cwd: /work/repo $ sleep 8; touch made.txt native fixture"
    )
    assert "1. Approve once 2. Approve for this session 3. Reject 4. Reject with feedback" in (
        prompt.whole
    )
    redrawn = DIALOGS["its approval panel, Approve for this session chosen"]["rows"]
    assert kimi_screen.screen_prompt(redrawn) == prompt, "the cursor moved, the same prompt"


def test_the_folder_trust_question_is_the_owners_naming_its_yes() -> None:
    prompt = kimi_screen.screen_prompt(TRUST["rows"])
    assert prompt is not None
    assert (prompt.shape, prompt.yes_key, prompt.no_key) == ("trust", None, None)
    assert prompt.yes_option == "Trust and continue"


@pytest.mark.parametrize("installing", [False, True], ids=["check-failed", "release-found"])
def test_the_forced_upgrade_is_a_dialog_no_key_may_answer(installing: bool) -> None:
    """Its Enter installs (``Install update now``) or retries the check: no quick answer, no
    captain's press, its words and its whole the same as its countdown runs."""
    rows = _installing(UPGRADE["rows"]) if installing else UPGRADE["rows"]
    prompt = kimi_screen.screen_prompt(rows)
    assert prompt is not None
    assert (prompt.shape, prompt.yes_key, prompt.no_key) == ("dialog", None, None)
    assert prompt.question.startswith(f"{kimi_screen.UPGRADE_TITLE} This version must be")
    later = DIALOGS["the forced upgrade, seconds later"]["rows"]
    if not installing:
        assert kimi_screen.screen_prompt(later) == prompt, "Skip (10s) and Skip (2s) read alike"


def _pane(rows: list[str]) -> Mock:
    pane = Mock()
    pane.screen.return_value = rows
    pane.captured.return_value = rows
    return pane


@pytest.mark.parametrize("installing", [False, True], ids=["check-failed", "release-found"])
def test_the_forced_upgrade_holds_a_spawns_prompt_and_a_tell(installing: bool) -> None:
    """A dialog before its start where an Enter answers for the human
    (``AgentScreen.start_dialog_mark``): its last row, ``Skip for this run (Ns)``. Before, a
    spawn's first prompt was typed into it once its process ran, the prompt's Enter
    confirming ``Install update now``. Its folder-trust question holds them too; its prompt,
    a turn and its approval panel do not."""
    adapter = get_adapter("kimi")
    rows = _installing(UPGRADE["rows"]) if installing else UPGRADE["rows"]
    assert rows[-1].strip().startswith(kimi_screen.SKIP_UPGRADE)
    assert fleet_service._at_a_start_dialog(_pane(rows), adapter)
    assert fleet_service._at_a_start_dialog(_pane(TRUST["rows"]), adapter)
    for shown in (DONE, WAITING, APPROVAL):
        assert not fleet_service._at_a_start_dialog(_pane(shown["rows"]), adapter), shown["what"]


def _row() -> FleetAgent:
    return FleetAgent(
        id="agt-1", project_id="prj", label="coder-1", role="coder", pane_id="%1",
        cwd=Path("/work/repo"), agent="kimi", created_at=datetime.now(UTC),
    )  # fmt: skip


def test_a_kimi_held_before_its_start_reads_at_its_dialog_not_waiting() -> None:
    """``fleet ls``'s word on a Kimi whose session has not spoken yet (``_start_dialog``): at
    the forced upgrade, a dialog of its own with its words; at its folder-trust question,
    Claude Code's and Codex's detail for it; at its prompt, nothing. Before, each read a
    healthy ``waiting``, a prompt for ``fleet tell`` and the manager's nudge."""
    row = _row()
    upgrade = fleet_service._start_dialog(row, _pane(UPGRADE["rows"]))
    assert upgrade == f"{fleet_service.AT_A_DIALOG}: {UPGRADE['words']}"
    trust = fleet_service._start_dialog(row, _pane(TRUST["rows"]))
    assert trust == fleet_service.trust_prompt_detail(row.cwd)
    assert fleet_service._start_dialog(row, _pane(DONE["rows"])) is None
