"""R17 (#150): Pause beside Stop and Restart, one box with *Don't ask again* for each, its
reset, an agent's ⋯ menu, and App settings ▸ Display — driven through the whole app.

The owner (2026-11-16): the agent view's header "should also show pause and all 3 of them
should have on click confirmation box, but an option to not ask again", reset from Settings
for every kind "even in future"; a ⋯ per agent in the left pane "for the same of pause stop
restart rename"; and simple switches "to hide things like all the decorations after the
agent for showing their usage". What each test pins is what the SERVICE was asked (the row
it is pinned to, never a label), what the file holds, and what the screen says.

The Stop box's own paths: tests/test_ui_stop_dont_ask.py. The bulk boxes' pick-list:
tests/test_ui_fleet_bulk.py and tests/test_ui_pause_resume.py. The store's keys:
tests/test_config.py.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from rich.text import Text
from textual.app import App, ComposeResult
from textual.geometry import Region
from textual.notifications import Notification, Notifications
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Button, Checkbox, OptionList, Static

from aisquare.cli.ui import agent_menu as agent_menu_module
from aisquare.cli.ui import icons
from aisquare.cli.ui.agent_menu import AgentMenu
from aisquare.cli.ui.app import FleetApp, Panes
from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.confirm_action import ConfirmActionScreen, ask_again_where, ask_first
from aisquare.cli.ui.sidebar import MENU_GLYPH, AgentRow, ProjectSelected
from aisquare.cli.ui.stop import StopAgentScreen
from aisquare.cli.ui.terminal import PANE_GONE, TMUX_UNAVAILABLE
from aisquare.cli.ui.views import agent as agent_view_module
from aisquare.cli.ui.views.agent import (
    PAUSED_WORDS,
    AgentView,
    MoveOffer,
    pause_question,
    restart_question,
)
from aisquare.cli.ui.views.app_settings import UiSettingsChanged
from aisquare.cli.ui.views.doctor import COMMAND
from aisquare.cli.ui.views.fleet_bulk import BulkAsked
from aisquare.core.config import load_config
from aisquare.models import FleetAgentStatus, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import settings as settings_service
from tests.test_ui_shell import (
    Script,
    composited,
    drive,
    ended,
    fleet_app,
    on_slot,
    row_for,
    seed,
    session_use,
    settle,
    status,
    to_the_sidebar,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

#: The owner's logo, the sidebar's top-left since R23: r, a backslash, x. Written out, not
#: read from ``core.version.PRODUCT_LOGO``, so a pin of it fails if the logo changes.
LOGO = r"r\x"

CODER = "agt_a_coder-auth"
MANAGER = "agt_a_manager"

POSTED: list[Notification] = []
"""Every toast the app was given, as it was given: never the app's live collection, which
Textual reaps of expired toasts as it is read (review of #477, M3; the Windows habit of #517)."""


@pytest.fixture(autouse=True)
def posted(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Notification]]:
    real = Notifications.add

    def recording(self: Notifications, notification: Notification) -> Notifications:
        POSTED.append(notification)
        return real(self, notification)

    POSTED.clear()
    monkeypatch.setattr(Notifications, "add", recording)
    yield POSTED
    POSTED.clear()


def messages() -> list[str]:
    return [str(n.message) for n in POSTED]


def drawn_line(widget: Widget) -> str:
    """The rows ``widget`` composites, as the eye gets them, one after another: a button's
    label, cut or whole (a box's buttons are three rows, the label on the middle one)."""
    lines = widget.render_lines(Region(0, 0, widget.region.width, widget.region.height))
    return "\n".join(strip.text for strip in lines)


def drawn(widget: Static) -> str:
    """What a sidebar row or the title draws: the text it was built for its width with (its
    padding left out, which ``composited`` reads the strip at the content's width with)."""
    plain = getattr(widget.visual, "plain", None)
    assert isinstance(plain, str), type(widget.visual).__name__
    return plain


class Calls:
    """Stands in for ``pause_agent`` and ``restart``: records each call by the row it is
    pinned to, and answers the receipt the service would."""

    def __init__(self, script: Script, project_id: str = "prj_a") -> None:
        self.script = script
        self.project_id = project_id
        self.paused: list[tuple[str, str, str | None, str | None]] = []
        self.restarted: list[tuple[str, str, str | None, tuple[int, int] | None]] = []
        self.pressed: list[fleet_service.PersonsPress | None] = []

    def pause_agent(
        self,
        project: ProjectInfo,
        label: str,
        *,
        agent_id: str | None = None,
        actor: str | None = None,
        grace: float = 5.0,
    ) -> fleet_service.StopReceipt:
        self.paused.append((project.id, label, agent_id, actor))
        rows = self.script.get(project.id, [])
        row = next(r for r in rows if r.agent.id == agent_id)
        self.script[project.id] = [
            r.model_copy(update={"state": "paused"}) if r is row else r for r in rows
        ]
        return fleet_service.StopReceipt(agent=ended(row.agent), released=[])

    def restart(
        self,
        project: ProjectInfo,
        label: str,
        *,
        size: tuple[int, int] | None = None,
        agent_id: str | None = None,
        press: fleet_service.PersonsPress | None = None,
        **_: object,
    ) -> fleet_service.RestartReceipt:
        self.pressed.append(press)
        self.restarted.append((project.id, label, agent_id, size))
        rows = self.script.get(project.id, [])
        row = next(r for r in rows if r.agent.id == agent_id)
        started = row.agent.model_copy(update={"id": f"{row.agent.id}-2"})
        self.script[project.id] = [
            FleetAgentStatus(agent=started, state="waiting") if r is row else r for r in rows
        ]
        return fleet_service.RestartReceipt(
            replaced=row.agent,
            started=started,
            resumed=True,
            was_running=row.state in fleet_service.PROCESS_STATES,
            tmux_session="asq-x",
        )


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, script: Script) -> Calls:
    recorder = Calls(script)
    monkeypatch.setattr(fleet_service, "pause_agent", recorder.pause_agent)
    monkeypatch.setattr(fleet_service, "restart", recorder.restart)
    monkeypatch.setattr(fleet_service, "project_of", lambda agent: _project(agent.project_id))
    return recorder


def _project(project_id: str) -> ProjectInfo:
    from aisquare.core.store import store_session

    with store_session() as store:
        project = store.get_project(project_id)
    assert project is not None
    return project


def one_coder(tmp_path: Path, script: Script, state: str = "working") -> FleetAgentStatus:
    seed(tmp_path, ("prj_a", "alpha", None))
    row = status("prj_a", "coder-auth", "coder", state)
    manager = status("prj_a", "manager", "manager", "waiting")
    script["prj_a"] = [manager, row]
    return row


async def open_view(pilot: Pilot[None], app: FleetApp, agent_id: str) -> AgentView:
    await to_the_sidebar(app)  # below 70 columns, the side its rows are on (L2)
    await pilot.click(row_for(app, agent_id))
    await pilot.pause()
    await settle(app)
    view = app.current_view()
    assert isinstance(view, AgentView) and view.status.agent.id == agent_id
    return view


def shown_buttons(view: AgentView) -> list[str]:
    """The header's buttons, left to right, as drawn: the ones with ``display`` on."""
    return [
        str(button.label)
        for button in view.query("#agent-bar Button").results(Button)
        if button.display
    ]


# --- A. the header ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "buttons"),
    [
        ("working", ["Pause", "Stop", "Restart"]),
        ("attention", ["Pause", "Stop", "Restart"]),
        ("paused", ["Resume", "Stop"]),
        ("exited", ["Stop", "Restart (resume)"]),
        ("lost", ["Restart (resume)"]),
    ],
)
def test_the_header_offers_pause_before_stop_and_resume_in_its_place_on_a_paused_row(
    tmp_path: Path, script: Script, state: str, buttons: list[str]
) -> None:
    """Pause while there is a process; a paused row's Resume sits in its place, and its
    Restart is hidden (restarting a paused row IS its resume, Q2)."""
    one_coder(tmp_path, script, state)

    async def go(pilot: Pilot[None]) -> list[str]:
        return shown_buttons(await open_view(pilot, fleet_app(pilot), CODER))

    assert drive(go) == buttons


