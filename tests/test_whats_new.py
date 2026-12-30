"""WN1: a release's notes, and when they are due (``services.whats_new``).

Every notes file in the package is checked here (:func:`test_every_notes_file_can_ship`): its
version, its length, and that each key and place it names is one the app has. docs/whats-new.md is
for the person writing one. The rest is the rules: once per person and release, nothing on a fresh
install or after going back, the newest notes for someone who skipped some.
"""

from __future__ import annotations

import re
import socket
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.cli.ui import whats_new as look
from aisquare.core.store import store_session
from aisquare.core.version import __version__
from aisquare.services import first_run_mark, install_route, updates, whats_new
from aisquare.services.whats_new import Highlight, News, Notes, NotesError
from tests.test_ui_shell import status

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "tests" / "fixtures" / "whats_new" / "0.10.6.toml"
PACKAGED = whats_new.FOLDER
"""The package's own notes, as the service finds them: a test has it look elsewhere
(``tests/conftest.py::no_release_notes``)."""


# --- the package's files ----------------------------------------------------------------------


def _releases() -> list[str]:
    """Every release CHANGELOG.md has a section for."""
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    return re.findall(r"^## \[(\d[^\]]*)\]", text, flags=re.MULTILINE)


def next_releases(version: str) -> set[str]:
    """What the release after ``version`` can be called."""
    parts = [int(part) for part in re.findall(r"\d+", version)[:3]]
    major, minor, patch = (*parts, 0, 0)[:3]
    return {
        f"{major}.{minor}.{patch}.1",
        f"{major}.{minor}.{patch + 1}",
        f"{major}.{minor + 1}.0",
        f"{major + 1}.0.0",
    }


def wrong_with(path: Path) -> list[str]:
    """Everything wrong with the notes file ``path``: what the person who wrote it is told."""
    try:
        notes = whats_new.read_file(path)
    except NotesError as exc:
        return [str(exc)]
    found = look.problems(notes)
    if notes.version not in {*_releases(), *next_releases(__version__)}:
        found.append(
            f"{notes.version} is no release in CHANGELOG.md, nor the next one after {__version__}"
        )
    return found


def test_the_notes_are_in_the_package() -> None:
    """Under its ``assets``, which the wheel carries whole."""
    assert PACKAGED == ROOT / "src" / "aisquare" / "assets" / "whats_new"


def test_every_notes_file_can_ship() -> None:
    files = sorted(PACKAGED.iterdir()) if PACKAGED.is_dir() else []
    assert [path.name for path in files if path.suffix != ".toml"] == [], "notes are .toml files"
    assert {path.name: wrong_with(path) for path in files if wrong_with(path)} == {}


def test_the_example_can_ship() -> None:
    assert wrong_with(EXAMPLE) == []
    notes = whats_new.read_file(EXAMPLE)
    assert (notes.version, notes.title) == ("0.10.6", "Everyone comes back")
    assert [one.key or one.place for one in notes.highlights] == [
        "Q",
        None,
        None,
        None,
        "your-week",
    ]


def test_the_file_the_docs_show_can_ship(tmp_path: Path) -> None:
    page = (ROOT / "docs" / "whats-new.md").read_text(encoding="utf-8")
    (shown,) = re.findall(r"^```toml\n(.*?)^```", page, flags=re.MULTILINE | re.DOTALL)
    path = tmp_path / f"{__version__}.toml"
    path.write_text(shown, encoding="utf-8")
    assert wrong_with(path) == []


@pytest.mark.parametrize("name", ["0.17.0", "0.10.60", "9.9.9"])
def test_a_file_named_for_a_release_that_never_was_is_told(tmp_path: Path, name: str) -> None:
    path = tmp_path / f"{name}.toml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    assert any("CHANGELOG" in said for said in wrong_with(path)), wrong_with(path)


