"""A page's file: what it says, what it refuses, and undo over every way to change it."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path

import pytest

from aisquare.services import pages
from aisquare.services.pages import Box, Page, PageChangeRefused, PageError, PageFile

FEEDS = ("asks", "dialogs", "github-reviews", "slack")

READY = """\
name = "My page"
columns = [["waits"]]

[box.waits]
title = "What waits for me"
feeds = ["asks", "dialogs", "github-reviews"]
owner = "me"
state = "open"
order = "oldest first"
view = "list"
"""


def box(title: str, *feeds: str) -> Box:
    return Box(id="", title=title, feeds=feeds or ("asks",))


@pytest.fixture
def file(tmp_path: Path) -> PageFile:
    found = PageFile(tmp_path / "pages" / "my-page.toml")
    found.look(FEEDS)
    return found


def add(file: PageFile, *titles: str) -> None:
    for title in titles:
        file.edit(f"add {title}", lambda page, t=title: pages.add_box(page, box(t)))  # type: ignore[misc]


def test_the_ready_box_makes_exactly_the_documented_file(file: PageFile) -> None:
    file.edit("add", lambda page: pages.add_box(page, pages.waits_for_me()))
    assert file.path.read_text(encoding="utf-8") == READY
    assert pages.parse(READY, FEEDS) == file.page


def test_what_is_written_reads_back_the_same_whatever_a_title_holds(file: PageFile) -> None:
    odd = 'a "quoted" \\ back\\slash [box.x] # not a comment \x1b[31m é 日本'
    file.edit("add", lambda page: pages.add_box(page, box(odd)))
    file.edit("name", lambda page: pages.rename_page(page, "[/b] = 'x'"))
    kept = replace(file.page, note="two\nlines\t\x7f")
    assert pages.parse(pages.dump(kept), FEEDS) == kept
    (only,) = file.page.boxes.values()
    assert "\x1b" not in only.title and '"quoted" \\ back\\slash [box.x]' in only.title


@pytest.mark.parametrize(
    ("title", "taken", "named"),
    [
        ("What waits for me", (), "waits"),
        ("What waits for me", ("waits",), "waits-2"),
        ("Merges this week", (), "merges"),
        ("For me", (), "for"),
        ("日本", (), "box"),
        ("日本", ("box", "box-2"), "box-3"),
    ],
)
def test_a_box_is_named_by_the_first_word_that_says_something(
    title: str, taken: tuple[str, ...], named: str
) -> None:
    assert pages.new_id(title, taken) == named


@pytest.mark.parametrize(
    ("old", "new", "line", "words"),
    [
        ('"dialogs"', '"githb"', 6, ['"githb"', "asks, dialogs, github-reviews or slack"]),
        ('view = "list"', 'view = "chart"', 10, ['"chart"', "list"]),
        ('owner = "me"', 'owner = "mee"', 7, ['"mee"', "me, anyone or nobody"]),
        ('state = "open"', 'stat = "open"', 8, ['"stat"', "no setting of a box"]),
        ('state = "open"', "state = 3", 8, ["state is a text"]),
        ('name = "My page"', 'nam = "My page"', 1, ['"nam"', "no setting of a page"]),
        ('[["waits"]]', '[["waits", "more"]]', 2, ["[box.more]"]),
        ('[["waits"]]', '[["waits"], ["waits"]]', 2, ["twice"]),
        ('[["waits"]]', '["waits"]', 2, ["lists of box names"]),
        ('order = "oldest first"', "order oldest", 9, ["not TOML"]),
        ('feeds = ["asks", "dialogs", "github-reviews"]', "feeds = []", 6, ["its feeds by name"]),
        ('feeds = ["asks", "dialogs", "github-reviews"]\n', "", 4, ["its feeds by name"]),
        ("[box.waits]", '[box."wa its"]', 4, ["letters, digits"]),
    ],
)
def test_a_wrong_file_is_refused_by_its_line_in_one_sentence(
    old: str, new: str, line: int, words: list[str]
) -> None:
    assert READY.count(old) == 1, "the premise: one place is changed"
    with pytest.raises(PageError) as refused:
        pages.parse(READY.replace(old, new), FEEDS)
    assert refused.value.line == line, refused.value
    assert all(word in refused.value.said for word in words), refused.value.said
    assert "\n" not in refused.value.said


def test_a_wrong_feed_in_a_list_over_several_lines_is_found_on_its_own_line() -> None:
    spread = READY.replace(
        '["asks", "dialogs", "github-reviews"]', '[\n  "asks",\n  "githb",\n]  # mine'
    )
    with pytest.raises(PageError) as refused:
        pages.parse(spread, FEEDS)
    assert refused.value.line == 8


def test_a_box_written_by_hand_needs_only_its_feeds() -> None:
    page = pages.parse('[box.mine]\nfeeds = ["asks"]\n', FEEDS)
    assert page.order == ("mine",)
    assert page.boxes["mine"] == Box(id="mine", title="mine", feeds=("asks",))


def test_a_wrong_file_leaves_the_last_good_page_and_is_never_written_over(file: PageFile) -> None:
    add(file, "Alpha")
    good = file.page
    broken = file.path.read_text(encoding="utf-8").replace('"asks"', '"askz"')
    file.path.write_text(broken, encoding="utf-8")
    assert file.look() is True
    assert file.page == good and file.error is not None and file.error.line == 6
    assert file.error.said.endswith("Use asks, dialogs, github-reviews or slack.")
    with pytest.raises(PageChangeRefused, match="line 6"):
        add(file, "Beta")
    assert file.path.read_text(encoding="utf-8") == broken
    file.path.write_text(broken.replace('"askz"', '"dialogs"'), encoding="utf-8")
    assert file.look() is True
    assert file.error is None and file.page.boxes["alpha"].feeds == ("dialogs",)


def test_undo_goes_back_from_a_wrong_file_and_redo_brings_its_text_again(file: PageFile) -> None:
    add(file, "Alpha")
    good = file.path.read_text(encoding="utf-8")
    file.path.write_text("half a", encoding="utf-8")
    file.look()
    assert file.can_undo
    file.undo()
    assert file.error is None and file.path.read_text(encoding="utf-8") == good
    file.redo()
    assert file.error is not None and file.path.read_text(encoding="utf-8") == "half a"
    file.undo()
    assert file.undo() == "add Alpha"
    assert not file.path.exists()


def test_a_file_that_was_never_right_is_never_deleted_by_undo(tmp_path: Path) -> None:
    path = tmp_path / "mine.toml"
    path.write_text("half a", encoding="utf-8")
    file = PageFile(path)
    file.look(FEEDS)
    assert file.error is not None and not file.can_undo
    with pytest.raises(PageChangeRefused, match="no earlier page"):
        file.undo()
    assert path.read_text(encoding="utf-8") == "half a"


def test_undo_and_redo_go_over_sixty_changes(file: PageFile) -> None:
    seen = [file.page]
    for n in range(60):
        file.edit("name", lambda page, n=n: pages.rename_page(page, f"Page {n}"))  # type: ignore[misc]
        seen.append(file.page)
    for page in reversed(seen[:-1]):
        assert file.undo() == "name"
        assert file.page == page
    assert file.undo() is None and not file.path.exists()
    for page in seen[1:]:
        assert file.redo() == "name"
        assert file.page == page
    assert file.redo() is None
    file.undo()
    add(file, "Alpha")
    assert not file.can_redo, "a new change ends what could be done again"


def test_a_change_in_the_file_is_taken_over_and_can_be_undone(file: PageFile) -> None:
    add(file, "Alpha")
    before = file.path.read_text(encoding="utf-8")
    mine = "# why I keep this\n" + before.replace('"Alpha"', '"Mine"')
    file.path.write_text(mine, encoding="utf-8")
    assert file.look() is True and file.look() is False
    assert file.page.boxes["alpha"].title == "Mine"
    assert file.undo() == pages.FILE_CHANGED
    assert file.path.read_text(encoding="utf-8") == before


def test_a_change_made_here_lands_on_the_change_made_in_the_file_a_moment_before(
    file: PageFile,
) -> None:
    add(file, "Alpha")
    text = file.path.read_text(encoding="utf-8")
    file.path.write_text(text.replace('"My page"', '"Ours"  # a comment'), encoding="utf-8")
    add(file, "Beta")
    assert file.page.name == "Ours" and file.page.order == ("alpha", "beta")
    assert file.dropped_comments
    file.undo()
    assert "# a comment" in file.path.read_text(encoding="utf-8")


def test_a_note_survives_every_change(file: PageFile) -> None:
    file.path.parent.mkdir(parents=True)
    file.path.write_text('note = "ours"\n' + READY[17:] + 'note = "why"\n', encoding="utf-8")
    file.look()
    assert file.error is None, file.error
    file.edit("t", lambda page: pages.change_box(page, "waits", title="New", state="any"))
    file.edit("n", lambda page: pages.rename_page(page, "Other"))
    assert file.page.note == "ours" and file.page.boxes["waits"].note == "why"
    assert pages.parse(file.path.read_text(encoding="utf-8")) == file.page


def test_moving_goes_over_the_rows_and_the_columns_and_stops_at_the_edges() -> None:
    page = Page()
    for title in ("Alpha", "Beta", "Gamma"):
        page = pages.add_box(page, box(title))

    def moved(page: Page, key: str, *ways: pages.Way) -> tuple[tuple[str, ...], ...]:
        for way in ways:
            page = pages.move_box(page, key, way)
        return page.columns

    assert moved(page, "alpha", "down") == (("beta", "alpha", "gamma"),)
    assert pages.move_box(page, "alpha", "up") is page
    assert pages.move_box(page, "alpha", "left") is page
    assert moved(page, "beta", "right") == (("alpha", "gamma"), ("beta",))
    assert moved(page, "beta", "right", "right") == (("alpha", "gamma"), ("beta",))
    assert moved(page, "beta", "right", "left") == (("beta", "alpha", "gamma"),)


def test_a_change_to_a_box_that_is_gone_is_refused_in_words(file: PageFile) -> None:
    add(file, "Alpha")
    for change in (
        lambda page: pages.remove_box(page, "beta"),
        lambda page: pages.move_box(page, "beta", "up"),
        lambda page: pages.change_box(page, "beta", title="x"),
    ):
        with pytest.raises(PageChangeRefused, match="no box"):
            file.edit("x", change)
    with pytest.raises(PageChangeRefused, match="at least one feed"):
        file.edit("x", lambda page: pages.change_box(page, "alpha", feeds=()))


def test_a_change_that_would_make_a_wrong_file_is_refused_and_not_written(file: PageFile) -> None:
    with pytest.raises(PageChangeRefused, match='"mail" is no feed'):
        file.edit("x", lambda page: pages.add_box(page, box("Mail", "mail")))
    assert not file.path.exists() and file.error is None


def test_two_files_open_on_one_path_lose_no_change(tmp_path: Path) -> None:
    path = tmp_path / "pages" / "shared.toml"
    path.parent.mkdir()
    files = [PageFile(path), PageFile(path)]

    def work(file: PageFile, name: str) -> None:
        file.look(FEEDS)
        for n in range(10):
            add(file, f"{name}{n}")

    threads = [
        threading.Thread(target=work, args=(file, name))
        for file, name in zip(files, ("Alpha", "Beta"), strict=True)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    files[0].look()
    assert len(files[0].page.boxes) == 20


def test_a_write_that_fails_leaves_the_page_as_it_was(
    file: PageFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(file, "Alpha", "Beta")
    before = file.page

    def full(*_: object, **__: object) -> bool:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(pages, "write_replacing", full)
        with pytest.raises(OSError, match="No space"):
            add(file, "Gamma")
        with pytest.raises(OSError, match="No space"):
            file.undo()
    assert file.page == before
    assert file.undo() == "add Beta"