@pytest.mark.parametrize(
    ("size", "tight"), [((36, 30), True), ((45, 30), None), ((120, 40), False)]
)
@pytest.mark.parametrize("state", ["working", "exited", "paused"])
def test_every_header_button_is_whole_in_a_45_column_terminal(
    tmp_path: Path, script: Script, size: tuple[int, int], tight: bool | None, state: str
) -> None:
    """Beside a 45-column terminal's sidebar the bar had 21 cells: three padded buttons took 22
    and Restart read ``Rest``. Below 70 columns the view has the whole row now (L2), so at 45
    each label is whole, tight or not, and a 36-column phone's bar is tight; padded at 120."""
    one_coder(tmp_path, script, state)

    async def go(pilot: Pilot[None]) -> tuple[bool, list[tuple[str, bool]]]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        await settle(app)
        bar = view.query_one("#agent-bar")
        right = bar.region.x + bar.region.width
        whole = [
            (str(b.label), b.region.right <= right and str(b.label) in drawn_line(b))
            for b in bar.query(Button)
            if b.display
        ]
        return bar.has_class("-tight"), whole

    is_tight, buttons = drive(go, size=size)
    assert tight is None or is_tight is tight
    assert buttons and all(inside for _, inside in buttons), buttons


@pytest.mark.parametrize("box", ["stop", "pause", "bulk"])
def test_every_box_shows_all_its_buttons_whole_in_a_45_column_terminal(
    tmp_path: Path, script: Script, box: str
) -> None:
    """At 45 columns the Stop box's Stop, Force and Cancel (16 cells each) put Cancel past the
    box, and the bulk box stayed 72 wide past the screen: every button of every box is on
    screen, whole, and so is the box."""
    one_coder(tmp_path, script)

    async def go(pilot: Pilot[None]) -> list[tuple[str, bool]]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        if box == "bulk":
            app.post_message(BulkAsked("pause", "prj_a"))
        else:
            view.query_one(f"#agent-{box}", Button).press()
        await pilot.pause()
        await settle(app)
        screen = app.screen
        assert type(screen).__name__ != "PaneScreen", "a box is up"
        width = app.size.width
        return [
            (str(b.label), b.region.right <= width and str(b.label) in drawn_line(b))
            for b in screen.query(Button)
            if b.display and b.region.width
        ]

    buttons = drive(go, size=(45, 30))
    assert len(buttons) >= 2 and all(whole for _, whole in buttons), buttons


