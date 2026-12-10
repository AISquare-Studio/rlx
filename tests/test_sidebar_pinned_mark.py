"""Pinned is a mark on the row, not a heading line (PN1).

The sidebar drew a "Pinned" heading line, a colour emoji its first cell, above the pinned
groups and projects. It cost a line, and the emoji followed no theme (IC1: every mark is a
one-cell text glyph in the theme's ink). The pinned rows still come first, in their pin order;
each says it is pinned itself: ``icons.PINNED_ICON`` (★ in every set) right after its name, one
space before it, in the muted ink its icon takes. A name too long for its row gives up its
cells to an ellipsis, never the mark. A row that is not pinned has none, and the mark follows
the Icons choice like every other mark.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from rich.text import Text
from textual.content import Content
from textual.geometry import Region
from textual.pilot import Pilot

from aisquare.cli.ui import icons
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import (
    GroupEmptyLine,
    GroupHeader,
    ProjectCard,
    ProjectTitle,
    keep_the_mark,
)
from aisquare.cli.ui.views.app_settings import UiSettingsChanged
from aisquare.core.store import store_session
from aisquare.services import project_groups as groups_service
from tests.test_icons import EXPORTS
from tests.test_ui_shell import (
    Script,
    card_for,
    composited,
    drive,
    fleet_app,
    seed,
    settle,
    status,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

LONG = "a-project-name-far-too-long-for-the-sidebar"
LONG_GROUP = "a-group-name-far-too-long-for-the-sidebar"


@pytest.fixture
def pinned(tmp_path: Path, script: Script) -> None:
    """``app`` (pinned) holding rlx and site; docs pinned on its own; ``tools`` (not pinned)
    holding scripts; notes loose; and a pinned project and a pinned group (holding misc) whose
    names are too long for their rows."""
    seed(
        tmp_path,
        ("prj_rlx", "rlx", None),
        ("prj_site", "site", None),
        ("prj_docs", "docs", None),
        ("prj_scripts", "scripts", None),
        ("prj_notes", "notes", None),
        ("prj_long", LONG, None),
        ("prj_misc", "misc", None),
    )
    with store_session() as store:
        groups_service.create_group(store, "app", ["prj_rlx", "prj_site"])
        groups_service.create_group(store, "tools", ["prj_scripts"])
        app = groups_service.resolve_group(store, "app").id
        groups_service.pin_group(store, app)
        groups_service.pin(store, "prj_docs")
        groups_service.pin(store, "prj_long")
        groups_service.create_group(store, LONG_GROUP, ["prj_misc"])
        long_group = groups_service.resolve_group(store, LONG_GROUP).id
        groups_service.pin_group(store, long_group)
        # The list orders pins by their time alone, and Windows' clock ticks about every 16 ms:
        # pins made back to back can share one there (CI's Windows leg drew docs and the long
        # name above app). So each pin gets its own second, in the order it was made.
        first = datetime(2026, 1, 1, tzinfo=UTC)
        store.update_project_group(app, pinned_at=first)
        store.update_project_layout("prj_docs", pinned_at=first + timedelta(seconds=1))
        store.update_project_layout("prj_long", pinned_at=first + timedelta(seconds=2))
        store.update_project_group(long_group, pinned_at=first + timedelta(seconds=3))


def _header(app: FleetApp, name: str) -> GroupHeader:
    return next(h for h in app.query(GroupHeader) if h.group.name == name)


def _title(app: FleetApp, project_id: str) -> str:
    """The card's title as drawn at its width: what the eye gets, a cut name's ellipsis too."""
    return composited(card_for(app, project_id).query_one(ProjectTitle)).rstrip()


def _line(header: GroupHeader) -> str:
    """The header's line as drawn across its whole width, its padding included."""
    (strip,) = header.render_lines(Region(0, 0, header.outer_size.width, 1))
    return strip.text.rstrip()


