"""Opt-in, as ``tests/test_opencode_native.py`` and on its kit: an opencode session forked while it
works, compacted through its door, and one answer asked for without a window."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter
from aisquare.core.claude_accounts import create_account
from aisquare.models import ClaudeAccount, FleetAgent, FleetAgentStatus
from aisquare.services import fleet, needs, persona_import, settings, team
from tests.opencode_model import Model
from tests.test_opencode_native import AGENT, Kit, opencode_kit
from tests.test_opencode_native_reader import A_CALL, Priced, _page, _rows, _spent, _transcript

#: The suite's own is one that never runs a model (``conftest.no_real_llm_import``); this one's is
#: the stand-in's.
_REAL_MANAGER = persona_import.draft_with_manager

pytestmark = pytest.mark.skipif(
    os.environ.get("AISQUARE_TEST_OPENCODE") != "1", reason="opt-in native opencode test"
)


@pytest.fixture
def model() -> Iterator[Model]:
    with Priced() as running:
        yield running


def _sessions(account: ClaudeAccount) -> dict[str, tuple[str, float]]:
    """Each session of the account as opencode keeps it: its folder and what it cost."""
    database = account.config_dir / "opencode.db"
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as held:
        rows = held.execute("select id, directory, cost from session_v2").fetchall()
    return {name: (folder, cost) for name, folder, cost in rows}


def _started_as_another(kit: Kit, row: FleetAgent, left: str | None) -> None:
    """The copy has said its name: until then the row is on the session it is of."""
    kit.until(lambda: kit.native_id(row) not in (None, left) or None, "the copy's start", row)


def _paid(kit: Kit, row: FleetAgent) -> tuple[int, float]:
    return kit.until(lambda: _spent(row), "its cost", row)


def test_a_fork_has_what_was_said_and_leaves_a_working_agent_to_its_work(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        kit.reaches("waiting", row)
        ran = Path.cwd() / "ran.txt"
        over = Path.cwd() / "over.txt"  # until the copy has answered, however long that takes
        fleet.tell(
            kit.project,
            row.label,
            f"RUN echo once >> {ran}; until [ -e {over} ]; do sleep 0.2; done",
        )
        kit.until(lambda: ran.exists() or None, "its command running", row)

        started = fleet.hand_off(kit.project, row.label, prompt="now the copy")
        fork = started.started.agent
        assert "starts fresh" not in " ".join(started.notes)
        call = kit.answered("now the copy", fork)

        assert any("the first message" in said for said in call.said), call.said
        assert kit.state(row) == "working", "the one it is of is still at its command"
        page = _page(fork)
        assert "the first message" in page and "now the copy" in page
        assert "sleep 0.2" in _page(row), "the source's call"
        over.touch()
        assert kit.native_id(fork) != kit.native_id(row)

        def spent() -> tuple[int, float] | None:
            found = _spent(fork)
            return found if found and found[1] else None

        requests, cost = kit.until(spent, "the fork's own cost", fork)
        assert cost == pytest.approx(requests * A_CALL) and requests <= 2, "none of the source's"
        kit.reaches("waiting", row)
        assert ran.read_text(encoding="utf-8").split() == ["once"]
        held = _sessions(kit.account)
        assert held[str(kit.native_id(fork))][1] == pytest.approx(cost)
        fleet.stop(kit.project, fork.label)
        fleet.stop(kit.project, row.label)


def test_on_another_account_and_back_it_knows_what_was_said_on_each(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        first, second = kit.account, create_account(AGENT)
        (second.config_dir / "opencode.json").write_text(
            json.dumps(model.settings), encoding="utf-8"
        )
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        kit.srv.send_literal(row.pane_id, "half a line")
        kit.until(lambda: "half a line" in kit.screen(row), "the line typed", row)
        with pytest.raises(fleet.FleetError, match="unsent text"):  # it would stay behind
            fleet.switch(kit.project, row.label, to=str(second.slot))
        assert "half a line" in kit.screen(row)
        kit.srv.send_keys(row.pane_id, "C-u")
        kit.until(lambda: "half a line" not in kit.screen(row), "the line cleared", row)
        told = ["the first message"]
        for account, words in ((second, "on the second account"), (first, "back on the first")):
            kit.reaches("waiting", row)
            left = kit.native_id(row)
            moved = fleet.switch(kit.project, row.label, to=str(account.slot))
            assert moved.resumed, moved.notes
            row = moved.started
            assert row.account_slot == account.slot
            _started_as_another(kit, row, left)
            kit.answered("continue exactly where you left off", row)
            fleet.tell(kit.project, row.label, words)
            call = kit.answered(words, row)
            for before in told:
                assert any(before in said for said in call.said), (before, call.said)
                assert before in _page(row)
            told.append(words)
            name = str(kit.native_id(row))
            assert _transcript(row).parent.parent == account.config_dir
            assert name in _sessions(account)
            requests, cost = _paid(kit, row)
            assert cost == pytest.approx(requests * A_CALL) and requests <= 3, "its own alone"
        assert len(_sessions(first)) == 2, "the first of all is there still"
        fleet.stop(kit.project, row.label)


def _at_a_long_command(kit: Kit) -> FleetAgent:
    row = kit.spawn("the first message")
    kit.answered("the first message", row)
    kit.reaches("waiting", row)
    ran = Path.cwd() / "ran.txt"
    fleet.tell(kit.project, row.label, f"RUN echo once >> {ran}; sleep 90")
    kit.until(lambda: ran.exists() or None, "its command running", row)
    return row


@pytest.mark.parametrize("onto", ["another account", "its own"])
def test_what_waits_for_an_agent_at_work_reaches_the_one_in_its_place_once(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch, onto: str
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        second = create_account(AGENT)
        (second.config_dir / "opencode.json").write_text(
            json.dumps(model.settings), encoding="utf-8"
        )
        row = _at_a_long_command(kit)
        news = "the release branch is cut"  # goes with the message, and is read on the board then
        team.add_note(news, to_role=row.label, cwd=kit.project.root)
        assert fleet.tell(kit.project, row.label, "one more thing").typed == "yes"
        moved: fleet.SwitchReceipt | fleet.RestartReceipt
        if onto == "its own":
            moved = fleet.restart(kit.project, row.label)
        else:
            moved = fleet.switch(kit.project, row.label, to=str(second.slot))
        assert moved.resumed, moved.notes
        row = moved.started

        def told(words: str) -> int:
            return sum(one.count(words) for one in model.calls[-1].said)

        kit.until(lambda: told("one more thing") or None, "the message that waited", row)
        kit.reaches("waiting", row)
        assert told("one more thing") == 1, model.calls[-1].said
        handed = [one for one in model.calls[-1].said if "team-delta" in one and news in one]
        assert len(handed) == 1, model.calls[-1].said  # a start pack lists it besides
        fleet.stop(kit.project, row.label)


@pytest.mark.parametrize("was", ["at work", "at its limit"])
def test_what_is_told_at_any_moment_of_a_move_reaches_the_agent(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch, was: str
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        second = create_account(AGENT)
        (second.config_dir / "opencode.json").write_text(
            json.dumps(model.settings), encoding="utf-8"
        )
        if was == "at work":
            row = _at_a_long_command(kit)
        else:
            row = kit.spawn("LIMIT 10800")
            kit.reaches("limited", row)
        told: dict[str, str] = {}
        moved = threading.Event()

        def tells() -> None:
            while not moved.wait(0.3):
                words = f"this is word {len(told) + 1:03}"
                try:
                    told[words] = fleet.tell(kit.project, row.label, words).how
                except fleet.FleetError as exc:  # said plainly: nobody has it
                    told[words] = f"refused: {exc}"

        teller = threading.Thread(target=tells)
        teller.start()
        try:
            now = fleet.switch(kit.project, row.label, to=str(second.slot)).started
        finally:
            moved.set()
            teller.join(30)
        while_moved = "it is being moved" if was == "at work" else "it is limited"
        assert any(while_moved in how for how in told.values()), told
        sent = [words for words, how in told.items() if not how.startswith("refused")]

        def missing() -> list[str]:
            heard = "\n".join(said for call in model.calls[-1:] for said in call.said)
            return [words for words in sent if words not in heard]

        def all_read() -> bool:
            # A message brings ten notes and its turn's end ten more; the others wait for the next.
            if missing() and kit.state(now) == kit.held(now) == "waiting":
                fleet.tell(kit.project, now.label, "read on")
            return not missing()

        try:
            kit.until(all_read, "all that was sent", now)
        except AssertionError as late:
            late.add_note(f"not read: {missing()}, of {told}")
            raise
        fleet.stop(kit.project, now.label, force=True)


def test_an_agent_whose_session_cannot_be_copied_goes_on_where_it_is(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        second = create_account(AGENT)
        (second.config_dir / "opencode.json").write_text(
            json.dumps(model.settings), encoding="utf-8"
        )
        (second.config_dir / "opencode.db").mkdir()
        row = _at_a_long_command(kit)
        left = kit.native_id(row)
        with pytest.raises(fleet.FleetError, match=r"could not be copied .*work$") as said:
            fleet.switch(kit.project, row.label, to=str(second.slot))
        assert str(said.value).endswith(
            "opencode's session import failed: Standalone server exited before reporting readiness "
            "— it stays where it is, and goes on with its work"
        )
        kit.answered("Go on exactly where you left off", row)
        assert kit.native_id(row) == left and kit.now(row).ended_at is None
        assert kit.now(row).account_slot == kit.account.slot
        fleet.stop(kit.project, row.label)


def test_an_agent_at_its_limit_waits_on_where_it_cannot_be_copied_and_else_moves(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        second = create_account(AGENT)
        (second.config_dir / "opencode.json").write_text(
            json.dumps(model.settings), encoding="utf-8"
        )
        (second.config_dir / "opencode.db").mkdir()
        row = kit.spawn("LIMIT 10800")
        kit.reaches("limited", row)
        waits = "too many requests"
        kit.until(lambda: waits in kit.screen(row).lower(), "its own wait", row)
        with pytest.raises(fleet.FleetError, match="nothing was changed"):
            fleet.switch(kit.project, row.label, to=str(second.slot))
        assert kit.state(row) == "limited" and waits in kit.screen(row).lower()

        (second.config_dir / "opencode.db").rmdir()
        moved = fleet.switch(kit.project, row.label, to=str(second.slot))
        assert moved.resumed, moved.notes
        call = kit.answered("continue exactly where you left off", moved.started)
        assert any("LIMIT 10800" in said for said in call.said), call.said
        fleet.stop(kit.project, moved.started.label)


def test_an_agent_that_opencode_does_not_start_is_not_spawned(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launch's own refusal is on its row, for one who does not have the window open."""
    with opencode_kit(model, monkeypatch) as kit:
        (kit.account.config_dir / "opencode.json").write_text("{ no settings", encoding="utf-8")
        with pytest.raises(fleet.DiedAtStart, match=r"ended as it started: .*opencode.json"):
            kit.spawn("the first message")
        (status,) = fleet.list_agents(kit.project)
        assert status.state == "exited" and "opencode.json" in (status.detail or "")
        assert model.calls == []


