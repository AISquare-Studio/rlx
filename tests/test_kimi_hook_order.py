"""#117 (2): Kimi Code's hooks land out of order, and its row's state follows its turns.

Kimi Code 2.9.0 fires ``PermissionRequest`` and ``PermissionResult`` fire-and-forget, each as its
own process, and ``Interrupt`` too: a ``PermissionResult`` (``tool_done``, which writes
``working``) could land after its own turn's ``Stop`` (``waiting``). Measured on #854's native
run: an approval refused with Esc while Kimi Code was at rest left the row ``working`` for good
("idle after the refusal"). Those hooks carry their turn's number (``turn_id``, 0 first), so the
state follows the turns (``capabilities.orders_its_turns``): a turn's end is recorded before it
writes ``waiting``, and a ``tool_done`` or an ``attention`` of a turn already over changes
nothing.

Kimi Code numbers each agent's turns apart, and a subagent's hooks come under the session's id
(the tester's B1 on #856: a subagent's approval, its own turn 0, read as a turn already over and
was dropped). So only the session's own agent's turns are ordered, by hooks that say they are
its (``AgentEvent.own_turn``): an approval naming ``agent_id`` ``main``, a ``Stop`` of
``agents/main``'s journal. An ``Interrupt`` names no agent and a ``StopFailure`` nothing at all:
each ends the turn the session's own journal says it ended (#1040), and none without one.

Each test drives 2.9.0's own payloads (``tests/fixtures/agent_events/kimi.json``) through
``agent_events.handle``; Claude Code and Codex are as they were.
"""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.types import AgentAdapter, AgentEvent
from aisquare.core.store import ContextStore, SqliteStore, store_session
from aisquare.services import agent_events
from aisquare.services import team as team_service
from tests.test_kimi_code_adapter import KIMI, SESSION, _payload, board  # noqa: F401 - fixture

SUBAGENT = "agent-0"
ASKED = "Running: rm -rf /repo/canary"


def _state(home: Path) -> str | None:
    with store_session() as store:
        session = store.get_session(agent_events.session_key(KIMI, home, SESSION))
    return session.state if session is not None else None


def _feed(home: Path) -> list[str]:
    """The board's ``attention`` lines for the session, oldest first."""
    with store_session() as store:
        session = store.get_session(agent_events.session_key(KIMI, home, SESSION))
        assert session is not None
        events = store.recent_events(session.project_id, limit=50)
    return [e.text for e in sorted(events, key=lambda e: e.seq) if e.kind == "attention"]


def _journal(home: Path, agent: str = "main") -> str:
    """An agent's wire journal, as its ``Stop`` names it: ``<session>/agents/<agent>/``."""
    return str(home / SESSION / "agents" / agent / "wire.jsonl")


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


def _stop(board: Path, home: Path, turn: int = 0, agent: str = "main") -> None:  # noqa: F811
    _hook(board, home, "Stop", turn, transcript_path=_journal(home, agent))


def _ended(board: Path, home: Path, turn: int = 0) -> None:  # noqa: F811
    """The session's own turn ``turn`` over: its ``Stop``."""
    _stop(board, home, turn)
    assert _state(home) == "waiting"


@pytest.mark.parametrize("decision", ["rejected", "approved"])
def test_a_permission_result_after_its_turns_end_leaves_the_row_waiting(
    board: Path,  # noqa: F811
    decision: str,
) -> None:
    """The measured race: the approval answered (Esc refuses it), the turn over, and its
    ``PermissionResult`` landing last. The row stays ``waiting``; it read ``working`` for good."""
    home = board / "k"
    _asked(board, home)
    _ended(board, home)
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
    _ended(board, home)


def test_the_next_turns_hooks_are_its_own_and_set_its_state(board: Path) -> None:  # noqa: F811
    """A later turn's approval and answer set the state as ever: only a turn that is over is."""
    home = board / "k"
    _asked(board, home)
    _ended(board, home)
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
    _ended(board, home)
    _hook(board, home, "PermissionRequest", 0)
    assert _state(home) == "waiting"


def test_a_resumed_session_goes_on_counting_and_its_old_turns_stay_over(
    board: Path,  # noqa: F811
) -> None:
    """S1 on #856: Kimi Code 2.9.0 replays its turn count from the session's journal and goes
    on from it (measured: turns 0 and 1, then 2 and 3 after the resume). So the turns that
    ended stay over: the old process's late result, landing after the resumed start, leaves
    the row at rest (forgotten at the start, it read ``working``), and the resumed turns,
    numbered on, set the state as ever."""
    home = board / "k"
    _asked(board, home, turn=3)
    _ended(board, home, turn=3)
    _hook(board, home, "SessionStart", source="resume")
    assert _state(home) == "waiting"
    _hook(board, home, "PermissionResult", 3, decision="rejected")
    assert _state(home) == "waiting"
    _hook(board, home, "UserPromptSubmit")
    _hook(board, home, "PermissionRequest", 4)
    assert _state(home) == "attention"
    _hook(board, home, "PermissionResult", 4, decision="approved")
    assert _state(home) == "working"


