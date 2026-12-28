"""``services.pending``: what waits for the person on this laptop, read from the local store.

Made-up people (Mira, Tomas), made-up projects (shop, payments) and a fixed clock. Every line
is written through the store, as the board writes it; the dialogs come from a fake source.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core.ids import new_event_id, new_task_id
from aisquare.core.store import store_session
from aisquare.core.workspace import project_id_for
from aisquare.models import ProjectInfo, TeamEvent, TeamSession, TeamTask
from aisquare.services import pending

NOW = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)


def _project(tmp_path: Path, name: str) -> ProjectInfo:
    root = tmp_path / name
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    info = ProjectInfo(id=project_id_for(root), root=root, linked_repos=[])
    with store_session() as store:
        store.onboard_project(info)
    return info


def _agent(project: ProjectInfo, label: str) -> str:
    """A session of an agent called ``label`` on ``project``'s board: its id."""
    session_id = f"ses-{label}"
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id=session_id,
                project_id=project.id,
                role="coder",
                label=label,
                started_at=NOW - DAY,
                last_seen_at=NOW,
            )
        )
    return session_id


def _line(
    project: ProjectInfo,
    text: str,
    *,
    kind: str = "question",
    to: str | None = None,
    ago: timedelta = 5 * MINUTE,
    session: str | None = None,
    meta: dict[str, object] | None = None,
    actor: str | None = None,
) -> TeamEvent:
    with store_session() as store:
        return store.add_team_event(
            TeamEvent(
                id=new_event_id(),
                project_id=project.id,
                session_id=session,
                kind=kind,
                text=text,
                to_role=to,
                created_at=NOW - ago,
                meta=meta,
                actor=actor,
            )
        )


class FakeDialogs:
    """The dialogs a test says are open, or a read that fails."""

    def __init__(self) -> None:
        self.open: list[pending.Dialog] = []
        self.fails = False

    def __call__(self, now: datetime) -> Sequence[pending.Dialog]:
        if self.fails:
            raise RuntimeError("tmux did not answer")
        return list(self.open)


@pytest.fixture
def dialogs() -> FakeDialogs:
    return FakeDialogs()


@pytest.fixture
def shop(tmp_path: Path) -> ProjectInfo:
    return _project(tmp_path, "shop")


def _read(
    dialogs: FakeDialogs,
    *,
    now: datetime = NOW,
    since: int | None = None,
    person: str | None = None,
    first_look: bool = False,
    notes: bool = True,
) -> pending.PendingRead:
    """A read with the notes (``rlx pending --notes``), unless a test says otherwise."""
    return pending.list_local_waiting(
        person,
        sources=pending.PendingSources(dialogs=dialogs),
        now=now,
        since=since,
        first_look=first_look,
        notes=notes,
    )


def _first_look(dialogs: FakeDialogs, at: datetime = NOW) -> None:
    """The person's first look, at ``at``: it stores when that was."""
    _read(dialogs, now=at, first_look=True)


def _settings() -> dict[str, str]:
    with store_session() as store:
        return store.list_meta("pending")


def _by_text(read: pending.PendingRead) -> dict[str, pending.WaitingItem]:
    return {item.text: item for item in read.items}