def test_an_agent_whose_account_lacks_its_model_needs_its_person(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode starts all the same and only its first turn fails, so the window looks at rest."""
    with opencode_kit(model, monkeypatch) as kit:
        row = fleet.spawn(
            kit.project,
            "coder",
            agent=AGENT,
            account=str(kit.account.slot),
            agent_args=("--model", "other/gone"),
            worktree=False,
            prompt="the first message",
        ).agent

        def failed() -> FleetAgentStatus | None:
            shown = {each.agent.id: each for each in fleet.list_agents(kit.project)}[row.id]
            return shown if shown.turn_failed else None

        shown = kit.until(failed, "its failed turn", row)
        assert needs.agent_need(shown) == needs.FAILED
        assert shown.turn_failed == "model_unavailable: Model unavailable: other/gone"
        assert needs.agent_said(shown, needs.FAILED) == (
            f"{row.label} lacks its model: open it to pick one"
        )
        fleet.stop(kit.project, row.label)


def test_a_summary_is_asked_for_with_a_draft_in_the_box_and_a_new_start_pack_follows(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        kit.reaches("waiting", row)
        kit.srv.run("send-keys", "-t", row.pane_id, "-l", "half a line")
        kit.until(lambda: "half a line" in kit.screen(row) or None, "the draft", row)
        since, journal = datetime.now(tz=UTC), _transcript(row)
        reader = get_adapter(AGENT).transcript_reader
        assert reader is not None

        done = fleet.compact(kit.now(row), "/compact", keep="KEEP THIS", acked=lambda: False)

        assert done.refused is None, done
        kit.until(lambda: reader.compacted_since(journal, since) or None, "the summary", row)
        (asked,) = model.summaries
        assert "KEEP THIS" in asked.said[-2] and "KEEP THIS" not in asked.said[-1]
        assert "half a line" in "\n".join(_rows(kit, row))

        def packs() -> int | None:
            held = journal.read_text(encoding="utf-8").count('"type":"context"')
            return held if held == 2 else None

        kit.until(packs, "the start pack after it", row)
        assert kit.state(row) == "waiting", "a summary at rest is no turn"
        kit.srv.run("send-keys", "-t", row.pane_id, "C-u")
        fleet.tell(kit.project, row.label, "after the summary")
        call = kit.answered("after the summary", row)
        assert not any("the first message" in said for said in call.said)
        fleet.stop(kit.project, row.label)


def test_one_answer_without_a_window_is_offered_nothing_and_leaves_nothing(
    model: Model, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = {"name": "skeptic", "description": "Doubts.", "body": "You are one.", "notes": []}
    model.answer = f"```json\n{json.dumps(draft)}\n```"
    with opencode_kit(model, monkeypatch) as kit:
        row = kit.spawn("the first message")
        kit.answered("the first message", row)
        before = _sessions(kit.account)

        settings.bind_role("manager", agent=AGENT, account=str(kit.account.slot))
        found = _REAL_MANAGER("Doubt it all.\nRUN echo no", condense=False)

        assert found.name == "skeptic"
        asked = [call for call in model.asides if any("Doubt it all" in s for s in call.said)]
        assert len(asked) == 1 and not asked[0].body.get("tools")
        assert _sessions(kit.account).keys() == before.keys()
        fleet.stop(kit.project, row.label)
