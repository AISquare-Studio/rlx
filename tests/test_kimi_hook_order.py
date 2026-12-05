"""#117 (2): Kimi Code's hooks land out of order, and its row's state follows its turns.

Kimi Code 2.9.0 fires ``PermissionRequest`` and ``PermissionResult`` fire-and-forget, each as its
own process, and ``Interrupt`` too: a ``PermissionResult`` (``tool_done``, which writes
``working``) could land after its own turn's ``Stop`` or ``Interrupt`` (``waiting``). Measured
on #854's native run: an approval refused with Esc while Kimi Code was at rest left the row
``working`` for good ("idle after the refusal"). Every one of those hooks carries its turn's
number (``turn_id``, 0 first), so the state follows the turns
(``capabilities.orders_its_turns``): a turn's end is recorded before it writes ``waiting``, and a
``tool_done`` or an ``attention`` of a turn already over changes nothing.

Each test drives 2.9.0's own payloads (``tests/fixtures/agent_events/kimi.json``) through
``agent_events.handle``; Claude Code and Codex are as they were.
"""

from __future__ import annotations

import dataclasses
import threading
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter
from aisquare.core.store import store_session
from aisquare.services import agent_events
from tests.test_kimi_code_adapter import KIMI, SESSION, _payload, board  # noqa: F401 - fixture


def _state(home: Path) -> str | None:
    with store_session() as store:
        session = store.get_session(agent_events.session_key(KIMI, home, SESSION))
    return session.state if session is not None else None


def _hook(board: Path, home: Path, event: str, turn: int | None = None, **extra: Any) -> None:  # noqa: F811
    changes: dict[str, Any] = {"session_id": SESSION, **extra}
    if turn is not None:
        changes["turn_id"] = turn
    agent_events.handle(KIMI, _payload(event, board, **changes), home)


def _asked(board: Path, home: Path, turn: int = 0) -> None:  # noqa: F811
    """A session at work on turn ``turn``, an approval of its open."""
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _hook(board, home, "PermissionRequest", turn)
    assert _state(home) == "attention"


def _ended(board: Path, home: Path, end: str, turn: int = 0) -> None:  # noqa: F811
    if end == "Stop":
        _hook(board, home, "Stop", turn, transcript_path=None)
    else:
        _hook(board, home, "Interrupt", turn)
    assert _state(home) == "waiting"


@pytest.mark.parametrize("end", ["Stop", "Interrupt"])
@pytest.mark.parametrize("decision", ["rejected", "approved"])
def test_a_permission_result_after_its_turns_end_leaves_the_row_waiting(
    board: Path,  # noqa: F811
    end: str,
    decision: str,
) -> None:
    """The measured race: the approval answered (Esc refuses it), the turn over, and its
    ``PermissionResult`` landing last. The row stays ``waiting``; it read ``working`` for good."""
    home = board / "k"
    _asked(board, home)
    _ended(board, home, end)
    _hook(board, home, "PermissionResult", 0, decision=decision)
    assert _state(home) == "waiting"


def test_a_permission_result_in_its_turn_is_working_until_the_turn_ends(
    board: Path,  # noqa: F811
) -> None:
    """In order, as before: the answer lands while the turn runs (``working``), then its end."""
    home = board / "k"
    _asked(board, home)
    _hook(board, home, "PermissionResult", 0, decision="approved")
    assert _state(home) == "working"
    _ended(board, home, "Stop")


def test_the_next_turns_hooks_are_its_own_and_set_its_state(board: Path) -> None:  # noqa: F811
    """A later turn's approval and answer set the state as ever: only a turn that is over is."""
    home = board / "k"
    _asked(board, home)
    _ended(board, home, "Stop")
    _hook(board, home, "UserPromptSubmit")
    _hook(board, home, "PermissionRequest", 1)
    assert _state(home) == "attention"
    _hook(board, home, "PermissionResult", 1, decision="approved")
    assert _state(home) == "working"


def test_a_permission_request_of_a_turn_already_over_raises_no_attention(
    board: Path,  # noqa: F811
) -> None:
    """Fired the same way: a request landing after its own turn's end shows no dialog that is
    up, and the row stays ``waiting``."""
    home = board / "k"
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _ended(board, home, "Interrupt")
    _hook(board, home, "PermissionRequest", 0)
    assert _state(home) == "waiting"


def test_a_resumed_session_numbers_its_turns_afresh(board: Path) -> None:  # noqa: F811
    """Its start forgets the turns that ended: a resumed session's first turn is working when
    its answer lands, whatever number the turns before reached."""
    home = board / "k"
    _asked(board, home, turn=3)
    _ended(board, home, "Stop", turn=3)
    _hook(board, home, "SessionStart", source="resume")
    _hook(board, home, "UserPromptSubmit")
    _hook(board, home, "PermissionResult", 0, decision="approved")
    assert _state(home) == "working"


def test_a_turn_id_that_is_no_number_orders_nothing(board: Path) -> None:  # noqa: F811
    """A hook whose turn is not a number (none, or another shape) is taken as before."""
    home = board / "k"
    _asked(board, home)
    _ended(board, home, "Stop")
    _hook(board, home, "PermissionResult", None, turn_id="not-a-number")
    assert _state(home) == "working"


def test_an_end_and_a_late_answer_at_once_always_leave_it_waiting(
    board: Path,  # noqa: F811
) -> None:
    """The two hooks at the same moment, as Kimi Code's processes run, many times: the check
    and the write are one write transaction, the end's record another, so whichever lands
    first, the turn ends ``waiting``."""
    home = board / "k"
    _hook(board, home, "SessionStart")
    for turn in range(12):
        _hook(board, home, "UserPromptSubmit")
        _hook(board, home, "PermissionRequest", turn)
        start = threading.Barrier(2)
        failures: list[BaseException] = []

        def run(
            event: str, current: int, start: threading.Barrier, failures: list[BaseException]
        ) -> None:
            start.wait()
            try:
                if event == "Interrupt":
                    _hook(board, home, "Interrupt", current)
                else:
                    _hook(board, home, "PermissionResult", current, decision="rejected")
            except BaseException as exc:  # pragma: no cover - reported below
                failures.append(exc)

        threads = [
            threading.Thread(target=run, args=(event, turn, start, failures))
            for event in ("Interrupt", "Result")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert not failures, failures
        assert _state(home) == "waiting", f"turn {turn}"


# --- as before: every other agent, and the knock-out ---------------------------------------


def test_only_kimi_code_orders_its_turns() -> None:
    """Claude Code's and Codex's hooks are taken as they come (Codex's ``turn-1`` is no
    number): the ordering is Kimi Code's alone."""
    assert KIMI.capabilities.orders_its_turns
    for other in ("claude-code", "codex"):
        adapter = get_adapter(other)
        assert not adapter.capabilities.orders_its_turns
        assert agent_events._turn_number(adapter, "1") is None
    assert agent_events._turn_number(KIMI, "turn-1") is None
    assert agent_events._turn_number(KIMI, "-1") is None
    assert agent_events._turn_number(KIMI, "2") == 2


def test_knocked_out_a_late_permission_result_leaves_the_row_working(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without ``orders_its_turns``: the measured bug, the row ``working`` while Kimi Code
    waits at its prompt."""
    home = board / "k"
    plain = dataclasses.replace(KIMI.capabilities, orders_its_turns=False)
    monkeypatch.setattr(type(KIMI), "capabilities", plain)
    _asked(board, home)
    _ended(board, home, "Interrupt")
    _hook(board, home, "PermissionResult", 0, decision="rejected")
    assert _state(home) == "working"
