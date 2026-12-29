"""The rail's reads from this laptop's store (``services.rr_local``): studios, what waits, posts.

Each test writes a small board into its own store (``tests/rr_scenes.py``) and reads it through
the same four calls the screen makes. Made-up projects and people.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.cli.ui.rr import RailModel, read_frame
from aisquare.core import store as store_module
from aisquare.core.store import store_session
from aisquare.models import FleetAgent
from aisquare.services import pending, rr_local
from aisquare.services.pending import PendingSources
from aisquare.services.rr_local import FIRST_OPEN_KEY, OLDER_AFTER, LocalRailSource
from aisquare.services.rr_source import ME, TEAM, Counts
from tests.rr_scenes import NOW, agent, answer, line, project, task


def test_studios_stand_in_the_order_they_were_added_pinned_ones_first() -> None:
    project("shop")
    project("billing")
    project("design", pinned=NOW)

    names = [studio.name for studio in LocalRailSource().studios()]

    assert names == ["design", "shop", "billing"]


def test_whom_a_question_waits_for() -> None:
    shop = project("shop")
    line(shop, "May the old size table go?", kind="question", to="owner")
    line(shop, "Who takes the thank-you page?", kind="question")
    line(shop, "Can somebody read the price list?", kind="question", to="everyone")
    line(shop, "Is the test of the basket green?", kind="question", to="shop-coder")
    line(shop, "Can anyone check the colours?", kind="question", to="anyone")
    line(shop, "A plain line, no question", to="owner")

    needs = LocalRailSource().needs()

    assert [(n.line, n.group) for n in needs] == [
        ("May the old size table go?", ME),
        ("Who takes the thank-you page?", ME),
        ("Can somebody read the price list?", TEAM),
        ("Can anyone check the colours?", TEAM),
    ], "rlx pending's words: to nobody is to the person here, to an agent is the agent's"
    assert LocalRailSource().studios()[0].counts == Counts(me=2, team=2, older=0)


def test_an_agent_mark_is_never_shown_as_you() -> None:
    shop = project("shop")
    line(shop, "Why is the retry red?", kind="question", to="team", actor="agent")
    assert LocalRailSource().needs()[0].by == pending.NO_NAME


def test_a_question_waits_until_rlx_pending_ends_it() -> None:
    """One rule, in rlx pending's list: its close ends a question. A note after it ends none,
    and so does a chat line that only names it (``reply_to`` with no close), as in that list."""
    shop = project("shop")
    coder = agent(shop, "design-coder")
    asked = line(shop, "Which basket design do you want?", kind="question", to="owner", by=coder)
    other = line(shop, "May the old size table go?", kind="question", to="owner", by=coder)
    line(shop, "The second one, please.", to="design-coder")
    line(shop, "Yes, the old one may go.", meta={"reply_to": other.id})
    source = LocalRailSource()
    assert [n.comment_id for n in source.needs()] == [asked.id, other.id]

    answer(shop, asked, "The second one.")

    assert [n.comment_id for n in source.needs()] == [other.id]
    assert source.changes(shop, ("local", other.seq)).removed == [asked.id]


def test_a_question_of_the_last_day_is_not_older() -> None:
    """Older is asked more than a day before the first open: a question of this morning stands
    with the new ones on day one, and one of last week is older. Neither ends by age."""
    shop = project("shop")
    line(shop, "Asked this morning?", kind="question", to="owner", at=NOW - timedelta(hours=5))
    line(shop, "Asked last week?", kind="question", to="owner", at=NOW - timedelta(days=6))

    needs = {n.line: n.older for n in LocalRailSource().needs()}

    assert needs == {"Asked this morning?": False, "Asked last week?": True}
    assert LocalRailSource().studios()[0].counts == Counts(me=1, team=0, older=1)


def test_the_first_open_that_the_laptop_kept_decides_what_is_older() -> None:
    """``rlx pending`` keeps when the list was first read: a question after it is never older,
    however long the rail stays closed."""
    shop = project("shop")
    first = NOW - timedelta(days=10)
    with store_session() as store:
        store.set_meta(FIRST_OPEN_KEY, first.isoformat())
    line(shop, "Asked nine days ago?", kind="question", to="owner", at=NOW - timedelta(days=9))
    line(shop, "Asked twelve days ago?", kind="question", to="owner", at=first - OLDER_AFTER * 2)

    needs = {n.line: n.older for n in LocalRailSource().needs()}

    assert needs == {"Asked nine days ago?": False, "Asked twelve days ago?": True}


def test_a_post_is_a_task_with_the_lines_of_it_and_those_that_name_it_alone() -> None:
    shop = project("shop")
    coder = agent(shop, "shop-coder")
    basket = task(shop, "The basket forgets its items")
    wish = task(shop, "A wish list")
    line(shop, "Found it, the session ends too early.", by=coder, task_id=basket.id)
    line(shop, f"#{wish.number} has two drafts now.", by=coder)
    line(shop, f"#{wish.number} and #{basket.number} wait for the same fix.", by=coder)
    line(shop, "The night was quiet.", by=coder)

    posts = LocalRailSource().posts(shop)

    by_title = {p.title: (p.comments, p.last) for p in posts.posts}
    assert by_title == {
        "A wish list": (1, f"shop-coder: #{wish.number} has two drafts now."),
        "The basket forgets its items": (1, "shop-coder: Found it, the session ends too early."),
    }
    assert posts.unplaced == 2, "a line that names two posts, and one that names none"
    assert posts.last_unplaced == "shop-coder: The night was quiet."
    assert posts.posts[0].title == "A wish list", "newest first"


def test_a_line_of_the_person_is_yours() -> None:
    shop = project("shop")
    line(shop, "Please keep the old colours.\nThe new ones are too light.")

    posts = LocalRailSource().posts(shop)

    assert posts.last_unplaced == "you: Please keep the old colours. The new ones are too light."


def test_a_read_after_the_first_counts_only_what_came_in_after_a_position() -> None:
    shop = project("shop")
    billing = project("billing")
    first = line(shop, "A first line")
    source = LocalRailSource()
    assert source.changes(shop, None).snapshot is True
    seen = source.changes(shop, None).seq

    line(shop, "A new line here")
    line(billing, "One in billing")
    line(shop, "And one more?", kind="question", to="owner")

    changes = source.changes(shop, ("local", seen))
    assert (changes.snapshot, changes.lines) == (False, 2)
    assert [n.line for n in changes.needs] == ["And one more?"]
    assert source.changes(shop, ("another store", first.seq)).snapshot is True
    studios = {s.name: s.seq for s in source.studios()}
    assert studios["billing"] > seen and studios["shop"] > seen


def test_a_read_with_nothing_new_reads_no_board_again(monkeypatch: pytest.MonkeyPatch) -> None:
    shop = project("shop")
    line(shop, "A first line")
    source = LocalRailSource()
    source.posts(shop)  # the studio it opens on: read whole
    real = store_module.SqliteStore.events_since
    read: list[str] = []

    def counted(self: store_module.SqliteStore, *args: Any, **kwargs: Any) -> Any:
        read.append(args[0])
        return real(self, *args, **kwargs)

    monkeypatch.setattr(store_module.SqliteStore, "events_since", counted)
    source.studios()
    assert read == [], "nothing moved, so no board is read again"

    line(shop, "A new line here")
    source.studios()
    assert read == [shop], "one line came in: its board is read, and no other"


def test_a_note_that_names_you_is_not_what_waits() -> None:
    """A note that names the owner may ask something or not: the rail shows none of them, as
    ``rlx pending``'s default look reads none."""
    shop = project("shop")
    coder = agent(shop, "shop-coder")
    line(shop, "The owner must tell the bank by noon.", by=coder)
    line(shop, "Please look at the new photos.", to="owner", by=coder)

    source = LocalRailSource()

    assert source.needs() == []
    assert source.studios()[0].counts == Counts(me=0, team=0, older=0)


