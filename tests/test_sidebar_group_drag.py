"""OA1: a sidebar group drags to any place in the list, as a project does.

The owner (2026-12-03): "Sidebar groups drag to reorder, as projects do: press on a group's
header and drop it where it should go." On rc a header dropped only onto another unpinned
group's header (or below the list); over a card, or an empty group's line, it snapped back.

Groups are listed before the loose projects (``project_groups.arrange``), so every row is a
place: a group's header, its members' cards and its empty line put the dragged group before
that group; a loose card, or the space below the list, after the last group. The drop mark is
a project's, on the row it lands before. The Pinned section is no place: a pinned group's and a
pinned card's place is the pin order, ``p``'s, and a pinned group is not dragged.

Every drag here is a real one, as the terminal sends it (``_drag_onto``: a press on the header,
a move onto the target with the button held, the release there).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from textual import events
from textual.containers import VerticalScroll
from textual.pilot import Pilot
from textual.widget import Widget

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import GroupEmptyLine, GroupHeader, ProjectCard, SectionLabel
from aisquare.core.store import store_session
from aisquare.services import project_groups as groups_service
from tests.test_ui_shell import (
    Script,
    _as_the_terminal_sends,
    _cards,
    card_for,
    drive,
    fleet_app,
    seed,
    settle,
    status,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

no_real_tmux = _no_real_tmux
script = _script

SIZE = (100, 40)
"""Tall enough that the list ends above the bottom: its own empty space is a place."""

ARRANGED = [
    "pinned",
    "prj_f",
    "group:kept",
    "prj_e",
    "group:tools",
    "prj_a",
    "group:web",
    "prj_b",
    "group:spare",
    "prj_c",
    "prj_d",
]
"""The list as seeded: a pinned project (notes) and a pinned group (kept), three groups (spare is
empty, its line under its header, which ``_cards`` leaves out) and two loose projects."""


@pytest.fixture
def seeded(tmp_path: Path, script: Script, isolated_home: Path) -> None:
    seed(
        tmp_path,
        ("prj_a", "api", None),
        ("prj_b", "cli", None),
        ("prj_c", "docs", None),
        ("prj_d", "site", None),
        ("prj_e", "ops", None),
        ("prj_f", "notes", None),
    )
    with store_session() as store:
        groups_service.pin(store, "prj_f")  # first: listed first, whatever the clock's grain
        kept, _ = groups_service.create_group(store, "kept", ["prj_e"])
        groups_service.create_group(store, "tools", ["prj_a"])
        groups_service.create_group(store, "web", ["prj_b"])
        groups_service.create_group(store, "spare", [])
        groups_service.pin_group(store, kept.id)


def _header(app: FleetApp, name: str) -> GroupHeader:
    return next(h for h in app.sidebar.query(GroupHeader) if h.group.name == name)


def _row(widget: Widget) -> str:
    """A row as ``_cards`` names it: ``group:<name>``, a project's id, ``empty:<name>``."""
    if isinstance(widget, GroupHeader):
        return f"group:{widget.group.name}"
    if isinstance(widget, ProjectCard):
        return widget.project.id
    if isinstance(widget, GroupEmptyLine):
        return f"empty:{widget.group_id}"
    return type(widget).__name__


def _target(app: FleetApp, where: str) -> tuple[Widget, tuple[int, int]]:
    """The widget a drag is released on, and where on it: ``group:<name>`` (a header),
    ``empty:<name>`` (an empty group's line), ``pinned`` (the Pinned label), ``below`` (the
    list's own empty space under its last row) or a project's id (its card)."""
    if where.startswith("group:"):
        return _header(app, where.removeprefix("group:")), (3, 0)
    if where.startswith("empty:"):
        group = _header(app, where.removeprefix("empty:")).group
        return app.sidebar.query_one(f"#group-empty-{group.id}", GroupEmptyLine), (5, 0)
    if where == "pinned":
        return app.sidebar.query_one(SectionLabel), (3, 0)
    if where == "below":
        holder = app.sidebar.query_one("#projects", VerticalScroll)
        return holder, (2, holder.region.height - 1)
    return card_for(app, where), (3, 0)


async def _drag(pilot: Pilot[None], group: str, where: str) -> dict[str, object]:
    """Drag group ``group``'s header onto ``where`` (:func:`_target`): the rows marked while it
    is held there, then the list once it is released, and how many steps ``u`` has."""
    app = fleet_app(pilot)
    target, offset = _target(app, where)
    await _as_the_terminal_sends(pilot, events.MouseDown, _header(app, group))
    await _as_the_terminal_sends(pilot, events.MouseMove, target, offset)
    marked = [_row(w) for w in app.sidebar.query(".-drop-before")]
    await _as_the_terminal_sends(pilot, events.MouseUp, target, offset)
    await settle(app)
    return {"marked": marked, "cards": _cards(app), "undo": len(app._undo)}


