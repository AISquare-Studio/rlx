"""The needs model (``services.needs``): the one rule the board's lane, its bell and the
sidebar's ● read (0.10.3's bell core, RA1 and RA2; RA3 and RA6 added two kinds).

The UI tests (``test_the_bell_says_what_needs_you``, ``test_board_needs_you``,
``test_session_failures_need_you``) pin what each place shows; these pin the rule itself: what
one fleet row raises, read off its DERIVED state; when the bell sounds; the order the lane
lists the needs in; and the words a row says.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len

from aisquare.core.agent_adapters import claude_provider
from aisquare.models import FleetAgent, FleetAgentStatus, LaunchSpec, ProjectInfo, TeamSession
from aisquare.services import needs

PROJECT = ProjectInfo(id="prj_needs", root=Path("/tmp/needs-project"))


@pytest.fixture
def now() -> datetime:
    """This test's time, read as it starts, never this file's import (as the bell's tests take
    theirs, task #21): a suite can run long after it collected the file."""
    return datetime.now(UTC).replace(microsecond=0)


def test_this_file_keeps_no_time_of_its_own_import() -> None:
    """Every case takes its time from :func:`now`, or hands the model one: no time is held from
    the import."""
    held = [
        name for name, value in vars(sys.modules[__name__]).items() if isinstance(value, datetime)
    ]
    assert held == []


def _session(now: datetime, label: str, role: str = "coder", state: str = "working") -> TeamSession:
    return TeamSession(
        id=f"ses_{label}",
        project_id=PROJECT.id,
        role=role,
        label=label,
        state=state,
        started_at=now - timedelta(minutes=20),
        last_seen_at=now - timedelta(minutes=1),
    )


def _row(
    now: datetime,
    label: str,
    state: str,
    *,
    stored: str = "working",
    failed: bool = False,
    turn_failed: str | None = None,
    not_restarted: bool = False,
) -> FleetAgentStatus:
    """``label``'s fleet row: ``state`` as the fleet derived it, ``stored`` as its session says,
    and what the listing flagged on it (``fleet._with_session_failures``)."""
    session = _session(now, label, state=stored)
    agent = FleetAgent(
        id=f"agt_{label}",
        project_id=PROJECT.id,
        label=label,
        role="coder",
        pane_id=f"%{label}",
        session_id=session.id,
        cwd=PROJECT.root,
        created_at=now - timedelta(minutes=20),
    )
    return FleetAgentStatus(
        agent=agent,
        state=state,
        session=session,
        handover_failed=failed,
        turn_failed=turn_failed,
        not_restarted=not_restarted,
    )


def test_a_row_s_need_is_read_off_its_derived_state_never_its_stored_one(now: datetime) -> None:
    """RA2: a row stored ``attention`` whose pane moved on after a grant derives ``working`` and
    raises nothing; a row the fleet derives ``attention`` waits. A failed hand-over with no reset
    is a need; a limit with a known reset (⏳) is waiting, never one. (A lost or crashed row is
    RA4's need: ``test_fleet_failures_need_the_person``.)"""
    assert needs.agent_need(_row(now, "a", "attention", stored="attention")) == needs.WAITING
    assert needs.agent_need(_row(now, "b", "working", stored="attention")) is None
    assert (
        needs.agent_need(_row(now, "c", "limited", stored="limited", failed=True)) == needs.HANDOVER
    )
    assert needs.agent_need(_row(now, "d", "limited", stored="limited")) is None
    for state in ("waiting", "exited", "paused", "unknown"):
        assert needs.agent_need(_row(now, "e", state)) is None, state


def test_the_bell_sounds_once_for_an_agent_seen_before_that_newly_waits(now: datetime) -> None:
    """``rings``: never on the first frame, nor for an agent first seen; once when a seen agent
    starts to wait; not again while it waits. A failed hand-over counts in the ● but has never
    sounded the bell, and a question is no agent's."""
    quiet = {"agt_a": None, "agt_b": None}
    waits = {"agt_a": needs.WAITING, "agt_b": None}

    assert not needs.rings({}, waits), "the first frame: the person just opened the app"
    assert not needs.rings({"agt_b": None}, waits), "agt_a first seen already waiting"
    assert needs.rings(quiet, waits)
    assert not needs.rings(waits, waits), "it still waits: no second bell"
    assert not needs.rings(quiet, {**quiet, "agt_a": needs.HANDOVER})
    assert needs.rings({**quiet, "agt_a": needs.HANDOVER}, waits), "the wait is new"
    assert needs.frame([_row(now, "a", "attention"), _row(now, "b", "working")]) == {
        "agt_a": needs.WAITING,
        "agt_b": None,
        needs.PROJECT_KEY + PROJECT.id: None,  # the project's own need (RA5): none here
    }


def test_the_needs_come_in_the_lane_s_order_and_no_frame_raises_any(now: datetime) -> None:
    """Waiting before a failed hand-over, whatever order the rows came in; before a frame came
    (``None``), a stored ``attention`` raises nothing. A question to the owner is no kind: the
    board's lines raise no need (RA7)."""
    rows = [_row(now, "c", "limited", failed=True), _row(now, "a", "attention", stored="attention")]

    found = needs.project_needs(rows, now=now)

    assert [(need.kind, need.subject) for need in found] == [
        (needs.WAITING, "a"),
        (needs.HANDOVER, "c"),
    ]
    assert [need.agent_id for need in found] == ["agt_a", "agt_c"]
    assert needs.project_needs(None, now=now) == []
    assert needs.KINDS == (
        needs.FLEET_DOWN,
        needs.MANAGER_DOWN,
        needs.WAITING,
        needs.ANSWER,
        needs.FAILED,
        needs.LOST,
        needs.CRASHED,
        needs.HANDOVER,
        needs.NOT_RESTARTED,
        needs.KILLED_AGAIN,
    )
    assert {
        needs.WAITING,
        needs.ANSWER,
        needs.FAILED,
        needs.HANDOVER,
        needs.NOT_RESTARTED,
        needs.KILLED_AGAIN,
        needs.LOST,
        needs.CRASHED,
    } == needs.AGENT_KINDS


@pytest.mark.parametrize(
    ("state", "wrapping", "more", "kind"),
    [
        ("waiting", "your answer", {}, needs.ANSWER),
        ("working", "your answer", {}, needs.ANSWER),
        ("waiting", "your answer to coder-2", {}, None),  # coder-2's own need says it
        ("waiting", "coder-2 to finish #7", {}, None),
        ("waiting", "", {}, None),
        ("waiting", None, {}, None),
        ("exited", "your answer", {}, None),
        ("attention", "your answer", {}, needs.WAITING),
        ("lost", "your answer", {}, needs.LOST),
        ("waiting", "your answer", {"turn_failed": "server_error: Overloaded"}, needs.FAILED),
    ],
)
def test_a_wrap_up_that_waits_for_its_person_is_one(
    state: str, wrapping: str | None, more: dict[str, Any], kind: str | None
) -> None:
    now = datetime.now(UTC)
    row = _row(now, "docs", state, stored="waiting")
    row = row.model_copy(update={"wrapping": wrapping, **more})
    assert needs.agent_need(row) == kind
    if kind == needs.ANSWER:
        said = needs.agent_said(row, kind)
        assert said == "docs waits for your answer before it quits"
        assert needs.short_said(said) == "docs waits for your answer"


def test_a_wrap_up_that_waits_rings_no_bell_and_silence_hides_it() -> None:
    """Nothing broke: it is shown where the person looks, and no more."""
    assert not needs.rings({"agt_docs": None}, {"agt_docs": needs.ANSWER})
    assert needs.ANSWER not in needs.CRITICAL
    assert needs.ANSWER in needs.heard_kinds("off") and not needs.heard_kinds("all")
    assert needs.ANSWER not in needs.heard_kinds("critical")


OVERLOADED = "server_error: Overloaded"


def test_a_failed_turn_and_a_hand_over_that_did_not_restart_ring_once_per_flip(
    now: datetime,
) -> None:
    """RA3 and RA6: the listing's flags are needs, each with its row's words, and each rings
    once when it starts, not while it stands. An agent the listing showed and then left out (a
    hand-over's row while its replacement starts) is still one seen before when it comes back:
    ``remember`` keeps its last need, so its flip rings; one never seen does not."""
    failed = _row(now, "a", "waiting", stored="waiting", turn_failed=OVERLOADED)
    stopped = _row(now, "b", "exited", not_restarted=True)
    assert needs.agent_need(failed) == needs.FAILED
    assert needs.agent_need(stopped) == needs.NOT_RESTARTED
    assert [(n.kind, n.subject, n.said) for n in needs.agent_needs([failed, stopped])] == [
        (needs.FAILED, "a", "a's turn failed: open it to retry"),
        (needs.NOT_RESTARTED, "b", "b didn't restart: open it to restart it"),
    ]
    assert {needs.FAILED, needs.NOT_RESTARTED} <= needs.RINGS
    assert needs.HANDOVER not in needs.RINGS, "#738's live path counts, and has never rung"

    working = needs.frame([_row(now, "a", "working"), _row(now, "b", "working")])
    assert needs.rings(working, needs.frame([failed, _row(now, "b", "working")]))
    assert not needs.rings(needs.frame([failed]), needs.frame([failed])), "it stands"

    moving = needs.remember(
        working, needs.frame([_row(now, "a", "working")])
    )  # b out of the listing
    assert moving == {"agt_a": None, "agt_b": None, needs.PROJECT_KEY + PROJECT.id: None}
    back = needs.frame([_row(now, "a", "working"), stopped])
    assert needs.rings(moving, back), "b seen before: its flip rings"
    assert not needs.rings(needs.remember(moving, back), back), "and only once"
    assert not needs.rings({"agt_a": None, needs.PROJECT_KEY + PROJECT.id: None}, back), (
        "an agent first seen rings nothing"
    )


LABEL_10 = "coder-1234"
"""The longest label the lane promises to draw whole at 100 columns (#738's row: 10)."""


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (
            "authentication_failed: OAuth token has expired",
            "{}'s login expired: open it to sign in",
        ),
        ("unauthorized: 401 Unauthorized", "{}'s login expired: open it to sign in"),
        ("billing_error: Credit balance is too low", "{} is out of credit: open it to move it"),
        ("model_unavailable: a/b", "{} lacks its model: open it to pick one"),
        (OVERLOADED, "{}'s turn failed: open it to retry"),
        ("max_output_tokens: the response hit the limit", "{}'s turn failed: open it to retry"),
        ("server_error: check your billing or log in", "{}'s turn failed: open it to retry"),
        ("", "{}'s turn failed: open it to retry"),
    ],
    ids=[
        "login",
        "codex-login",
        "credit",
        "no-model",
        "overloaded",
        "output",
        "message-not-read",
        "none",
    ],
)
def test_a_failed_turn_s_row_says_what_happened_and_the_one_thing_to_do(
    failure: str, said: str
) -> None:
    """The row is read off the error alone (the message is the API's, and may say anything):
    a login that expired is signed in again, credit run out is mended on another account, and
    anything else is tried again."""
    assert needs.failed_turn_said("coder-1", failure) == said.format("coder-1")