@pytest.mark.usefixtures("pinned")
def test_no_pinned_heading_line_is_mounted() -> None:
    """The list holds the rows alone: group headers, cards and an empty group's line, the
    pinned ones first in their pin order. No line of words above them."""

    async def go(pilot: Pilot[None]) -> tuple[list[str], list[str]]:
        app = fleet_app(pilot)
        await settle(app)
        holder = app.sidebar.query_one("#projects")
        rows = (ProjectCard, GroupHeader, GroupEmptyLine)
        others = [
            f"{type(child).__name__}#{child.id}"
            for child in holder.children
            if child.display and not isinstance(child, rows) and child.id != "projects-empty"
        ]
        order = [
            f"group:{child.group.name}" if isinstance(child, GroupHeader) else child.id or ""
            for child in holder.children
            if child.display and isinstance(child, (ProjectCard, GroupHeader))
        ]
        return others, order

    others, order = drive(go)
    assert others == [], others
    assert order == [
        "group:app",
        "card-prj_rlx",
        "card-prj_site",
        "card-prj_docs",
        "card-prj_long",
        f"group:{LONG_GROUP}",
        "card-prj_misc",
        "group:tools",
        "card-prj_scripts",
        "card-prj_notes",
    ], order


@pytest.mark.usefixtures("pinned")
def test_a_pinned_group_and_a_pinned_project_end_their_name_with_the_mark() -> None:
    """``app ★`` on the pinned group's header, ``docs ★`` on the pinned project's card; the
    mark in the muted ink of the row's icon, not the name's."""

    async def go(pilot: Pilot[None]) -> tuple[str, str, object, object]:
        app = fleet_app(pilot)
        await settle(app)
        app.screen.set_focus(None)
        await settle(app)
        visual = card_for(app, "prj_docs").query_one(ProjectTitle).visual
        assert isinstance(visual, Content)
        spans = {visual.plain[span.start : span.end]: span.style for span in visual.spans}
        return (
            _line(_header(app, "app")),
            _title(app, "prj_docs"),
            spans.get(icons.PINNED_ICON),
            spans.get(icons.PROJECT_ICON),
        )

    app_line, docs, mark_style, icon_style = drive(go)
    mark = icons.PINNED_ICON
    assert mark == "★"
    assert f"app {mark}" in app_line, app_line
    assert docs.endswith(f"docs {mark}"), docs
    assert mark_style is not None and mark_style == icon_style, (mark_style, icon_style)
    assert "\U0001f4cc" not in app_line + docs  # no colour emoji anywhere


@pytest.mark.usefixtures("pinned")
@pytest.mark.parametrize("size", [(140, 40), (80, 24)], ids=["140x40", "80x24"])
def test_a_cut_name_keeps_the_mark(size: tuple[int, int]) -> None:
    """A pinned project's name too long for its row is cut, an ellipsis where it was cut, and
    its mark stays after it; so does a pinned group's, its roll-up cut first."""

    async def go(pilot: Pilot[None]) -> tuple[str, int, str]:
        app = fleet_app(pilot)
        await settle(app)
        app.screen.set_focus(None)  # no row's ⋯ shown: the header's whole width is its line
        await settle(app)
        title = card_for(app, "prj_long").query_one(ProjectTitle)
        return _title(app, "prj_long"), title.content_size.width, _line(_header(app, LONG_GROUP))

    title, width, header = drive(go, size=size)
    mark = icons.PINNED_ICON
    assert LONG not in title and title.endswith(f"… {mark}"), (title, width)
    assert LONG_GROUP not in header and header.endswith(f"… {mark}"), header


@pytest.mark.usefixtures("pinned")
def test_a_row_that_is_not_pinned_has_no_mark() -> None:
    """rlx is in the pinned group, not pinned itself: its card has no mark. Nor has the group
    ``tools``, its member scripts, or the loose notes."""

    async def go(pilot: Pilot[None]) -> list[str]:
        app = fleet_app(pilot)
        await settle(app)
        return [
            _title(app, "prj_rlx"),
            _title(app, "prj_scripts"),
            _title(app, "prj_notes"),
            _line(_header(app, "tools")),
        ]

    lines = drive(go)
    assert all(icons.PINNED_ICON not in line for line in lines), lines