async def _listed(pilot: Pilot[None]) -> list[str]:
    await pilot.pause()
    return _cards(fleet_app(pilot))


@pytest.mark.parametrize(
    ("group", "where", "lands_before", "listed"),
    [
        pytest.param(
            "spare",
            "group:tools",
            "group:tools",
            ["group:spare", "group:tools", "prj_a", "group:web", "prj_b"],
            id="onto-a-header",
        ),
        pytest.param(
            "spare",
            "prj_b",
            "group:web",
            ["group:tools", "prj_a", "group:spare", "group:web", "prj_b"],
            id="onto-a-member-card",
        ),
        pytest.param(
            "tools",
            "prj_d",
            "prj_c",
            ["group:web", "prj_b", "group:spare", "group:tools", "prj_a"],
            id="onto-a-loose-card",
        ),
        pytest.param(
            "tools",
            "empty:spare",
            "group:spare",
            ["group:web", "prj_b", "group:tools", "prj_a", "group:spare"],
            id="onto-an-empty-group",
        ),
        pytest.param(
            "tools",
            "below",
            "prj_c",
            ["group:web", "prj_b", "group:spare", "group:tools", "prj_a"],
            id="below-the-list",
        ),
    ],
)
def test_a_group_dropped_on_any_row_lands_there_and_stays_after_a_restart(
    group: str, where: str, lands_before: str, listed: list[str], seeded: None
) -> None:
    """Held over the row, the mark is on the row it lands before (a project's mark); released,
    it is there, one step for ``u``, and the next start lists it there: the store's order."""

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        before = _cards(fleet_app(pilot))
        dropped = await _drag(pilot, group, where)
        return {**dropped, "before": before}

    seen = drive(go, size=SIZE)
    expected = [*ARRANGED[:4], *listed, "prj_c", "prj_d"]
    assert seen["before"] == ARRANGED
    assert seen["marked"] == [lands_before], seen["marked"]
    assert seen["cards"] == expected, seen["cards"]
    assert seen["undo"] == 1, "one drag, one step back"
    assert drive(_listed, size=SIZE) == expected, "kept across a restart"
    with store_session() as store:
        unpinned = [g.name for g in sorted(store.project_groups(), key=lambda g: g.position)]
    assert [name for name in unpinned if name != "kept"] == [
        row.removeprefix("group:") for row in listed if row.startswith("group:")
    ]


@pytest.mark.parametrize(
    ("group", "where"),
    [
        pytest.param("tools", "prj_a", id="onto-its-own-member"),
        pytest.param("tools", "group:web", id="onto-the-next-groups-header"),
        pytest.param("web", "prj_b", id="onto-its-own-card-again"),
        pytest.param("spare", "prj_c", id="the-last-group-onto-a-loose-card"),
        pytest.param("spare", "below", id="the-last-group-below-the-list"),
        pytest.param("tools", "group:kept", id="onto-a-pinned-groups-header"),
        pytest.param("tools", "prj_e", id="onto-a-pinned-groups-member"),
        pytest.param("tools", "prj_f", id="onto-a-pinned-card"),
        pytest.param("tools", "pinned", id="onto-the-pinned-label"),
        pytest.param("kept", "group:tools", id="a-pinned-group-dragged"),
    ],
)
def test_a_group_snaps_back_where_it_would_land_where_it_is_or_in_the_pinned_section(
    group: str, where: str, seeded: None
) -> None:
    """No mark while it is held there, nothing moved once released, nothing for ``u``: where it
    would land where it is, and in the Pinned section, whose order is the pins' (``p``), never
    a drag's. A pinned group is not dragged at all."""

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        return await _drag(pilot, group, where)

    seen = drive(go, size=SIZE)
    assert seen["marked"] == [], seen["marked"]
    assert seen["cards"] == ARRANGED, seen["cards"]
    assert seen["undo"] == 0, "nothing moved: nothing to undo"


@pytest.fixture
def filtered(tmp_path: Path, script: Script, isolated_home: Path) -> None:
    """Groups fa, fh, fc, fz in that order, one project each, and a loose project; only fh's and
    fz's projects run no agent, so the active-only filter hides fh between fa and fc, and fz
    after fc, the last group shown."""
    seed(
        tmp_path,
        ("prj_a", "api", None),
        ("prj_h", "hid", None),
        ("prj_c", "cli", None),
        ("prj_z", "zed", None),
        ("prj_l", "loose", None),
    )
    for project_id in ("prj_a", "prj_c", "prj_l"):
        script[project_id] = [status(project_id, f"coder-{project_id}", "coder", "working")]
    with store_session() as store:
        for name, project_id in (
            ("fa", "prj_a"),
            ("fh", "prj_h"),
            ("fc", "prj_c"),
            ("fz", "prj_z"),
        ):
            groups_service.create_group(store, name, [project_id])