def test_a_kimi_agents_refused_key_says_so_and_never_to_sign_in(now: datetime) -> None:
    """RR1 of 0.10.3, MINOR 8 (K2b's addendum): an agent on a Kimi Code key whose turn failed on
    its login read "login expired: open it to sign in", and a sign-in in its pane would put an
    Anthropic login into the Kimi slot. Keyed on the provider its launch spec recorded, its row
    says the key was refused and where a new one goes, in words and within the lane's 48 cells.
    A Claude Code agent's failed login, a spec recorded before the provider and a Kimi agent's
    other failures keep today's words."""
    refused = "authentication_failed: Invalid Authentication"
    kimi = _row(now, LABEL_10, "waiting", stored="waiting", turn_failed=refused)
    kimi.agent.launch_spec = LaunchSpec(binary="claude", provider="kimi")
    anthropic = _row(now, LABEL_10, "waiting", stored="waiting", turn_failed=refused)
    anthropic.agent.launch_spec = LaunchSpec(binary="claude", provider="anthropic")
    unrecorded = _row(now, LABEL_10, "waiting", stored="waiting", turn_failed=refused)

    said = needs.agent_said(kimi, needs.FAILED, now=now)

    assert said == f"{LABEL_10}'s Kimi key was refused: open Accounts"
    assert "sign in" not in said and "login" not in said
    assert cell_len(said) <= 48, cell_len(said)
    for command in ("`", "/", "--", "rlx ", "aisquare ", "claude "):
        assert command not in said, (command, said)
    login = f"{LABEL_10}'s login expired: open it to sign in"
    assert needs.agent_said(anthropic, needs.FAILED, now=now) == login
    assert needs.agent_said(unrecorded, needs.FAILED, now=now) == login
    assert needs.failed_turn_said(LABEL_10, OVERLOADED, provider="kimi") == (
        f"{LABEL_10}'s turn failed: open it to retry"
    )