def test_source_key_is_the_lines_own_id_never_board_and_seq(
    tmp_path: Path, shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    payments = _project(tmp_path, "payments")
    a = _line(shop, "Which of the two basket designs do you want?")
    b = _line(payments, "Why is the invoice test red?")
    read = _read(dialogs)
    items = _by_text(read)
    assert items["Which of the two basket designs do you want?"].id == a.id
    assert items["Which of the two basket designs do you want?"].source == pending.Source(
        "board", a.id
    )
    assert items["Why is the invoice test red?"].source.key == b.id
    assert items["Why is the invoice test red?"].seq == b.seq
    assert {item.project for item in read.items} == {shop.id, payments.id}
    assert items["Why is the invoice test red?"].project_name == "payments"


def test_unnamed_question_is_the_laptop_owner_and_a_fresh_one_waits_now(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    _line(shop, "Which blue do we take?", to=None)
    _line(shop, "May the old guide go?", to="owner")
    _line(shop, "Tomas, may I merge?", to="coder-2")
    items = _by_text(_read(dialogs))
    assert items["Which blue do we take?"].audience == "me"
    assert items["Which blue do we take?"].group == "now"
    assert items["May the old guide go?"].audience == "me"
    assert "Tomas, may I merge?" not in items, "a question to an agent is not the person's"


def test_a_question_of_the_last_day_is_not_older_and_one_of_two_days_is(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    _line(shop, "Asked an hour before the first look?", ago=timedelta(hours=1))
    _line(shop, "Asked two days before the first look?", ago=2 * DAY)
    items = _by_text(_read(dialogs))
    assert timedelta(hours=24) == pending.OLDER_AFTER
    assert items["Asked an hour before the first look?"].group == "now"
    assert items["Asked two days before the first look?"].group == "older"


def test_nothing_ends_by_age(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    asker = _agent(shop, "design-coder")
    _line(shop, "Choose the blue or the plain logo?", session=asker, ago=3 * DAY)
    _first_look(dialogs)
    _line(shop, "The logo is on hold.", kind="note", session=asker, ago=-MINUTE)
    for later in (DAY, 7 * DAY, 60 * DAY):
        items = _by_text(_read(dialogs, now=NOW + later))
        assert "Choose the blue or the plain logo?" in items, later
        assert items["Choose the blue or the plain logo?"].group == "older"


def test_only_explicit_link_ends_an_old_question(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    keep = _line(shop, "Rename the invoice page?", ago=8 * DAY)
    gone = _line(shop, "May the old size table go?", ago=9 * DAY)
    _line(shop, "Answered in a chat: yes.", kind="note", meta={"reply_to": gone.id})
    assert {i.id for i in _read(dialogs).items} == {keep.id, gone.id}
    pending.close_waiting(str(gone.seq), "settled in a call", now=NOW)
    left = {i.id for i in _read(dialogs).items}
    assert left == {keep.id}
    with pytest.raises(pending.NotWaiting):
        pending.close_waiting(str(gone.seq), now=NOW)


def test_closed_old_question_keeps_reason_and_line(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    gone = _line(shop, "Keep the paper invoice for one more month?", ago=11 * DAY)
    closed = pending.close_waiting(gone.id, "the bank said no", now=NOW)
    assert closed.id == gone.id
    with store_session() as store:
        assert store.get_event(gone.id) is not None, "closing is history, not deletion"
        marks = [
            e
            for e in store.events_since(shop.id, gone.seq, limit=10)
            if (e.meta or {}).get(pending.MARK) == "close"
        ]
    assert len(marks) == 1
    assert marks[0].meta is not None
    assert marks[0].meta["reply_to"] == gone.id
    assert marks[0].meta["why"] == "the bank said no"
    assert "the owner" not in marks[0].text.lower(), "a mark names nobody, so it waits for nobody"
    assert "paper invoice" not in marks[0].text, "a mark holds ids and the reason, not the words"


def test_the_agent_that_asked_hears_the_close(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    asker = _agent(shop, "design-coder")
    line = _line(shop, "Choose the blue or the plain logo?", session=asker)
    pending.close_waiting(str(line.seq), "the plain one", now=NOW)
    with store_session() as store:
        mark = store.events_since(shop.id, line.seq, limit=5)[-1]
    assert (mark.to_role, mark.session_id, mark.actor) == ("design-coder", None, "user")


def test_a_second_mark_at_once_writes_nothing(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    line = _line(shop, "Rename the invoice page?")
    item = pending.find_waiting(
        str(line.seq), sources=pending.PendingSources(dialogs=dialogs), now=NOW
    )
    assert pending._write_mark(item, "close", "first") is True
    assert pending._write_mark(item, "close", "second") is False
    with store_session() as store:
        marks = [e for e in store.lines_after(line.seq, ("note",)) if e.meta]
    assert len(marks) == 1


def test_close_many_closes_none_when_one_does_not_wait(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    a = _line(shop, "Rename the invoice page?")
    b = _line(shop, "May the old size table go?")
    with pytest.raises(pending.NotWaiting):
        pending.close_many([str(a.seq), "999999"], now=NOW)
    assert {i.id for i in _read(dialogs).items} == {a.id, b.id}
    pending.close_many([str(a.seq), b.id], now=NOW)
    assert _read(dialogs).items == ()


def test_note_naming_the_person_is_not_sure_and_another_persons_is_not_listed(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    asker = _agent(shop, "shop-coder")
    _line(shop, "The owner must tell the bank by noon.", kind="note", session=asker)
    _line(shop, "Mira must say yes to the new prices first.", kind="result", session=asker)
    _line(shop, "Tomas must check the tax rule.", kind="note", session=asker)
    _line(shop, "A plain line.", kind="note", session=asker)
    _line(shop, "The owner must sign the form.", kind="note", to="manager", session=asker)
    _line(shop, "Logs are in docs/mira/work and @mira and mira.k@example.com.", kind="note")
    _line(shop, "Miranda wrote the guide.", kind="note")
    _line(shop, "MIRA decides the colour.", kind="note")
    _line(shop, "This waits for Mira's word.", kind="note")
    before = _by_text(_read(dialogs))
    assert before["The owner must tell the bank by noon."].group == "not_sure"
    assert "Mira must say yes to the new prices first." not in before, "no name is kept yet"
    assert "A plain line." not in before
    pending.set_person("Mira")
    after = _by_text(_read(dialogs))
    assert after["Mira must say yes to the new prices first."].group == "not_sure"
    assert after["Mira must say yes to the new prices first."].asker == "shop-coder"
    assert "Tomas must check the tax rule." not in after
    assert "A plain line." not in after
    assert "The owner must sign the form." not in after, "a note to a seat is between agents"
    assert "Logs are in docs/mira/work and @mira and mira.k@example.com." not in after
    assert "Miranda wrote the guide." not in after
    assert after["MIRA decides the colour."].group == "not_sure"
    assert after["This waits for Mira's word."].group == "not_sure"


def test_a_note_to_the_owner_waits_even_when_its_words_name_nobody(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    _line(shop, "The cover is ready for a look.", kind="note", to="owner")
    _line(shop, "The cover is ready for review.", kind="note", to="coder-2")
    items = _by_text(_read(dialogs))
    assert items["The cover is ready for a look."].group == "not_sure"
    assert "The cover is ready for review." not in items


def test_names_a_person_with_names_of_real_shape() -> None:
    people = ("Dev A", "Dev B", "Mira")
    said = {
        "Mira must tell the bank by noon.": "Mira",
        "MIRA decides.": "Mira",
        "This waits for Mira's word.": "Mira",
        "Dev B must sign the form.": "Dev B",
        "dev a, may I merge?": "Dev A",
        "The owner picks the cover.": "the owner",
        "The user must approve the release.": "the user",
        "Miranda wrote the guide.": None,
        "Plan B is ready.": None,
        "Phase A passed.": None,
        "Logs are in docs/mira/work.": None,
        "Ask @mira on the chat.": None,
        "Write to mira.k@example.com.": None,
        "The mira-laptop is slow.": None,
        "A plain line.": None,
    }
    for text, name in said.items():
        assert pending.names_a_person(text, people=people) == name, text
    assert pending.names_a_person("Tomas must check.", "Tomas") == "Tomas"
    assert pending.names_a_person("Mira K. signs.", "Mira K., Mira") == "Mira K."


def test_notes_that_ask_stand_first_in_their_group(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    _line(shop, "The owner must pick a cover.", kind="note", ago=3 * MINUTE * 10)
    _line(shop, "The owner was told about the build.", kind="note", ago=MINUTE)
    notes = [i.text for i in _read(dialogs).items if i.group == "not_sure"]
    assert notes == ["The owner must pick a cover.", "The owner was told about the build."]


def test_a_note_ages_but_stays_not_sure(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    _line(shop, "The owner picks the cover image.", kind="note", ago=timedelta(hours=1))
    _first_look(dialogs)
    item = _by_text(_read(dialogs, now=NOW + 30 * DAY))["The owner picks the cover image."]
    assert item.group == "not_sure"


def test_notes_from_before_the_line_of_older_are_counted_not_listed(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    for i in range(4):
        _line(shop, f"The owner signs list {i}.", kind="note", ago=(i + 2) * DAY)
    _line(shop, "The owner signs the new list.", kind="note", ago=MINUTE)
    read = _read(dialogs)
    assert [i.text for i in read.items] == ["The owner signs the new list."]
    assert read.earlier == 4
    assert read.counts()["not_sure"] == 1, "the head counts only what the group lists"
    every = pending.list_local_waiting(
        sources=pending.PendingSources(dialogs=dialogs), now=NOW, with_earlier=True
    )
    assert every.earlier == 4
    assert len([i for i in every.items if i.group == "not_sure"]) == 5


def test_mine_moves_a_note_to_now_and_close_ends_it(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    kept = _line(shop, "The owner picks the cover image.", kind="note")
    other = _line(shop, "The owner may want the second host.", kind="note")
    moved = pending.take_note(str(kept.seq), now=NOW)
    assert moved.group == "now"
    pending.close_waiting(str(other.seq), "not for me", now=NOW)
    items = _by_text(_read(dialogs))
    assert items["The owner picks the cover image."].group == "now"
    assert "The owner may want the second host." not in items


def test_since_gives_what_came_and_what_ended(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    old = _line(shop, "Rename the invoice page?", ago=DAY)
    first = _read(dialogs)
    assert first.seq >= old.seq
    new = _line(shop, "Which of the two charts goes on page one?", ago=-MINUTE)
    pending.close_waiting(str(old.seq), now=NOW)
    later = _read(dialogs, since=first.seq)
    assert [item.id for item in later.items] == [new.id]
    assert later.ended == (old.id,)
    assert later.seq > new.seq
    again = _read(dialogs, since=later.seq)
    assert again.items == () and again.ended == ()


def test_since_resends_a_note_that_moved_to_now(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    note = _line(shop, "The owner picks the cover image.", kind="note")
    first = _read(dialogs)
    pending.take_note(str(note.seq), now=NOW)
    later = _read(dialogs, since=first.seq)
    assert [(item.id, item.group) for item in later.items] == [(note.id, "now")]


def test_dialog_ends_only_when_its_source_disappears(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    dialog = pending.Dialog(
        id="need-1",
        project=shop.id,
        project_name="shop",
        agent="pay-coder",
        text="Allow the test retry?",
        since=NOW - MINUTE,
        kind="permission",
    )
    dialogs.open = [dialog]
    read = _read(dialogs)
    item = _by_text(read)["Allow the test retry?"]
    assert (item.group, item.source.type, item.number, item.asker) == (
        "now",
        "dialog",
        pending.dialog_number("need-1"),
        "pay-coder",
    )
    assert item.number.startswith("d") and len(item.number) == 5
    dialogs.fails = True
    stale = _read(dialogs)
    assert "Allow the test retry?" in _by_text(stale), "a failed read never closes a dialog"
    dialogs.fails = False
    dialogs.open = []
    assert "Allow the test retry?" not in _by_text(_read(dialogs))


def test_failed_read_keeps_last_good_items_and_marks_stale(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    _line(shop, "Which blue do we take?")
    dialogs.open = [
        pending.Dialog("need-2", shop.id, "shop", "web-coder", "Run the build?", NOW, "question")
    ]
    good = _read(dialogs)
    assert good.stale == ()
    dialogs.fails = True
    bad = _read(dialogs)
    assert bad.stale == ("dialogs",)
    assert {i.text for i in bad.items} == {i.text for i in good.items}


def test_first_open_is_stored_once_and_looking_writes_no_line(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    _line(shop, "Which blue do we take?")
    with store_session() as store:
        lines = store.newest_event_seq()
    before = _settings()
    looked = _read(dialogs, now=NOW)
    assert (looked.first_open, looked.first_look_kept) == (NOW, False), "counts from now"
    assert _settings() == before, "a look that is not a person's first look writes nothing"
    first = _read(dialogs, now=NOW, first_look=True)
    kept = _settings()
    assert kept == {**before, pending.FIRST_OPEN_KEY: NOW.isoformat()}
    second = _read(dialogs, now=NOW + 3 * DAY, first_look=True)
    third = _read(dialogs, now=NOW + 4 * DAY)
    assert first.first_open == NOW == second.first_open == third.first_open
    assert _settings() == kept, "the first look is stored once"
    with store_session() as store:
        assert store.newest_event_seq() == lines


def test_counts_are_counted_from_the_items(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    _line(shop, "Which blue do we take?")
    _line(shop, "Rename the invoice page?", ago=8 * DAY)
    _line(shop, "The owner picks the cover image.", kind="note")
    read = _read(dialogs)
    assert read.counts() == {"now": 1, "not_sure": 1, "older": 1}


def test_a_team_question_is_the_teams(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    _line(shop, "Who takes the release notes?", to="team")
    item = _by_text(_read(dialogs))["Who takes the release notes?"]
    assert (item.audience, item.group) == ("team", "now")


def test_a_slow_dialog_scan_leaves_the_last_good_ones_and_says_so(
    shop: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    dialog = pending.Dialog("need-9", shop.id, "shop", "web-coder", "Run the build?", NOW, "plan")
    slow = {"wait": 0.0}

    def scan(now: datetime) -> Sequence[pending.Dialog]:
        time.sleep(slow["wait"])
        return [dialog]

    sources = pending.PendingSources(dialogs=scan)
    first = pending.list_local_waiting(sources=sources, now=NOW)
    assert first.stale == () and [i.text for i in first.items] == ["Run the build?"]
    monkeypatch.setattr(pending, "DIALOG_WAIT", 0.05)
    slow["wait"] = 1.0
    started = time.monotonic()
    late = pending.list_local_waiting(sources=sources, now=NOW)
    assert time.monotonic() - started < 0.8, "a look does not wait for a slow scan"
    assert late.stale == ("dialogs",) and [i.text for i in late.items] == ["Run the build?"]


def test_a_close_reads_no_dialogs(shop: ProjectInfo) -> None:
    line = _line(shop, "Rename the invoice page?")
    asked: list[datetime] = []

    def scan(now: datetime) -> Sequence[pending.Dialog]:
        asked.append(now)
        return []

    sources = pending.PendingSources(dialogs=scan)
    assert pending.find_waiting(str(line.seq), sources=sources, now=NOW).id == line.id
    pending.close_waiting(str(line.seq), now=NOW)
    assert asked == [], "a line's number needs no scan of the panes"


def test_the_asker_is_the_seats_name_never_the_role_word(shop: ProjectInfo) -> None:
    named = _agent(shop, "design-coder")
    unnamed = "ses-no-label"
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id=unnamed, project_id=shop.id, role="coder", started_at=NOW, last_seen_at=NOW
            )
        )
        assert pending.asker_name(store, named) == "design-coder"
        assert pending.asker_name(store, unnamed) is None
        assert pending.asker_name(store, None) is None
    _line(shop, "Which logo?", session=unnamed)
    _line(shop, "Which font?", session=named)
    items = _by_text(_read(FakeDialogs()))
    assert items["Which logo?"].asker == "an agent"
    assert items["Which font?"].asker == "design-coder"


def test_the_default_read_reads_no_notes_but_a_taken_one(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    question = _line(shop, "Which logo?")
    taken = _line(shop, "The owner picks the cover image.", kind="note")
    _line(shop, "The owner may want the second host.", kind="note")
    plain = _read(dialogs, notes=False)
    assert [i.id for i in plain.items] == [question.id]
    assert plain.counts()["not_sure"] == 0 and plain.earlier == 0
    pending.take_note(str(taken.seq), now=NOW)
    after = _read(dialogs, notes=False)
    assert {(i.id, i.group) for i in after.items} == {(question.id, "now"), (taken.id, "now")}


def test_a_close_reads_one_line_not_the_list(
    shop: ProjectInfo, dialogs: FakeDialogs, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = _line(shop, "Rename the invoice page?", ago=3 * DAY)
    note = _line(shop, "The owner picks the cover image.", kind="note")

    def no_list(*args: object, **kw: object) -> pending.PendingRead:
        raise AssertionError("a close of a number read the whole list")

    monkeypatch.setattr(pending, "list_local_waiting", no_list)
    assert pending.find_waiting(str(line.seq), now=NOW).group == "older"
    assert pending.take_note(str(note.seq), now=NOW).group == "now"
    assert pending.close_waiting(line.id, now=NOW).id == line.id
    with pytest.raises(pending.NotWaiting, match="is closed already"):
        pending.close_waiting(str(line.seq), now=NOW)
    with pytest.raises(pending.NotWaiting):
        pending.take_note(str(note.seq), now=NOW)


def test_a_replaced_question_waits_no_more(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    old = _line(shop, "Use the first host for the retry?", ago=2 * DAY)
    first = _read(dialogs)
    new = _line(shop, "Use the second host for the retry?", meta={"replaces": old.id})
    read = _read(dialogs)
    assert [i.id for i in read.items] == [new.id], "a replaced question waits no more"
    assert read.items[0].replaces == old.id
    later = _read(dialogs, since=first.seq)
    assert [i.id for i in later.items] == [new.id] and later.ended == (old.id,)
    with pytest.raises(pending.NotWaiting):
        pending.find_waiting(str(old.seq), now=NOW)


def test_a_line_to_an_agent_that_replaces_a_question_ends_it(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    old = _line(shop, "May the old size table go?")
    _line(
        shop, "Settled: the size table goes.", kind="note", to="coder-2", meta={"replaces": old.id}
    )
    assert _read(dialogs).items == (), "the replacing line is an agent's, and it ends the question"


def test_an_ok_answer_ends_its_question_and_since_reports_it(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    asked = _line(shop, "Use the second host?", to="owner")
    _line(
        shop,
        "Use the second host.",
        kind="answer",
        meta={"reply_to": asked.id, "status": "ok"},
    )
    assert _read(dialogs).items == ()
    assert _read(dialogs, since=asked.seq).ended == (asked.id,)
    with pytest.raises(pending.NotWaiting, match="answered already"):
        pending.find_waiting(
            str(asked.seq), sources=pending.PendingSources(dialogs=dialogs), now=NOW
        )


@pytest.mark.parametrize("status", ["question_changed", "stopped"])
def test_a_stale_or_stopped_answer_does_not_end_its_question(
    shop: ProjectInfo, dialogs: FakeDialogs, status: str
) -> None:
    asked = _line(shop, "Use the second host?", to="owner")
    _line(
        shop, "Use the second host.", kind="answer", meta={"reply_to": asked.id, "status": status}
    )
    assert [item.id for item in _read(dialogs).items] == [asked.id]


def test_an_agents_ok_answer_does_not_end_an_only_you_question(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    writer = _agent(shop, "answerer")
    asked = _line(
        shop,
        "Please merge draft 12: it is green.",
        to="team",
        session=writer,
        meta={"agent_may": True, "only_you": True},
    )
    _line(
        shop,
        "Merge it.",
        kind="answer",
        session=writer,
        meta={"reply_to": asked.id, "status": "ok"},
    )
    assert [item.id for item in _read(dialogs).items] == [asked.id]


def test_a_no_session_agent_mark_does_not_close_only_you(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    asked = _line(
        shop,
        "Please merge draft 12: it is green.",
        to="team",
        meta={"agent_may": True, "only_you": True},
    )
    _line(
        shop,
        "Merge it.",
        kind="answer",
        actor="agent",
        meta={"reply_to": asked.id, "status": "ok"},
    )
    assert [item.id for item in _read(dialogs).items] == [asked.id]


def test_a_no_session_agent_mark_is_named_an_agent(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    _line(shop, "Why is the retry red?", to="team", actor="agent")
    assert _read(dialogs).items[0].asker == "an agent"


def test_a_replace_counts_only_from_the_writer_of_the_line_it_names(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    a = _agent(shop, "design-coder")
    b = _agent(shop, "shop-coder")
    asked = _line(shop, "Choose the blue or the plain logo?", session=a)
    _line(shop, "Settled, take the blue.", kind="note", session=b, meta={"replaces": asked.id})
    read = _read(dialogs)
    assert [i.id for i in read.items] == [asked.id], "another agent's copied id ends nothing"
    assert pending.find_waiting(str(asked.seq), now=NOW).id == asked.id
    own = _line(shop, "Choose the blue logo?", session=a, meta={"replaces": asked.id})
    assert [i.id for i in _read(dialogs).items] == [own.id], "its writer may replace it"
    nobody = _line(shop, "Keep the old guide?")
    _line(shop, "Keep the new guide?", session=b, meta={"replaces": nobody.id})
    assert nobody.id in {i.id for i in _read(dialogs).items}, "a session cannot replace no one's"
    _line(shop, "Keep the newest guide?", meta={"replaces": nobody.id})
    assert nobody.id not in {i.id for i in _read(dialogs).items}, "no session replaces no one's"


class _Tty:
    def __init__(self, tty: bool) -> None:
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


def test_a_person_runs_this_is_a_terminal_with_no_agents_mark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    from aisquare.core import prompt_origin

    monkeypatch.setattr(prompt_origin, "origin_sender", lambda: prompt_origin.HUMAN)
    for stdin, stdout, person in ((True, True, True), (True, False, False), (False, True, False)):
        monkeypatch.setattr(sys, "stdin", _Tty(stdin))
        monkeypatch.setattr(sys, "stdout", _Tty(stdout))
        assert pending.a_person_runs_this() is person, (stdin, stdout)
    monkeypatch.setattr(sys, "stdin", _Tty(True))
    monkeypatch.setattr(sys, "stdout", _Tty(True))
    assert pending.a_person_runs_this() is True, "the control: a person in a terminal"
    monkeypatch.setattr(prompt_origin, "origin_sender", lambda: prompt_origin.AGENT)
    assert pending.a_person_runs_this() is False, "an agent's pane is a terminal too"
    monkeypatch.undo()
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", "agt_made_up")
    assert pending.in_agent_session() is True, "rlx's own sign of an agent"


def test_the_reader_by_itself_reads_no_pane(
    shop: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.services import remote_needs

    scanned: list[str] = []

    def no_scan(*args: object, **kw: object) -> list[object]:
        # A flag, not only a raise: the dialog thread swallows what a scan raises, so a raise
        # alone would show only as a stale list.
        scanned.append("a pane was read")
        raise RuntimeError("the reader scanned the panes by itself")

    monkeypatch.setattr(remote_needs, "scan_needs_you", no_scan)
    monkeypatch.setattr(remote_needs, "live_needs_sources", no_scan)
    line = _line(shop, "Which logo?")
    read = pending.list_local_waiting(now=NOW)
    assert [i.id for i in read.items] == [line.id]
    assert pending.find_waiting(str(line.seq), now=NOW).id == line.id
    with pytest.raises(pending.NotWaiting):
        pending.find_waiting("d0a1b", now=NOW)
    assert scanned == [], "the reader by itself read a pane"
    assert read.stale == ()


def test_the_task_of_a_line_is_kept(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    with store_session() as store:
        task, _ = store.upsert_task(
            TeamTask(
                id=new_task_id(),
                project_id=shop.id,
                key="basket-designs",
                title="Basket designs",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        event = store.add_team_event(
            TeamEvent(
                id=new_event_id(),
                project_id=shop.id,
                kind="question",
                text="Which of the two basket designs do you want?",
                task_id=task.id,
                created_at=NOW,
            )
        )
    item = _by_text(_read(dialogs))[event.text]
    assert item.task_id == task.id


def test_json_keeps_every_field_and_the_whole_text(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    long = "Start. " + "one two three four five six seven " * 29 + "End?"
    _line(shop, long)
    item = _by_text(_read(dialogs))[long]
    data = item.as_json()
    assert data["text"] == long
    assert len(str(data["summary"])) <= 80
    for name in (
        "id",
        "seq",
        "source",
        "project",
        "project_name",
        "group",
        "audience",
        "kind",
        "asker",
        "task_id",
        "created",
        "ends_with",
        "replaces",
        "words_version",
        "stopped",
        "local_write_id",
        "detail",
    ):
        assert name in data, name
