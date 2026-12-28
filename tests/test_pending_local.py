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
) -> pending.PendingRead:
    return pending.list_local_waiting(
        person, sources=pending.PendingSources(dialogs=dialogs), now=now, since=since
    )


def _first_look(dialogs: FakeDialogs, at: datetime = NOW) -> None:
    """The laptop's first look, at ``at``: it stores when that was."""
    _read(dialogs, now=at)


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
    assert pending.OLDER_AFTER == timedelta(hours=24)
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
    pending.close(str(gone.seq), "settled in a call", now=NOW)
    left = {i.id for i in _read(dialogs).items}
    assert left == {keep.id}
    with pytest.raises(pending.NotWaiting):
        pending.close(str(gone.seq), now=NOW)


def test_closed_old_question_keeps_reason_and_line(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    gone = _line(shop, "Keep the paper invoice for one more month?", ago=11 * DAY)
    closed = pending.close(gone.id, "the bank said no", now=NOW)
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


def test_note_naming_the_person_is_not_sure_and_another_persons_is_not_listed(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    asker = _agent(shop, "shop-coder")
    _line(shop, "The owner must tell the bank by noon.", kind="note", session=asker)
    _line(shop, "Mira must say yes to the new prices first.", kind="result", session=asker)
    _line(shop, "Tomas must check the tax rule.", kind="note", session=asker)
    _line(shop, "A plain line.", kind="note", session=asker)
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


def test_a_note_ages_but_stays_not_sure(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    _line(shop, "The owner picks the cover image.", kind="note", ago=5 * DAY)
    item = _by_text(_read(dialogs))["The owner picks the cover image."]
    assert item.group == "not_sure"


def test_mine_moves_a_note_to_now_and_close_ends_it(
    shop: ProjectInfo, dialogs: FakeDialogs
) -> None:
    kept = _line(shop, "The owner picks the cover image.", kind="note")
    other = _line(shop, "The owner may want the second host.", kind="note")
    moved = pending.mine(str(kept.seq), now=NOW)
    assert moved.group == "now"
    pending.close(str(other.seq), "not for me", now=NOW)
    items = _by_text(_read(dialogs))
    assert items["The owner picks the cover image."].group == "now"
    assert "The owner may want the second host." not in items


def test_since_gives_what_came_and_what_ended(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    old = _line(shop, "Rename the invoice page?", ago=DAY)
    first = _read(dialogs)
    assert first.seq >= old.seq
    new = _line(shop, "Which of the two charts goes on page one?", ago=-MINUTE)
    pending.close(str(old.seq), now=NOW)
    later = _read(dialogs, since=first.seq)
    assert [item.id for item in later.items] == [new.id]
    assert later.ended == (old.id,)
    assert later.seq > new.seq
    again = _read(dialogs, since=later.seq)
    assert again.items == () and again.ended == ()


def test_since_resends_a_note_that_moved_to_now(shop: ProjectInfo, dialogs: FakeDialogs) -> None:
    note = _line(shop, "The owner picks the cover image.", kind="note")
    first = _read(dialogs)
    pending.mine(str(note.seq), now=NOW)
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
        "d1",
        "pay-coder",
    )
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
    first = _read(dialogs, now=NOW)
    second = _read(dialogs, now=NOW + 3 * DAY)
    assert first.first_open == NOW == second.first_open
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