def test_an_ergo_agents_refused_key_says_its_bedrock_key_was_refused(now: datetime) -> None:
    """The tester's U7 on #146: an agent on an Amazon Ergo slot, whose launch spec records its
    route (``ergo@us-west-2/global``), says its key was refused and where a new one goes, never
    to sign in, within the lane's 48 cells: "Ergo key", as Kimi's says "Kimi key" ("Bedrock
    key" ran the row to 51). Every provider's words fit."""
    refused = "authentication_failed: Invalid Authentication"
    ergo = _row(now, LABEL_10, "waiting", stored="waiting", turn_failed=refused)
    ergo.agent.launch_spec = LaunchSpec(binary="claude", provider="ergo@us-west-2/global")

    said = needs.agent_said(ergo, needs.FAILED, now=now)

    assert said == f"{LABEL_10}'s Ergo key was refused: open Accounts"
    for name in claude_provider.PROVIDERS:
        words = needs.failed_turn_said(LABEL_10, refused, provider=name)
        assert words.endswith("key was refused: open Accounts"), words
        assert cell_len(words) <= 48, (words, cell_len(words))


def test_the_rows_words_are_plain_name_no_command_and_fit_the_lane() -> None:
    """R13: asq never points to the command line, so no row names a command, a flag or a
    slash command. And each sentence, at a 10-character label, is at most 48 cells: the lane's
    67 at 100 columns less the row's key (3), its glyph (3) and its key's words (13), so the
    row draws whole, and at 60 columns (58 cells) the sentence still does."""
    sentences = [
        needs.failed_turn_said(LABEL_10, "authentication_failed: expired"),
        needs.failed_turn_said(LABEL_10, "billing_error: no credit"),
        needs.failed_turn_said(LABEL_10, "model_unavailable: a/b"),
        needs.failed_turn_said(LABEL_10, OVERLOADED),
        needs.not_restarted_said(LABEL_10),
    ]
    for sentence in sentences:
        assert cell_len(sentence) <= 48, (sentence, cell_len(sentence))
        assert ": open it to " in sentence, sentence
        for command in ("`", "/", "--", "rlx ", "aisquare ", "fleet ", "claude "):
            assert command not in sentence, (command, sentence)