def test_a_turn_id_that_is_no_number_orders_nothing(board: Path) -> None:  # noqa: F811
    """A hook whose turn is not a number (none, or another shape) is taken as before."""
    home = board / "k"
    _asked(board, home)
    _ended(board, home)
    _hook(board, home, "PermissionResult", None, turn_id="not-a-number")
    assert _state(home) == "working"


# --- its subagents: each numbers its turns afresh, under the session's id (B1 on #856) -------


def test_a_subagents_approval_after_the_sessions_turn_ended_reads_attention_with_its_line(
    board: Path,  # noqa: F811
) -> None:
    """The tester's B1, in 2.9.0's payloads: the kickoff turn (0) over, the next turn's
    subagent asks, under the session's id with ``agent_id`` ``agent-0`` and its own turn 0.
    It read as a turn already over: the row stayed ``working`` and the board said nothing.
    Now it reads ``attention`` with its line, and its answer sets the row ``working`` again."""
    home = board / "k"
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _ended(board, home, turn=0)
    _hook(board, home, "UserPromptSubmit")
    assert _state(home) == "working"
    _hook(board, home, "PermissionRequest", 0, agent_id=SUBAGENT, action=ASKED)
    assert _state(home) == "attention"
    assert _feed(home)[-1:] == [f"Kimi Code asks for approval: {ASKED}"]
    _hook(board, home, "PermissionResult", 0, agent_id=SUBAGENT, decision="approved")
    assert _state(home) == "working"


def test_a_subagents_stop_numbered_past_the_sessions_turn_ends_none_of_its_turns(
    board: Path,  # noqa: F811
) -> None:
    """A subagent's ``Stop`` names no ``agent_id``, and its number is its own count (a subagent
    resumed runs turn 4 while the session is on its turn 1). It ends no turn of the session's:
    the session's own approval of turn 1 after it reads ``attention`` (recorded, it was
    dropped as a turn already over), and its answer ``working``."""
    home = board / "k"
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _ended(board, home, turn=0)
    _hook(board, home, "UserPromptSubmit")
    _stop(board, home, turn=4, agent=SUBAGENT)
    _hook(board, home, "PermissionRequest", 1, action=ASKED)
    assert _state(home) == "attention"
    assert _feed(home)[-1:] == [f"Kimi Code asks for approval: {ASKED}"]
    _hook(board, home, "PermissionResult", 1, decision="approved")
    assert _state(home) == "working"


def test_an_interrupt_names_no_agent_and_ends_none_of_the_sessions_turns(
    board: Path,  # noqa: F811
) -> None:
    """An ``Interrupt`` carries a turn number and no agent, the session's own and a subagent's
    alike (2.9.0's ``notifyTurnEnded``): one numbered past the session's turn (a subagent's,
    cut short) ends none of its turns, and the session's own approval after it reads
    ``attention``."""
    home = board / "k"
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _ended(board, home, turn=0)
    _hook(board, home, "UserPromptSubmit")
    _hook(board, home, "Interrupt", 3)
    _hook(board, home, "PermissionRequest", 1, action=ASKED)
    assert _state(home) == "attention"


def test_the_sessions_stop_answered_from_the_cache_still_ends_its_turn(
    board: Path,  # noqa: F811
) -> None:
    """A subagent's ``Stop`` and the session's own of the same number share the redelivery key
    (the session's id and the number): whichever lands second is answered from the cache, not
    handled. The session's own end is recorded all the same, before that check, so its late
    result still finds the turn over."""
    home = board / "k"
    _asked(board, home, turn=0)
    _stop(board, home, turn=0, agent=SUBAGENT)
    _stop(board, home, turn=0)
    _hook(board, home, "PermissionResult", 0, decision="rejected")
    assert _state(home) == "waiting"


@pytest.mark.parametrize(
    ("event", "changes", "own"),
    [
        ("PermissionRequest", {}, True),
        ("PermissionRequest", {"agent_id": SUBAGENT}, False),
        ("PermissionRequest", {"agent_id": None}, False),
        ("PermissionResult", {}, True),
        ("PermissionResult", {"agent_id": SUBAGENT}, False),
        ("Stop", {}, True),
        ("Stop", {"transcript_path": "/s/session_1/agents/agent-0/wire.jsonl"}, False),
        ("Stop", {"transcript_path": "C:\\k\\session_1\\agents\\main\\wire.jsonl"}, True),
        ("Stop", {"transcript_path": None}, False),
        ("Interrupt", {}, False),
        ("UserPromptSubmit", {}, False),
    ],
)
def test_kimi_says_whose_turn_each_hook_is(
    tmp_path: Path, event: str, changes: dict[str, Any], own: bool
) -> None:
    """``own_turn`` off each 2.9.0 payload: an approval by its ``agent_id``, a ``Stop`` by its
    journal's folder (``agents/main``, on Windows too), and an ``Interrupt``, which names
    neither, no one's."""
    decoded = KIMI.decode_event(_payload(event, tmp_path, **changes))
    assert decoded is not None
    assert decoded.own_turn is own


# --- the check and the write, one transaction (S2 on #856) --------------------------------


