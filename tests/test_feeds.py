"""Feeds (``services.feeds``): the item, the filter, ``items`` and ``feeds``, and the two feeds
that need no connection, the questions on the boards and the agents at a dialog.

Every test has its own home. The fleet's agents run in the fleet tests' in-memory tmux."""

from __future__ import annotations

import contextlib
import itertools
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import experimental, orchestrator, paths
from aisquare.core.config import load_config, save_config
from aisquare.core.store import ContextStore, store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamEvent, TeamSession
from aisquare.services import feeds, store_broker
from aisquare.services import fleet as fleet_service
from aisquare.services.feeds import Filter, Item, NotRead, Reach, Read
from tests.feed_adapter_checks import AdapterChecks, Source
from tests.test_fleet_service import (
    TRUST_SCREEN,
    FakeTmux,
    _board_session,
    _coder,
    claude_on_path,  # noqa: F401 - the fixture, by name
    project,  # noqa: F401 - the fixture, by name
    repo,  # noqa: F401 - the fixture, by name
    tmux,  # noqa: F401 - the fixture, by name
)

HERE = "prj_here"
THERE = "prj_there"
PRIVATE = "the words of a person"


@pytest.fixture(autouse=True)
def feeds_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Feeds on, in a directory whose board is :data:`HERE`, nothing kept of another test."""
    monkeypatch.setenv(experimental.FEEDS_ENV, "1")
    feeds._KEPT.clear()
    with store_session() as store:
        for project_id in (HERE, THERE):
            root = tmp_path / project_id
            root.mkdir()
            store.onboard_project(ProjectInfo(id=project_id, root=root))
    monkeypatch.setattr(
        orchestrator,
        "team_project",
        lambda cwd=None: ProjectInfo(id=HERE, root=tmp_path / HERE),
    )
    yield
    feeds._KEPT.clear()


def _session(project_id: str, label: str, role: str = "coder") -> TeamSession:
    now = datetime.now(UTC)
    session = TeamSession(
        id=f"ses_{project_id}_{label}",
        project_id=project_id,
        role=role,
        label=label,
        started_at=now - timedelta(minutes=20),
        last_seen_at=now,
    )
    with store_session() as store:
        return store.upsert_session(session)


_COUNT = itertools.count(1)


def _event(
    project_id: str,
    text: str,
    *,
    kind: str = "question",
    by: TeamSession | None = None,
    to: str | None = None,
    ago: timedelta = timedelta(0),
) -> TeamEvent:
    return TeamEvent(
        id=f"evt_{next(_COUNT):06d}",
        project_id=project_id,
        session_id=by.id if by is not None else None,
        kind=kind,
        text=text,
        to_role=to,
        created_at=datetime.now(UTC) - ago,
    )


def _say(project_id: str, text: str, **said: object) -> TeamEvent:
    with store_session() as store:
        return store.add_team_event(_event(project_id, text, **said))  # type: ignore[arg-type]


def _titles(reading: feeds.Reading) -> list[str]:
    assert reading.items is not None
    return [item.title for item in reading.items]


def _feed(reading: feeds.Reading, feed_id: str) -> feeds.Feed:
    return next(feed for feed in reading.feeds if feed.id == feed_id)


def _line(**changed: object) -> dict[str, object]:
    return {
        "id": "mine:1",
        "feed": "mine",
        "kind": "review",
        "title": "Look at this",
        "at": "2026-01-02T03:04:05+00:00",
        **changed,
    }


# --- the item ---------------------------------------------------------------------------------


def test_an_item_has_the_agreed_fields_and_none_for_a_message() -> None:
    assert feeds.FIELDS == (
        "id", "feed", "project", "kind", "title", "owner", "from", "state", "how", "link",
        "at", "changed_at", "by", "maybe", "ask",
    )  # fmt: skip
    line = feeds.check(_line(**{"from": "@ann"}))
    assert tuple(line.as_json()) == feeds.FIELDS
    assert (line.from_, line.changed_at) == ("@ann", line.at)


@pytest.mark.parametrize("field", ["text", "body", "excerpt", "Title", "from_"])
def test_a_line_with_a_field_an_item_does_not_have_is_refused_by_its_name(field: str) -> None:
    with pytest.raises(feeds.Refused, match=f"unknown field: {field}") as refused:
        feeds.check(_line(**{field: PRIVATE}))
    assert PRIVATE not in str(refused.value), "and what it held is not repeated"


@pytest.mark.parametrize(
    "changed",
    [
        {"kind": PRIVATE},
        {"state": PRIVATE},
        {"at": PRIVATE},
        {"at": "2026-01-02T03:04:05"},
        {"id": "other:1"},
        {"id": "mine:"},
        {"link": "https://x\x1b[2J"},
        {"link": "file:///etc/passwd"},
        {"link": "vscode://open?x"},
        {"ask": {"options": ["a"], "text": PRIVATE}},
    ],
    ids=[
        "kind",
        "state",
        "time",
        "no zone",
        "another feed",
        "no own id",
        "link",
        "a file",
        "a program",
        "in the ask",
    ],
)
def test_a_line_that_is_no_item_is_refused_and_never_repeated(changed: dict[str, object]) -> None:
    with pytest.raises(feeds.Refused) as refused:
        feeds.check(_line(**changed))
    assert PRIVATE not in str(refused.value) and "\x1b" not in str(refused.value)


def test_a_long_title_with_brackets_is_cut_and_stays_text() -> None:
    title = ("[bold red]x[/bold red] [link=file:///etc]y[/link] " * 200)[:5000]
    cut = feeds.check(_line(title=title)).title
    assert len(cut) == feeds.TITLE_MAX and cut.endswith("…")
    assert cut.startswith("[bold red]x[/bold red] [link=file:///etc]y[/link] [bold red]")


@pytest.mark.parametrize(
    ("title", "shown"),
    [
        ("one\ntwo\r\n  three\t4", "one two three 4"),
        ("\x1b[31mred\x1b[0m \x1b]8;;http://x\x07link\x1b]8;;\x07\x07", "red link"),
        ("safe \u202egnp.exe\u2069", "safe gnp.exe"),
        ("a" * 140, "a" * 140),
        ("a" * 141, "a" * 139 + "…"),
        ("Zoë 👩\u200d💻 done", "Zoë 👩\u200d💻 done"),
    ],
    ids=["lines", "escapes", "direction", "fits", "one over", "an emoji of two"],
)
def test_a_title_is_one_plain_line(title: str, shown: str) -> None:
    assert feeds.check(_line(title=title)).title == shown


# --- asks -------------------------------------------------------------------------------------


def test_a_question_on_this_board_is_an_item_and_a_guess() -> None:
    coder = _session(HERE, "coder-1")
    asked = _say(HERE, "Which port?\nThe old one is taken.", by=coder, to="owner")
    (item,) = feeds.items(Filter(feeds="asks")).items or ()
    assert (item.id, item.kind, item.title) == (f"asks:{asked.id}", "ask", "Which port?")
    assert (item.owner, item.from_, item.state, item.maybe) == ("owner", "coder-1", "open", True)
    assert (item.project, item.link) == (HERE, f"rlx:event/{asked.id}")
    assert (item.at, item.by) == (asked.created_at, "agent")


def test_a_guess_never_closes_a_question() -> None:
    """A word to its asker marks it replied, which is still open; that its asker wrote again
    marks nothing."""
    coder, other = _session(HERE, "coder-1"), _session(HERE, "coder-2")
    _say(HERE, "8000 is free", kind="note", to="coder-1")
    _say(HERE, "Which port?", by=coder, to="owner")
    _say(HERE, "Which name?", by=other, to="owner")
    _say(HERE, "Going on with the docs.", kind="note", by=other)
    _say(HERE, "And which colour?", by=other, to="owner")
    waits = Filter(feeds="asks", owner="me", state="open")
    before = feeds.items(waits)
    assert [item.state for item in before.items or ()] == ["open"] * 3
    reply = _say(HERE, "8080", kind="decision", to="Coder-1 ")
    port, name, _ = feeds.items(waits).items or ()
    assert (port.title, port.state, port.how) == ("Which port?", "replied", "")
    assert port.changed_at == reply.created_at and port.at < port.changed_at
    assert (name.title, name.state) == ("Which name?", "open")
    assert _titles(feeds.items(Filter(state="unreplied"))) == ["Which name?", "And which colour?"]


@pytest.mark.parametrize(
    ("role", "to", "owner"),
    [
        ("manager", None, "owner"),
        ("manager2", None, "owner"),
        ("manager", "coder-1", "coder-1"),
        ("coder", None, ""),
        ("coder", "manager", "manager"),
        ("coder", "Owner", "owner"),
        ("coder", "everyone", "owner"),
        ("coder", "@ann", "@ann"),
    ],
)
def test_whom_a_question_waits_for(role: str, to: str | None, owner: str) -> None:
    _say(HERE, "Which port?", by=_session(HERE, "asker", role), to=to)
    (item,) = feeds.items(Filter(feeds="asks")).items or ()
    assert item.owner == owner


def test_a_question_on_another_board_shows_only_when_the_filter_names_it_or_all() -> None:
    _say(HERE, "Asked here?", ago=timedelta(minutes=1))
    _say(THERE, "Asked there?")
    here, there, both = ["Asked here?"], ["Asked there?"], ["Asked here?", "Asked there?"]
    assert _titles(feeds.items()) == here
    assert _titles(feeds.items(Filter(projects="this"))) == here
    assert _titles(feeds.items(Filter(projects=THERE))) == there
    assert _titles(feeds.items(Filter(projects=("this", THERE)))) == both
    assert _titles(feeds.items(Filter(projects="all"))) == both
    assert _titles(feeds.items(here=THERE)) == there, "a page says which project it shows"
    assert _feed(feeds.items(Filter(projects=THERE)), "asks").project == THERE
    assert _feed(feeds.items(Filter(projects="all")), "asks").project == "all"


def test_a_project_rlx_does_not_have_is_said_and_never_an_empty_list() -> None:
    _say(HERE, "Asked here?")
    alone = feeds.items(Filter(projects="nowhere"))
    assert alone.items == ()
    assert {(feed.state, feed.why, feed.said) for feed in alone.feeds} == {
        ("off", "not connected", "No project here has that name.")
    }
    beside = feeds.items(Filter(projects=("this", "nowhere")))
    assert _titles(beside) == ["Asked here?"]
    asks = _feed(beside, "asks")
    assert (asks.state, asks.why) == ("error", "not connected"), "a part is missing"


@pytest.fixture
def sandboxed(monkeypatch: pytest.MonkeyPatch) -> None:
    """This process is a command a sandboxed agent of :data:`HERE` asked its broker for."""
    monkeypatch.setenv(store_broker.CALLER_ENV, "1")
    monkeypatch.setenv(store_broker.BOARD_ENV, HERE)


@pytest.mark.usefixtures("sandboxed")
def test_a_sandboxed_agent_reads_its_own_board_only() -> None:
    _say(HERE, "Asked here?")
    _say(THERE, "Asked there?")
    assert _titles(feeds.items()) == ["Asked here?"]
    every = feeds.items(Filter(projects="all"))
    assert _titles(every) == ["Asked here?"]
    assert {feed.why for feed in every.feeds} == {"permission missing"}
    said = []
    for name in (THERE, "nowhere"):
        other = feeds.items(Filter(projects=name), here=THERE)
        assert other.items == ()
        said.append([(feed.state, feed.why, feed.said) for feed in other.feeds])
    assert said[0] == said[1], "whether a project has that name is not said"


def test_a_sandboxed_command_with_no_board_reads_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(store_broker.CALLER_ENV, "1")
    _say(HERE, "Asked here?")
    for wanted in (Filter(), Filter(projects="all"), Filter(projects=HERE)):
        reading = feeds.items(wanted, here=HERE)
        assert reading.items == ()
        assert {feed.why for feed in reading.feeds} == {"permission missing"}


def test_a_sandboxed_agents_broker_runs_the_two_reads() -> None:
    assert store_broker.vet(["feed", "ls", "--json"]) is None
    assert store_broker.vet(["--json", "feed", "items", "--state", "open"]) is None
    assert store_broker.vet(["feed", "publish", "x"]) is not None


def test_a_thousand_questions_are_read_quickly() -> None:
    askers = [_session(HERE, f"coder-{n}") for n in range(20)]
    with store_session() as store:
        for n in range(1000):
            store.add_team_event(_event(HERE, f"Question {n}?", by=askers[n % 20], to="owner"))
    assert _best_of_three() < 0.2


def _best_of_three() -> float:
    """The seconds one first read of ``asks`` takes: the machine is shared, so the best of
    three is the code's."""
    took = []
    for _ in range(3):
        feeds._KEPT.clear()
        began = time.perf_counter()
        read = feeds.Asks().read(_reach_of()(), "")
        took.append(time.perf_counter() - began)
        assert read.items
    return min(took)