def test_the_bell_forgets_an_agent_gone_past_the_ra6_window(now: datetime) -> None:
    """``needs.Bell`` (#7491, NIT 2): what asq's sidebar and ``board -w`` keep between frames.
    An agent no frame shows is kept as long as its ended row can come back as a need
    (``fleet.NOT_RESTARTED_WINDOW``), so a hand-over's row that returns ``not_restarted``
    within it rings; past it the agent is forgotten, rather than kept as long as asq runs."""
    from aisquare.services import fleet

    assert needs.FORGET_AFTER == fleet.NOT_RESTARTED_WINDOW
    a, b = _row(now, "a", "working"), _row(now, "b", "working")
    stopped = _row(now, "b", "exited", not_restarted=True)
    bell = needs.Bell()
    assert not bell.ring(needs.frame([a, b]), now), "never on the first frame"
    left = now + timedelta(minutes=1)
    assert not bell.ring(needs.frame([a]), left)  # b out of the listing
    assert bell.gone_since == {"agt_b": left}

    within = needs.Bell(dict(bell.seen), dict(bell.gone_since))
    assert not within.ring(needs.frame([a]), left + needs.FORGET_AFTER), "kept to the end"
    assert within.ring(needs.frame([a, stopped]), left + needs.FORGET_AFTER), "seen: it rings"
    assert within.gone_since == {}

    past = left + needs.FORGET_AFTER + timedelta(seconds=1)
    assert not bell.ring(needs.frame([a]), past)
    assert (bell.seen, bell.gone_since) == (
        {"agt_a": None, needs.PROJECT_KEY + PROJECT.id: None},
        {},
    ), "b is forgotten"
    assert not bell.ring(needs.frame([a, stopped]), past), "first seen again: no bell"