def test_who_asks_is_the_seats_own_name_never_its_role() -> None:
    """``rlx note --to`` knows a seat by its label: the rail names it so. A seat with no name is
    "an agent", answered in its terminal, never "coder", which several seats share."""
    shop = project("shop")
    named = agent(shop, "design-coder")
    nameless = agent(shop, "", role="coder")
    line(shop, "Which basket design?", kind="question", to="owner", by=named)
    line(shop, "May the old table go?", kind="question", to="owner", by=nameless)
    line(shop, "Is the bank file right?", kind="question", to="owner")

    asked = {n.line: (n.by, n.to) for n in LocalRailSource().needs()}

    assert asked == {
        "Which basket design?": ("design-coder", "design-coder"),
        "May the old table go?": ("an agent", None),
        "Is the bank file right?": ("you", None),
    }


def test_a_seat_of_the_fleet_is_named_by_its_fleet_label() -> None:
    shop = project("shop")
    session = agent(shop, "", role="coder")
    with store_session() as store:
        store.upsert_fleet_agent(
            FleetAgent(
                id="agt_pay",
                project_id=shop,
                label="pay-coder",
                role="coder",
                pane_id="%7",
                session_id=session,
                cwd=Path("/tmp/rr-scenes/shop"),
                created_at=NOW,
            )
        )
    line(shop, "May the old table go?", kind="question", to="owner", by=session)

    (need,) = LocalRailSource().needs()

    assert (need.by, need.to) == ("pay-coder", "pay-coder")


