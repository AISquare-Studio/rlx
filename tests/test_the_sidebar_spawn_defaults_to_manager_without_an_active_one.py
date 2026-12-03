"""The sidebar's *Spawn agent* opens Role on ``manager`` when the project has no active manager,
and on *(none) — general-purpose agent* otherwise (OA7, the owner's ask of 2026-12-03).

ACTIVE, by the owner's GO: a manager that is live (working, idle, asking), paused, or at a
usage limit, mid hand-over too, so the default never adds a second manager beside a paused
one. An exited (stopped or crashed) or lost manager is not active. And the dialog never
defaults to an option it greys out (the manager's ruling, #7190): while the project's manager
row is live in the store, a lost one's until ``reap`` among them, ``manager`` is greyed and the
default is (none). Before this the dialog always opened on ``coder``.

Every row of the table is read twice: by ``default_role`` alone, the owner's rule with no
greying in the way, each active state and the hand-over mark on its own (review of #747, m1);
and through the shell itself: ``FleetApp`` answers the sidebar's ``SpawnAgent`` (the *Spawn
agent* row and the receiver's ``open_spawn`` post it) with the dialog, over a scripted
``fleet_service.list_agents``. The dialog lists the project once per open and per project
change, and that one listing feeds the default and *Continue from* both (m2). An opener that
names a role keeps it, and one that passes no default reader opens on ``coder`` as before;
the CLI's ``fleet spawn`` names its role itself and is not touched. ``fleet_service.spawn`` is
the recorder of ``tests/test_ui_spawn.py``, so nothing here starts tmux or an agent.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Sequence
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
    ACTIVE_MANAGER_STATES,
    NO_ROLE,
    SpawnDialog,
    default_role,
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
    label_input,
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

REAL_HANDOFF_SOURCES = fleet_service.handoff_sources
"""The fleet's own *Continue from* rule, taken before the suite's ``teammates`` stub replaces
it for each test: the listing tests put it back, to see the dialog hand it its listing."""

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

ACTIVE = True
"""The owner's rule (``default_role``): the rows hold an active manager, so (none)."""
GONE = False
GREYED = True
"""The Role field greys ``manager`` out: the project's manager row is live in the store."""
FREE = False

TABLE: list[tuple[str, Rows, bool, bool]] = [
    ("none", lambda project: [], GONE, FREE),
    ("none, a coder working", lambda project: [row(project, "working", role="coder")], GONE, FREE),
    ("working", manager("working"), ACTIVE, GREYED),
    ("idle", manager("waiting"), ACTIVE, GREYED),
    ("attention", manager("attention"), ACTIVE, GREYED),
    ("paused", manager("paused"), ACTIVE, FREE),
    ("limited", manager("limited"), ACTIVE, GREYED),
    ("unknown: tmux could not say", manager("unknown"), ACTIVE, GREYED),
    ("switching, its pane dead", manager("exited", marked=MID_SWITCH, ended=False), ACTIVE, GREYED),
    ("switching, its window gone", manager("lost", marked=MID_SWITCH), ACTIVE, GREYED),
    # The hand-over's stop has ended the row and the replacement is not recorded yet: the mark
    # alone says the manager is coming back, and nothing greys manager out.
    ("switching, its row ended", manager("exited", marked=MID_SWITCH, ended=True), ACTIVE, FREE),
    ("exited", manager("exited"), GONE, FREE),
    # Not active, but its row stays live in the store until reap: manager is greyed out, and
    # the default is never an option the field greys out (the manager's ruling, #7190).
    ("lost", manager("lost"), GONE, GREYED),
    (
        "exited, under a hand-over mark gone stale",
        manager("exited", marked=fleet_service.HANDOVER_GRACE + timedelta(minutes=1)),
        GONE,
        FREE,
    ),
    (
        "two managers: one exited, one paused",
        lambda project: [
            row(project, "exited", suffix="old"),
            row(project, "paused", suffix="new"),
        ],
        ACTIVE,
        FREE,
    ),
]


def shown_default(active: bool, greyed: bool) -> str:
    """What the dialog opens Role on: ``manager`` only with no active manager AND the option
    selectable (#7190), else (none)."""
    return NO_ROLE if active or greyed else "manager"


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


# --- the owner's rule alone ----------------------------------------------------------------


def test_the_active_states_are_the_owners_live_paused_and_limited() -> None:
    """The owner's GO (2026-12-03): live (working, idle, asking), paused, or at a usage limit,
    plus ``unknown`` (tmux could not say). Derived from the fleet's ``PROCESS_STATES`` (review
    of #747, n4), so a state the fleet adds there comes here for a decision first."""
    assert {
        "working",
        "waiting",
        "attention",
        "limited",
        "unknown",
        "paused",
    } == ACTIVE_MANAGER_STATES
    assert {*fleet_service.PROCESS_STATES, "paused"} == ACTIVE_MANAGER_STATES