@contextmanager
def _answer_held_at_its_check(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[threading.Event, threading.Event]]:
    """``tool_done`` held between its check (``_turn_over`` with its store, in its transaction)
    and its write: the first event yielded is set once it has checked, and it goes on once the
    second is."""
    checked, go_on = threading.Event(), threading.Event()
    real = agent_events._turn_over

    def held(
        adapter: AgentAdapter,
        session_id: str,
        event: AgentEvent,
        *,
        store: ContextStore | None = None,
    ) -> bool:
        over = real(adapter, session_id, event, store=store)
        if store is not None:
            checked.set()
            assert go_on.wait(30), "never let go on"
        return over

    monkeypatch.setattr(agent_events, "_turn_over", held)
    yield checked, go_on


def _late_answer_as_its_turn_ends(board: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> str:  # noqa: F811
    """The answer reads its turn running, and is held there; its turn's ``Stop`` runs meanwhile,
    then the answer goes on. The row's state after both."""
    monkeypatch.setenv("AISQUARE_DB_BUSY_MS", "30000")
    _asked(board, home)
    failures: list[BaseException] = []

    def run(hook: Any) -> None:
        try:
            hook()
        except BaseException as exc:  # pragma: no cover - reported below
            failures.append(exc)

    with _answer_held_at_its_check(monkeypatch) as (checked, go_on):
        answer = threading.Thread(
            target=run,
            args=(lambda: _hook(board, home, "PermissionResult", 0, decision="rejected"),),
        )
        answer.start()
        assert checked.wait(30), f"the answer never read its turn: {failures}"
        end = threading.Thread(target=run, args=(lambda: _stop(board, home),))
        end.start()
        # Held in its transaction, the answer holds the store's write lock: the end's record
        # waits for it. Without the transaction the end runs through here, `waiting` written.
        end.join(2)
        go_on.set()
        answer.join(30)
        end.join(30)
    assert not failures, failures
    return str(_state(home))


def test_an_end_while_a_late_answer_is_between_its_check_and_its_write_leaves_it_waiting(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S2 on #856, forced: the answer has read its turn as running and not yet written
    ``working`` when the turn's ``Stop`` runs. Its check and write are one write transaction
    (``BEGIN IMMEDIATE``) and the end's record is another, so the end waits for the answer's
    write and then writes ``waiting``: the row ends ``waiting``."""
    assert _late_answer_as_its_turn_ends(board, board / "k", monkeypatch) == "waiting"


def test_knocked_out_without_the_transaction_the_held_answer_leaves_it_working(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same, with :meth:`ContextStore.transaction` opening none: the end runs through while
    the answer is held, and the answer's ``working`` lands last."""

    @contextmanager
    def none(_store: Any) -> Iterator[None]:
        yield

    monkeypatch.setattr(SqliteStore, "transaction", none)
    assert _late_answer_as_its_turn_ends(board, board / "k", monkeypatch) == "working"


# --- as before: every other agent, and the knock-out ---------------------------------------


def test_only_kimi_code_orders_its_turns() -> None:
    """Claude Code's and Codex's hooks are taken as they come (Codex's ``turn-1`` is no
    number): the ordering is Kimi Code's alone, and only of a hook of its session's own agent."""
    assert KIMI.capabilities.orders_its_turns

    def ordered(adapter: AgentAdapter, turn: str, own: bool = True) -> int | None:
        event = AgentEvent("tool_done", SESSION, turn_id=turn, own_turn=own)
        return agent_events._ordered_turn(adapter, event)

    for other in ("claude-code", "codex"):
        assert not get_adapter(other).capabilities.orders_its_turns
        assert ordered(get_adapter(other), "1") is None
    assert ordered(KIMI, "turn-1") is None
    assert ordered(KIMI, "-1") is None
    assert ordered(KIMI, "2") == 2
    assert ordered(KIMI, "2", own=False) is None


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
    _ended(board, home)
    _hook(board, home, "PermissionResult", 0, decision="rejected")
    assert _state(home) == "working"


# --- a subagent's late hook after the session's own turn ended (ci.yml 50996600539) ----------
#
# The red Kimi Code 2.9.0 job's hook log, the session's turn 1 asking a subagent to run a command:
# the subagent's PermissionRequest (agent-0, its turn 0), refused; then, side by side, the
# session's Stop (main, turn 1) from 50.336 to 51.422 and the subagent's PermissionResult
# (agent-0, turn 0, rejected) from 50.418 to 51.536. The result landed last and wrote `working`:
# a subagent's hook is no turn of the session's, so it was never read as over.


def _second_turn_with_a_subagent_asking(board: Path, home: Path) -> None:  # noqa: F811
    """The job's turns: the kickoff (0) over, the next turn's subagent asking."""
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _ended(board, home, turn=0)
    _hook(board, home, "UserPromptSubmit")
    _hook(board, home, "PermissionRequest", 0, agent_id=SUBAGENT, action=ASKED)
    assert _state(home) == "attention"
    assert _feed(home)[-1:] == [f"Kimi Code asks for approval: {ASKED}"]


@pytest.mark.parametrize("decision", ["rejected", "approved"])
def test_a_subagents_answer_landing_after_the_sessions_stop_leaves_the_row_waiting(
    board: Path,  # noqa: F811
    decision: str,
) -> None:
    """The job's writes in the order they landed: the session's Stop of turn 1, the subagent's
    own Stop, then its answer. The row stays ``waiting``; it read ``working`` for good."""
    home = board / "k"
    _second_turn_with_a_subagent_asking(board, home)
    _ended(board, home, turn=1)
    _stop(board, home, turn=0, agent=SUBAGENT)
    _hook(board, home, "PermissionResult", 0, agent_id=SUBAGENT, decision=decision)
    assert _state(home) == "waiting"


def _the_jobs_interleaving(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    """The job's timeline, forced: the session's Stop begins (its end recorded at once) and is
    held before its ``waiting``; the subagent's answer begins then (50.418, inside the Stop) and
    is held before it reads anything; the Stop ends (51.422), then the answer (51.536). The
    row's state after both."""
    from aisquare.services import hooks as hooks_module

    monkeypatch.setenv("AISQUARE_DB_BUSY_MS", "30000")
    home = board / "k"
    _second_turn_with_a_subagent_asking(board, home)
    stop_in, answer_began, stop_done = threading.Event(), threading.Event(), threading.Event()
    real_stopped = hooks_module.turn_stopped
    real_decode = type(KIMI).decode_event

    def stopped(*args: Any, **kwargs: Any) -> Any:
        stop_in.set()
        assert answer_began.wait(30), "the answer never began"
        return real_stopped(*args, **kwargs)

    def decode(self: AgentAdapter, payload: dict[str, Any]) -> AgentEvent | None:
        if payload.get("hook_event_name") == "PermissionResult":
            answer_began.set()
            assert stop_done.wait(30), "the Stop never ended"
        return real_decode(self, payload)

    monkeypatch.setattr(hooks_module, "turn_stopped", stopped)
    monkeypatch.setattr(type(KIMI), "decode_event", decode)
    failures: list[BaseException] = []

    def run(hook: Any, done: threading.Event | None = None) -> None:
        try:
            hook()
        except BaseException as exc:  # pragma: no cover - reported below
            failures.append(exc)
        finally:
            if done is not None:
                done.set()

    end = threading.Thread(target=run, args=(lambda: _stop(board, home, turn=1), stop_done))
    end.start()
    assert stop_in.wait(30), f"the Stop never reached its write: {failures}"
    answer = threading.Thread(
        target=run,
        args=(
            lambda: _hook(
                board, home, "PermissionResult", 0, agent_id=SUBAGENT, decision="rejected"
            ),
        ),
    )
    answer.start()
    end.join(30)
    answer.join(30)
    assert not end.is_alive() and not answer.is_alive(), "a hook never ended"
    assert not failures, failures
    return str(_state(home))


def test_the_jobs_own_interleaving_leaves_the_row_waiting(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ci.yml 50996600539's Kimi Code job, replayed in its order: the session's Stop of turn 1
    and the subagent's refused answer side by side, the answer ending last. ``waiting``."""
    assert _the_jobs_interleaving(board, monkeypatch) == "waiting"


def test_knocked_out_the_jobs_interleaving_leaves_the_row_working(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same, with the closed own turn never read: the job's failure, ``working``."""
    monkeypatch.setattr(agent_events, "_own_turn_closed", lambda *args, **kwargs: False)
    assert _the_jobs_interleaving(board, monkeypatch) == "working"


def test_a_subagents_answer_while_the_sessions_turn_runs_sets_working_as_before(
    board: Path,  # noqa: F811
) -> None:
    """The session's own turn still open: its subagent's answer sets ``working``, as it always
    did, and the turn's Stop then ``waiting``."""
    home = board / "k"
    _second_turn_with_a_subagent_asking(board, home)
    _hook(board, home, "PermissionResult", 0, agent_id=SUBAGENT, decision="approved")
    assert _state(home) == "working"
    _ended(board, home, turn=1)


def test_a_subagents_late_approval_still_shows_and_its_answer_clears_it_to_waiting(
    board: Path,  # noqa: F811
) -> None:
    """A subagent's approval landing after the session's own turn ended is still shown: an
    approval is never dropped. Its answer then clears the line, to the end's ``waiting``, never
    back to ``working``."""
    home = board / "k"
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _ended(board, home, turn=0)
    _hook(board, home, "UserPromptSubmit")
    _ended(board, home, turn=1)
    _hook(board, home, "PermissionRequest", 0, agent_id=SUBAGENT, action=ASKED)
    assert _state(home) == "attention"
    assert _feed(home)[-1:] == [f"Kimi Code asks for approval: {ASKED}"]
    _hook(board, home, "PermissionResult", 0, agent_id=SUBAGENT, decision="rejected")
    assert _state(home) == "waiting"


def test_the_next_prompt_opens_a_turn_whose_subagents_set_working_again(
    board: Path,  # noqa: F811
) -> None:
    """Only a new turn of the session's own agent opens it again: its prompt. Then its
    subagent's approval and answer set the state as ever."""
    home = board / "k"
    _second_turn_with_a_subagent_asking(board, home)
    _ended(board, home, turn=1)
    _hook(board, home, "PermissionResult", 0, agent_id=SUBAGENT, decision="rejected")
    assert _state(home) == "waiting"
    _hook(board, home, "UserPromptSubmit")
    assert _state(home) == "working"
    _hook(board, home, "PermissionRequest", 1, agent_id=SUBAGENT, action=ASKED)
    assert _state(home) == "attention"
    _hook(board, home, "PermissionResult", 1, agent_id=SUBAGENT, decision="approved")
    assert _state(home) == "working"


def test_claude_code_and_codex_subagents_are_as_before(board: Path) -> None:  # noqa: F811
    """Claude Code and Codex wait for their hooks, which so come in order: no turn of theirs is
    opened or closed, and a subagent's result is never read as late, whatever the record says."""
    with store_session() as store:
        for other in ("claude-code", "codex"):
            adapter = get_adapter(other)
            store.set_meta(agent_events._OWN_TURN_OPEN + "s-" + other, "0")
            late = AgentEvent("tool_done", SESSION, turn_id="0", own_turn=False)
            assert not agent_events._own_turn_closed(adapter, "s-" + other, late, store)
    for other in ("claude-code", "codex"):
        agent_events._open_turn(get_adapter(other), "s2-" + other)
    with store_session() as store:
        assert store.get_meta(agent_events._OWN_TURN_OPEN + "s2-claude-code") is None
        assert store.get_meta(agent_events._OWN_TURN_OPEN + "s2-codex") is None


# --- a turn of the session's own agent that opens with no UserPromptSubmit (review of bc40c1ef1) --
#
# Kimi Code 2.9.0 fires UserPromptSubmit for a prompt of the human's alone. It takes a Stop hook's
# block (rlx's reply that keeps it going on a note that reached it while it worked), a background
# task's end and a scheduled run each as a turn of its own, with no prompt hook: such a turn is
# open all the same, and its subagents' hooks set the state as in any other.

NOTE = "check the migration first"
RECORDED = Path(__file__).parent / "fixtures" / "kimi_wire" / "fleet-draft-wire.jsonl"
"""A recorded Kimi Code 2.9.0 journal: its turn 8 ends at line 154 (``step.end`` at 151, then
``turn.ended``, its count, ``prompt.completed``), and a background command's end opens turn 9
at line 155 (``turn.prompt``, origin ``task``), its first step at 157, with no prompt hook."""


def _open_record(home: Path) -> str | None:
    with store_session() as store:
        key = agent_events.session_key(KIMI, home, SESSION)
        return store.get_meta(agent_events._OWN_TURN_OPEN + key)


def _a_note_reaches_it_while_it_works(board: Path, home: Path) -> None:  # noqa: F811
    """The kickoff over, the next turn at work, and a note to its role on the board (a fleet
    tell to a busy agent is one)."""
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _ended(board, home, turn=0)
    _hook(board, home, "UserPromptSubmit")
    team_service.add_note(NOTE, to_role="coder", cwd=board)


def _its_stop_kept_going(board: Path, home: Path) -> str:  # noqa: F811
    """The session's own Stop of turn 1, rlx's reply: what it prints."""
    stop = _payload("Stop", board, session_id=SESSION, turn_id=1, transcript_path=_journal(home))
    return agent_events.handle(KIMI, stop, home)


def _its_subagent_asks_and_is_answered(board: Path, home: Path) -> str | None:  # noqa: F811
    _hook(board, home, "PermissionRequest", 0, agent_id=SUBAGENT, action=ASKED)
    assert _state(home) == "attention"
    _hook(board, home, "PermissionResult", 0, agent_id=SUBAGENT, decision="approved")
    return _state(home)


def test_a_note_while_it_works_keeps_its_turn_going_and_its_subagents_answer_sets_working(
    board: Path,  # noqa: F811
) -> None:
    """The review's replay: a note reached the coder while it worked, so its Stop's reply keeps
    it going (a turn of Kimi Code's own, with no UserPromptSubmit). The turn is open: its
    subagent's approval answered sets ``working``, and the turn's own Stop then ``waiting``."""
    home = board / "k"
    _a_note_reaches_it_while_it_works(board, home)
    assert NOTE in _its_stop_kept_going(board, home)
    assert _state(home) == "working" and _open_record(home) == "1"
    assert _its_subagent_asks_and_is_answered(board, home) == "working"
    _ended(board, home, turn=2)
    assert _open_record(home) == "0"


def test_knocked_out_a_kept_going_turn_reads_closed_and_its_subagents_answer_waiting(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same, with the Stop's reply opening no turn: the review's finding, ``waiting`` while
    the agent works."""
    home = board / "k"
    _a_note_reaches_it_while_it_works(board, home)
    with monkeypatch.context() as patched:
        patched.setattr(agent_events, "_kept_going", lambda *args, **kwargs: None)
        assert NOTE in _its_stop_kept_going(board, home)
    assert _state(home) == "working" and _open_record(home) == "0"
    assert _its_subagent_asks_and_is_answered(board, home) == "waiting"


def _a_subagents_stop_takes_the_note_first(board: Path, home: Path) -> str:  # noqa: F811
    """The kickoff at work with a subagent asking, a note to its role, then the subagent's own
    Stop of turn 0 landing first: its reply carries the note, cached for the turn's number."""
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _hook(board, home, "PermissionRequest", 0, agent_id=SUBAGENT, action=ASKED)
    team_service.add_note(NOTE, to_role="coder", cwd=board)
    first = _payload(
        "Stop", board, session_id=SESSION, turn_id=0, transcript_path=_journal(home, SUBAGENT)
    )
    reply = agent_events.handle(KIMI, first, home)
    assert NOTE in reply
    return reply


def _its_own_stop(board: Path, home: Path, turn: int) -> str:  # noqa: F811
    own = _payload("Stop", board, session_id=SESSION, turn_id=turn, transcript_path=_journal(home))
    return agent_events.handle(KIMI, own, home)


def test_a_reply_given_first_to_a_subagents_stop_opens_the_sessions_turn_from_the_cache(
    board: Path,  # noqa: F811
) -> None:
    """The session's own Stop of the same number is answered from the cache with that reply,
    so it goes on with the note: its turn is open, and its subagent's answer sets ``working``."""
    home = board / "k"
    reply = _a_subagents_stop_takes_the_note_first(board, home)
    assert _its_own_stop(board, home, 0) == reply
    assert _open_record(home) == "1"
    assert _its_subagent_asks_and_is_answered(board, home) == "working"


def test_knocked_out_the_cached_reply_leaves_its_turn_closed(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same with the cached reply opening no turn: ``waiting`` while it works."""
    home = board / "k"
    reply = _a_subagents_stop_takes_the_note_first(board, home)
    with monkeypatch.context() as patched:
        patched.setattr(agent_events, "_kept_going", lambda *args, **kwargs: None)
        assert _its_own_stop(board, home, 0) == reply
    assert _open_record(home) == "0"
    assert _its_subagent_asks_and_is_answered(board, home) == "waiting"


def test_a_late_redelivery_of_an_older_stop_opens_nothing(board: Path) -> None:  # noqa: F811
    """The kept-going turn ended since (its own Stop, turn 2): the first Stop delivered again
    answers as before, from the cache, and opens no turn, so the end stands."""
    home = board / "k"
    _a_note_reaches_it_while_it_works(board, home)
    reply = _its_stop_kept_going(board, home)
    _ended(board, home, turn=2)
    assert _its_own_stop(board, home, 1) == reply
    assert _open_record(home) == "0" and _state(home) == "waiting"


def _ended_on_the_recording(board: Path, home: Path, written: int) -> list[str]:  # noqa: F811
    """The session's own turn over with :data:`RECORDED`'s first ``written`` lines in its
    journal; the recording's lines, to write more of."""
    lines = RECORDED.read_text(encoding="utf-8").splitlines(keepends=True)
    journal = Path(_journal(home))
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("".join(lines[:written]), encoding="utf-8")
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _ended(board, home, turn=0)
    return lines


def _then_written(home: Path, lines: list[str]) -> None:
    with Path(_journal(home)).open("a", encoding="utf-8") as journal:
        journal.write("".join(lines))


def test_a_background_tasks_turn_opens_with_no_hook_and_its_subagents_answer_sets_working(
    board: Path,  # noqa: F811
) -> None:
    """A background command's end opens a turn after the Stop, with no hook to say so: its
    journal does. Its subagent's answer sets ``working``, and the turn reads open from then."""
    home = board / "k"
    lines = _ended_on_the_recording(board, home, 154)
    assert _open_record(home) == "0"
    _then_written(home, lines[154:157])
    assert _its_subagent_asks_and_is_answered(board, home) == "working"
    assert _open_record(home) == "1"


def test_knocked_out_a_background_tasks_turn_reads_closed(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same with the journal never read: ``waiting`` while the task's turn runs."""
    monkeypatch.setattr(agent_events, "_begun_since_its_end", lambda *args, **kwargs: False)
    home = board / "k"
    lines = _ended_on_the_recording(board, home, 154)
    _then_written(home, lines[154:157])
    assert _its_subagent_asks_and_is_answered(board, home) == "waiting"
    assert _open_record(home) == "0"


def test_the_ended_turns_own_records_after_its_stop_open_no_turn(
    board: Path,  # noqa: F811
) -> None:
    """The Stop read the journal before its turn's last records were written (``turn.ended``,
    its count, ``prompt.completed``): none of them opens a turn, so a subagent's late answer
    leaves the row ``waiting``, as in the job's race."""
    home = board / "k"
    lines = _ended_on_the_recording(board, home, 151)
    _then_written(home, lines[151:154])
    assert _its_subagent_asks_and_is_answered(board, home) == "waiting"
    assert _open_record(home) == "0"


def test_a_journal_that_cannot_be_read_leaves_the_end_standing(
    board: Path,  # noqa: F811
) -> None:
    """No journal where the Stop named it: nothing says a turn began, so the end's state
    stands (the job's race), never ``working`` with no Stop to come."""
    home = board / "k"
    _second_turn_with_a_subagent_asking(board, home)
    _ended(board, home, turn=1)
    with store_session() as store:
        key = agent_events.session_key(KIMI, home, SESSION)
        assert store.get_meta(agent_events._OWN_TURN_ENDED_AT + key) == ""
    _hook(board, home, "PermissionResult", 0, agent_id=SUBAGENT, decision="approved")
    assert _state(home) == "waiting"


def test_a_copy_of_the_ended_turns_stop_after_the_next_prompt_closes_nothing(
    board: Path,  # noqa: F811
) -> None:
    """Only a new end, a higher number, closes the session's own turn: its turn 0's Stop again,
    landing after the next prompt opened turn 1, leaves that turn open, and its subagent's
    answer sets ``working``."""
    home = board / "k"
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _ended(board, home, turn=0)
    _hook(board, home, "UserPromptSubmit")
    assert _open_record(home) == "1"
    _stop(board, home, turn=0)
    assert _open_record(home) == "1"
    assert _its_subagent_asks_and_is_answered(board, home) == "working"


def test_a_session_with_no_record_reads_open_as_before(board: Path) -> None:  # noqa: F811
    """A session no prompt or end was recorded for (one that ran before this record existed,
    resumed at its prompt): nothing says its turn is closed, so its subagent's answer sets
    ``working``, as it always did."""
    home = board / "k"
    _hook(board, home, "SessionStart", source="resume")
    assert _state(home) == "waiting" and _open_record(home) is None
    assert _its_subagent_asks_and_is_answered(board, home) == "working"


# --- a turn that failed or was cut short, and a request held at its write (#1040) ----------------
#
# StopFailure names no turn and no agent, Interrupt no agent: which turn of the session's own agent
# is over, its journal says. In RECORDED: turn 4 cancelled (its records 70 to 79), turn 10 failed
# on a monthly quota (170 to 175).

CUT_SHORT, FAILED = (70, 79), (170, 175)
QUOTA: dict[str, Any] = {
    "error_type": "APIProviderQuotaExhaustedError",
    "error_message": "monthly usage limit",
}


def _at_work(board: Path, home: Path, turn: tuple[int, int], *, agent: str = "main") -> Path:  # noqa: F811
    """A session whose own turn ``turn`` of :data:`RECORDED` runs, its journal where Kimi Code
    keeps it and ending at the turn's prompt, and an approval of ``agent``'s open."""
    journal = home / "sessions" / "wd_repo_1" / SESSION / "agents" / "main" / "wire.jsonl"
    journal.parent.mkdir(parents=True)
    _write(journal, 1, turn[0])
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    _hook(board, home, "PermissionRequest", _number(turn) if agent == "main" else 0, agent_id=agent)
    assert _state(home) == "attention"
    return journal


def _write(journal: Path, first: int, last: int) -> None:
    """Records ``first`` to ``last`` of :data:`RECORDED`, added to ``journal``."""
    lines = RECORDED.read_text(encoding="utf-8").splitlines(keepends=True)
    with journal.open("a", encoding="utf-8") as out:
        out.write("".join(lines[first - 1 : last]))


def _number(turn: tuple[int, int]) -> int:
    return {CUT_SHORT: 4, FAILED: 10}[turn]


def _answered(board: Path, home: Path, turn: tuple[int, int], agent: str) -> str | None:  # noqa: F811
    number = _number(turn) if agent == "main" else 0
    _hook(board, home, "PermissionResult", number, agent_id=agent, decision="approved")
    return _state(home)


@pytest.mark.parametrize("agent", ["main", SUBAGENT])
@pytest.mark.parametrize(
    ("failure", "state"), [(QUOTA, "limited"), ({}, "waiting")], ids=["a quota", "an API error"]
)
def test_a_late_answer_after_a_failed_turn_leaves_its_state(
    board: Path,  # noqa: F811
    agent: str,
    failure: dict[str, Any],
    state: str,
) -> None:
    """The issue's first two rows: the turn failed, then the answer to an earlier approval of it,
    or of its subagent, lands. It read ``working`` for good; what the failure wrote stands."""
    home = board / "k"
    journal = _at_work(board, home, FAILED, agent=agent)
    _write(journal, FAILED[0] + 1, FAILED[1])
    _hook(board, home, "StopFailure", **failure)
    assert _state(home) == state
    assert _answered(board, home, FAILED, agent) == state
    _hook(board, home, "UserPromptSubmit")
    _hook(board, home, "PermissionRequest", 11)
    _hook(board, home, "PermissionResult", 11, decision="approved")
    assert _state(home) == "working", "its next turn sets the state as ever"


@pytest.mark.parametrize("agent", ["main", SUBAGENT])
def test_a_late_answer_after_a_turn_cut_short_leaves_it_waiting(
    board: Path,  # noqa: F811
    agent: str,
) -> None:
    """The same after an Esc: ``Interrupt`` names its turn, and the journal whose it was."""
    home = board / "k"
    journal = _at_work(board, home, CUT_SHORT, agent=agent)
    _write(journal, CUT_SHORT[0] + 1, CUT_SHORT[1])
    _hook(board, home, "Interrupt", 4)
    assert _state(home) == "waiting"
    assert _answered(board, home, CUT_SHORT, agent) == "waiting"


def test_an_end_its_journal_takes_a_moment_to_write_is_found(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hook starts beside the journal's own write: the end is there at its third look."""
    home = board / "k"
    journal = _at_work(board, home, FAILED)
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            _write(journal, FAILED[0] + 1, FAILED[1])

    monkeypatch.setattr(agent_events, "_sleep", sleep)
    _hook(board, home, "StopFailure", **QUOTA)
    assert len(slept) == 2
    assert _answered(board, home, FAILED, "main") == "limited"


@pytest.mark.parametrize("event", ["StopFailure", "Interrupt"])
def test_a_subagents_end_ends_no_turn_of_the_sessions(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    event: str,
) -> None:
    """A subagent fails, or is cut short, while the session's own turn runs on: its journal says
    so, and the session's own approval and answer set the state as ever. The look is bounded."""
    home = board / "k"
    _at_work(board, home, FAILED)
    slept: list[float] = []
    monkeypatch.setattr(agent_events, "_sleep", slept.append)
    _hook(board, home, event, 10 if event == "Interrupt" else None)
    assert sum(slept) <= 1
    _hook(board, home, "PermissionRequest", 10)
    assert _state(home) == "attention"
    assert _answered(board, home, FAILED, "main") == "working"


def test_an_agent_that_numbers_its_own_failures_is_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """opencode's plugin says whose turn failed: nothing is looked up, and no end is recorded that
    was not before."""
    recorded: list[AgentEvent] = []
    monkeypatch.setattr(agent_events, "_end_turn", lambda _a, _s, event: recorded.append(event))
    monkeypatch.setattr(agent_events, "_dispatch", lambda *_args: None)
    opencode = get_adapter("opencode")
    monkeypatch.setattr(
        type(opencode), "decode_event", lambda _self, payload: AgentEvent(**payload)
    )
    for kind in ("turn_failed", "interrupt", "stop"):
        own = {"kind": kind, "session_id": SESSION, "turn_id": "3", "own_turn": True}
        agent_events.handle(opencode, own, Path("/nowhere"))
    assert [event.kind for event in recorded] == ["interrupt", "stop"]


def test_knocked_out_a_failed_turn_goes_back_to_working(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the journal not asked: the issue, ``limited`` and then ``working``."""
    monkeypatch.setattr(agent_events, "_with_its_turn", lambda _adapter, event: event)
    home = board / "k"
    journal = _at_work(board, home, FAILED)
    _write(journal, FAILED[0] + 1, FAILED[1])
    _hook(board, home, "StopFailure", **QUOTA)
    assert _state(home) == "limited"
    assert _answered(board, home, FAILED, "main") == "working"


def _a_request_held_while_its_turn_ends(board: Path, home: Path, mp: pytest.MonkeyPatch) -> str:  # noqa: F811
    """The issue's third row: the request has read its turn running; the turn's ``Stop`` runs
    whole, then the request goes on to its write. The row's state after both."""
    from aisquare.services import hooks as hooks_module

    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    real = hooks_module.needs_attention

    def after_the_stop(*args: Any, **kwargs: Any) -> None:
        _ended(board, home)
        real(*args, **kwargs)

    mp.setattr(hooks_module, "needs_attention", after_the_stop)
    _hook(board, home, "PermissionRequest", 0)
    return str(_state(home))


def test_a_request_held_past_its_turns_end_raises_no_attention(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = board / "k"
    assert _a_request_held_while_its_turn_ends(board, home, monkeypatch) == "waiting"
    assert _feed(home) == [], "and the board says nothing of it"


def test_knocked_out_a_request_checked_once_leaves_the_row_needing_you(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With nothing asked at the write, as it was: ``attention`` for an agent at its prompt."""
    real = team_service.hook_notification

    def unasked(*args: Any, **kwargs: Any) -> None:
        kwargs["over"] = None
        real(*args, **kwargs)

    monkeypatch.setattr(team_service, "hook_notification", unasked)
    home = board / "k"
    assert _a_request_held_while_its_turn_ends(board, home, monkeypatch) == "attention"


def test_a_requests_check_and_write_are_one_transaction(
    board: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Asked inside the write's own transaction, so no end can land between the two: the end's
    record is another write transaction, and waits."""
    home = board / "k"
    _hook(board, home, "SessionStart")
    _hook(board, home, "UserPromptSubmit")
    asked: list[int] = []
    real = agent_events._turn_over

    def over(*args: Any, **kwargs: Any) -> bool:
        store = kwargs.get("store")
        if isinstance(store, SqliteStore):
            asked.append(store._transaction_depth)
        return real(*args, **kwargs)

    monkeypatch.setattr(agent_events, "_turn_over", over)
    _hook(board, home, "PermissionRequest", 0)
    assert asked == [1] and _state(home) == "attention"