def test_a_question_that_a_newer_line_replaces_waits_no_more() -> None:
    """The board only grows: a question asked again in new words is a new line that names the
    old one, and only the new one waits."""
    shop = project("shop")
    old = line(shop, "May the old table go?", kind="question", to="owner")
    line(
        shop,
        "May the old size table go today?",
        kind="question",
        to="owner",
        meta={"replaces": old.id},
    )

    assert [n.line for n in LocalRailSource().needs()] == ["May the old size table go today?"]


def test_reading_again_and_again_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The window only reads: a minute of reads from the first one on, with new lines between
    them, leaves every table of the store as it was but the lines themselves."""
    shop = project("shop")
    line(shop, "May the old size table go?", kind="question", to="owner")
    source = LocalRailSource()

    def tables() -> dict[str, list[str]]:
        with store_session() as store:
            conn = store._conn  # type: ignore[attr-defined]
            names = [
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            ]
            return {
                n: sorted(repr(tuple(row)) for row in conn.execute(f'SELECT * FROM "{n}"'))
                for n in names
            }

    before = tables()
    for i in range(60):
        if i % 10 == 0:
            line(shop, f"A new line {i}")
        source.studios()
        source.needs()
        source.posts(shop)
        source.changes(shop, ("local", 1))
    after = tables()

    changed = sorted(n for n in set(before) | set(after) if before.get(n) != after.get(n))
    assert changed == ["sqlite_sequence", "team_event"], "only the test's own lines"


def test_the_rail_and_rlx_pending_count_the_same() -> None:
    """One read, one count: what the rail's top row adds up is the head of ``rlx pending``, on
    the same store (a store with no dialog, as the rail reads no pane)."""
    shop, billing = project("shop"), project("billing")
    coder = agent(shop, "shop-coder")
    line(shop, "May the old size table go?", kind="question", to="owner", by=coder)
    line(shop, "Who takes the thank-you page?", kind="question", by=coder)
    line(shop, "Can anyone read the price list?", kind="question", to="all", by=coder)
    line(shop, "Is the test green?", kind="question", to="shop-coder")
    line(billing, "Asked last week?", kind="question", to="owner", at=NOW - timedelta(days=6))
    old = line(billing, "May the bank file go out?", kind="question", to="owner")
    line(
        billing,
        "May the bank file go out today?",
        kind="question",
        to="owner",
        meta={"replaces": old.id},
    )
    closed = line(billing, "Is the invoice page done?", kind="question", to="owner")
    answer(billing, closed)
    line(shop, "The owner must tell the bank by noon.", by=coder)

    studios = LocalRailSource().studios()
    head = pending.list_local_waiting(sources=PendingSources(dialogs=lambda now: [])).counts()

    now = sum(s.counts.me + s.counts.team for s in studios)
    older = sum(s.counts.older for s in studios)
    assert (now, older) == (head["now"], head["older"]) == (4, 1)


def test_a_read_with_nothing_new_opens_the_store_once_and_builds_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The window only reads, and an idle one costs nearly nothing: a read with nothing new
    asks the store once for its newest position, and builds no post and no question again."""
    shop = project("shop")
    coder = agent(shop, "shop-coder")
    for i in range(40):
        line(shop, f"Line {i} of the night.", by=coder, task_id=task(shop, f"Task {i}").id)
    line(shop, "May the old size table go?", kind="question", to="owner", by=coder)
    source = LocalRailSource()
    model = RailModel()
    model.take(read_frame(source, None, None))
    model.take(read_frame(source, model.open_id, model.since))
    opened: list[int] = []
    built: list[str] = []
    real_open, real_one_line = store_module.open_store, rr_local.one_line

    def counted_open() -> store_module.ContextStore:
        opened.append(1)
        return real_open()

    def counted_one_line(text: str) -> str:
        built.append(text)
        return real_one_line(text)

    monkeypatch.setattr(store_module, "open_store", counted_open)
    monkeypatch.setattr(rr_local, "one_line", counted_one_line)

    changed = model.take(read_frame(source, model.open_id, model.since))

    assert (len(opened), built, changed) == (1, [], False), "one look, nothing built, nothing drawn"