@pytest.mark.parametrize(
    ("rows", "active"),
    [(r, a) for _, r, a, _ in TABLE],
    ids=[i for i, *_ in TABLE],
)
def test_the_default_role_is_manager_only_without_an_active_one(
    tmp_path: Path, rows: Rows, active: bool
) -> None:
    """``default_role`` alone, the dialog's greying out of the way (review of #747, m1): each
    active state, and each row a hand-over mark keeps, decides the answer by itself."""
    project = register(tmp_path / "alpha", project_id="prj_a")
    assert default_role(rows(project)) == (NO_ROLE if active else "manager")


# --- through the shell ---------------------------------------------------------------------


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
    ("rows", "active", "greyed"),
    [(r, a, g) for _, r, a, g in TABLE],
    ids=[i for i, *_ in TABLE],
)
def test_the_sidebar_spawn_opens_on_manager_only_without_an_active_one(
    tmp_path: Path,
    fleet: dict[str, list[FleetAgentStatus]],
    rows: Rows,
    active: bool,
    greyed: bool,
) -> None:
    project = register(tmp_path / "alpha", project_id="prj_a")
    fleet[project.id] = rows(project)
    expected = shown_default(active, greyed)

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
    asked: list[int] = []

    def reader(statuses: Sequence[FleetAgentStatus]) -> str:
        asked.append(len(statuses))
        return default_role(statuses)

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
            role_default=default_role,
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


# --- one listing ---------------------------------------------------------------------------


def test_one_listing_per_open_and_project_change_feeds_the_default_and_the_teammates(
    tmp_path: Path, fleet: dict[str, list[FleetAgentStatus]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review of #747 (m2): the sidebar's dialog lists the project once when it opens and
    once per project change, and that one listing feeds both readers: the Role default and
    *Continue from*, which ``fleet.handoff_sources`` fills from it by its own rule (the lost
    row left out). Never per keystroke: label edits list nothing."""
    alpha = register(tmp_path / "alpha", project_id="prj_a")
    beta = register(tmp_path / "beta", project_id="prj_b", codename="brave-lynx")
    fleet[alpha.id] = [
        row(alpha, "working", role="coder", label="coder-1"),
        row(alpha, "lost", role="tester", label="tester-1"),
    ]
    fleet[beta.id] = manager("limited")(beta)
    monkeypatch.setattr(fleet_service, "handoff_sources", REAL_HANDOFF_SOURCES)
    scripted = fleet_service.list_agents
    asked: list[str] = []

    def listing(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        asked.append(project.id)
        return scripted(project, live_only=live_only)

    monkeypatch.setattr(fleet_service, "list_agents", listing)

    async def scenario(pilot: Pilot[None], dialog: SpawnDialog) -> list[Any]:
        def read() -> tuple[list[str], Any, list[str]]:
            labels = [status.agent.label for status in dialog._sources]
            return list(asked), select(dialog, "role").value, labels

        await settle(pilot)
        seen: list[Any] = [read()]
        for typed in ("c", "co", "cod"):  # what each keystroke in Label sends: Input.Changed
            label_input(dialog).value = typed
            await settle(pilot)
        seen.append(list(asked))
        select(dialog, "project").value = beta.id
        await settle(pilot)
        seen.append(read())
        select(dialog, "project").value = alpha.id
        await settle(pilot)
        seen.append(read())
        return seen

    seen = opened(
        lambda: SpawnDialog(
            alpha, projects=[alpha, beta], accounts=None, role_default=default_role
        ),
        scenario,
    )
    assert seen == [
        ([alpha.id], "manager", ["coder-1"]),
        [alpha.id],
        ([alpha.id, beta.id], NO_ROLE, ["manager"]),
        ([alpha.id, beta.id, alpha.id], "manager", ["coder-1"]),
    ]


def test_a_listing_that_fails_defaults_to_the_general_purpose_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A manager nobody could see is never answered with a second: tmux or the store would
    not say, so the default is (none), not manager. *Continue from* says why from the same
    failed listing, which is not asked again."""
    project = register(tmp_path / "alpha", project_id="prj_a")
    asked: list[str] = []

    def refused(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        asked.append(project.id)
        raise fleet_service.FleetUnavailable("tmux would not answer")

    monkeypatch.setattr(fleet_service, "list_agents", refused)
    monkeypatch.setattr(fleet_service, "handoff_sources", REAL_HANDOFF_SOURCES)

    async def scenario(pilot: Pilot[None], dialog: SpawnDialog) -> tuple[Any, Any, str | None]:
        await settle(pilot)
        return select(dialog, "role").value, dialog._sources, dialog._sources_unavailable

    role, sources, why = opened(
        lambda: SpawnDialog(project, accounts=None, role_default=default_role), scenario
    )
    assert role == NO_ROLE
    assert sources == []
    assert why == "teammates unavailable — FleetUnavailable: tmux would not answer"
    assert asked == [project.id]
    # The control: the same project, listed with no rows, gets a manager.
    monkeypatch.setattr(fleet_service, "list_agents", lambda project, *, live_only=True: [])
    assert opened(
        lambda: SpawnDialog(project, accounts=None, role_default=default_role), role_of
    ) == ("manager", "manager")