def _spawned(row: FleetAgentStatus, at: datetime) -> FleetAgentStatus:
    """``row``, its agent spawned at ``at`` (``FleetAgent.created_at``)."""
    return row.model_copy(update={"agent": row.agent.model_copy(update={"created_at": at})})


def _heard(bell: needs.Bell, rows: list[FleetAgentStatus], at: datetime) -> bool:
    """One frame of ``rows`` to ``bell`` at ``at``, as asq's sidebar and ``board -w`` hand it."""
    return bell.ring(needs.frame(rows), at, born=needs.born(rows))


def test_an_agent_spawned_since_the_bell_opened_and_first_seen_held_rings_once(
    now: datetime,
) -> None:
    """RA9b (the tester of #774, NIT 5; ruled: it rings once, as any new need does). A spawn
    whose first frame finds it at its folder trust got its lane row and the ● but no bell:
    ``needs.Bell`` rang only for a flip of an agent an earlier frame saw. It now rings once for
    an agent spawned since the bell's first frame (``FleetAgent.created_at`` later than it) and
    first seen with a need that rings, and not again while the need stays. The first frame rings
    nothing (the person just opened the app), a held agent in it included, and a spawn first
    seen with no need rings nothing."""
    a, held = _row(now, "a", "working"), _row(now, "b", "attention")
    assert needs.frame([held])["agt_b"] == needs.WAITING, "the premise"

    opened = needs.Bell()
    assert not _heard(opened, [a, held], now), "the first frame rings nothing"
    assert not _heard(opened, [a, held], now + timedelta(seconds=2)), "nor the next"

    bell = needs.Bell()
    assert not _heard(bell, [a], now)
    spawn = _spawned(held, now + timedelta(seconds=1))
    assert _heard(bell, [a, spawn], now + timedelta(seconds=2)), "b spawned held: a new need"
    assert not _heard(bell, [a, spawn], now + timedelta(seconds=4)), "once, not per frame"
    quiet = _spawned(_row(now, "c", "working"), now + timedelta(seconds=5))
    assert not _heard(bell, [a, spawn, quiet], now + timedelta(seconds=6)), "c: no need"

    empty = needs.Bell()
    assert not _heard(empty, [], now), "asq opened on a fleet with no agent"
    first = _spawned(held, now + timedelta(seconds=1))
    assert _heard(empty, [first], now + timedelta(seconds=2)), "its first spawn, held, rings"


