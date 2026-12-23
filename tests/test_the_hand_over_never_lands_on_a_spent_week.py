"""SL-2: a hand-over never lands on an account whose week is spent for the model the agent
runs, and ``fleet switch --to`` onto a spent account says so.

A per-family week (``seven_day_opus``) counted for a pick only when the agent's model family
was known (``headroom_percent``), and it is read off the session's model, which is not on
record for a session whose hooks never reported one. Such an agent was moved onto an account
whose Opus week was spent, and its first request was refused there. Its family now counts as
unknown (``claude_accounts.UNKNOWN_FAMILY``): every family's week and limit mark counts, the
fullest week the one that blocks.

``--to`` names an account by hand, which the pick takes as named and reads no usage for: it
was taken spent, or at a limit it had hit, without a word. It is refused now by what is on
record (a limit mark in force, a window read 100 % used that has not reset since), and moved
there with ``--force``, the receipt naming the account spent and when it resets.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.store import store_session
from aisquare.models import ClaudeUsage, FleetAgent, FleetAgentStatus, ProjectInfo
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from tests.test_claude_accounts import NOW
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _command,
    _flag,
    _with_transcript,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_usage_aware_accounts import _payload, _slot, _Usage, work  # noqa: F401

SONNET = "claude-sonnet-4-5"

#: ``is spent — its <window> is 100% used until <Ddd HH:MM> (in <distance>)``: the clock time is
#: this machine's zone, so a test reads its shape, not its digits.
_UNTIL = r"until \w{3} \d\d:\d\d \(in \d+[dhm]"


def _live(session: float, *, week: float, opus: float | None = None) -> dict[str, Any]:
    """The usage endpoint's answer, its windows resetting AHEAD of the real clock, which the
    fleet's tests run on: the five hours in 3 h, the week (and the Opus week) in 2 days."""
    soon = datetime.now(tz=UTC) + timedelta(hours=3)
    payload = _payload(session, resets_at=soon, week=week)
    later = (soon + timedelta(days=2)).isoformat()
    payload["seven_day"]["resets_at"] = later
    if opus is not None:
        payload["seven_day_opus"] = {"utilization": opus, "resets_at": later}
    return payload


def _three_slots(monkeypatch: pytest.MonkeyPatch, **by_token: dict[str, Any]) -> _Usage:
    """Slots 2, 3 and 4 signed in, read by a scripted endpoint (``tok-2``… by slot)."""
    for slot in (2, 3, 4):
        made = _slot(f"slot{slot}@example.com", f"tok-{slot}", expires_in=timedelta(days=3650))
        assert made.slot == slot
    fetch = _Usage(dict(by_token))
    monkeypatch.setattr(accounts_service, "http_get", fetch)
    return fetch


def _limited_on_two(where: ProjectInfo, tmp_path: Path, *, model: str | None) -> FleetAgent:
    """A coder on slot 2, at its limit, its session's model ``model`` (``None``: not on
    record, as for a session whose hooks never reported one)."""
    agent = fleet_service.spawn(where, "coder", worktree=False, account="2").agent
    transcript = tmp_path / f"{agent.session_id}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(agent, transcript)
    assert agent.session_id is not None
    with store_session() as store:
        store.mark_limited(agent.session_id, datetime.now(tz=UTC) + timedelta(hours=2))
        store.set_session_model(agent.session_id, model, None)
        session = store.get_session(agent.session_id)
    assert session is not None and session.model == model
    return agent


# --- the hand-over -------------------------------------------------------------------------