def _store_order() -> list[str]:
    with store_session() as store:
        return [g.name for g in sorted(store.project_groups(), key=lambda g: g.position)]


def _on_screen(app: FleetApp) -> list[str]:
    """The rows the list shows, as ``_cards`` names them: a header the filter hides is left out
    (``_cards`` keeps every header)."""
    holder = app.sidebar.query_one("#projects", VerticalScroll)
    return [
        _row(child)
        for child in holder.children
        if isinstance(child, ProjectCard | GroupHeader) and child.display
    ]


async def _drag_filtered(pilot: Pilot[None], group: str, where: str) -> dict[str, object]:
    """:func:`_drag` with the active-only filter on: the rows on screen before it and after."""
    app = fleet_app(pilot)
    app.sidebar.set_active_only(True)
    await settle(app)
    shown = _on_screen(app)
    dragged = await _drag(pilot, group, where)
    return {**dragged, "shown": shown, "after": _on_screen(app)}


FILTERED = ["group:fa", "prj_a", "group:fc", "prj_c", "prj_l"]
"""The filtered list: fh and fz, whose projects run no agent, are hidden."""


@pytest.mark.parametrize(
    ("group", "where"),
    [
        pytest.param("fa", "group:fc", id="onto-the-next-header-shown-past-a-hidden-group"),
        pytest.param("fa", "prj_c", id="onto-the-next-groups-card-past-a-hidden-group"),
        pytest.param("fc", "prj_l", id="the-last-group-shown-onto-a-loose-card"),
        pytest.param("fc", "below", id="the-last-group-shown-below-the-list"),
    ],
)
def test_with_the_active_only_filter_a_group_snaps_back_where_it_would_land_where_it_is(
    group: str, where: str, filtered: None
) -> None:
    """MINOR 1 of #793's review: "where it is" is among the groups shown, as
    ``project_groups.step_group`` steps. fa dropped on fc, the next group shown, would land
    where it is on screen; so would fc, the last group shown, dropped on a loose card or below
    the list. No mark, nothing moved, nothing for ``u``, and the store's order as it was: the
    hidden fh and fz did not let it move past them unseen."""

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        return await _drag_filtered(pilot, group, where)

    seen = drive(go, size=SIZE)
    assert seen["shown"] == FILTERED, seen["shown"]
    assert seen["marked"] == [], seen["marked"]
    assert seen["after"] == FILTERED, seen["after"]
    assert seen["undo"] == 0, "nothing moved: nothing to undo"
    assert _store_order() == ["fa", "fh", "fc", "fz"]


@pytest.mark.parametrize(
    ("group", "where", "lands_before", "listed", "stored", "step"),
    [
        pytest.param(
            "fc",
            "group:fa",
            "group:fa",
            ["group:fc", "prj_c", "group:fa", "prj_a", "prj_l"],
            ["fc", "fa", "fh", "fz"],
            -1,
            id="up-onto-the-header-shown-before-it",
        ),
        pytest.param(
            "fa",
            "prj_l",
            "prj_l",
            ["group:fc", "prj_c", "group:fa", "prj_a", "prj_l"],
            ["fh", "fc", "fa", "fz"],
            +1,
            id="down-past-the-last-group-shown",
        ),
    ],
)
def test_with_the_active_only_filter_a_group_lands_where_a_step_would_put_it(
    group: str,
    where: str,
    lands_before: str,
    listed: list[str],
    stored: list[str],
    step: int,
    filtered: None,
) -> None:
    """Its landing slot is taken from the groups shown, as ``project_groups.step_group`` takes
    it: up, before the group it is dropped on; down, right after the group shown that it then
    follows, so the hidden groups keep their place as a step leaves them (fa past fc lands
    before fz, not after it). The store's order is the step's, checked against the step itself
    once the drag is undone."""

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        return await _drag_filtered(pilot, group, where)

    seen = drive(go, size=SIZE)
    assert seen["shown"] == FILTERED, seen["shown"]
    assert seen["marked"] == [lands_before], seen["marked"]
    assert seen["after"] == listed, seen["after"]
    assert seen["undo"] == 1, "one drag, one step back"
    assert _store_order() == stored
    with store_session() as store:
        for name, position in (("fa", 0), ("fh", 1), ("fc", 2), ("fz", 3)):
            store.update_project_group(
                groups_service.resolve_group(store, name).id, position=position
            )
        hidden = {groups_service.resolve_group(store, name).id for name in ("fh", "fz")}
        group_id = groups_service.resolve_group(store, group).id
        groups_service.step_group(store, group_id, step, hidden=hidden)
    assert _store_order() == stored, "as the keyboard's step leaves it"