def test_a_spawn_first_listed_frames_after_its_birth_rings_once(now: datetime) -> None:
    """The tester of #805's fold (MINOR 2): the bell keeps its FIRST frame's time
    (``Bell.opened``), and a spawn first listed two or more frames after it was born (its first
    read failed for a frame or two, or its group was folded) rings once, at the frame that lists
    it held, and not again. A bell that took each frame's time as its opening rang only for a
    spawn listed in the very next frame after its birth, and so not for this one."""
    a = _row(now, "a", "working")
    frames = [now + timedelta(seconds=2 * n) for n in range(6)]
    spawn = _spawned(_row(now, "b", "attention"), now + timedelta(seconds=3))
    assert frames[1] < spawn.agent.created_at < frames[2], "the premise: born between 2 and 3"

    bell = needs.Bell()
    rung = [_heard(bell, [a], at) for at in frames[:4]]
    rung += [_heard(bell, [a, spawn], at) for at in frames[4:]]

    assert rung == [False, False, False, False, True, False], "listed 3 frames on: once"
    assert bell.opened == now, "the first frame's time, kept"


def test_a_row_first_seen_that_was_not_spawned_since_rings_nothing(now: datetime) -> None:
    """RA9b, the tester of #805 (MINOR 2; ruled: the first-seen bell is a spawn's). A row is
    first seen in other ways, its need standing since before the person looked, and nothing
    new arrived: it is heard, silently. (a) asq opened while a project's first read failed
    (tmux timed out), b held since before; the next frame reads it. (b) b, held all along in a
    collapsed group, which asq does not read, is forgotten past ``FORGET_AFTER``; the group is
    opened again. At 676af214 each rang once."""
    a, held = _row(now, "a", "working"), _row(now, "b", "attention")
    assert held.agent.created_at < now, "b was spawned before the bell opened"

    failed_first = needs.Bell()
    assert not _heard(failed_first, [a], now), "alpha's first read failed: b unseen"
    assert not _heard(failed_first, [a, held], now + timedelta(seconds=2)), "(a) no bell"

    folded = needs.Bell()
    rung = [_heard(folded, [a, held], now)]
    rung.append(_heard(folded, [a], now + timedelta(minutes=1)))  # its group collapsed
    past = now + timedelta(minutes=1) + needs.FORGET_AFTER + timedelta(seconds=1)
    rung.append(_heard(folded, [a], past))
    assert "agt_b" not in folded.seen, "b is forgotten"
    rung.append(_heard(folded, [a, held], past + timedelta(seconds=2)))  # the group opened
    assert rung == [False, False, False, False], "(b) no bell"

    spawn = _spawned(_row(now, "c", "attention"), past + timedelta(seconds=3))
    assert _heard(folded, [a, held, spawn], past + timedelta(seconds=4)), "a spawn still rings"


def test_an_agent_first_seen_with_a_need_that_never_rings_rings_nothing(now: datetime) -> None:
    """RA9b, the tester of #805 (NIT 4): a spawn first seen with a failed hand-over
    (``handover``, outside ``needs.RINGS``: it counts in the ● and has its lane row, but has
    never sounded the bell) rings nothing, as a spawn first seen with no need does."""
    a = _row(now, "a", "working")
    handed = _spawned(
        _row(now, "h", "limited", stored="limited", failed=True), now + timedelta(seconds=1)
    )
    assert needs.agent_need(handed) == needs.HANDOVER, "the premise"
    assert needs.HANDOVER not in needs.RINGS, "the premise"

    bell = needs.Bell()
    assert not _heard(bell, [a], now)
    assert not _heard(bell, [a, handed], now + timedelta(seconds=2)), "first seen: no bell"