# --- an ending written between the rail's two reads of the store -----------------------------


def _between_the_two_reads(monkeypatch: pytest.MonkeyPatch, write: Any) -> None:
    """The rail's next read as a busy store gives it: the boards are read, then ``write`` lands,
    then rlx pending's list is read. Once: the read after it is as always."""
    real = pending.list_local_waiting

    def read(*args: Any, **kwargs: Any) -> pending.PendingRead:
        monkeypatch.setattr(pending, "list_local_waiting", real)
        write()
        return real(*args, **kwargs)

    monkeypatch.setattr(pending, "list_local_waiting", read)


def _persons_answer(shop: str, asked: Any) -> None:
    line(shop, "The second one.", kind="answer", meta={"reply_to": asked.id, "status": "ok"})


@pytest.mark.parametrize("ending", ["a close", "the person's answer"])
def test_an_ending_written_between_the_two_reads_is_counted_as_ended(
    ending: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A line in another studio makes the read; the line that ends the question lands after the
    boards are read and before rlx pending's list is. It still counts as what ended after the
    position the screen let in: the bar can say so."""
    shop, billing = project("shop"), project("billing")
    coder = agent(shop, "design-coder")
    asked = line(shop, "Which basket design do you want?", kind="question", to="owner", by=coder)
    source = LocalRailSource()
    assert [n.comment_id for n in source.needs()] == [asked.id]
    let_in = {s.id: s.seq for s in source.studios()}[shop]

    line(billing, "A line in another studio.")
    if ending == "a close":
        _between_the_two_reads(monkeypatch, lambda: answer(shop, asked, "The second one."))
    else:
        _between_the_two_reads(monkeypatch, lambda: _persons_answer(shop, asked))

    assert source.needs() == []
    assert source.changes(shop, ("local", let_in)).removed == [asked.id]


@pytest.mark.parametrize("between", ["the agent's answer", "the person's answer"])
def test_an_answer_the_rule_does_not_allow_ends_nothing_and_the_allowed_one_ends_it_once(
    between: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent's answer to the person's question names it first and ends nothing (rlx pending's
    rule); the person's answer after it ends it, once. Each of the two lands between the
    rail's two reads in turn, with the key pressed between the two answers."""
    shop, billing = project("shop"), project("billing")
    coder = agent(shop, "design-coder")
    asked = line(shop, "Which basket design do you want?", kind="question", to="owner", by=coder)
    source = LocalRailSource()
    source.needs()
    let_in = {s.id: s.seq for s in source.studios()}[shop]

    def agents() -> None:
        meta: dict[str, object] = {"reply_to": asked.id, "status": "ok"}
        line(shop, "Take the first one.", kind="answer", by=coder, meta=meta)

    if between == "the agent's answer":
        line(billing, "A line in another studio.")
        _between_the_two_reads(monkeypatch, agents)
    else:
        agents()
    assert [n.comment_id for n in source.needs()] == [asked.id], "not ended by the agent"
    assert source.changes(shop, ("local", let_in)).removed == []
    let_in = {s.id: s.seq for s in source.studios()}[shop]  # he lets it in: the key

    if between == "the person's answer":
        line(billing, "One more line in another studio.")
        _between_the_two_reads(monkeypatch, lambda: _persons_answer(shop, asked))
    else:
        _persons_answer(shop, asked)
    assert source.needs() == []
    assert source.changes(shop, ("local", let_in)).removed == [asked.id], "ended once"


def test_where_a_question_ended_is_looked_up_once_for_each_question_that_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cost of knowing where an ending stands: one look in the store for each question that
    ended, and none for a read in which nothing ended."""
    shop = project("shop")
    coder = agent(shop, "design-coder")
    first = line(shop, "Which basket design do you want?", kind="question", to="owner", by=coder)
    second = line(shop, "May the old size table go?", kind="question", to="owner", by=coder)
    source = LocalRailSource()
    source.needs()
    looks: list[str] = []
    real = rr_local._newest_of_its_board

    def where(project_id: str) -> int:
        looks.append(project_id)
        return real(project_id)

    monkeypatch.setattr(rr_local, "_newest_of_its_board", where)
    for n in range(3):
        line(shop, f"A line that ends nothing, {n}.")
        source.needs()
    assert looks == []

    answer(shop, first)
    answer(shop, second)
    source.needs()
    source.needs()
    assert looks == [shop, shop]
