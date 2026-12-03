"""The sidebar's *Spawn agent* opens Role on ``manager`` when the project has no active manager,
and on *(none) — general-purpose agent* otherwise (OA7, the owner's ask of 2026-12-03).

ACTIVE, by the owner's GO: a manager that is live (working, idle, asking), paused, or at a
usage limit, mid hand-over too, so the default never adds a second manager beside a paused
one. An exited (stopped or crashed) or lost manager is not active. And the dialog never
defaults to an option it greys out (the manager's ruling, #7190): while the project's manager
row is live in the store, a lost one's until ``reap`` among them, ``manager`` is greyed and the
default is (none). Before this the dialog always opened on ``coder``.

Every row of the table is read through the shell itself: ``FleetApp`` answers the sidebar's
``SpawnAgent`` (the *Spawn agent* row and the receiver's ``open_spawn`` post it) with the
dialog, over a scripted ``fleet_service.list_agents``. An opener that names a role keeps it,
and one that passes no default reader opens on ``coder`` as before; the CLI's ``fleet spawn``
names its role itself and is not touched. ``fleet_service.spawn`` is the recorder of
``tests/test_ui_spawn.py``, so nothing here starts tmux or an agent.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

import pytest
from textual.app import App
from textual.pilot import Pilot
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from aisquare.cli.ui.sidebar import SpawnAgent
from aisquare.cli.ui.spawn import (
    NO_ROLE,
    SpawnDialog,
    default_role,
    read_default_role,
)
from aisquare.models import (
    FleetAgent,
    FleetAgentState,
    FleetAgentStatus,
    ProjectInfo,
    TeamSession,
)
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests import test_ui_spawn as spawn_suite
from tests.test_ui_spawn import (
    PRIVATE_SOCKET,
    RecordingFleetApp,
    SpawnRecorder,
    _first_frame,
    register,
    select,
    settle,
    submit,
)
from tests.ui_workers import settle_page, settle_until_held, settle_workers

# The Spawn dialog suite's fixtures, bound here so pytest finds them for this module's tests
# (``no_real_tmux``, ``spawns`` and ``teammates`` are autouse there; ``fleet`` scripts
# ``list_agents`` and the tick's listing from one dict).
no_real_tmux = spawn_suite.no_real_tmux
spawns = spawn_suite.spawns
teammates = spawn_suite.teammates
fleet = spawn_suite.fleet

T = TypeVar("T")
Rows = Callable[[ProjectInfo], list[FleetAgentStatus]]

STARTED = timedelta(hours=1)
"""How long ago every scripted row started: before any hand-over mark below."""


def row(
    project: ProjectInfo,
    state: FleetAgentState,
    *,
    role: str = "manager",
    label: str | None = None,
    marked: timedelta | None = None,
    ended: bool | None = None,
    suffix: str = "",
) -> FleetAgentStatus:
    """A listed row of ``project`` in ``state``; ``marked``: its session marked
    ``team.HANDOVER_STATE`` that long ago (a hand-over moving it to another account).

    ``ended`` as the listing leaves the store: an exited row is ended (the listing records a
    dead pane's end), a paused one too (``fleet pause`` ended it); a lost row stays live until
    ``reap``, and so does the row a hand-over in flight is stopping (pass ``ended=False``)."""
    now = datetime.now(tz=UTC)
    if ended is None:
        ended = state in ("exited", "paused")
    agent = FleetAgent(
        id=f"agt_{role}{suffix}",
        project_id=project.id,
        label=label or role,
        role=role,
        pane_id="%4",
        cwd=project.root,
        created_at=now - STARTED,
        tmux_socket=PRIVATE_SOCKET,  # never the real fleet's default
        session_id=f"ses_{role}{suffix}" if marked is not None else None,
        ended_at=now - timedelta(minutes=1) if ended else None,
        paused_at=now - timedelta(minutes=1) if state == "paused" else None,
    )
    session = (
        TeamSession(
            id=f"ses_{role}{suffix}",
            project_id=project.id,
            role=role,
            started_at=now - STARTED,
            last_seen_at=now - marked,
            state=team_service.HANDOVER_STATE,
        )
        if marked is not None
        else None
    )
    return FleetAgentStatus(agent=agent, state=state, session=session)


def manager(state: FleetAgentState, **kwargs: Any) -> Rows:
    return lambda project: [row(project, state, **kwargs)]


MID_SWITCH = timedelta(seconds=20)
"""A hand-over in flight: its mark is that old, well inside ``fleet.HANDOVER_GRACE``."""

GREYED = True
"""The Role field greys ``manager`` out: the project's manager row is live in the store."""
FREE = False

TABLE: list[tuple[str, Rows, str, bool]] = [
    ("none", lambda project: [], "manager", FREE),
    (
        "none, a coder working",
        lambda project: [row(project, "working", role="coder")],
        "manager",
        FREE,
    ),
    ("working", manager("working"), NO_ROLE, GREYED),
    ("idle", manager("waiting"), NO_ROLE, GREYED),
    ("attention", manager("attention"), NO_ROLE, GREYED),
    ("paused", manager("paused"), NO_ROLE, FREE),
    ("limited", manager("limited"), NO_ROLE, GREYED),
    (
        "switching, its pane dead",
        manager("exited", marked=MID_SWITCH, ended=False),
        NO_ROLE,
        GREYED,
    ),
    ("switching, its window gone", manager("lost", marked=MID_SWITCH), NO_ROLE, GREYED),
    ("unknown: tmux could not say", manager("unknown"), NO_ROLE, GREYED),
    ("exited", manager("exited"), "manager", FREE),
    # Not active, but its row stays live in the store until reap: manager is greyed out, and
    # the default is never an option the field greys out (the manager's ruling, #7190).
    ("lost", manager("lost"), NO_ROLE, GREYED),
    (
        "exited, under a hand-over mark gone stale",
        manager("exited", marked=fleet_service.HANDOVER_GRACE + timedelta(minutes=1)),
        "manager",
        FREE,
    ),
    (
        "two managers: one exited, one paused",
        lambda project: [
            row(project, "exited", suffix="old"),
            row(project, "paused", suffix="new"),
        ],
        NO_ROLE,
        FREE,
    ),
]


@pytest.fixture(autouse=True)
def store_manager(
    monkeypatch: pytest.MonkeyPatch, fleet: dict[str, list[FleetAgentStatus]]
) -> None:
    """``fleet_service.manager_of`` as the store answers it, from the same scripted rows: the
    project's manager row while it is live (not ended), lost or not. That is what greys
    ``manager`` out in the Role field."""

    def manager_of(project: ProjectInfo) -> FleetAgent | None:
        return next(
            (
                status.agent
                for status in fleet.get(project.id, [])
                if status.agent.role == "manager" and status.agent.ended_at is None
            ),
            None,
        )

    monkeypatch.setattr(fleet_service, "manager_of", manager_of)


def manager_option(dialog: SpawnDialog) -> Option:
    """The Role field's ``manager`` option, as its overlay lists it."""
    overlay = select(dialog, "role").query_one(OptionList)
    return overlay.get_option_at_index(dialog._roles.index("manager"))


def run_app(scenario: Callable[[Pilot[None], RecordingFleetApp], Coroutine[Any, Any, T]]) -> T:
    async def run() -> T:
        app = RecordingFleetApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await _first_frame(app)
            return await scenario(pilot, app)

    return asyncio.run(run())


async def sidebar_spawn(app: RecordingFleetApp, project: ProjectInfo) -> SpawnDialog:
    """What *Spawn agent* posts for ``project``, answered by the shell: its dialog, settled."""
    app.post_message(SpawnAgent(project.id))
    await settle_until_held(
        app, lambda: isinstance(app.screen, SpawnDialog), what="the Spawn dialog", timeout=10
    )
    dialog = app.screen
    assert isinstance(dialog, SpawnDialog)
    await settle_workers(app)
    await settle_page(app)  # the manager option's greying lands after a refresh (on_mount)
    return dialog


@pytest.mark.parametrize(
    ("rows", "expected", "greyed"),
    [(r, e, g) for _, r, e, g in TABLE],
    ids=[i for i, *_ in TABLE],
)
def test_the_sidebar_spawn_opens_on_manager_only_without_an_active_one(
    tmp_path: Path,
    fleet: dict[str, list[FleetAgentStatus]],
    rows: Rows,
    expected: str,
    greyed: bool,
) -> None:
    project = register(tmp_path / "alpha", project_id="prj_a")
    fleet[project.id] = rows(project)

    async def scenario(pilot: Pilot[None], app: RecordingFleetApp) -> tuple[Any, str, bool]:
        dialog = await sidebar_spawn(app, project)
        return select(dialog, "role").value, dialog._role, manager_option(dialog).disabled

    shown, held, disabled = run_app(scenario)
    assert (shown, held) == (expected, expected)
    assert disabled is greyed  # the greying is the dialog's own rule, unchanged
    assert not (shown == "manager" and disabled), "the default is an option the field greys out"


def test_a_lost_manager_the_store_still_holds_opens_on_none_with_manager_greyed(
    tmp_path: Path, fleet: dict[str, list[FleetAgentStatus]], spawns: SpawnRecorder
) -> None:
    """The manager's ruling on #7190: the dialog never defaults to an option it greys out. A
    lost manager is no active one (its window is gone), but its row stays live in the store
    until ``reap``: the Role field greys ``manager`` out ("already running") and ``fleet
    spawn`` would refuse a second beside it. So the default is (none), which spawns. The
    lost-row rule itself is left as it is (a follow-up)."""
    (tmp_path / "alpha" / ".git").mkdir(parents=True)
    project = register(tmp_path / "alpha", project_id="prj_a")
    fleet[project.id] = manager("lost")(project)

    async def scenario(pilot: Pilot[None], app: RecordingFleetApp) -> list[Any]:
        dialog = await sidebar_spawn(app, project)
        option = manager_option(dialog)
        seen: list[Any] = [
            select(dialog, "role").value,
            option.disabled,
            str(option.prompt),
            submit(dialog).disabled,
        ]
        submit(dialog).press()
        await settle_until_held(
            app, lambda: bool(spawns.calls), what="the spawn the press asked for", timeout=10
        )
        return seen

    role, disabled, prompt, blocked = run_app(scenario)
    # The listing alone calls the lost manager gone: the pure rule would say manager.
    assert default_role(manager("lost")(project)) == "manager"
    assert role == NO_ROLE
    assert disabled is True and "already running" in prompt  # greyed, as before
    assert blocked is False
    assert [(project_id, role) for project_id, role, _ in spawns.calls] == [
        (project.id, fleet_service.PLAIN_ROLE)
    ]


@pytest.mark.parametrize(
    ("rows", "sent"),
    [(lambda project: [], "manager"), (manager("paused"), fleet_service.PLAIN_ROLE)],
    ids=["no manager: a manager", "a paused manager: the general-purpose agent"],
)
def test_spawn_on_the_default_sends_that_role(
    tmp_path: Path,
    fleet: dict[str, list[FleetAgentStatus]],
    spawns: SpawnRecorder,
    rows: Rows,
    sent: str,
) -> None:
    """The Role field shows the default, and Spawn sends it: ``manager``, or the plain role
    (``fleet.PLAIN_ROLE``) the general-purpose agent runs as."""
    (tmp_path / "alpha" / ".git").mkdir(parents=True)
    project = register(tmp_path / "alpha", project_id="prj_a")
    fleet[project.id] = rows(project)

    async def scenario(pilot: Pilot[None], app: RecordingFleetApp) -> tuple[Any, bool]:
        dialog = await sidebar_spawn(app, project)
        shown = select(dialog, "role").value
        enabled = not submit(dialog).disabled
        submit(dialog).press()
        await settle_workers(app)
        await settle_until_held(
            app, lambda: bool(spawns.calls), what="the spawn the press asked for", timeout=10
        )
        return shown, enabled

    shown, enabled = run_app(scenario)
    assert (shown, enabled) == (sent, True)
    assert [(project_id, role) for project_id, role, _ in spawns.calls] == [(project.id, sent)]


# --- the other openers, and the Project field --------------------------------------------


class Opener(App[None]):
    """A bare app that pushes the dialog ``open_dialog`` builds, as any opener does."""

    def __init__(self, open_dialog: Callable[[], SpawnDialog]) -> None:
        super().__init__()
        self._open = open_dialog

    def on_mount(self) -> None:
        self.push_screen(self._open())


def opened(
    open_dialog: Callable[[], SpawnDialog],
    scenario: Callable[[Pilot[None], SpawnDialog], Coroutine[Any, Any, T]],
) -> T:
    async def run() -> T:
        app = Opener(open_dialog)
        async with app.run_test(size=spawn_suite.SIZE) as pilot:
            await settle(pilot)
            dialog = app.screen
            assert isinstance(dialog, SpawnDialog)
            return await scenario(pilot, dialog)

    return asyncio.run(run())


async def role_of(pilot: Pilot[None], dialog: SpawnDialog) -> tuple[Any, str]:
    await settle(pilot)
    return select(dialog, "role").value, dialog._role


@pytest.mark.parametrize("preset", ["tester", "coder", NO_ROLE, "manager"])
def test_an_opener_that_names_a_role_keeps_it(
    tmp_path: Path, fleet: dict[str, list[FleetAgentStatus]], preset: str
) -> None:
    """The captain's start, the persona-first flow's preset and a form reopened after a
    sign-in name the role: the default reader is never asked over it, nor on a project
    change. Here the project has an active manager (default (none)) and the other none
    (default manager), so neither default is the preset in both."""
    alpha = register(tmp_path / "alpha", project_id="prj_a")
    beta = register(tmp_path / "beta", project_id="prj_b", codename="brave-lynx")
    fleet[alpha.id] = manager("working")(alpha)
    asked: list[str] = []

    def reader(project: ProjectInfo) -> str:
        asked.append(project.id)
        return read_default_role(project)

    async def scenario(pilot: Pilot[None], dialog: SpawnDialog) -> list[tuple[Any, str]]:
        seen = [await role_of(pilot, dialog)]
        select(dialog, "project").value = beta.id
        seen.append(await role_of(pilot, dialog))
        return seen

    seen = opened(
        lambda: SpawnDialog(
            alpha, projects=[alpha, beta], role=preset, accounts=None, role_default=reader
        ),
        scenario,
    )
    assert seen == [(preset, preset), (preset, preset)]
    assert asked == []


def test_an_opener_with_no_default_reader_opens_on_coder_as_before(
    tmp_path: Path, fleet: dict[str, list[FleetAgentStatus]]
) -> None:
    """The persona-first flow with an account target names no role and passes no reader:
    ``coder``, as every opener but the sidebar's did before, though the project has no
    manager."""
    project = register(tmp_path / "alpha", project_id="prj_a")

    async def scenario(pilot: Pilot[None], dialog: SpawnDialog) -> tuple[Any, str]:
        return await role_of(pilot, dialog)

    assert opened(lambda: SpawnDialog(project, accounts=None), scenario) == ("coder", "coder")


def test_the_default_follows_the_project_field_until_the_owner_picks_a_role(
    tmp_path: Path, fleet: dict[str, list[FleetAgentStatus]]
) -> None:
    """Changing Project re-reads what hangs on the project (``spawn.py``'s docstring), the
    default role with it, while Role still shows the default. Kept at alpha's manager, the
    form moved to beta (a manager at its usage limit) would offer beta a second one. A role
    the owner picked stays."""
    alpha = register(tmp_path / "alpha", project_id="prj_a")
    beta = register(tmp_path / "beta", project_id="prj_b", codename="brave-lynx")
    fleet[beta.id] = manager("limited")(beta)

    async def scenario(pilot: Pilot[None], dialog: SpawnDialog) -> list[tuple[Any, str]]:
        seen = [await role_of(pilot, dialog)]
        select(dialog, "project").value = beta.id
        seen.append(await role_of(pilot, dialog))
        select(dialog, "project").value = alpha.id
        seen.append(await role_of(pilot, dialog))
        select(dialog, "role").value = "tester"  # the owner's pick
        seen.append(await role_of(pilot, dialog))
        select(dialog, "project").value = beta.id
        seen.append(await role_of(pilot, dialog))
        return seen

    seen = opened(
        lambda: SpawnDialog(
            alpha,
            projects=[alpha, beta],
            accounts=None,
            role_default=read_default_role,
        ),
        scenario,
    )
    assert seen == [
        ("manager", "manager"),
        (NO_ROLE, NO_ROLE),
        ("manager", "manager"),
        ("tester", "tester"),
        ("tester", "tester"),
    ]


def test_a_listing_that_fails_defaults_to_the_general_purpose_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A manager nobody could see is never answered with a second: tmux or the store would
    not say, so the default is (none), not manager."""
    project = register(tmp_path / "alpha", project_id="prj_a")

    def refused(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        raise fleet_service.FleetUnavailable("tmux would not answer")

    monkeypatch.setattr(fleet_service, "list_agents", refused)
    assert read_default_role(project) == NO_ROLE
    # The control: the same project, listed with no rows, gets a manager.
    monkeypatch.setattr(fleet_service, "list_agents", lambda project, *, live_only=True: [])
    assert read_default_role(project) == "manager"