def test_the_captains_row_offers_no_pause(
    tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    one_coder(tmp_path, script)
    monkeypatch.setattr(fleet_service, "is_the_captains_row", lambda agent: True)

    async def go(pilot: Pilot[None]) -> list[str]:
        return shown_buttons(await open_view(pilot, fleet_app(pilot), CODER))

    assert drive(go) == ["Stop", "Restart"]


# --- B. Pause and Restart ask first, and Don't ask again -------------------------------------


async def press(pilot: Pilot[None], view: AgentView, button: str) -> None:
    view.query_one(f"#agent-{button}", Button).press()
    await pilot.pause()
    await settle(fleet_app(pilot))


@pytest.mark.parametrize("kind", ["pause", "restart"])
@pytest.mark.parametrize("answer", ["cancel", "escape"])
def test_a_box_cancelled_acts_on_nothing_and_saves_nothing(
    tmp_path: Path, script: Script, calls: Calls, kind: str, answer: str
) -> None:
    one_coder(tmp_path, script)

    async def go(pilot: Pilot[None]) -> tuple[str, str]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        await press(pilot, view, kind)
        box = app.screen
        assert isinstance(box, ConfirmActionScreen) and box.kind == kind
        question = str(box.query_one(f"#{kind}-question", Static).render())
        box.query_one(f"#{kind}-dont-ask", Checkbox).value = True  # ticked, then not confirmed
        if answer == "cancel":
            box.query_one(f"#{kind}-cancel", Button).press()
        else:
            await pilot.press("escape")
        await settle(app)
        return type(app.screen).__name__, question

    screen, question = drive(go)
    assert screen != "ConfirmActionScreen"
    assert (calls.paused, calls.restarted) == ([], [])
    assert load_config().ui.dont_ask == [], "Cancel and Escape save nothing"
    assert question.startswith(f"{kind.capitalize()} coder-auth?"), question


def test_pause_confirmed_pauses_this_row_and_says_what_is_kept(
    tmp_path: Path, script: Script, calls: Calls
) -> None:
    one_coder(tmp_path, script)

    async def go(pilot: Pilot[None]) -> list[str]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        await press(pilot, view, "pause")
        assert app.focused is not None and app.focused.id == "pause-confirm", "Enter acts"
        await pilot.press("enter")
        await settle(app)
        return shown_buttons(view)

    assert drive(go) is not None
    assert calls.paused == [("prj_a", "coder-auth", CODER, "user")], "pinned to the row"
    assert (
        f"{icons.PAUSED_ICON} coder-auth paused: its task, worktree and session are kept."
        in messages()
    )
    assert load_config().ui.dont_ask == []


@pytest.mark.parametrize("kind", ["pause", "restart"])
def test_ticked_dont_ask_again_saves_the_kind_and_the_next_press_acts_at_once(
    tmp_path: Path, script: Script, calls: Calls, kind: str
) -> None:
    one_coder(tmp_path, script)
    verb = kind.capitalize()

    async def go(pilot: Pilot[None]) -> tuple[bool, list[str]]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        await press(pilot, view, kind)
        box = app.screen
        assert isinstance(box, ConfirmActionScreen)
        box.query_one(f"#{kind}-dont-ask", Checkbox).value = True
        box.query_one(f"#{kind}-confirm", Button).press()
        await settle(app)
        script["prj_a"] = [status("prj_a", "coder-auth", "coder", "working")]  # running again
        await settle(app)
        app.refresh_data()
        await settle(app)
        view = await open_view(pilot, app, CODER)
        await press(pilot, view, kind)
        return isinstance(app.screen, ConfirmActionScreen), messages()

    asked_again, said = drive(go)
    assert asked_again is False, "one click acts"
    assert load_config().ui.dont_ask == [kind]
    assert load_config().ui.confirm_stop is True, "Stop still asks: the tick is per kind"
    assert f"{verb} will not ask again. {ask_again_where()} turns it back on." in said
    done = calls.paused if kind == "pause" else calls.restarted
    assert len(done) == 2, done


def test_resume_never_asks(tmp_path: Path, script: Script, calls: Calls) -> None:
    """Q1: Resume undoes a pause and loses nothing; it acts on its one click, box or no box."""
    one_coder(tmp_path, script, "paused")

    async def go(pilot: Pilot[None]) -> bool:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        await press(pilot, view, "resume")
        return isinstance(app.screen, ConfirmActionScreen)

    assert drive(go) is False
    assert [(c[1], c[2]) for c in calls.restarted] == [("coder-auth", CODER)]


def test_a_tick_another_asq_saved_holds_at_the_next_press(
    tmp_path: Path, script: Script, calls: Calls
) -> None:
    """Read from the file at each press: another asq on this home saved it, and nothing
    told this one."""
    one_coder(tmp_path, script)

    async def go(pilot: Pilot[None]) -> bool:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        settings_service.stop_asking_first("pause")  # the other asq's tick
        await press(pilot, view, "pause")
        return isinstance(app.screen, ConfirmActionScreen)

    assert drive(go) is False
    assert len(calls.paused) == 1


def test_a_tick_over_an_unreadable_file_is_not_saved_and_the_action_goes_on(
    tmp_path: Path, script: Script, calls: Calls
) -> None:
    one_coder(tmp_path, script)
    from aisquare.core import paths

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        paths.config_path().parent.mkdir(parents=True, exist_ok=True)
        paths.config_path().write_text("[ui\nnot toml", encoding="utf-8")
        await press(pilot, view, "pause")
        box = app.screen
        assert isinstance(box, ConfirmActionScreen), "an unreadable file asks"
        box.query_one("#pause-dont-ask", Checkbox).value = True
        box.query_one("#pause-confirm", Button).press()
        await settle(app)

    drive(go)
    assert len(calls.paused) == 1, "the pause went on"
    assert any(
        said.startswith("Don't ask again was not saved, so Pause will ask again: ")
        for said in messages()
    ), messages()
    assert paths_text() == "[ui\nnot toml"


def paths_text() -> str:
    from aisquare.core import paths

    return paths.config_path().read_text(encoding="utf-8")


def test_the_boxes_say_what_happens_in_words_and_never_a_command() -> None:
    """R13: no command in any box; the label is data, brackets and all."""
    for state in ("working", "exited"):
        row = status("prj_a", "[wip] coder", "coder", state)
        for question in (pause_question(row), restart_question(row)):
            assert isinstance(question, Text)
            assert "[wip] coder" in question.plain
            assert not COMMAND.search(question.plain), question.plain
    manager = status("prj_a", "manager", "manager", "working")
    assert "the agents it started keep running" in pause_question(manager).plain
    exited = restart_question(status("prj_a", "c", "coder", "exited")).plain
    assert exited.startswith("Start c again?\nIt starts again with the same role")


# --- C. the reset covers every kind, one added later too -------------------------------------


class BoxHost(App[None]):
    def __init__(self) -> None:
        super().__init__()
        self.acted: list[str] = []
        self.told: list[list[str]] = []

    def compose(self) -> ComposeResult:
        yield Static("host")

    def on_ui_settings_changed(self, event: UiSettingsChanged) -> None:
        self.told.append(list(event.ui.dont_ask))


def test_a_kind_added_later_asks_until_ticked_and_the_reset_brings_it_back() -> None:
    """The store is a list of kinds: a kind no release knew yet asks by default, is saved by
    its own box's tick, and *Ask again before every action* clears it with the rest."""
    settings_service.stop_asking_first("stop")

    async def run() -> tuple[bool, bool, list[list[str]]]:
        host = BoxHost()
        async with host.run_test() as pilot:
            box: ConfirmActionScreen[bool] = ConfirmActionScreen("archive", Text("Archive it?"))
            shown = ask_first(host, box, lambda: host.acted.append("archive"))
            await pilot.pause()
            box.query_one("#archive-dont-ask", Checkbox).value = True
            box.query_one("#archive-confirm", Button).press()
            await pilot.pause()
            again: ConfirmActionScreen[bool] = ConfirmActionScreen("archive", Text("Archive?"))
            shown_again = ask_first(host, again, lambda: host.acted.append("archive"))
            await pilot.pause()
            return shown, shown_again, host.told

    shown, shown_again, told = asyncio.run(run())
    assert (shown, shown_again) == (True, False)
    assert told == [["stop", "archive"]]
    assert load_config().ui.dont_ask == ["stop", "archive"]
    assert settings_service.asks_first("archive") is False

    settings_service.ask_first_again()
    assert load_config().ui.dont_ask == [] and load_config().ui.confirm_stop is True
    assert all(settings_service.asks_first(kind) for kind in ("stop", "pause", "archive"))


# --- D. an agent's ⋯ menu ---------------------------------------------------------------------


def entries(menu: AgentMenu) -> list[tuple[str, bool]]:
    options = menu.query_one(OptionList)
    return [
        (str(options.get_option_at_index(i).prompt), options.get_option_at_index(i).disabled)
        for i in range(options.option_count)
    ]


async def right_click(pilot: Pilot[None], app: FleetApp, agent_id: str) -> AgentMenu:
    await pilot.click(row_for(app, agent_id), button=3)
    await pilot.pause()
    await settle(app)
    menu = app.screen
    assert isinstance(menu, AgentMenu), type(menu).__name__
    return menu


@pytest.mark.parametrize(
    ("state", "listed"),
    [
        ("working", [f"{icons.PAUSED_ICON} Pause", "■ Stop", "↺ Restart", "✎ Rename"]),
        ("paused", ["▶ Resume", "■ Stop", "✎ Rename"]),
        ("exited", ["■ Stop", "↺ Restart", "✎ Rename"]),
    ],
)
def test_a_right_click_opens_the_agents_menu_with_the_headers_entries(
    tmp_path: Path, script: Script, state: str, listed: list[str]
) -> None:
    one_coder(tmp_path, script, state)

    async def go(pilot: Pilot[None]) -> list[tuple[str, bool]]:
        app = fleet_app(pilot)
        await settle(app)
        return entries(await right_click(pilot, app, CODER))

    got = drive(go)
    assert [prompt for prompt, _ in got] == listed
    assert dict(got)["✎ Rename"] is False, "a coder's row renames"


def test_the_managers_menu_greys_rename_and_says_why(tmp_path: Path, script: Script) -> None:
    one_coder(tmp_path, script)

    async def go(pilot: Pilot[None]) -> tuple[list[tuple[str, bool]], str]:
        app = fleet_app(pilot)
        await settle(app)
        menu = await right_click(pilot, app, MANAGER)
        return entries(menu), str(menu.query_one("#agent-menu-note", Static).render())

    got, note = drive(go)
    assert dict(got)["✎ Rename"] is True
    refusal = fleet_service.relabel_refusal(status("prj_a", "manager", "manager", "waiting").agent)
    assert refusal is not None and note == f"Rename: {refusal}"


def test_a_paused_agents_menu_says_why_rename_waits_and_names_no_command(
    tmp_path: Path, script: Script
) -> None:
    """R13 in the menu's note: the service's refusal for a paused agent names the command that
    resumes it, which asq never shows; asq says it in words."""
    seed(tmp_path, ("prj_a", "alpha", None))
    row = status("prj_a", "coder-auth", "coder", "paused")
    now = datetime.now(tz=UTC)
    paused = row.model_copy(
        update={"agent": row.agent.model_copy(update={"ended_at": now, "paused_at": now})}
    )
    script["prj_a"] = [paused]
    assert "fleet resume" in (fleet_service.relabel_refusal(paused.agent) or ""), "the CLI's"

    async def go(pilot: Pilot[None]) -> str:
        app = fleet_app(pilot)
        await settle(app)
        menu = await right_click(pilot, app, CODER)
        return str(menu.query_one("#agent-menu-note", Static).render())

    note = drive(go)
    assert note == "Rename: coder-auth is paused; once it is resumed it can be renamed"
    assert not COMMAND.search(note), note


def test_dot_on_a_highlighted_agent_opens_its_menu_and_on_a_card_the_cards(
    tmp_path: Path, script: Script
) -> None:
    """Q-F1: ``.`` on an agent's row is its menu; on its card's title, the card's."""
    one_coder(tmp_path, script)

    async def go(pilot: Pilot[None]) -> tuple[str, str]:
        app = fleet_app(pilot)
        await open_view(pilot, app, CODER)
        app.sidebar.focus()
        await pilot.press("full_stop")
        await settle(app)
        on_agent = type(app.screen).__name__
        await pilot.press("escape")
        await settle(app)
        app.sidebar.select("project:prj_a")
        await pilot.press("full_stop")
        await settle(app)
        return on_agent, type(app.screen).__name__

    assert drive(go) == ("AgentMenu", "ProjectMenu")


def test_the_dots_show_on_the_highlighted_and_the_hovered_row_alone(
    tmp_path: Path, script: Script
) -> None:
    """Q-F2: no other row gives up a cell; a click on the ⋯ opens the menu."""
    one_coder(tmp_path, script)
    glyph = MENU_GLYPH.strip()

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app = fleet_app(pilot)
        await settle(app)
        seen: dict[str, object] = {
            "none highlighted": [glyph in drawn(r) for r in app.query(AgentRow)]
        }
        await open_view(pilot, app, CODER)
        coder, manager = drawn(row_for(app, CODER)), drawn(row_for(app, MANAGER))
        seen["coder highlighted"] = (coder.endswith(MENU_GLYPH), glyph in manager)
        seen["fits"] = Text(coder).cell_len == row_for(app, CODER).content_size.width
        await pilot.hover(row_for(app, MANAGER))
        await pilot.pause()
        seen["manager hovered"] = drawn(row_for(app, MANAGER)).endswith(MENU_GLYPH)
        row = row_for(app, CODER)
        # The ⋯'s last cell: the row's own padding follows it (SB1), as a group header's does.
        await pilot.click(row, offset=(row.content_region.right - row.region.x - 1, 0))
        await settle(app)
        seen["clicked"] = type(app.screen).__name__
        return seen

    seen = drive(go)
    assert seen["none highlighted"] == [False, False]
    assert seen["coder highlighted"] == (True, False)
    assert seen["fits"] is True, "the label gave way for it: the ⋯ ends the row, inside it"
    assert seen["manager hovered"] is True
    assert seen["clicked"] == "AgentMenu"


async def choose(pilot: Pilot[None], app: FleetApp, menu: AgentMenu, entry: str) -> None:
    options = menu.query_one(OptionList)
    index = next(
        i
        for i in range(options.option_count)
        if str(options.get_option_at_index(i).prompt).endswith(entry)
    )
    options.highlighted = index
    options.action_select()
    await pilot.pause()
    await settle(app)


def test_the_menus_pause_with_no_view_open_asks_then_pauses_the_row(
    tmp_path: Path, script: Script, calls: Calls
) -> None:
    one_coder(tmp_path, script)

    async def go(pilot: Pilot[None]) -> tuple[str, list[AgentView]]:
        app = fleet_app(pilot)
        await settle(app)
        await choose(pilot, app, await right_click(pilot, app, CODER), "Pause")
        asked = type(app.screen).__name__
        app.screen.query_one("#pause-confirm", Button).press()
        await settle(app)
        return asked, list(app.query(AgentView))

    asked, views = drive(go)
    assert asked == "ConfirmActionScreen"
    assert views == [], "the menu opened no view"
    assert calls.paused == [("prj_a", "coder-auth", CODER, "user")]
    assert (
        f"{icons.PAUSED_ICON} coder-auth paused: its task, worktree and session are kept."
        in messages()
    )


def test_the_menus_restart_with_the_view_open_is_the_views_own_press(
    tmp_path: Path, script: Script, calls: Calls
) -> None:
    """The open view runs it, so its buttons grey while it runs and its pane's size goes."""
    one_coder(tmp_path, script)
    settings_service.stop_asking_first("restart")

    async def go(pilot: Pilot[None]) -> bool:
        app = fleet_app(pilot)
        await open_view(pilot, app, CODER)
        await choose(pilot, app, await right_click(pilot, app, CODER), "Restart")
        return isinstance(app.screen, ConfirmActionScreen)

    assert drive(go) is False, "Don't ask again holds in the menu too"
    [(_, label, agent_id, size)] = calls.restarted
    assert (label, agent_id) == ("coder-auth", CODER)
    assert size is not None, "the view's own press, with its pane's size"


@pytest.mark.parametrize(("kind", "entry"), [("pause", "Pause"), ("restart", "Restart")])
def test_the_menus_ticked_action_with_no_view_open_acts_at_once(
    tmp_path: Path, script: Script, calls: Calls, kind: str, entry: str
) -> None:
    """Don't ask again holds on the menu's own path too (tester-rlx-quiet's K1, K2): with no
    view of the agent open, a ticked kind acts on the one click, pinned to the row."""
    one_coder(tmp_path, script)
    settings_service.stop_asking_first(kind)

    async def go(pilot: Pilot[None]) -> tuple[bool, int]:
        app = fleet_app(pilot)
        await settle(app)
        await choose(pilot, app, await right_click(pilot, app, CODER), entry)
        return isinstance(app.screen, ConfirmActionScreen), len(list(app.query(AgentView)))

    assert drive(go) == (False, 0), "no box, and the menu opened no view"
    done = calls.paused if kind == "pause" else calls.restarted
    assert [(call[1], call[2]) for call in done] == [("coder-auth", CODER)]


def test_the_menus_resume_with_no_view_open_never_asks(
    tmp_path: Path, script: Script, calls: Calls
) -> None:
    """Q1 on the menu's own path (K6): Resume acts on its click, box or no box."""
    one_coder(tmp_path, script, "paused")

    async def go(pilot: Pilot[None]) -> tuple[bool, int]:
        app = fleet_app(pilot)
        await settle(app)
        await choose(pilot, app, await right_click(pilot, app, CODER), "Resume")
        return isinstance(app.screen, ConfirmActionScreen), len(list(app.query(AgentView)))

    assert drive(go) == (False, 0), "no box, and the menu opened no view"
    assert [(call[1], call[2]) for call in calls.restarted] == [("coder-auth", CODER)]


def test_a_restart_asked_of_a_paused_rows_view_resumes_it_without_asking(
    tmp_path: Path, script: Script, calls: Calls
) -> None:
    """K7: a Restart that reaches a view whose row is paused by then (the press before the
    repaint hid the button, or the menu's) is its Resume, which never asks."""
    one_coder(tmp_path, script, "paused")

    async def go(pilot: Pilot[None]) -> bool:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        view.act("restart")
        await pilot.pause()
        await settle(app)
        return isinstance(app.screen, ConfirmActionScreen)

    assert drive(go) is False
    assert [(call[1], call[2]) for call in calls.restarted] == [("coder-auth", CODER)]


def _runs_still(tmp_path: Path, script: Script) -> None:
    """One that is paused by the files in use and runs in a window they know nothing of."""
    row = one_coder(tmp_path, script, "paused")
    marked = {"runs_unlisted": True, "detail": fleet_service.RUNS_UNLISTED_DETAIL}
    script["prj_a"] = [script["prj_a"][0], row.model_copy(update=marked)]


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
@pytest.mark.parametrize("by", ["the header", "its menu"])
def test_one_that_runs_in_a_window_from_before_has_restart_in_place_of_stop_and_resume(
    tmp_path: Path, script: Script, calls: Calls, size: tuple[int, int], by: str
) -> None:
    """A Stop took it off every page, with no way back but a terminal (tester 25484)."""
    _runs_still(tmp_path, script)
    settings_service.stop_asking_first("restart")

    async def go(pilot: Pilot[None]) -> tuple[list[str], str, str, int]:
        app = fleet_app(pilot)
        if by == "the header":
            view = await open_view(pilot, app, CODER)
            offered, said = shown_buttons(view), pane_said(view)[1]
            await press(pilot, view, "restart")
        else:
            await settle(app)
            menu = await right_click(pilot, app, CODER)
            entries = menu.query_one(OptionList)
            offered = [str(entry.prompt) for entry in entries.options]
            said = ""
            await choose(pilot, app, menu, "Restart")
        box = app.screen
        assert isinstance(box, ConfirmActionScreen), "asked, though Restart does not ask any more"
        question = " ".join(str(box.query_one("#restart-question", Static).render()).split())
        ticks = len(box.query(Checkbox))
        assert calls.restarted == [], "nothing before the yes"
        box.query_one("#restart-confirm", Button).press()
        await settle(app)
        return offered, said, question, ticks

    offered, said, question, ticks = drive(go, size=size)
    if by == "the header":
        assert offered == ["Restart"]
        assert "Restart closes that window" in said and "Resume" not in said
    else:
        assert not [word for word in offered if "Stop" in word or "Resume" in word], offered
    assert question.startswith("Restart coder-auth?") and "window from before" in question
    assert fleet_service.WHAT_WAS_SAID_SINCE in question, "it may be the only copy"
    assert "tasks stay its own" in question
    assert ticks == 0, "no everyday question: nothing to tick away"
    assert [(call[1], call[2]) for call in calls.restarted] == [("coder-auth", CODER)]
    [pressed] = calls.pressed
    assert pressed is not None and pressed.ends_unlisted


def test_no_other_press_ends_a_window_from_before(
    tmp_path: Path, script: Script, calls: Calls
) -> None:
    one_coder(tmp_path, script, "paused")

    async def go(pilot: Pilot[None]) -> None:
        await press(pilot, await open_view(pilot, fleet_app(pilot), CODER), "resume")

    drive(go)
    [pressed] = calls.pressed
    assert pressed is not None and not pressed.ends_unlisted


def test_x_opens_no_stop_box_for_one_that_runs_in_a_window_from_before(
    tmp_path: Path, script: Script
) -> None:
    _runs_still(tmp_path, script)

    async def go(pilot: Pilot[None]) -> bool:
        app = fleet_app(pilot)
        await open_view(pilot, app, CODER)
        await pilot.press("x")
        await settle(app)
        return isinstance(app.screen, StopAgentScreen)

    assert drive(go) is False


def test_the_menus_stop_is_the_stop_box_and_rename_the_rows_field(
    tmp_path: Path, script: Script
) -> None:
    one_coder(tmp_path, script)

    async def go(pilot: Pilot[None]) -> tuple[str, bool]:
        app = fleet_app(pilot)
        await settle(app)
        await choose(pilot, app, await right_click(pilot, app, CODER), "Stop")
        stop_box = type(app.screen).__name__
        app.screen.query_one("#stop-cancel", Button).press()
        await settle(app)
        await choose(pilot, app, await right_click(pilot, app, CODER), "Rename")
        await pilot.pause()
        return stop_box, row_for(app, CODER).renaming

    assert drive(go) == (StopAgentScreen.__name__, True)


# --- E. Display --------------------------------------------------------------------------------


def _display(app: FleetApp, key: str, on: bool) -> None:
    """What App settings ▸ Display does at a tick: the key saved, the shell told."""
    app.post_message(UiSettingsChanged(settings_service.set_display_choice(key, on)))


def test_account_usage_and_the_live_count_go_and_come_back_live(
    tmp_path: Path, script: Script
) -> None:
    seed(tmp_path, ("prj_a", "alpha", None))
    script["prj_a"] = [on_slot(status("prj_a", "coder-auth", "coder", "working"), 1)]

    async def go(pilot: Pilot[None]) -> list[tuple[str, str, str]]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        app.sidebar.show_live_total(1)  # what the frame's capacity read hands it
        await settle(app)
        header = view.query_one("#agent-header", Static)
        title = app.query_one("#fleet-title", Static)

        def now() -> tuple[str, str, str]:
            return drawn(row_for(app, CODER)), composited(header), drawn(title)

        seen = [now()]
        _display(app, "show_usage", False)
        _display(app, "show_live_count", False)
        await settle(app)
        seen.append(now())
        _display(app, "show_usage", True)
        _display(app, "show_live_count", True)
        await settle(app)
        seen.append(now())
        return seen

    on, off, back = drive(go, headroom=session_use((1, 42.0)))
    assert "#1·42%" in on[0] and "· 42%" in on[1] and "1 live" in on[2], on
    assert "#1" not in off[0] and "42%" not in off[1] and "live" not in off[2], off
    assert back == on


def test_display_is_read_as_asq_starts(tmp_path: Path, script: Script) -> None:
    seed(tmp_path, ("prj_a", "alpha", None))
    script["prj_a"] = [on_slot(status("prj_a", "coder-auth", "coder", "working"), 1)]
    for key in ("show_usage", "show_live_count", "fade_unfocused", "bell"):
        settings_service.set_display_choice(key, False)

    async def go(pilot: Pilot[None]) -> tuple[str, str, bool]:
        app = fleet_app(pilot)
        await settle(app)
        app.sidebar.show_live_total(1)
        await settle(app)
        return (
            drawn(row_for(app, CODER)),
            drawn(app.query_one("#fleet-title", Static)),
            app.ui_shown.bell,
        )

    row, title, bell = drive(go, headroom=session_use((1, 42.0)))
    assert "#1" not in row and title.strip() == LOGO and bell is False


def test_the_fade_and_the_bell_follow_their_switches(
    tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    one_coder(tmp_path, script)
    rang: list[int] = []
    monkeypatch.setattr(App, "bell", lambda self: rang.append(1))

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app = fleet_app(pilot)
        await open_view(pilot, app, CODER)  # the pane has the keyboard: the sidebar fades
        panes = app.query_one(Panes)

        def faded() -> bool:
            return app.sidebar.has_class("-unfocused")

        seen: dict[str, object] = {"faded": faded()}
        app.bell()
        _display(app, "fade_unfocused", False)
        _display(app, "bell", False)
        await settle(app)
        panes.mark_focus()
        seen["off"] = faded()
        app.bell()
        seen["rang"] = len(rang)
        _display(app, "fade_unfocused", True)
        await settle(app)
        seen["back"] = faded()
        return seen

    seen = drive(go)
    assert seen == {"faded": True, "off": False, "rang": 1, "back": True}


def test_the_board_opens_following_its_feed_as_display_says() -> None:
    assert BoardPanel(None).autoscroll is True
    settings_service.set_display_choice("board_autoscroll", False)
    assert BoardPanel(None).autoscroll is False


def test_an_open_board_follows_display_at_the_tick(tmp_path: Path, script: Script) -> None:
    """K8: the board already open turns its autoscroll off and on with Display's *Follow the
    board's live feed*, not only the next one opened."""
    one_coder(tmp_path, script)

    async def go(pilot: Pilot[None]) -> tuple[bool, bool, bool]:
        app = fleet_app(pilot)
        await settle(app)
        await app.on_project_selected(ProjectSelected("prj_a"))
        await settle(app)
        board = app.query_one(BoardPanel)
        before = board.autoscroll
        _display(app, "board_autoscroll", False)
        await settle(app)
        off = board.autoscroll
        _display(app, "board_autoscroll", True)
        await settle(app)
        return before, off, board.autoscroll

    assert drive(go) == (True, False, True)


def test_agent_marks_off_draws_a_mixed_fleets_rows_without_them(
    tmp_path: Path, script: Script
) -> None:
    seed(tmp_path, ("prj_a", "alpha", None))
    claude = status("prj_a", "coder-auth", "coder", "working")
    codex_row = status("prj_a", "coder-codex", "coder", "working")
    codex = codex_row.model_copy(
        update={"agent": codex_row.agent.model_copy(update={"agent": "codex"})}
    )
    script["prj_a"] = [claude, codex]

    async def go(pilot: Pilot[None]) -> tuple[bool, bool, str, str]:
        app = fleet_app(pilot)
        await settle(app)
        marked, row = app.sidebar.agents_marked, drawn(row_for(app, CODER))
        _display(app, "show_agent_marks", False)
        await settle(app)
        return marked, app.sidebar.agents_marked, row, drawn(row_for(app, CODER))

    marked, after, with_mark, without = drive(go)
    assert (marked, after) == (True, False)
    assert "✻" in with_mark and "✻" not in without


# --- F. what a view with no pane says where its pane was ---------------------------------------


def header_of(view: AgentView) -> str:
    """The view's info line as drawn."""
    return composited(view.query_one("#agent-header", Static))


def pane_said(view: AgentView) -> tuple[list[str], str]:
    """The pane's rows as drawn, and their words run together as one reads them."""
    pane = view.pane
    strips = pane.render_lines(Region(0, 0, pane.size.width, pane.size.height))
    rows = [strip.text.rstrip() for strip in strips]
    return rows, " ".join(row.strip() for row in rows if row.strip())


def test_the_paused_words_say_what_is_kept_and_what_resume_does_and_name_no_command() -> None:
    assert PAUSED_WORDS == (
        "Paused. Its task, worktree and session are kept; Resume brings it back where it was."
    )


@pytest.mark.parametrize("size", [(120, 40), (45, 30)], ids=["120x40", "45x30"])
def test_a_paused_agents_view_says_it_is_paused_where_its_pane_was(
    tmp_path: Path, script: Script, size: tuple[int, int]
) -> None:
    """Brief 233: a paused agent's view said "(pane gone)" where its pane was, which read as if
    something broke. It says it is paused, what is kept and what Resume does, whole beside a
    45-column terminal's sidebar too: wrapped over the pane's rows, never cut at its first. Its
    header names no pane: the killed window's id is the next agent's to be given."""
    one_coder(tmp_path, script, "paused")

    async def go(pilot: Pilot[None]) -> tuple[str | None, str, list[str], str]:
        view = await open_view(pilot, fleet_app(pilot), CODER)
        return view.pane.pane_id, header_of(view), *pane_said(view)

    pane_id, header, rows, said = drive(go, size=size)
    assert pane_id is None, "no pane: the pause killed its window"
    assert "%1" not in header, header
    assert said == PAUSED_WORDS, rows
    assert PANE_GONE not in said
    if size == (45, 30):
        assert len([row for row in rows if row]) > 1, rows


def test_the_paused_words_wrap_again_when_the_terminal_narrows(
    tmp_path: Path, script: Script
) -> None:
    """Opened wide, then narrowed beside a 45-column terminal's sidebar: the sentence wraps again
    at the new width, whole. Wrapped once and kept, it stayed one wide row, cut at the pane's
    edge: brief 233's cut sentence again (P9, tester 12849)."""
    one_coder(tmp_path, script, "paused")

    async def go(pilot: Pilot[None]) -> tuple[list[str], str, list[str], str]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        wide = pane_said(view)
        await pilot.resize_terminal(45, 30)
        await pilot.pause()
        await settle(app)
        return *wide, *pane_said(view)

    wide_rows, wide, narrow_rows, narrow = drive(go, size=(120, 40))
    assert wide == PAUSED_WORDS, wide_rows
    assert narrow == PAUSED_WORDS, narrow_rows
    assert len([row for row in narrow_rows if row]) > 1, narrow_rows


def test_pausing_from_the_view_puts_the_paused_words_where_its_pane_was(
    tmp_path: Path, script: Script, calls: Calls
) -> None:
    one_coder(tmp_path, script)

    async def go(pilot: Pilot[None]) -> tuple[str | None, str | None, str, str]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        before = view.pane.pane_id
        await press(pilot, view, "pause")
        await pilot.press("enter")
        await settle(app)
        return before, view.pane.pane_id, view.status.state, pane_said(view)[1]

    before, after, state, said = drive(go)
    assert calls.paused, "paused"
    assert (before, after, state) == ("%1", None, "paused")
    assert said == PAUSED_WORDS


@pytest.mark.parametrize(
    ("state", "held", "pane", "words"),
    [
        ("lost", False, None, PANE_GONE),
        ("unknown", True, None, f"({fleet_service.ANOTHER_SERVER})"),
        ("exited", False, "%1", None),
        ("working", False, "%1", None),
    ],
    ids=["lost", "held", "exited", "working"],
)
def test_every_other_state_keeps_its_own_words(
    tmp_path: Path, script: Script, state: str, held: bool, pane: str | None, words: str | None
) -> None:
    """Only a paused row's words changed. A lost row's pane is gone, and the view says so. A row
    held as another server's says the listing's own reason: its pane may still run on that
    server, which "gone" would deny. An exited row keeps its pane, its last screen under
    tmux's own ``(exited N)`` (tests/test_terminal_pane.py pins that notice), as a live row
    keeps its own."""
    row = one_coder(tmp_path, script, state)
    if held:
        script["prj_a"] = [script["prj_a"][0], row.model_copy(update={"held": True})]

    async def go(pilot: Pilot[None]) -> tuple[str | None, str, str]:
        view = await open_view(pilot, fleet_app(pilot), CODER)
        return view.pane.pane_id, header_of(view), pane_said(view)[1]

    pane_id, header, said = drive(go)
    assert pane_id == pane
    # The header names no pane, shown or not: a %N is tmux's name for it (0.10.2's Q2).
    assert "%1" not in header and "%" not in header, header
    if words is not None:
        assert said == words
    assert PAUSED_WORDS not in said


def test_a_held_row_read_lost_with_its_view_open_says_its_pane_is_gone(
    tmp_path: Path, script: Script
) -> None:
    """A row held as another server's, then read lost, with its view open: it shows no pane
    either way, so nothing re-attaches and only the view's own redraw puts the new words on
    the screen. Without it, the lost row went on saying the held row's reason (P8, tester
    12849)."""
    row = one_coder(tmp_path, script, "unknown")
    script["prj_a"] = [script["prj_a"][0], row.model_copy(update={"held": True})]

    async def go(pilot: Pilot[None]) -> tuple[str, str, str | None]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        before = pane_said(view)[1]
        lost = row.model_copy(update={"state": "lost", "held": False})
        script["prj_a"] = [script["prj_a"][0], lost]
        app.refresh_data()
        await settle(app)
        return before, pane_said(view)[1], view.pane.pane_id

    before, after, pane_id = drive(go)
    assert before == f"({fleet_service.ANOTHER_SERVER})", before
    assert pane_id is None
    assert after == PANE_GONE, after


def test_an_open_view_whose_agent_was_stopped_elsewhere_keeps_its_pane_and_says_it_is_gone(
    tmp_path: Path, script: Script
) -> None:
    """Stopped from another asq or a shell, the row leaves the listing and its view keeps what
    it has: the last screen under the pane's own notice, "(pane gone)" once tmux has no window
    for it, which is what happened (tests/test_terminal_pane.py pins that notice); here, with no
    tmux behind the harness, that or "(tmux unavailable)" where no tmux is installed (Windows).
    A stop from the view itself goes back to the project."""
    one_coder(tmp_path, script)

    async def go(pilot: Pilot[None]) -> tuple[str, str | None, str | None, str]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        script["prj_a"] = script["prj_a"][:1]  # the manager alone: the coder was stopped
        app.refresh_data()
        await settle(app)
        return view.status.state, view.pane.pane_id, view.pane.notice, pane_said(view)[1]

    state, pane_id, notice, said = drive(go)
    assert (state, pane_id) == ("working", "%1"), "the view keeps its pane"
    assert notice in (PANE_GONE, TMUX_UNAVAILABLE), "the pane's own notice, never the view's words"
    assert PAUSED_WORDS not in said


def test_resume_from_the_paused_view_shows_the_live_pane_and_none_of_the_paused_words(
    tmp_path: Path, script: Script, calls: Calls
) -> None:
    one_coder(tmp_path, script, "paused")

    async def go(pilot: Pilot[None]) -> tuple[str, str, str | None, str | None, bool, str]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        paused = pane_said(view)[1]
        await press(pilot, view, "resume")
        await pilot.pause()
        await settle(app)
        shown = app.current_view()
        assert isinstance(shown, AgentView)
        return (
            paused,
            shown.status.agent.id,
            app.content.current,
            shown.pane.pane_id,
            app.focused is shown.pane,
            pane_said(shown)[1],
        )

    paused, shown_id, current, pane_id, typing, said = drive(go)
    assert paused == PAUSED_WORDS
    assert (shown_id, current) == (f"{CODER}-2", f"agent-{CODER}-2"), "the resumed row's view"
    assert pane_id == "%1" and typing, "its live pane, with the keyboard"
    assert "Paused" not in said and "Resume" not in said, said


# --- M1: a limited agent's Move and Wait (#14) ----------------------------------------------

OFFER = MoveOffer(ref="claude-code:3", name="personal@example.com", left=80.0)
"""Where Move takes the limited coder: the account the switch's own pick names (its pick is
tests/test_usage_aware_accounts.py's ``…_move_offer_is_the_account_with_the_most_room``)."""


SwitchCall = tuple[str, str, str | None, str | None]
"""One switch as :class:`Switched` records it: project, label, ``to`` and ``agent_id``."""

NOTED = "account 3 read 20% used just now"
"""A note every switch has (the headroom read), in the receipt :class:`Switched` answers."""

FAILED = "its claims were not moved: the board was busy"
"""What the switch could NOT do with its replacement up: a failure, in ``notes`` too."""

MOVED = "⇄ coder-auth (alpha) moved to personal@example.com — resumed its session"
"""A Move's one toast that it went, the shell's (``AgentRestarted.headline``), naming the
project as a restart's does."""


class Switched:
    """Stands in for ``fleet_service.switch``: records each call, and answers the receipt the
    service would, the row replaced by one on the new account."""

    def __init__(self, script: Script) -> None:
        self.script = script
        self.calls: list[SwitchCall] = []

    def __call__(
        self,
        project: ProjectInfo,
        label: str,
        *,
        to: str | None = None,
        agent_id: str | None = None,
        **_: object,
    ) -> fleet_service.SwitchReceipt:
        self.calls.append((project.id, label, to, agent_id))
        rows = self.script.get(project.id, [])
        row = next(r for r in rows if r.agent.id == agent_id)
        started = row.agent.model_copy(update={"id": f"{row.agent.id}-2", "account_slot": 3})
        self.script[project.id] = [
            FleetAgentStatus(agent=started, state="waiting") if r is row else r for r in rows
        ]
        return fleet_service.SwitchReceipt(
            stopped=row.agent,
            started=started,
            from_slot=row.agent.account_slot,
            to_slot=3,
            resumed=True,
            tmux_session="asq-x",
            notes=[NOTED, FAILED],
            failures=[FAILED],
        )


@pytest.fixture
def switched(monkeypatch: pytest.MonkeyPatch, script: Script) -> Switched:
    """The switch recorded, and the offer the header and the menu read (no usage read)."""
    recorder = Switched(script)
    monkeypatch.setattr(fleet_service, "switch", recorder)
    monkeypatch.setattr(fleet_service, "project_of", lambda agent: _project(agent.project_id))

    def offer(status: FleetAgentStatus) -> MoveOffer | None:
        return OFFER if status.state == "limited" else None

    monkeypatch.setattr(agent_view_module, "move_offer", offer)
    monkeypatch.setattr(agent_menu_module, "move_offer", offer)
    return recorder


def offer_bar(view: AgentView) -> tuple[bool, list[str]]:
    """Whether the bar under the header shows, and its buttons' labels."""
    bar = view.query_one("#agent-offer")
    return bar.display, [str(button.label) for button in bar.query(Button)]


@pytest.mark.parametrize("state", ["limited", "working", "waiting"])
def test_a_limited_agents_header_offers_move_to_the_account_with_room_and_wait(
    tmp_path: Path, script: Script, switched: Switched, state: str
) -> None:
    """The 0.10.2 UX audit's M1, the one daily job that still needed the command line: under a
    limited agent's header, *Move to personal@example.com (80% left)*, the account with the
    most room and what it has left, and *Wait*. Nowhere else: an agent that is not limited
    is offered no move."""
    one_coder(tmp_path, script, state)

    async def go(pilot: Pilot[None]) -> tuple[bool, list[str], str]:
        view = await open_view(pilot, fleet_app(pilot), CODER)
        await settle(fleet_app(pilot))
        shown, buttons = offer_bar(view)
        return shown, buttons, header_of(view)

    shown, buttons, header = drive(go)
    assert "%" not in header.replace("80%", ""), header  # and no pane id (Q2)
    if state == "limited":
        assert shown and buttons == ["Move to personal@example.com (80% left)", "Wait"]
    else:
        assert not shown
    assert switched.calls == []  # offered, never run by itself


def test_move_moves_this_row_to_the_offered_account_and_wait_calls_nothing(
    tmp_path: Path, script: Script, switched: Switched
) -> None:
    """*Move* is the switch ``fleet switch --to`` runs, to the account offered (``to``) and
    pinned to THIS row (``agent_id``); one toast says where it went and how it began (never
    also "✓ restarted"), and the switch's notes follow it (review of #579, m3). *Wait* calls
    nothing, and puts the offer away while this limit lasts."""
    one_coder(tmp_path, script, "limited")

    async def go(pilot: Pilot[None]) -> tuple[list[SwitchCall], bool, list[SwitchCall]]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        await settle(app)
        await press(pilot, view, "wait")
        await settle(app)
        waited = list(switched.calls)
        hidden = not offer_bar(view)[0]
        view._waited = None  # as after this limit: offered again
        view._paint_offer()
        await pilot.pause()
        await press(pilot, view, "move")
        await settle(app)
        return waited, hidden, list(switched.calls)

    waited, hidden, moved = drive(go)
    assert waited == [] and hidden, "Wait calls nothing and puts the offer away"
    assert moved == [("prj_a", "coder-auth", "claude-code:3", CODER)]
    said = messages()
    assert [m for m in said if m.startswith(("⇄", "✓ restarted"))] == [MOVED], "said once"
    assert NOTED in said and FAILED in said, "the switch's notes and failures, as a restart's"


@pytest.mark.parametrize("view_open", [False, True], ids=["no-view", "view-open"])
def test_a_limited_agents_menu_offers_move_and_wait_and_move_runs_the_switch(
    tmp_path: Path, script: Script, switched: Switched, view_open: bool
) -> None:
    """The ⋯ menu offers what the header does, first: *Move to personal@example.com (80%
    left)* once the account is found, and *Wait*. Move from the menu is the same switch, to
    the same account, pinned to the row, with the view open or not, and is said the same
    way: one headline, then the switch's notes and failures, as Restart from the menu says
    a restart's (review of #579, m2). Wait calls nothing."""
    one_coder(tmp_path, script, "limited")

    async def go(
        pilot: Pilot[None],
    ) -> tuple[list[tuple[str, bool]], list[SwitchCall], list[SwitchCall]]:
        app = fleet_app(pilot)
        if view_open:
            await open_view(pilot, app, CODER)
        else:
            await settle(app)
        menu = await right_click(pilot, app, CODER)
        await settle(app)
        listed = entries(menu)
        await choose(pilot, app, menu, "Wait")
        waited = list(switched.calls)
        await choose(pilot, app, await right_click(pilot, app, CODER), "(80% left)")
        await settle(app)
        return listed, waited, list(switched.calls)

    listed, waited, moved = drive(go)
    assert listed[:2] == [
        ("⇄ Move to personal@example.com (80% left)", False),
        (f"{icons.LIMITED_ICON} Wait", False),
    ]
    assert waited == []
    assert moved == [("prj_a", "coder-auth", "claude-code:3", CODER)]
    said = messages()
    assert [m for m in said if m.startswith(("⇄", "✓ restarted"))] == [MOVED], "said once"
    assert NOTED in said and FAILED in said, "the switch's notes and failures, view or none"


FAILED_READS = ["waiting", "working"]
"""What a failed hand-over's row reads once its last hook is past the board's stale mark: what
tmux says, not ``limited``, still flagged (``handover_failed``) and parked
(``views.agent.parked``). Such a row stands for hours (review of #787, M1)."""


@pytest.fixture
def failed_hand_over(switched: Switched, monkeypatch: pytest.MonkeyPatch) -> Switched:
    """The switch recorded (:func:`switched`), and the offer the header and the menu read:
    :data:`OFFER` for a parked row (limited, or its hand-over failed), as ``move_offer``'s is,
    and none for any other."""

    def offer(status: FleetAgentStatus) -> MoveOffer | None:
        return OFFER if status.state == "limited" or status.handover_failed else None

    monkeypatch.setattr(agent_view_module, "move_offer", offer)
    monkeypatch.setattr(agent_menu_module, "move_offer", offer)
    return switched


def _failed(tmp_path: Path, script: Script, state: str) -> None:
    """:func:`one_coder` reading ``state``, its hand-over failed."""
    row = one_coder(tmp_path, script, state)
    failed = row.model_copy(update={"handover_failed": True})
    script["prj_a"] = [failed if r is row else r for r in script["prj_a"]]


@pytest.mark.parametrize("state", FAILED_READS)
def test_move_on_a_failed_hand_over_s_view_runs_the_switch_whatever_its_row_reads(
    tmp_path: Path, script: Script, failed_hand_over: Switched, state: str
) -> None:
    """Review of #787 (#8210, m1): the view of a failed hand-over reading ``waiting`` or
    ``working`` offers *Move* (and *Wait*), and pressing *Move* runs the switch, to the account
    offered and pinned to this row, said once, as a limited agent's is. Showing *Move* was
    pinned; pressing it was not (its press checked ``limited`` alone and did nothing)."""
    _failed(tmp_path, script, state)

    async def go(pilot: Pilot[None]) -> tuple[bool, list[str], list[SwitchCall]]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        await settle(app)
        shown, buttons = offer_bar(view)
        assert view.status.state == state and view.status.handover_failed, "the premise"
        await press(pilot, view, "move")
        await settle(app)
        return shown, buttons, list(failed_hand_over.calls)

    shown, buttons, moved = drive(go)
    assert shown and buttons == ["Move to personal@example.com (80% left)", "Wait"], buttons
    assert moved == [("prj_a", "coder-auth", "claude-code:3", CODER)], "pressed: the switch ran"
    assert [m for m in messages() if m.startswith(("⇄", "✓ restarted"))] == [MOVED], "said once"


@pytest.mark.parametrize("state", FAILED_READS)
def test_move_on_a_failed_hand_over_s_menu_finds_room_and_runs_the_switch_with_no_view_open(
    tmp_path: Path, script: Script, failed_hand_over: Switched, state: str
) -> None:
    """Review of #787 (#8210, m1): the ⋯ menu of a failed hand-over reading ``waiting`` or
    ``working``, its view not open, lists *Move* and *Wait* first, finds the account *Move*
    takes it to (not "finding room…" for good), and *Move* from it runs the switch, to that
    account and pinned to the row, said once, as a limited agent's is."""
    _failed(tmp_path, script, state)

    async def go(pilot: Pilot[None]) -> tuple[list[tuple[str, bool]], list[SwitchCall]]:
        app = fleet_app(pilot)
        await settle(app)
        menu = await right_click(pilot, app, CODER)
        await settle(app)
        listed = entries(menu)
        if any(prompt.endswith("(80% left)") for prompt, _ in listed):
            await choose(pilot, app, menu, "(80% left)")
            await settle(app)
        assert not isinstance(app.current_view(), AgentView), "no view open: the menu's own"
        return listed, list(failed_hand_over.calls)

    listed, moved = drive(go)
    assert listed[:2] == [
        ("⇄ Move to personal@example.com (80% left)", False),
        (f"{icons.LIMITED_ICON} Wait", False),
    ]
    assert moved == [("prj_a", "coder-auth", "claude-code:3", CODER)], "chosen: the switch ran"
    assert [m for m in messages() if m.startswith(("⇄", "✓ restarted"))] == [MOVED], "said once"


SPARE = MoveOffer(ref="claude-code:4", name="spare@example.com", left=60.0)
"""Where a later limit's own read says Move would take the agent."""


def test_when_the_limit_ends_the_offer_goes_and_the_next_limit_offers_its_own_read(
    tmp_path: Path, script: Script, switched: Switched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #579, m4: the offer was kept past its limit, so the next limit on the row
    showed the last one's *Move to X (N% left)* until its own read landed, an account and
    room read minutes before. The offer goes with its limit: a new limit shows nothing until
    its read answers, then that read's account."""
    row = one_coder(tmp_path, script, "limited")
    reads: list[str] = []

    def offer(status: FleetAgentStatus) -> MoveOffer | None:
        reads.append(status.state)
        return OFFER if len(reads) == 1 else SPARE

    monkeypatch.setattr(agent_view_module, "move_offer", offer)

    async def go(pilot: Pilot[None]) -> tuple[list[str], MoveOffer | None, bool, list[str]]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        await settle(app)
        first = offer_bar(view)[1]
        view.refresh_status(row.model_copy(update={"state": "working"}))
        after = view.offer
        view.refresh_status(row)  # limited again: nothing shown before its own read answers
        between = offer_bar(view)[0]
        await settle(app)
        return first, after, between, offer_bar(view)[1]

    first, after, between, again = drive(go)
    assert first == ["Move to personal@example.com (80% left)", "Wait"]
    assert after is None, "the offer goes with its limit"
    assert not between, "no stale Move to the last limit's account"
    assert again == ["Move to spare@example.com (60% left)", "Wait"]
    assert switched.calls == []


def test_a_second_move_from_the_menu_while_the_first_runs_does_nothing(
    tmp_path: Path, script: Script, switched: Switched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One move of a row at a time from its ⋯ menu, as from its view (review of #579, nit):
    the switch would refuse the second, but it is not asked."""
    row = one_coder(tmp_path, script, "limited")
    running, gate = threading.Event(), threading.Event()

    def held(*args: object, **kwargs: object) -> fleet_service.SwitchReceipt:
        running.set()
        assert gate.wait(10)
        return switched(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fleet_service, "switch", held)

    async def go(pilot: Pilot[None]) -> list[SwitchCall]:
        app = fleet_app(pilot)
        await settle(app)
        agent_view_module.from_menu(app, row, agent_view_module.MOVE, OFFER)
        # The first is under way (its switch called) before the second press.
        assert await asyncio.get_running_loop().run_in_executor(None, running.wait, 10)
        agent_view_module.from_menu(app, row, agent_view_module.MOVE, OFFER)
        gate.set()
        await settle(app)
        return list(switched.calls)

    assert drive(go) == [("prj_a", "coder-auth", "claude-code:3", CODER)]


def test_a_working_agents_menu_has_no_move() -> None:
    """Only a limited agent's menu offers a move: the others list what they did."""
    row = status("prj_a", "coder-auth", "coder", "working")
    ids = [
        option.id
        for option in agent_menu_module.agent_menu_options(row, pausable=True, rename_refusal=None)
    ]
    assert "move" not in ids and "wait" not in ids
    limited = row.model_copy(update={"state": "limited"})
    finding = agent_menu_module.agent_menu_options(limited, pausable=True, rename_refusal=None)
    assert [(str(o.prompt), o.disabled) for o in finding[:2]] == [
        (agent_menu_module.FINDING, True),
        (f"{icons.LIMITED_ICON} Wait", False),
    ]
    assert agent_menu_module.move_prompt(None, asked=True) == agent_menu_module.NO_ROOM


def test_the_open_views_header_names_the_account_by_email_and_the_task_it_is_on(
    tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The header as it runs: the account by the name the Accounts page gives it (Q1: the
    email, ``accounts_service.display_labels``) and the task the agent is on (M2: ``#14`` and
    its title, ``agent_task``), each read off the UI thread and painted when it lands; no
    pane id (Q2)."""
    from aisquare.models import TeamTask
    from aisquare.services import claude_accounts as accounts_service

    row = one_coder(tmp_path, script)
    on_two = row.model_copy(update={"agent": row.agent.model_copy(update={"account_slot": 2})})
    script["prj_a"] = [script["prj_a"][0], on_two]
    monkeypatch.setattr(accounts_service, "display_labels", lambda: {2: "me@example.com"})
    now = datetime.now(tz=UTC)
    task = TeamTask(
        id="tsk_1",
        project_id="prj_a",
        number=14,
        key="agent-view",
        title="Agent view",
        status="doing",
        created_at=now,
        updated_at=now,
    )
    asked: list[str] = []

    def agent_task(status: FleetAgentStatus) -> TeamTask:
        asked.append(status.agent.id)
        return task

    monkeypatch.setattr(agent_view_module, "agent_task", agent_task)

    async def go(pilot: Pilot[None]) -> str:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        await settle(app)
        return header_of(view)

    header = drive(go)
    assert "me@example.com" in header and "account 2" not in header, header
    assert "#14 Agent view" in header, header
    assert header.index("me@example.com") < header.index("#14"), "the task after the account"
    assert "%" not in header, header
    assert asked and set(asked) == {CODER}