GOOD = 'title = "T"\n[[highlight]]\nname = "N"\ntext = "Words."\n'


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ('title = "T"\n', "no [[highlight]]"),
        ('title = "T"\nhighlight = []\n', "no [[highlight]]"),
        ('title = "T"\nhighlight = ["x"]\n', "not a [[highlight]] table"),
        ('[[highlight]]\nname = "N"\ntext = "W"\n', "no title"),
        ('title = " "\n[[highlight]]\nname = "N"\ntext = "W"\n', "no title"),
        ('title = 7\n[[highlight]]\nname = "N"\ntext = "W"\n', "no title"),
        ('title = "T"\n[[highlight]]\ntext = "W"\n', "highlight 1: no name"),
        (GOOD + '[[highlight]]\nname = "N"\n', "highlight 2: no text"),
        (GOOD + 'key = "Q"\nplace = "doctor"\n', "a key or a place, not both"),
        (GOOD + 'link = "https://example.com"\n', "unknown link (known: key, name, place, text)"),
        ('tilte = "T"\n' + GOOD, "unknown tilte"),
        ("title = \n", "Invalid value"),
    ],
)
def test_a_file_that_does_not_read_says_what_is_wrong(tmp_path: Path, text: str, said: str) -> None:
    path = tmp_path / "0.10.6.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(NotesError, match=re.escape(said)) as raised:
        whats_new.read_file(path)
    assert str(raised.value).startswith("0.10.6.toml")


def _notes(version: str = "0.10.6", title: str = "T", **fields: str) -> Notes:
    one = {"name": "Name", "text": "Words.", **fields}
    return Notes(version, title, (Highlight(**one),))


@pytest.mark.parametrize(
    ("notes", "said"),
    [
        (_notes(version="0.10.6rc1"), "is not a release's version"),
        (_notes(version="v0.10.6"), "is not a release's version"),
        (_notes(title="x" * 41), "the title is 41 long: 40 at most"),
        (replace(_notes(), highlights=_notes().highlights * 6), "6 highlights: 5 at most"),
        (_notes(name="x" * 73), "is 73 long: 72 at most here"),
        (_notes(name="x" * 60, place="your-week"), "is 60 long: 48 at most here"),
        (_notes(text="word " * 40), "its text takes more than 2 lines of 72"),
        (_notes(key="Z"), "no key 'Z' opens anything (F1, ?, Q, w,"),
        (_notes(key="q"), "no key 'q'"),
        (_notes(place="nowhere"), "no place 'nowhere' (app-settings,"),
        (_notes(place="whats-new"), "no place 'whats-new'"),
    ],
)
def test_notes_that_cannot_ship_say_why(notes: Notes, said: str) -> None:
    assert any(said in problem for problem in look.problems(notes)), look.problems(notes)


def test_notes_at_every_limit_can_ship() -> None:
    text = " ".join(["words"] * 24)  # 143 cells: two lines of 72, full
    notes = Notes("0.10.7", "x" * 40, (Highlight("x" * 72, text),) * 5)
    assert look.problems(notes) == []


# --- when they are due ------------------------------------------------------------------------


