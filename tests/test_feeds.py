"""Feeds (``services.feeds``): the item, the filter, ``items`` and ``feeds``, and the two feeds
that need no connection, the questions on the boards and the agents at a dialog.

Every test has its own home. An agent's derived state is given by a stand-in of the fleet's
read, but for the tests of that read itself."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core import experimental
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo, TeamEvent, TeamSession
from aisquare.services import feeds
from aisquare.services.feeds import Filter

HERE = "prj_here"
THERE = "prj_there"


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
        feeds.orchestrator, "team_project", lambda: ProjectInfo(id=HERE, root=tmp_path / HERE)
    )
    yield
    feeds._KEPT.clear()


def _session(
    project_id: str, label: str, *, state: str = "working", seen: datetime | None = None
) -> TeamSession:
    now = datetime.now(UTC)
    session = TeamSession(
        id=f"ses_{project_id}_{label}",
        project_id=project_id,
        role="coder",
        label=label,
        state=state,
        started_at=now - timedelta(minutes=20),
        last_seen_at=seen or now,
    )
    with store_session() as store:
        return store.upsert_session(session)


_COUNT = iter(range(1, 1_000_000))


def _say(
    project_id: str,
    text: str,
    *,
    kind: str = "question",
    by: TeamSession | None = None,
    to: str | None = None,
    ago: timedelta = timedelta(0),
) -> TeamEvent:
    event = TeamEvent(
        id=f"evt_{next(_COUNT):06d}",
        project_id=project_id,
        session_id=by.id if by is not None else None,
        kind=kind,
        text=text,
        to_role=to,
        created_at=datetime.now(UTC) - ago,
    )
    with store_session() as store:
        return store.add_team_event(event)


def _titles(reading: feeds.Reading) -> list[str]:
    assert reading.items is not None
    return [item.title for item in reading.items]


def _feed(reading: feeds.Reading, feed_id: str) -> feeds.Feed:
    return next(feed for feed in reading.feeds if feed.id == feed_id)


def test_a_question_on_this_board_is_an_item_and_a_guess() -> None:
    coder = _session(HERE, "coder-1")
    asked = _say(HERE, "Which port?\nThe old one is taken.", by=coder, to="owner")
    (item,) = feeds.items(Filter(feeds="asks")).items or ()
    assert (item.id, item.kind, item.title) == (f"asks:{asked.id}", "ask", "Which port?")
    assert (item.owner, item.from_, item.state, item.maybe) == ("owner", "coder-1", "open", True)
    assert (item.project, item.link) == (HERE, f"rlx:event/{asked.id}")


def test_an_item_has_the_agreed_fields_and_none_for_a_message() -> None:
    assert feeds.FIELDS == (
        "id", "feed", "project", "kind", "title", "owner", "from", "state", "how", "link",
        "at", "changed_at", "by", "maybe", "ask",
    )  # fmt: skip