@pytest.mark.parametrize("automatic", [True, False], ids=["automatic", "by-hand"])
def test_a_hand_over_of_a_session_with_no_model_on_record_never_lands_on_a_spent_opus_week(
    automatic: bool,
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Slot 3 has the most room by every window an agent shares, and its Opus week is spent.
    The agent's model is not on record, so it may run Opus: slot 3 is no target, and the
    hand-over (the hook's, and a switch by hand) takes slot 4. Weighed as no family at all,
    it took slot 3."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    _three_slots(
        monkeypatch,
        **{
            "tok-2": _live(100, week=60),
            "tok-3": _live(5, week=10, opus=100),
            "tok-4": _live(30, week=40, opus=10),
        },
    )
    agent = _limited_on_two(project, tmp_path, model=None)

    receipt = fleet_service.switch(
        project, agent.label, automatic=automatic, reason="session limit"
    )

    assert (receipt.from_slot, receipt.to_slot) == (2, 4), receipt.notes
    assert _flag(_command(tmux), "--account") == "4"
    assert any("account 3 skipped — its opus week is spent" in note for note in receipt.notes), (
        receipt.notes
    )


def test_an_agent_known_to_run_sonnet_still_goes_where_only_the_opus_week_is_spent(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The control: a family on record is weighed as itself. An Opus week binds an Opus
    agent only, so a Sonnet agent takes slot 3, the most room, as it did before."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    _three_slots(
        monkeypatch,
        **{
            "tok-2": _live(100, week=60),
            "tok-3": _live(5, week=10, opus=100),
            "tok-4": _live(30, week=40, opus=10),
        },
    )
    agent = _limited_on_two(project, tmp_path, model=SONNET)

    receipt = fleet_service.switch(project, agent.label, automatic=True, reason="session limit")

    assert (receipt.from_slot, receipt.to_slot) == (2, 3), receipt.notes


def test_the_unknown_family_counts_the_fullest_week_and_every_familys_mark() -> None:
    """The rule itself: an agent whose family is not on record is weighed by the fullest
    family week a reading has, and shut out by any family's limit mark, as by a shared
    one."""
    reading = ClaudeUsage(
        available=True,
        session_percent=5.0,
        week_percent=10.0,
        family_week_percent={"opus": 100.0, "sonnet": 30.0},
        fetched_at=NOW,
    )
    unknown = accounts_service.session_family(None, None)
    assert unknown == accounts_service.UNKNOWN_FAMILY
    assert accounts_service.family_week(reading, unknown) == ("opus", 100.0)
    assert accounts_service.headroom_percent(reading, unknown) == 100.0
    assert accounts_service.headroom_percent(reading, "sonnet") == 30.0
    assert accounts_service.headroom_percent(reading, None) == 10.0
    # A model of no family is no family on record either; an agent of its own models has none.
    assert accounts_service.session_family(None, "some-model") == unknown
    assert accounts_service.session_family(None, SONNET) == "sonnet"
    assert accounts_service.session_family("codex", None) is None
    opus = accounts_service.LimitMark(slot=3, window="opus", until=NOW, at=NOW)
    assert opus.blocks(unknown) and opus.blocks("opus")
    assert not opus.blocks("sonnet") and not opus.blocks(None)


# --- fleet switch --to -----------------------------------------------------------------------


def test_switch_to_a_spent_account_is_refused_and_with_force_the_receipt_names_it(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    tmp_path: Path,
) -> None:
    """Slot 3's week reads 100 % used on record. ``--to 3`` is refused before anything is
    stopped, saying so and when it resets; ``--to 3 --force`` moves the agent there, and its
    receipt says the account is spent and when it resets. Taken as named, it was accepted
    without a word."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    _three_slots(
        monkeypatch,
        **{
            "tok-2": _live(100, week=60),
            "tok-3": _live(5, week=100),
            "tok-4": _live(30, week=40),
        },
    )
    accounts_service.cached_usage(accounts_service.list_accounts())  # asq's reads, on record
    agent = _limited_on_two(project, tmp_path, model=None)
    spawned = len(tmux.spawned)

    refused = runner.invoke(
        app, ["fleet", "switch", agent.label, "--project", project.id, "--to", "3"]
    )

    assert refused.exit_code == 1, refused.output
    assert re.search(
        rf"cannot switch '{agent.label}': account 3 \(slot 3\) is spent — its week is 100% "
        rf"used {_UNTIL}.*\); nothing was changed \(`--force` moves it there anyway\)",
        refused.output,
    ), refused.output
    assert tmux.killed == [] and len(tmux.spawned) == spawned  # nothing stopped or started

    forced = runner.invoke(
        app, ["fleet", "switch", agent.label, "--project", project.id, "--to", "3", "--force"]
    )

    assert forced.exit_code == 0, forced.output
    assert f"✓ {agent.label}: moved from account 2 (slot 2) to account 3 (slot 3)" in (
        forced.stdout
    )
    assert re.search(
        rf"· moved anyway \(--force\): account 3 \(slot 3\) is spent — its week is 100% used "
        rf"{_UNTIL}",
        forced.stdout,
    ), forced.stdout
    assert _flag(_command(tmux), "--account") == "3"


def test_switch_to_an_account_at_a_limit_it_named_is_refused_for_the_family_it_binds(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Slot 3 refused with its Opus limit (a limit mark, no reading on record). ``--to 3``
    is refused for an agent whose model is not on record, which may run Opus, saying the
    limit and when it lifts; an agent on record as Sonnet is not bound by it and moves."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    _three_slots(monkeypatch)  # nothing read: the mark alone says it
    until = datetime.now(tz=UTC) + timedelta(days=2, hours=1)
    accounts_service.remember_limit(3, "opus", until)
    unknown = _limited_on_two(project, tmp_path, model=None)

    with pytest.raises(fleet_service.FleetError) as refused:
        fleet_service.switch(project, unknown.label, to="3")

    assert re.search(
        r"account 3 \(slot 3\) is spent — opus limit until \w{3} \d\d:\d\d \(in 2d",
        str(refused.value),
    ), refused.value
    assert tmux.killed == []

    with store_session() as store:
        store.set_session_model(unknown.session_id or "", SONNET, None)
    moved = fleet_service.switch(project, unknown.label, to="3")

    assert moved.to_slot == 3
    assert not any("spent" in note for note in moved.notes), moved.notes


# --- the app's Move ------------------------------------------------------------------------


def test_moves_offer_for_an_agent_with_no_model_on_record_is_never_a_spent_opus_week(
    fake_home: Path,
    work: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """asq's *Move* (the agent's view and its menu) offers the switch's own pick, with the
    switch's own family: for a limited agent whose model is not on record, slot 3, the most
    room but its Opus week spent, is not offered; slot 4 is. The Accounts page moves no
    agent. And a failed hand-over's row reads no room while an Opus mark shuts the only other
    account (``move_room``), as the offer would find none."""
    from aisquare.cli.ui.views.agent import move_offer

    spent = _payload(20)
    spent["seven_day_opus"] = {
        "utilization": 100.0,
        "resets_at": (NOW + timedelta(days=3)).isoformat(),
    }
    _three_slots(monkeypatch, **{"tok-2": _payload(100), "tok-3": spent, "tok-4": _payload(60)})
    agent = FleetAgent(
        id="agt_1",
        project_id=work.id,
        label="coder-1",
        role="coder",
        pane_id="%1",
        cwd=work.root,
        created_at=datetime.now(tz=UTC),
        account_slot=2,
    )

    offer = move_offer(FleetAgentStatus(agent=agent, state="limited"))

    assert offer is not None and offer.ref == "claude-code:4", offer

    accounts_service.set_disabled("4", True)
    unknown = accounts_service.session_family(None, None)
    shut = accounts_service.move_room(2, family=unknown, now=NOW)
    assert not shut.open and shut.at == NOW + timedelta(days=3)  # its mark's end
    assert accounts_service.move_room(2, family="sonnet", now=NOW).open