def test_a_few_questions_among_many_thousand_lines_are_read_quickly() -> None:
    coder = _session(HERE, "coder-1")
    for n in range(60):
        _say(HERE, f"Question {n}?", by=coder, to="owner")
    _say(HERE, "A line of the day. " * 40, kind="note", by=coder, to="manager")
    with contextlib.closing(sqlite3.connect(paths.db_path())) as raw, raw:
        columns = [row[1] for row in raw.execute("PRAGMA table_info(team_event)")]
        same = ", ".join(name for name in columns if name not in ("seq", "id"))
        raw.execute(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 18000) "
            f"INSERT INTO team_event (id, {same}) SELECT 'evt_copy_' || i, {same} "
            "FROM team_event, n WHERE seq = (SELECT MAX(seq) FROM team_event)"
        )
    assert _best_of_three() < 0.1


def test_a_board_nobody_wrote_on_is_not_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC).replace(second=0)
    monkeypatch.setattr(feeds, "_now", lambda: now)
    _say(HERE, "Asked here?", ago=timedelta(minutes=1))
    _say(THERE, "Asked there?")
    read: list[str] = []
    asked = feeds._asked

    def counted(store: ContextStore, board: str, since: datetime) -> list[feeds._Asked]:
        read.append(board)
        return asked(store, board, since)

    monkeypatch.setattr(feeds, "_asked", counted)
    everywhere = Filter(feeds="asks", projects="all")
    first = feeds.items(everywhere)
    assert sorted(read) == [HERE, THERE]
    assert feeds.items(everywhere).items == first.items and len(read) == 2
    _say(THERE, "And there?")
    assert _titles(feeds.items(everywhere))[-1] == "And there?"
    assert read[2:] == [THERE], "the board that changed, alone"