@pytest.mark.usefixtures("pinned")
def test_the_mark_follows_the_icons_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every set draws ★ today; a set that drew another mark would draw it on the rows, as the
    Icons choice switches to it, with nothing of the old one left. The app draws the pick into
    ``icons``' module globals (``icons.draw_style``): the set drawn before is put back after the
    test, as ``test_icon_style_setting`` does, or a later test in the worker draws this one's
    marks (``test_agent_info_line``: 10 failed after it)."""
    for name in (*EXPORTS, "SETTINGS_NAME", "ACTIVE", "_applied"):
        monkeypatch.setattr(icons, name, getattr(icons, name))  # restored at teardown
    bar = icons.SETS["D"]._replace(pinned="▪")
    monkeypatch.setitem(icons.SETS, "D", bar)

    async def go(pilot: Pilot[None]) -> tuple[str, str, str, str]:
        app = fleet_app(pilot)
        await settle(app)
        before = _title(app, "prj_docs"), _line(_header(app, "app"))
        app.post_message(UiSettingsChanged(app.ui_shown.model_copy(update={"icons": "bar"})))
        await settle(app)
        return (*before, _title(app, "prj_docs"), _line(_header(app, "app")))

    docs_before, app_before, docs_after, app_after = drive(go)
    assert docs_before.endswith("★") and "★" in app_before
    assert docs_after.endswith("docs ▪"), docs_after
    assert "app ▪" in app_after and "★" not in app_after + docs_after, app_after


@pytest.mark.parametrize(
    "tail", [None, "  3", "  3 · ●"], ids=["no roll-up", "a count", "a count and a dot"]
)
def test_no_width_gives_up_the_mark(tail: str | None) -> None:
    """``keep_the_mark`` at every width a row can have, for every name's length: the line fits;
    the mark is on it once, after the name, whole where the name and the mark fit. Where the
    name and the mark filled the row exactly, a roll-up after them, the roll-up's ellipsis took
    the mark's cell (one width for each name's length)."""
    mark = Text(f" {icons.PINNED_ICON}")
    lost = []
    for length in range(1, 40):
        head = Text("▾ ▤ " + "n" * length)
        for width in range(mark.cell_len + 1, 50):
            line = keep_the_mark(head, mark, Text(tail) if tail else None, width)
            whole = head.cell_len + mark.cell_len <= width
            kept = (
                line.plain.startswith(head.plain + mark.plain)
                if whole
                else line.plain.endswith(f"…{mark.plain}")
            )
            if line.cell_len > width or line.plain.count(icons.PINNED_ICON) != 1 or not kept:
                lost.append((length, width, line.plain))
    assert lost == [], lost[:5]


def test_a_header_its_name_and_mark_fill_keeps_the_mark(tmp_path: Path, script: Script) -> None:
    """Pinned groups whose names run from 14 cells to 28, an agent at work in each, so each
    header has a roll-up after its mark: every header draws its mark after its name. One of the
    names, with its mark, fills its header's line to the last cell: it keeps the mark, whole,
    and the roll-up goes. That header drew ``…`` in the mark's cell."""
    names = [f"g{length:02d}-" + "x" * (length - 4) for length in range(14, 29)]
    seed(tmp_path, *((f"prj_{n}", f"p{n}", None) for n in range(len(names))))
    with store_session() as store:
        for n, name in enumerate(names):
            groups_service.create_group(store, name, [f"prj_{n}"])
            groups_service.pin_group(store, groups_service.resolve_group(store, name).id)
    for n in range(len(names)):
        script[f"prj_{n}"] = [status(f"prj_{n}", "coder", "coder", "working")]

    async def go(pilot: Pilot[None]) -> list[tuple[str, str, int]]:
        app = fleet_app(pilot)
        await settle(app)
        app.screen.set_focus(None)  # no row's ⋯ shown
        await settle(app)
        drawn = []
        for name in names:
            header = _header(app, name)
            (strip,) = header.render_lines(Region(0, 0, header.outer_size.width, 1))
            left, width = header.gutter.left, header.content_size.width
            drawn.append((name, strip.text[left : left + width], width))
        return drawn

    drawn = drive(go)
    mark = f" {icons.PINNED_ICON}"
    assert all(line.count(icons.PINNED_ICON) == 1 for _, line, _ in drawn), drawn
    # The line is drawn to its width, spaces after a short one: the mark in its last cell.
    full = [name for name, line, _ in drawn if line.endswith(f"{name}{mark}")]
    assert full, drawn