@pytest.fixture
def ship(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Ship ``release`` with notes for each of ``versions``, and run it: what the package holds."""
    folder = tmp_path / "shipped"
    monkeypatch.setattr(whats_new, "FOLDER", folder)

    def shipped(release: str, *versions: str) -> None:
        folder.mkdir(exist_ok=True)
        for version in versions:
            text = f'title = "Title of {version}"\n[[highlight]]\nname = "N"\ntext = "W."\n'
            (folder / f"{version}.toml").write_text(text, encoding="utf-8")
        monkeypatch.setattr(whats_new, "__version__", release)
        monkeypatch.setattr(updates, "__version__", release)

    return shipped


def _open_rlx() -> News | None:
    """A start of rlx, as the app makes it: the release recorded, then what is due; shown."""
    updates.restart_after_update(False)
    news = whats_new.due()
    if news is not None:
        assert whats_new.claim(news)
    return news


def _title(news: News | None) -> str | None:
    return None if news is None else news.notes.title


def test_the_first_start_after_an_update_and_never_again(ship: Callable[..., None]) -> None:
    ship("0.10.5")
    assert _open_rlx() is None
    ship("0.10.6", "0.10.6")
    news = _open_rlx()
    assert (_title(news), news and news.since) == ("Title of 0.10.6", "0.10.5")
    assert [_open_rlx() for _ in range(3)] == [None] * 3


def test_a_fresh_install_is_shown_nothing_then_the_next_update_is(
    ship: Callable[..., None],
) -> None:
    ship("0.10.6", "0.10.6")
    assert [_open_rlx(), _open_rlx()] == [None, None], "Welcome is for that"
    ship("0.10.7", "0.10.6", "0.10.7")
    news = _open_rlx()
    assert _title(news) == "Title of 0.10.7"
    assert news is not None and news.skipped == ()


def test_not_while_welcome_asks_its_first_question(ship: Callable[..., None]) -> None:
    ship("0.10.5")
    _open_rlx()
    ship("0.10.6", "0.10.6")
    updates.restart_after_update(False)
    with store_session() as store:
        store.set_ui_state(first_run_mark.KEY, first_run_mark.PENDING)
    assert whats_new.due() is None


def test_a_release_without_notes_shows_nothing_and_is_no_error(ship: Callable[..., None]) -> None:
    ship("0.10.5", "0.10.5")
    _open_rlx()
    ship("0.10.6")
    assert _open_rlx() is None


def test_going_back_shows_nothing_and_coming_forward_shows_nothing_twice(
    ship: Callable[..., None],
) -> None:
    ship("0.10.5", "0.10.5")
    _open_rlx()
    ship("0.10.6", "0.10.6")
    assert _title(_open_rlx()) == "Title of 0.10.6"
    ship("0.10.5")
    assert _open_rlx() is None, "back on the older release"
    ship("0.10.6")
    assert _open_rlx() is None, "seen before"
    ship("0.10.7", "0.10.7")
    assert _title(_open_rlx()) == "Title of 0.10.7"


def test_going_back_before_any_notes_were_seen_shows_nothing(ship: Callable[..., None]) -> None:
    ship("0.10.7")
    _open_rlx()
    ship("0.10.6", "0.10.5", "0.10.6")
    assert _open_rlx() is None


def test_someone_who_skipped_releases_gets_the_newest_and_the_other_titles(
    ship: Callable[..., None],
) -> None:
    ship("0.10.3", "0.10.3")
    _open_rlx()
    ship("0.10.6", "0.10.4", "0.10.5", "0.10.6")
    news = _open_rlx()
    assert news is not None
    assert (news.notes.title, news.since) == ("Title of 0.10.6", "0.10.3")
    assert news.skipped == ("Title of 0.10.5", "Title of 0.10.4")
    assert _open_rlx() is None


def test_notes_of_a_release_in_between_show_when_this_one_has_none(
    ship: Callable[..., None],
) -> None:
    ship("0.10.4")
    _open_rlx()
    ship("0.10.6", "0.10.5")
    assert _title(_open_rlx()) == "Title of 0.10.5"
    assert _open_rlx() is None


def test_notes_for_a_release_still_to_come_wait_for_it(ship: Callable[..., None]) -> None:
    ship("0.10.5")
    _open_rlx()
    ship("0.10.6", "0.10.7")
    assert (_open_rlx(), whats_new.again(), whats_new.available()) == (None, None, [])


def test_versions_are_compared_as_versions(ship: Callable[..., None]) -> None:
    ship("0.9.12", "0.9.12")
    _open_rlx()
    ship("0.10.10", "0.10.9", "0.10.10")
    news = _open_rlx()
    assert _title(news) == "Title of 0.10.10"
    assert news is not None and news.skipped == ("Title of 0.10.9",)


def test_a_file_that_does_not_read_is_passed_over(
    ship: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    ship("0.10.4")
    _open_rlx()
    ship("0.10.6", "0.10.5", "0.10.6")
    (whats_new.FOLDER / "0.10.6.toml").write_text("title = ", encoding="utf-8")
    (whats_new.FOLDER / "README.toml").write_text("not notes", encoding="utf-8")
    assert _title(whats_new.again()) == "Title of 0.10.5"
    assert _title(_open_rlx()) == "Title of 0.10.5"


def test_a_store_that_does_not_open_shows_nothing(
    ship: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    ship("0.10.6", "0.10.6")

    def locked() -> None:
        raise OSError("locked")

    monkeypatch.setattr(whats_new, "store_session", locked)
    assert whats_new.due() is None
    assert whats_new.claim(News(_notes())) is False
    whats_new.give_back(News(_notes()))
    assert _title(whats_new.again()) == "Title of 0.10.6", "asked for by hand, it still opens"


def test_nothing_asks_the_network(
    ship: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    ship("0.10.5")
    _open_rlx()
    ship("0.10.6", "0.10.6")

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("asked the network")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    assert _title(_open_rlx()) == "Title of 0.10.6"


# --- once, whoever asks -----------------------------------------------------------------------


@pytest.mark.parametrize("seen", [None, "0.10.4"])
def test_of_windows_opened_together_one_shows_them(
    ship: Callable[..., None], seen: str | None
) -> None:
    ship("0.10.5")
    _open_rlx()
    ship("0.10.6", "0.10.6")
    updates.restart_after_update(False)
    with store_session() as store:
        store.replace_ui_state(whats_new.SEEN_KEY, None, seen)
    found = [whats_new.due() for _ in range(4)]
    together = threading.Barrier(4)
    won: list[bool] = []

    def window(news: News | None) -> None:
        assert news is not None
        together.wait(10)
        won.append(whats_new.claim(news))

    threads = [threading.Thread(target=window, args=(news,)) for news in found]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(won) == [False, False, False, True]


@pytest.mark.parametrize("seen", [None, "0.10.4"])
def test_notes_given_back_are_due_again(ship: Callable[..., None], seen: str | None) -> None:
    ship("0.10.5")
    _open_rlx()
    ship("0.10.6", "0.10.6")
    updates.restart_after_update(False)
    with store_session() as store:
        store.replace_ui_state(whats_new.SEEN_KEY, None, seen)
    news = whats_new.due()
    assert news is not None and whats_new.claim(news)
    assert whats_new.due() is None
    whats_new.give_back(news)
    assert whats_new.due() == news


# --- the release before -----------------------------------------------------------------------


def _before() -> updates.Before | None:
    with store_session() as store:
        return updates.release_before(store)


def test_an_update_keeps_the_release_before_it_and_since_when(ship: Callable[..., None]) -> None:
    ship("0.10.5")
    updates.restart_after_update(False)
    assert _before() is None, "a home's first release has none before it"
    began = datetime.now(UTC)
    ship("0.10.6")
    updates.restart_after_update(False)
    first = _before()
    assert first is not None and first.version == "0.10.5"
    assert began <= first.at <= datetime.now(UTC)
    updates.restart_after_update(False)
    assert _before() == first, "a start of the same release changes nothing"


@pytest.mark.parametrize("held", ["", "0.10.5", "0.10.5 yesterday"])
def test_a_record_that_does_not_read_is_none(held: str) -> None:
    with store_session() as store:
        store.set_ui_state(updates.BEFORE_KEY, held)
    assert _before() is None


def test_only_an_agent_from_before_the_update_wants_a_restart() -> None:
    row = status("prj_a", "coder-1", "coder", "working")
    at = row.agent.created_at
    news = News(_notes(), updated_at=at + timedelta(seconds=1))
    assert whats_new.from_before(news, [row])
    assert not whats_new.from_before(replace(news, updated_at=at), [row]), "started since"
    assert not whats_new.from_before(replace(news, updated_at=None), [row])
    assert not whats_new.from_before(news, [status("prj_a", "coder-1", "coder", "exited")])
    assert not whats_new.from_before(news, [])


def test_the_version_that_runs_is_one_a_file_can_be_compared_with() -> None:
    assert install_route.version_key(__version__) is not None