# --- dialogs ----------------------------------------------------------------------------------


def _agent(project: ProjectInfo) -> FleetAgent:  # noqa: F811
    agent = _coder(project)
    _board_session(agent, "working")
    return agent


def _asks_permission(agent: FleetAgent) -> None:
    assert agent.session_id is not None
    with store_session() as store:
        store.mark_attention(agent.session_id)


@pytest.mark.usefixtures("tmux", "claude_on_path")
def test_an_agent_at_a_dialog_is_one_item_and_leaves_when_it_goes_on(
    project: ProjectInfo,  # noqa: F811
) -> None:
    agent = _agent(project)
    dialogs = Filter(feeds="dialogs")
    working = feeds.items(dialogs)
    assert working.items == () and _feed(working, "dialogs").state == "ok"

    _asks_permission(agent)
    asking = feeds.items(dialogs, working.cursor)
    (item,) = asking.items or ()
    assert (item.kind, item.owner, item.state) == ("dialog", "owner", "open")
    assert (item.link, item.project) == (f"rlx:agent/{agent.id}", project.id)
    assert (item.from_, item.title) == (agent.label, f"{agent.label} waits for you in its pane")
    assert not item.maybe and item.by == "rule"
    assert feeds.items(dialogs, asking.cursor).unchanged

    assert agent.session_id is not None
    with store_session() as store:
        store.touch_session(agent.session_id, state="working")
    assert feeds.items(dialogs, asking.cursor).items == ()

    _asks_permission(agent)
    (second,) = feeds.items(dialogs).items or ()
    assert second.id != item.id, "a second dialog is another item"


