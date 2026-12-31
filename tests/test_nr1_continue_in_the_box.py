"""rlx's continue left in an agent's box (NR1): rlx's own line, never a person's draft.

When tmux answers a paste late (``maybe``: a wedged server that ran it), or refuses the Enter
after it (``unsent``), rlx's "The network is back. Continue where you left off." sits in the
agent's input box. Read as a person's draft, it held every later continue back for good, and
the row said to retry a turn rlx had already typed. Now the line rlx typed (any wording it
ever typed, ``netcheck.CONTINUE_TEXTS``) is recognised in the box and sent with an Enter once
the pane answers, never pasted again; if the Enter still cannot go, the board and the row say
to open the agent and press Enter.

Driven for real down the fleet's own path: ``net_back.tick_net_back`` → ``continue_agent`` →
``fleet.quiet_prompt_refusal`` and ``fleet.type_line`` → ``delivery.deliver_typed``, over the
fleet suite's fake tmux, whose panes draw Claude Code's input box, take a paste into it and
send it on Enter (``FakeTmux.draws_box``). The rows are the fleet's own listing
(``fleet.list_agents``) and their needs (``services.needs``). Only tmux and the network check
are stand-ins; nothing looks up a name (``tests/conftest.py::no_real_dns``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core import netcheck
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError, TmuxTimedOut
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import delivery, needs, net_back
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests import test_fleet_service as fleet_suite
from tests.captain_screens import INPUT_BOX, MARK
from tests.one_clock import one_clock
from tests.test_fleet_service import FakeTmux, _board_session

# The fleet suite's fixtures, bound here so pytest finds them for this module's tests.
tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project

OLDER = "Network's back. Carry on from where you stopped."
"""A wording rlx might have typed before today's (none has shipped yet): the tests add it to
``CONTINUE_TEXTS`` as a rewording would."""


@pytest.fixture
def when(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """One clock for the store, the hooks and the tick (:func:`tests.one_clock.one_clock`), a
    step ahead of the real one: the hook's touch of its session and the failure it writes
    after it are the test's stamps, however slow the runner."""
    return one_clock(monkeypatch, datetime.now(UTC) + timedelta(seconds=2))