@pytest.mark.usefixtures("tmux", "claude_on_path")
def test_an_answered_dialog_leaves_while_another_agent_cannot_be_asked(
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answered, silent = _agent(project), _agent(project)
    _asks_permission(answered)
    _asks_permission(silent)
    dialogs = Filter(feeds="dialogs")
    assert len(feeds.items(dialogs).items or ()) == 2
    status = fleet_service._status

    def silent_server(place, session, *rest):  # type: ignore[no-untyped-def]
        found = status(place, session, *rest)
        if place.row.id != silent.id:
            return found
        return found.model_copy(update={"unheard": True, "state": "unknown"})

    monkeypatch.setattr(fleet_service, "_status", silent_server)
    assert answered.session_id is not None
    with store_session() as store:
        store.touch_session(answered.session_id, state="working")
    reading = feeds.items(dialogs)
    assert [item.from_ for item in reading.items or ()] == [silent.label]
    assert (reading.feeds[0].state, reading.feeds[0].why) == ("error", "unreachable")


@pytest.mark.usefixtures("claude_on_path")
def test_a_dialog_no_hook_tells_of_is_an_item(
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """The folder-trust question: its agent fires no hook, so no board row says it."""
    agent = _coder(project)
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = TRUST_SCREEN
    assert _titles(feeds.items(Filter(feeds="dialogs"))) == [
        f"{agent.label} asks for folder trust: open it to answer"
    ]


@pytest.mark.usefixtures("tmux", "claude_on_path")
def test_dialogs_are_every_projects_until_the_filter_names_some(
    project: ProjectInfo,  # noqa: F811
) -> None:
    _asks_permission(_agent(project))
    seen = {
        name: len(feeds.items(Filter(feeds="dialogs", projects=name)).items or ())
        for name in ((), "all", project.id, HERE)
    }
    assert seen == {(): 1, "all": 1, project.id: 1, HERE: 0}


@pytest.mark.usefixtures("tmux", "claude_on_path", "sandboxed")
def test_a_sandboxed_agent_sees_no_dialog_of_another_project(
    project: ProjectInfo,  # noqa: F811
) -> None:
    _asks_permission(_agent(project))
    assert feeds.items(Filter(feeds="dialogs")).items == ()
    assert feeds.items(Filter(feeds="dialogs", projects="all")).items == ()


def _store_as_it_is() -> list[str]:
    with sqlite3.connect(f"{paths.db_path().as_uri()}?mode=ro", uri=True) as found:
        return list(found.iterdump())


@pytest.mark.usefixtures("claude_on_path")
def test_a_read_writes_nothing_and_wakes_nobody(
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not even where the fleet's own listing does: it ends the row of an agent whose pane
    died, says so on the board, and nudges the manager."""
    manager = fleet_service.spawn(project, "manager").agent
    _board_session(manager, "waiting")
    dead, asking = _agent(project), _agent(project)
    tmux.die(dead.pane_id, 1)
    _asks_permission(asking)
    _say(project.id, "Which port?", to="owner")
    woken: list[object] = []
    monkeypatch.setattr(fleet_service, "nudge_manager", lambda *a, **k: woken.append(a))
    before, typed = _store_as_it_is(), list(tmux.typed)

    reading = feeds.items(Filter(projects="all"))
    feeds.feeds()
    assert len(reading.items or ()) == 2
    assert _store_as_it_is() == before
    assert (tmux.typed, woken) == (typed, [])

    fleet_service.list_agents(project)
    assert _store_as_it_is() != before, "the listing it does without would have written"


# --- each adapter passes the same checks ------------------------------------------------------


def _reach_of(**named: object) -> Callable[[], Reach]:
    return lambda: feeds._reach(Filter(**named), None)


class TestAsks(AdapterChecks):
    @pytest.fixture
    def source(self, monkeypatch: pytest.MonkeyPatch) -> Source:
        coder = _session(HERE, "coder-1")
        _say(HERE, f"Which port?\n{PRIVATE}", by=coder, to="owner")

        def down() -> AbstractContextManager[object]:
            patch = pytest.MonkeyPatch.context()
            return _failing(patch, feeds, "store_session", sqlite3.OperationalError("locked"))

        return Source(feeds.Asks(), _reach_of(), down, PRIVATE)


class TestDialogs(AdapterChecks):
    @pytest.fixture
    def source(
        self,
        tmux: FakeTmux,  # noqa: F811
        claude_on_path: Path,  # noqa: F811
        project: ProjectInfo,  # noqa: F811
    ) -> Source:
        agent = _agent(project)
        tmux.screens[agent.pane_id] = [PRIVATE]
        _asks_permission(agent)

        def down() -> AbstractContextManager[object]:
            patch = pytest.MonkeyPatch.context()
            return _failing(patch, fleet_service, "read_listings", OSError("gone"))

        return Source(feeds.Dialogs(), _reach_of(), down, PRIVATE)


class _failing:
    """While entered, ``name`` of ``module`` raises ``error``."""

    def __init__(
        self,
        patch: AbstractContextManager[pytest.MonkeyPatch],
        module: object,
        name: str,
        error: Exception,
    ) -> None:
        self._patch, self._module, self._name, self._error = patch, module, name, error

    def __enter__(self) -> None:
        def raises(*_args: object, **_kwargs: object) -> None:
            raise self._error

        self._patch.__enter__().setattr(self._module, self._name, raises)

    def __exit__(self, *exc: object) -> None:
        self._patch.__exit__(None, None, None)


# --- a feed's health --------------------------------------------------------------------------


class _Fake:
    """An adapter that reads as a test says."""

    id = "fake"
    name = "Fake"
    adapter = "test"
    shape: feeds.Shape = "list"
    every = 10.0
    said = "A test's."

    def __init__(self, *reads: Read | Exception) -> None:
        self.reads = list(reads)

    def read(self, reach: Reach, cursor: str) -> Read:
        found = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        if isinstance(found, Exception):
            raise found
        return found


def _item(own: str, **changed: object) -> Item:
    return feeds.check(_line(id=f"fake:{own}", feed="fake", title=own, **changed))


def _with(monkeypatch: pytest.MonkeyPatch, adapter: feeds.Adapter) -> None:
    monkeypatch.setattr(feeds, "ADAPTERS", (adapter, feeds.Asks()))


def test_a_feed_that_raises_stops_no_other(monkeypatch: pytest.MonkeyPatch) -> None:
    _say(HERE, "Asked here?")
    _with(monkeypatch, _Fake(RuntimeError("a bug")))
    reading = feeds.items()
    assert _titles(reading) == ["Asked here?"]
    assert [(feed.id, feed.state, feed.why) for feed in reading.feeds] == [
        ("fake", "error", "unreachable"),
        ("asks", "ok", ""),
    ]


@pytest.mark.parametrize(
    "why",
    [
        "signed out",
        "not connected",
        "permission missing",
        "unreachable",
        feeds.wait_until(datetime(2026, 1, 2, 10, 50, tzinfo=UTC)),
    ],
)
def test_a_feed_says_why_it_was_not_read(monkeypatch: pytest.MonkeyPatch, why: str) -> None:
    _with(monkeypatch, _Fake(NotRead(why)))
    feed = _feed(feeds.items(), "fake")
    state = "off" if why in ("signed out", "not connected") else "error"
    assert (feed.state, feed.why, feed.as_of) == (state, why, None)


def test_a_reason_outside_the_words_reads_unreachable() -> None:
    with pytest.raises(ValueError, match="not a reason"):
        NotRead("the server said: " + PRIVATE)


@pytest.mark.parametrize(("ago", "state"), [(29, "ok"), (31, "stale")])
def test_a_feed_not_read_for_three_of_its_intervals_is_stale_and_says_when(
    monkeypatch: pytest.MonkeyPatch, ago: int, state: str
) -> None:
    now = datetime.now(UTC)
    monkeypatch.setattr(feeds, "_now", lambda: now)
    last = now - timedelta(seconds=ago)
    _with(monkeypatch, _Fake(Read((_item("1"),), as_of=last)))
    reading = feeds.items(Filter(feeds="fake"))
    (feed,) = reading.feeds
    assert (feed.state, feed.why, feed.as_of) == (state, "", last)
    assert _titles(reading) == ["1"], "its rows stay"


def test_a_read_that_failed_in_part_keeps_the_rows_of_that_part_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = _item("one/a"), _item("two/b")
    cut = Read((), unread=("fake:two/",))
    _with(monkeypatch, _Fake(Read((a, b)), cut, cut, Read(())))
    wanted = Filter(feeds="fake")
    assert _titles(feeds.items(wanted)) == ["one/a", "two/b"]
    for _ in range(2):
        reading = feeds.items(wanted)
        assert _titles(reading) == ["two/b"], "the first part was read, and its row is gone"
        assert (reading.feeds[0].state, reading.feeds[0].why) == ("error", "unreachable")
    assert _titles(feeds.items(wanted)) == []


def test_a_store_that_cannot_be_read_keeps_every_row(monkeypatch: pytest.MonkeyPatch) -> None:
    _say(HERE, "Asked here?")
    good = feeds.items()
    with _failing(pytest.MonkeyPatch.context(), feeds, "_reach", sqlite3.OperationalError("x")):
        bad = feeds.items()
    assert bad.items == good.items
    assert {(feed.state, feed.why) for feed in bad.feeds} == {("error", "unreachable")}
    assert [feed.as_of for feed in bad.feeds] == [feed.as_of for feed in good.feeds]


def test_a_feed_that_is_not_there_is_not_connected() -> None:
    reading = feeds.items(Filter(feeds=("asks", "slack")))
    assert [(f.id, f.state, f.why) for f in reading.feeds] == [
        ("asks", "ok", ""),
        ("slack", "off", "not connected"),
    ]


# --- items and feeds --------------------------------------------------------------------------


def test_the_same_cursor_is_unchanged_until_something_changes() -> None:
    _say(HERE, "First?", ago=timedelta(minutes=1))
    first = feeds.items()
    same = feeds.items(since=first.cursor)
    assert same.items is None and same.unchanged
    assert same.as_json()["items"] == "unchanged", "never an empty list"
    assert [feed.state for feed in same.feeds] == ["ok", "ok"], "health comes all the same"
    _say(HERE, "Second?")
    after = feeds.items(since=first.cursor)
    assert _titles(after) == ["First?", "Second?"] and after.cursor != first.cursor


def test_both_may_be_called_from_a_worker_thread() -> None:
    _say(HERE, "Asked here?")
    found: list[object] = []
    workers = [
        threading.Thread(target=lambda: found.append((_titles(feeds.items()), len(feeds.feeds()))))
        for _ in range(4)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    assert found == [(["Asked here?"], 2)] * 4


def test_feeds_are_listed_for_a_picker() -> None:
    asks, dialogs = feeds.feeds()
    assert (asks.id, asks.project, asks.shape, asks.state) == ("asks", HERE, "list", "ok")
    assert (dialogs.id, dialogs.project, dialogs.state) == ("dialogs", "all", "ok")
    assert set(asks.as_json()) == {
        "id", "name", "project", "adapter", "shape", "cursor", "as_of", "said", "connection",
        "state", "why",
    }  # fmt: skip


def _shown(monkeypatch: pytest.MonkeyPatch, wanted: Filter, *rows: Item) -> list[str]:
    _with(monkeypatch, _Fake(Read(rows)))
    return _titles(feeds.items(wanted.model_copy(update={"feeds": ("fake",)})))


def test_me_is_the_owner_and_the_handles_of_the_persons_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = load_config()
    config.feeds.handles = ["@Ann", "ann-at-work"]
    save_config(config)
    rows = [
        _item(name, owner=owner)
        for name, owner in [
            ("mine", "owner"), ("handle", "@ann"), ("work", "@Ann-At-Work"), ("theirs", "@bob"),
            ("free", ""), ("an agent's", "coder-1"),
        ]
    ]  # fmt: skip
    assert _shown(monkeypatch, Filter(owner="me"), *rows) == ["handle", "mine", "work"]
    assert _shown(monkeypatch, Filter(owner="nobody"), *rows) == ["free"]
    assert _shown(monkeypatch, Filter(owner="@Bob"), *rows) == ["theirs"]
    assert _shown(monkeypatch, Filter(owner="coder-1"), *rows) == ["an agent's"]
    assert len(_shown(monkeypatch, Filter(), *rows)) == 6


def test_open_takes_in_replied(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_item(state, state=state) for state in ("open", "replied", "deferred", "closed")]
    assert _shown(monkeypatch, Filter(state="open"), *rows) == ["open", "replied"]
    assert _shown(monkeypatch, Filter(state="replied"), *rows) == ["replied"]
    assert _shown(monkeypatch, Filter(state="closed"), *rows) == ["closed"]


def test_the_other_filters_narrow_together(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)
    old, new = (now - timedelta(hours=3)).isoformat(), (now - timedelta(hours=1)).isoformat()
    rows = [
        _item("old ask", kind="ask", at=old),
        _item("new ask", kind="ask", at=new, maybe=True),
        _item("old review", at=old),
    ]
    assert _shown(monkeypatch, Filter(older_than="2h"), *rows) == ["old ask", "old review"]
    assert _shown(monkeypatch, Filter(kinds="ask"), *rows) == ["old ask", "new ask"]
    assert _shown(monkeypatch, Filter(maybe=True), *rows) == ["new ask"]
    assert _shown(monkeypatch, Filter(maybe=False, kinds=("ask",)), *rows) == ["old ask"]


@pytest.mark.parametrize(
    "wrong", [{"kind": "ask"}, {"kinds": "asks"}, {"state": "done"}, {"older_than": "soon"}]
)
def test_a_filter_that_says_nothing_is_refused(wrong: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=next(iter(wrong))):
        Filter(**wrong)


# --- the switch and the commands --------------------------------------------------------------


def _run(runner: CliRunner, *args: str) -> tuple[int, str, str]:
    result = runner.invoke(app, list(args))
    return result.exit_code, result.stdout, result.stderr


@pytest.mark.parametrize("command", [("feed", "ls"), ("feed", "items")])
def test_off_by_default_and_the_commands_say_so(
    monkeypatch: pytest.MonkeyPatch, runner: CliRunner, command: tuple[str, ...]
) -> None:
    monkeypatch.delenv(experimental.FEEDS_ENV)
    _say(HERE, "Asked here?")
    code, out, err = _run(runner, *command)
    assert (code, out) == (2, "")
    assert "experimental and off" in err and "experimental.feeds true" in err
    code, out, _ = _run(runner, *command, "--json")
    assert code == 2 and json.loads(out)["error"] == "feeds_off"


def test_off_every_feed_reads_off_and_nothing_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(experimental.FEEDS_ENV)
    monkeypatch.setattr(feeds, "_reach", lambda *_: pytest.fail("a feed that is off was read"))
    reading = feeds.items()
    assert reading.items == () and [feed.state for feed in reading.feeds] == ["off", "off"]


def test_the_config_turns_feeds_on_and_the_variable_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(experimental.FEEDS_ENV)
    config = load_config()
    config.experimental.feeds = True
    save_config(config)
    assert experimental.feeds_enabled()
    monkeypatch.setenv(experimental.FEEDS_ENV, "0")
    assert not experimental.feeds_enabled()


def test_the_commands_print_what_the_functions_return(runner: CliRunner) -> None:
    coder = _session(HERE, "coder-1")
    _say(HERE, "Which [bold]port[/bold]?", by=coder, to="owner")
    _say(HERE, "For the manager?", to="manager")
    wanted = Filter(feeds="asks", kinds="ask", owner="me", state="open", maybe=True)
    flags = ["--feed", "asks", "--kind", "ask", "--owner", "me", "--state", "open", "--maybe"]
    code, out, _ = _run(runner, "feed", "items", *flags, "--json")
    reading = feeds.items(wanted)
    printed = json.loads(out)
    assert (code, printed["items"]) == (0, reading.as_json()["items"])
    assert printed["cursor"] == reading.cursor
    code, out, _ = _run(runner, "feed", "items", *flags, "--since", reading.cursor, "--json")
    assert (code, json.loads(out)["items"]) == (0, "unchanged")
    code, out, _ = _run(runner, "feed", "items", *flags)
    assert code == 0 and "Which [bold]port[/bold]?" in out and "(maybe)" in out
    assert "team show evt_" in out, "a person can type what opens it"
    code, out, _ = _run(runner, "feed", "ls", "--json")
    assert code == 0 and [one["id"] for one in json.loads(out)["feeds"]] == ["asks", "dialogs"]


def test_a_person_is_told_how_many_feeds_an_empty_list_speaks_for(runner: CliRunner) -> None:
    code, out, _ = _run(runner, "feed", "items", "--feed", "asks", "--feed", "slack")
    assert code == 0
    assert "0 items from 1 of 2 feeds." in out and "slack: off (not connected)" in out


def test_a_wrong_flag_is_a_usage_error_that_names_it(runner: CliRunner) -> None:
    code, _, err = _run(runner, "feed", "items", "--older-than", "soon")
    assert code == 2 and "--older-than" in err
    code, _, err = _run(runner, "feed", "items", "--kind", "asks")
    assert code == 2 and "--kind" in err
    code, _, err = _run(runner, "feed", "items", "--state", "done")
    assert code == 2 and "--state" in err and "unreplied" in err