def _waiting_coder(
    tmux: FakeTmux, project: ProjectInfo, when: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> FleetAgent:
    """``coder-1``: Claude Code at its idle prompt, its turn failed on the network, and the
    pane's Enter starting a turn on what the box holds (its ``UserPromptSubmit``)."""
    tmux.draws_box = True
    agent = fleet_service.spawn(project, "coder", worktree=False).agent
    _board_session(agent, "waiting")
    tmux.set_command(agent.pane_id, "claude")
    tmux.typed.clear()
    assert agent.session_id is not None
    # The failure must be newer than what the spawn and the session just stamped with the real
    # clock (the fleet's and this helper's own, not the test's): on a slow runner the setup
    # above takes longer than the fixture's step ahead, and the tick then sees no failure to
    # wait on. So the test's clock is at least as far ahead of the real one here as the
    # fixture meant it to be.
    when[0] = max(when[0], datetime.now(UTC) + timedelta(seconds=2))
    team_service.hook_stop_failure(
        agent.session_id,
        error="server_error",
        message="API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)",
        details=None,
    )
    session_id = agent.session_id

    def submitted(_pane_id: str) -> None:
        with store_session() as store:
            store.mark_prompted(session_id, when[0] + timedelta(seconds=1))
            store.touch_session(session_id, state="working")

    monkeypatch.setattr(tmux, "_submitted", submitted)
    return agent


def _box(text: str) -> list[str]:
    """Claude Code's idle input box holding ``text``, as the fake draws a paste."""
    return [INPUT_BOX[0], f"{MARK} {text}", *INPUT_BOX[2:]]


def _tick(when: list[datetime], times: int = 1) -> None:
    """The service's tick, every 5 s: the network found again on each check."""
    for _ in range(times):
        when[0] += timedelta(seconds=5)
        net_back.tick_net_back(check=lambda _host: netcheck.OK)


def _notices(project: ProjectInfo) -> list[str]:
    with store_session() as store:
        return [e.text for e in store.events_since(project.id, 0) if e.kind == "notice"]


def _row(project: ProjectInfo, agent: FleetAgent) -> tuple[str | None, str | None, str | None]:
    """``agent``'s row as the fleet lists it: what it says of its network failure, its need,
    and the lane's words for that need."""
    [status] = [s for s in fleet_service.list_agents(project) if s.agent.id == agent.id]
    need = needs.agent_need(status)
    said = needs.agent_said(status, need) if need is not None else None
    return status.net, need, said


def _pastes(tmux: FakeTmux) -> list[str]:
    return [text for _pane, kind, text in tmux.typed if kind == "paste"]


def test_a_late_paste_is_sent_with_an_enter_once_the_pane_answers(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """tmux ran the paste and answered past its timeout (``maybe``): the line is in the box.
    The next tick reads it as rlx's own and presses Enter on it, pasting nothing."""
    agent = _waiting_coder(tmux, project, when, monkeypatch)
    real_paste = tmux.paste

    def late(pane_id: str, text: str) -> None:
        real_paste(pane_id, text)  # the paste ran: the line is in the box
        raise TmuxTimedOut("tmux did not answer within 2s: paste-buffer")

    monkeypatch.setattr(tmux, "paste", late)
    _tick(when)
    assert tmux.screens[agent.pane_id] == _box(netcheck.CONTINUE_LINE)
    assert _row(project, agent) == (netcheck.SENDING, None, None), "rlx sends it: no need yet"
    _tick(when, 4)
    assert _pastes(tmux) == [netcheck.CONTINUE_LINE], "never a second copy"
    assert [kind for _pane, kind, _text in tmux.typed] == ["paste", "key"]
    assert _notices(project) == [
        net_back.MAYBE_SAID.format(label=agent.label),
        net_back.TOLD_SAID.format(label=agent.label),
    ]


def test_an_enter_that_never_goes_through_ends_with_open_it_and_press_enter(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every Enter refused (``unsent``): rlx presses it again on its next ticks, its row no need
    meanwhile, then gives up after its tries: the board and the row say to open the agent and
    press Enter, not to retry the turn. Its line is pasted once."""
    agent = _waiting_coder(tmux, project, when, monkeypatch)
    enters: list[str] = []

    def refused(pane_id: str, *keys: str) -> None:
        enters.append(pane_id)
        raise TmuxError("send-keys failed (fake)")

    monkeypatch.setattr(tmux, "send_keys", refused)
    _tick(when)
    assert _row(project, agent) == (netcheck.SENDING, None, None)
    _tick(when, 6)
    assert _pastes(tmux) == [netcheck.CONTINUE_LINE]
    assert len(enters) == net_back.TRIES_PER_LINE
    assert tmux.screens[agent.pane_id] == _box(netcheck.CONTINUE_LINE), "still in its box"
    said = f"{agent.label}: open it and press Enter to continue"
    assert _row(project, agent) == (netcheck.UNSENT, needs.FAILED, said)
    assert _notices(project) == [
        net_back.UNSENT_SAID.format(label=agent.label),
        net_back.STUCK_SAID.format(label=agent.label),
    ]
    assert "open coder-1 and press Enter" in _notices(project)[-1]
    [status] = [s for s in fleet_service.list_agents(project) if s.agent.id == agent.id]
    assert status.detail == netcheck.UNSENT_DETAIL


def test_a_paste_that_never_arrived_is_not_typed_again_and_is_the_person_s_to_retry(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """tmux timed out and the paste never ran: once the pane answers with an empty box, rlx
    types nothing again, and says the continue never arrived. With nothing left for rlx to
    type, the outage is over: the row is the turn's failure, the person's to retry."""
    agent = _waiting_coder(tmux, project, when, monkeypatch)

    def lost(pane_id: str, text: str) -> None:
        raise TmuxTimedOut("tmux did not answer within 2s: paste-buffer")

    monkeypatch.setattr(tmux, "paste", lost)
    _tick(when, 5)
    assert _pastes(tmux) == [] and tmux.typed == []
    assert _notices(project) == [
        net_back.MAYBE_SAID.format(label=agent.label),
        net_back.LOST_SAID.format(label=agent.label),
    ]
    said = f"{agent.label}'s turn failed: open it to retry"
    assert _row(project, agent) == (None, needs.FAILED, said)


def test_a_paste_that_never_arrived_beside_the_person_s_own_text_is_theirs_to_retry(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """tmux timed out and the paste never ran; meanwhile the person typed into the box. rlx
    sends nothing, and says its continue never arrived: the row is the turn's failure, not
    "open it and press Enter" on a line that is not there."""
    agent = _waiting_coder(tmux, project, when, monkeypatch)

    def lost(pane_id: str, text: str) -> None:
        raise TmuxTimedOut("tmux did not answer within 2s: paste-buffer")

    monkeypatch.setattr(tmux, "paste", lost)
    _tick(when)
    tmux.screens[agent.pane_id] = _box("and then run the tests")
    _tick(when, 4)
    assert tmux.typed == []
    assert _notices(project) == [
        net_back.MAYBE_SAID.format(label=agent.label),
        net_back.LOST_DRAFT_SAID.format(label=agent.label),
    ]
    said = f"{agent.label}'s turn failed: open it to retry"
    assert _row(project, agent) == (None, needs.FAILED, said)


@pytest.mark.parametrize("left", ["today", "older"])
def test_its_own_line_found_in_the_box_is_sent_not_typed_beside_itself(
    left: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A continue an earlier run of rlx typed sits in the box, in today's words or an older
    wording rlx typed: it is rlx's, sent with an Enter, never a draft that holds the continue
    back, and never pasted beside."""
    monkeypatch.setattr(netcheck, "CONTINUE_TEXTS", (netcheck.CONTINUE_LINE, OLDER))
    agent = _waiting_coder(tmux, project, when, monkeypatch)
    words = netcheck.CONTINUE_LINE if left == "today" else OLDER
    tmux.screens[agent.pane_id] = _box(words)
    _tick(when)
    assert tmux.typed == [(agent.pane_id, "key", "Enter")]
    assert _notices(project) == [net_back.TOLD_SAID.format(label=agent.label)]


def test_without_its_wording_a_line_in_the_box_is_a_draft_and_holds_the_continue(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: words rlx never typed are a person's draft, and nothing is typed or sent."""
    agent = _waiting_coder(tmux, project, when, monkeypatch)
    tmux.screens[agent.pane_id] = _box(OLDER)
    _tick(when, 3)
    assert tmux.typed == [] and _notices(project) == []


CHIP = "[Pasted text #1 +42 lines]"
"""What Claude Code shows in its box for a person's long paste: never rlx's one short line."""
FOLD = f"[Pasted Content {len(netcheck.CONTINUE_LINE)} chars]"
"""Codex's fold of a paste the length of rlx's line, drawn in the box: the other callers' rule
(``delivery.holds``) reads it as the line by its count, as since GS1 it reads no Claude Code
chip."""


class ServiceStopped(BaseException):
    """The service stopped mid-typing (its restart): nothing below it catches this."""


@pytest.mark.parametrize("box", [CHIP, f"{CHIP} ", f"{netcheck.CONTINUE_LINE} {CHIP}"])
def test_a_person_s_paste_chip_in_the_box_is_held_never_sent(
    box: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person pasted a long prompt into the waiting agent and left it for later: Claude Code
    shows a chip. rlx's line is one short line it never folds, so the chip is the person's:
    nothing is typed or pressed, and nothing is said."""
    agent = _waiting_coder(tmux, project, when, monkeypatch)
    tmux.screens[agent.pane_id] = _box(box)
    _tick(when, 3)
    assert tmux.typed == [] and _notices(project) == []


@pytest.mark.parametrize("paste", [True, False], ids=["paste", "enter-only"])
def test_the_typing_s_own_guard_and_left_check_never_take_a_chip_for_rlx_s_line(
    paste: bool,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second place: ``type_line`` itself, past ``quiet_prompt_refusal``, with a chip in
    the box. Nothing is pasted beside it and no Enter sends it. Since GS1 the other callers'
    rule (``chips=True``) refuses Claude Code's chip too. The control is a chip that rule reads
    as the line, Codex's fold of the line's own length drawn in the box: under ``chips=True``
    its Enter is pressed, so ``chips`` reaches the typing's own checks."""
    agent = _waiting_coder(tmux, project, when, monkeypatch)
    tmux.screens[agent.pane_id] = _box(CHIP)

    def typed(chips: bool) -> object:
        return fleet_service.type_line(
            agent,
            netcheck.CONTINUE_LINE,
            acked=lambda: False,
            ours=netcheck.CONTINUE_TEXTS,
            paste=paste,
            chips=chips,
        )

    done = typed(chips=False)
    assert tmux.typed == [], "nothing pasted beside the chip, no Enter on it"
    assert getattr(done, "refused", None) in (delivery.DRAFT_REFUSED, delivery.NOT_IN_BOX)
    typed(chips=True)
    assert tmux.typed == [], "GS1's rule: Claude Code's chip is a draft to every caller"
    tmux.screens[agent.pane_id] = _box(FOLD)
    done = typed(chips=False)
    assert tmux.typed == [], "nor is the fold rlx's line"
    assert getattr(done, "refused", None) in (delivery.DRAFT_REFUSED, delivery.NOT_IN_BOX)
    typed(chips=True)
    assert (agent.pane_id, "key", "Enter") in tmux.typed, "the premise: that rule sends it"


@pytest.mark.parametrize("chip", [CHIP, FOLD], ids=["claude", "codex"])
def test_a_chip_pasted_just_after_the_guard_looked_is_still_never_sent(
    chip: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard (``delivery.draft_guard``) looked a moment before the person's paste landed and
    saw nothing; then the box shows their chip. Each later look stands on its own:
    ``quiet_prompt_refusal``'s own read of the box finds a draft, and the typing's own check of
    the box (the Enter-only resend) finds none of rlx's words, so nothing is pressed. ``codex``:
    a fold the other callers' rule reads as the line (:data:`FOLD`), so each look is NR1's own.
    """
    agent = _waiting_coder(tmux, project, when, monkeypatch)
    tmux.screens[agent.pane_id] = _box(chip)
    monkeypatch.setattr(delivery, "draft_guard", lambda *args, **kwargs: None)
    refused = fleet_service.quiet_prompt_refusal(agent, ours=netcheck.CONTINUE_TEXTS, chips=False)
    assert refused == delivery.DRAFT_REFUSED
    done = fleet_service.type_line(
        agent,
        netcheck.CONTINUE_LINE,
        acked=lambda: False,
        ours=netcheck.CONTINUE_TEXTS,
        paste=False,
        chips=False,
    )
    assert getattr(done, "refused", None) == delivery.NOT_IN_BOX
    assert tmux.typed == [], "no Enter sends the person's paste"


@pytest.mark.parametrize("added", [" and then run the tests", f" {CHIP}"], ids=["text", "chip"])
def test_a_person_s_text_beside_rlx_s_line_makes_it_theirs_at_once(
    added: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rlx's line went in late (``maybe``); then the person typed (or pasted) beside it. The
    next tick hands it to them at once: the board and the row say to open the agent and press
    Enter, and rlx presses nothing."""
    agent = _waiting_coder(tmux, project, when, monkeypatch)
    real_paste = tmux.paste

    def late(pane_id: str, text: str) -> None:
        real_paste(pane_id, text)
        raise TmuxTimedOut("tmux did not answer within 2s: paste-buffer")

    monkeypatch.setattr(tmux, "paste", late)
    _tick(when)
    tmux.screens[agent.pane_id] = _box(netcheck.CONTINUE_LINE + added)
    _tick(when, 5)
    assert [kind for _pane, kind, _text in tmux.typed] == ["paste"], "no Enter"
    assert _notices(project) == [
        net_back.MAYBE_SAID.format(label=agent.label),
        net_back.DRAFT_SAID.format(label=agent.label),
    ]
    said = f"{agent.label}: open it and press Enter to continue"
    assert _row(project, agent) == (netcheck.UNSENT, needs.FAILED, said)


def test_a_service_stopped_between_the_paste_and_the_enter_presses_it_next_tick(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The service stops right after the paste, before its Enter (tester-nr1's case). The line
    stays its typer's for :data:`net_back.TYPING_SECONDS`; then the next tick, from a new
    service, finds rlx's line in the box and presses its Enter."""
    agent = _waiting_coder(tmux, project, when, monkeypatch)
    real_keys = tmux.send_keys

    def stops(pane_id: str, *keys: str) -> None:
        monkeypatch.setattr(tmux, "send_keys", real_keys)
        raise ServiceStopped

    monkeypatch.setattr(tmux, "send_keys", stops)
    with pytest.raises(ServiceStopped):
        _tick(when)
    assert tmux.screens[agent.pane_id] == _box(netcheck.CONTINUE_LINE)
    assert _row(project, agent) == (netcheck.SENDING, None, None)
    _tick(when, 3)
    assert [kind for _pane, kind, _text in tmux.typed] == ["paste"], "its typer's, meanwhile"
    when[0] += timedelta(seconds=net_back.TYPING_SECONDS)
    _tick(when)
    assert _pastes(tmux) == [netcheck.CONTINUE_LINE], "pasted once"
    assert [kind for _pane, kind, _text in tmux.typed] == ["paste", "key"]
    assert _notices(project) == [net_back.TOLD_SAID.format(label=agent.label)]


def test_once_rlx_gave_up_a_box_the_person_cleared_clears_the_row(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    when: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every Enter refused, rlx gave up: the row says to open it and press Enter. The person
    clears the box instead: the row says the turn failed, as before rlx typed, and nothing is
    typed again."""
    agent = _waiting_coder(tmux, project, when, monkeypatch)

    def refused(pane_id: str, *keys: str) -> None:
        raise TmuxError("send-keys failed (fake)")

    monkeypatch.setattr(tmux, "send_keys", refused)
    _tick(when, 4)
    assert _row(project, agent)[0] == netcheck.UNSENT
    tmux.screens[agent.pane_id] = list(INPUT_BOX)  # the person cleared it
    _tick(when, 3)
    net, need, said = _row(project, agent)
    assert net != netcheck.UNSENT and need == needs.FAILED
    assert said == f"{agent.label}'s turn failed: open it to retry"
    assert _pastes(tmux) == [netcheck.CONTINUE_LINE], "nothing typed again"
