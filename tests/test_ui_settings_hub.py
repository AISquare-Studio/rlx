"""The sidebar's second section and the Settings hub it opens.

The human: "I want there to just be 2 sections, 1 the fleet projects one, the other the
"others" type section … within that you can see for now just one option - Settings …
and below that green dot or red dot small with aisquare written next to it based on login
status and claude account headroom status"; "doctor and all is completely removed from
left pane but within settings, there would be links to various things"; and later:
"the line items below it of the red/green dots clicking on that should directly take me
to accounts page but still that line wont be highlighted/in focus, still settings would
be in focus".
"""

from __future__ import annotations

import asyncio
import itertools
import math
import sys
import threading
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

import pytest
from rich.text import Text
from textual.color import Color, rgb_to_lab
from textual.geometry import Region
from textual.pilot import Pilot
from textual.widgets import Button, Checkbox, Static, TabbedContent

from aisquare.cli.ui import icons
from aisquare.cli.ui.app import FleetApp, HelpScreen
from aisquare.cli.ui.settings_kit import HelpPanel
from aisquare.cli.ui.sidebar import (
    GREEN,
    ORANGE_RED,
    RED,
    SETTINGS_KEY,
    YELLOW,
    AgentHeadroom,
    AppSettingsSelected,
    OthersSection,
    SettingsRow,
    StatusLine,
    UpdateRow,
    accounts_dot,
    headroom_dot,
    status_line_text,
    status_line_tooltip,
)
from aisquare.cli.ui.views import personas_tab, tmux_page
from aisquare.cli.ui.views.app_settings import (
    AGENT_TAB,
    PREFERENCES_TAB,
    AppSettingsView,
)
from aisquare.cli.ui.views.personas_tab import PersonasTab
from aisquare.cli.ui.views.remote import RemotePanel
from aisquare.cli.ui.views.settings_captain import CaptainToggle, ExperimentalSection
from aisquare.cli.ui.views.settings_hub import (
    DOCTOR_FOUND,
    FLEET_ABOUT,
    SettingsHubView,
)
from aisquare.cli.ui.views.settings_hub import links as hub_links
from aisquare.cli.ui.views.tmux_page import ConfirmPaneScreen, TmuxView
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.store import store_session
from aisquare.core.version import __version__
from aisquare.models import (
    AccountsOverview,
    CheckStatus,
    ClaudeAccount,
    ClaudeAccountStatus,
    ClaudeUsage,
    DoctorCheck,
    FleetAgent,
    FleetAgentStatus,
    HeadroomSummary,
    ProjectInfo,
)
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import tmux_panes
from aisquare.services.tmux_panes import TmuxReport
from tests import toast_log
from tests.fleet_fakes import list_agents_as
from tests.test_claude_accounts import _sign_in
from tests.test_ui_accounts import _overview, _status
from tests.test_ui_shell import composited, composited_text, to_the_sidebar
from tests.ui_workers import settle_page, settle_until

T = TypeVar("T")
SIZE = (140, 40)
GOOD = HeadroomSummary(level="good", percent_left=80.0, usable=3)


def _drive(
    fn: Callable[[Pilot[None]], Awaitable[T]],
    *,
    headroom: Callable[[Sequence[ClaudeAccount] | None], HeadroomSummary] | None = None,
    refresh_seconds: float = 3600,
    doctor: Callable[[], list[DoctorCheck]] | None = None,
    accounts: Callable[[], AccountsOverview] | None = None,
) -> T:
    """``fn`` against a ``FleetApp`` with a scripted headroom, a stub doctor (no findings
    unless told) and no accounts reader unless ``accounts`` is one, once the doctor's run at
    start has been painted."""

    async def run() -> T:
        app = FleetApp(
            refresh_seconds=refresh_seconds,
            doctor=doctor or (lambda: []),
            accounts=accounts,
            headroom=headroom or (lambda accounts: GOOD),
            headroom_seconds=3600,
        )
        async with app.run_test(size=SIZE) as pilot:
            await settle_page(app)
            return await fn(pilot)

    return asyncio.run(run())


def _app(pilot: Pilot[None]) -> FleetApp:
    app = pilot.app
    assert isinstance(app, FleetApp)
    return app


def _shown(widget: Static) -> str:
    plain = getattr(widget.visual, "plain", None)
    assert isinstance(plain, str)
    return plain


# --- the sidebar ------------------------------------------------------------------------


def test_the_sidebar_has_the_projects_then_settings_and_its_status_and_nothing_else(
    captain_off: None,
) -> None:
    async def go(pilot: Pilot[None]) -> tuple[list[str], list[str], list[str], str, bool, bool]:
        app = _app(pilot)
        sidebar = app.sidebar
        sections = [child.id or type(child).__name__ for child in sidebar.children]
        others = app.query_one(OthersSection)
        # Remote's chip (#33) is there too, and shows only while Remote is on: off, as here,
        # it takes no row. The ⚙ Settings row shares its line with the quick toggles, power
        # saver's (QT1; never shown on native Windows) and silence mode's (OA2): they are read in
        # that line's order.
        rows = [
            row
            for child in others.children
            for row in (child.children if child.id == "settings-bar" else (child,))
        ]
        inside = [type(row).__name__ for row in rows if row.display]
        order = [type(row).__name__ for row in rows]
        return (
            sections,
            inside,
            order,
            _shown(app.query_one(SettingsRow)),
            app.query_one(StatusLine).can_focus,
            app.query_one(UpdateRow).display,
        )

    sections, inside, order, settings, focusable, offered = _drive(go)
    assert sections == ["fleet-header", "actions", "projects-notice", "projects", "others"]
    power = [] if sys.platform == "win32" else ["PowerSaverToggle"]
    assert inside == ["SettingsRow", *power, "SilenceToggle", "StatusLine"]
    # The ⬆ row (tests/test_ui_update_row.py) sits between the two, and shows only while a
    # newer release is offered: never here, as the suite runs from a checkout, which the
    # release check never checks (services.updates.route_is_checked).
    assert order.index("SettingsRow") < order.index("UpdateRow") < order.index("StatusLine")
    assert offered is False
    assert settings == f"{icons.SETTINGS_NAME}"  # ⚙ in its text (monotone) presentation
    assert not focusable


def test_settings_opens_the_hub_and_each_link_opens_its_page_under_settings() -> None:
    async def go(pilot: Pilot[None]) -> list[tuple[str | None, str | None]]:
        app = _app(pilot)
        seen: list[tuple[str | None, str | None]] = []
        await pilot.click(app.query_one(SettingsRow))
        await settle_page(app)
        seen.append((app.content.current, app.sidebar.selected_key))
        links = ("#hub-app-settings", "#hub-accounts", "#hub-personas", "#hub-usage-stats")
        for link in (*links, "#hub-doctor"):
            await pilot.click(app.query_one(SettingsRow))
            await settle_page(app)
            await pilot.click(link)
            await settle_page(app)
            seen.append((app.content.current, app.sidebar.selected_key))
        assert isinstance(app.query_one("#app-settings"), AppSettingsView)
        return seen

    assert _drive(go) == [
        ("settings-hub", SETTINGS_KEY),
        ("app-settings", SETTINGS_KEY),
        ("accounts", SETTINGS_KEY),
        ("personas", SETTINGS_KEY),
        ("usage-stats", SETTINGS_KEY),
        ("doctor", SETTINGS_KEY),
    ]


def test_settings_personas_opens_your_personas_with_no_project_and_reads_them_each_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R27: Personas is one of Settings' own pages, at the user level: the Personas page with
    no project, so no project layer and no Attach, under *⚙ Settings*. Built when first
    opened, it reads the catalogue then, and again each later time it is opened."""
    reads: list[Path | None] = []
    read_entries = personas_tab.read_entries

    def counted(root: Path | None) -> list[personas_tab.Entry]:
        reads.append(root)
        return read_entries(root)

    monkeypatch.setattr(personas_tab, "read_entries", counted)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = _app(pilot)
        seen: dict[str, Any] = {}
        for _ in range(2):
            await pilot.click(app.query_one(SettingsRow))
            await settle_page(app)
            await pilot.click("#hub-personas")
            await settle_page(app)
        page = app.query_one("#personas", PersonasTab)
        seen["page"] = (app.content.current, app.sidebar.selected_key, page.project, page.root)
        seen["chips"] = [str(box.id) for box in page.query("Checkbox")]
        seen["attach"] = len(page.query("#persona-attach-existing, #persona-attach-new"))
        seen["pages"] = len(app.query(PersonasTab))
        return seen

    seen = _drive(go)
    assert seen["page"] == ("personas", SETTINGS_KEY, None, None)
    assert seen["chips"] == [], "no layer checkboxes (0.10.2): yours and the bundled ones"
    assert seen["attach"] == 0
    assert seen["pages"] == 1, "one page, kept"
    assert reads == [None, None], "read at the first opening and again at the second"


def test_app_settings_shown_again_reads_the_bindings_a_shell_wrote_meanwhile() -> None:
    """The page is built once and kept: opened again from the hub, it showed the bindings
    as they were when it was built, until ``asq`` restarted (review of #334)."""
    from aisquare.services import settings as settings_service
    from tests.test_ui_app_settings import _binding_shown

    async def go(pilot: Pilot[None]) -> tuple[str | None, str | None]:
        app = _app(pilot)

        async def open_app_settings() -> None:
            await pilot.click(app.query_one(SettingsRow))
            await settle_page(app)
            await pilot.click("#hub-app-settings")
            await settle_page(app)

        await open_app_settings()
        before = _binding_shown(app, "coder")
        settings_service.bind_role("coder", env={"GH_TOKEN": "x"})
        await open_app_settings()
        return before, _binding_shown(app, "coder")

    before, after = _drive(go)
    assert before is None
    assert after is not None and "GH_TOKEN" in after


def test_the_hubs_doctor_link_runs_the_checks() -> None:
    runs: list[int] = []

    async def go(pilot: Pilot[None]) -> tuple[int, int]:
        app = _app(pilot)
        app._doctor = lambda: runs.append(1) or []  # type: ignore[func-returns-value]
        before = len(runs)
        await pilot.click(app.query_one(SettingsRow))
        await settle_page(app)
        await pilot.click("#hub-doctor")
        await settle_page(app)
        return before, len(runs)

    before, after = _drive(go)
    assert after == before + 1


def test_the_status_line_opens_accounts_and_settings_stays_the_highlighted_row() -> None:
    async def go(pilot: Pilot[None]) -> tuple[str | None, str | None, bool, bool]:
        app = _app(pilot)
        await pilot.click(app.query_one(StatusLine))
        await settle_page(app)
        settings = app.query_one(SettingsRow)
        line = app.query_one(StatusLine)
        return (
            app.content.current,
            app.sidebar.selected_key,
            settings.has_class("selected"),
            app.focused is line or line.has_class("selected"),
        )

    current, selected, highlighted, line_lit = _drive(go)
    assert current == "accounts"
    assert selected == SETTINGS_KEY and highlighted
    assert not line_lit


def test_the_keyboard_reaches_settings_and_walks_the_hubs_links_but_never_the_status_line() -> None:
    async def go(pilot: Pilot[None]) -> tuple[list[str], str | None, str | None, str | None]:
        app = _app(pilot)
        app.sidebar.focus()
        await pilot.pause()
        keys = [row.selection_key for row in app.sidebar._rows()]
        for _ in range(len(keys)):
            await pilot.press("down")  # to the last row: Settings
        await pilot.press("enter")
        await settle_page(app)
        first = app.focused.id if app.focused is not None else None
        await pilot.press("down")
        second = app.focused.id if app.focused is not None else None
        await pilot.press("enter")
        await settle_page(app)
        return keys, first, second, type(app.screen).__name__

    keys, first, second, current = _drive(go)
    assert keys[-1] == SETTINGS_KEY and "" not in keys  # the status line is no row
    assert first == "hub-app-settings"  # opened from the keyboard: the first link has it
    assert second == "hub-remote"  # Remote control, then Experimental (#41, #46)
    assert current == "RemotePanel", "Enter on Remote control: the Remote page (Q17)"


def test_remote_control_opens_the_remote_page_and_captain_app_settings_last_tab() -> None:
    """The hub has one obvious way in to each (#41). Remote is one page (Q17), which the
    hub's *Remote control* opens over the hub, as ``R`` does; the Captain box is the last
    section of App settings' *Agent settings* (Q18), where the hub's *Captain* lands, scrolled
    to it."""

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app = _app(pilot)
        seen: dict[str, object] = {}
        await pilot.click(app.query_one(SettingsRow))
        await settle_page(app)
        hub = app.query_one(SettingsHubView)
        seen["hub holds"] = (len(hub.query(RemotePanel)), len(hub.query(CaptainToggle)))
        await pilot.click("#hub-remote")
        await settle_page(app)
        screen = app.screen
        seen["remote"] = (
            type(screen).__name__,
            isinstance(screen, RemotePanel) and screen.controller is app.remote,
            app.content.current,
        )
        await pilot.press("escape")
        await settle_page(app)
        seen["back"] = (app.screen is app.screen_stack[0], app.content.current)
        app.post_message(AppSettingsSelected())  # from another tab, so the link brings its own
        await settle_page(app)
        app.query_one("#app-settings-tabs", TabbedContent).active = PREFERENCES_TAB
        await pilot.click(app.query_one(SettingsRow))
        await settle_page(app)
        await pilot.click("#hub-experimental")
        await settle_page(app)
        tabs = app.query_one("#app-settings-tabs", TabbedContent)
        seen["captain"] = (app.content.current, app.sidebar.selected_key, tabs.active)
        view = app.query_one(AppSettingsView)
        box = view.query_one(ExperimentalSection)  # the captain's box's section since #46
        agent = view.query_one("#agent-settings")
        seen["captain last"] = agent.children[-1] is box
        seen["boxes"] = [str(one.label).lower() for one in box.query(Checkbox)]
        seen["captain shown"] = box.region.area > 0 and agent.region.contains_region(box.region)
        return seen

    seen = _drive(go)
    assert seen["hub holds"] == (0, 0)
    assert seen["remote"] == ("RemotePanel", True, "settings-hub"), "over the hub, as R opens it"
    assert seen["back"] == (True, "settings-hub"), "Esc: back on the hub"
    assert seen["captain"] == ("app-settings", SETTINGS_KEY, AGENT_TAB)
    assert seen["captain last"] is True, "Q18: the tab's last section"
    assert seen["captain shown"] is True, "scrolled to it, whole in the tab"
    said = next(about for stem, _label, about in hub_links() if stem == "experimental")
    named = said.removeprefix("the ").partition(", each off")[0].replace(" and ", ", ")
    assert named.lower().split(", ") == seen["boxes"], "the link's line names every box, in order"


def test_the_hub_is_titled_settings_and_says_what_each_link_opens() -> None:
    """What each link opens is said in the page's one panel as the link takes the keyboard (SU2),
    the Fleet's four at once; no line is drawn under a link (nothing is found by the doctor)."""

    async def go(pilot: Pilot[None]) -> tuple[str, list[str], list[str], list[str], list[str]]:
        app = _app(pilot)
        await pilot.click(app.query_one(SettingsRow))
        await settle_page(app)
        hub = app.query_one(SettingsHubView)
        panel = hub.query_one(HelpPanel)
        said: list[str] = []
        for link in hub.query(".hub-link").results(Button):
            if link.parent is not None and link.parent.display:
                link.focus()
                await settle_page(app)
                said.append(panel.said)
        # Remote's link shows only while Remote is on (#46).
        shown = [
            about for stem, _l, about in hub_links() if hub.query_one(f"#hub-{stem}-row").display
        ]
        drawn = [
            _shown(line)
            for line in hub.query(Static).results(Static)
            if line.display
            and line.region.area
            and line.id != "settings-title"
            and not isinstance(line, HelpPanel)
        ]
        return (
            _shown(hub.query_one("#settings-title", Static)),
            [str(button.label) for button in hub.query(".hub-link").results(Button)],
            said,
            shown,
            drawn,
        )

    title, links, said, shown, drawn = _drive(go)
    assert title.endswith("Settings")
    assert links == [
        "App settings",
        "Remote control",
        "Experimental",
        "Accounts",
        "Personas",
        "Usage & stats",
        "Your week",
        "Agent resources",
        "tmux",
        "Doctor",
        "Restart all…",
        "Stop all…",
        "Pause all…",
        "Resume all…",
    ]
    assert len(shown) >= 8, shown
    assert said == shown + [FLEET_ABOUT] * 4, said
    assert drawn == ["Fleet"], "the Fleet section's title, and no line under any link"


def test_the_tmux_link_sits_after_agent_resources_and_opens_its_page_under_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Handoff E (the owner's Q2): a page of the hub's, next to Agent resources. With no tmux
    (Windows) the page says so in one plain line and shows nothing else."""
    report = TmuxReport(read_at=datetime.now(UTC), unavailable=tmux_panes.NO_TMUX_ON_WINDOWS)
    monkeypatch.setattr(tmux_page, "default_reader", lambda: lambda: report)

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app = _app(pilot)
        await pilot.click(app.query_one(SettingsRow))
        await settle_page(app)
        hub = app.query_one(SettingsHubView)
        ids = [button.id for button in hub.query(".hub-link").results(Button)]
        await pilot.click("#hub-tmux")
        page = app.query_one("#tmux", TmuxView)
        await settle_until(app, lambda: page.report is not None)
        await settle_page(app)
        return {
            "after": ids[ids.index("hub-resources") + 1],
            "open": (app.content.current, app.sidebar.selected_key),
            "said": _shown(page.query_one("#tmux-unavailable", Static)),
            "table": page.query_one("#tmux-panes").display,
        }

    seen = _drive(go)
    assert seen["after"] == "hub-tmux"
    assert seen["open"] == ("tmux", SETTINGS_KEY)
    assert seen["said"] == tmux_panes.NO_TMUX_ON_WINDOWS
    assert seen["table"] is False


def test_adopt_still_works_from_the_tmux_page_under_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's sandbox feedback F on 0.10.2 took *Adopt a conversation…* off the sidebar's
    ``+``; Adopt stays on Settings ▸ tmux. Reached as a person reaches it (⚙ Settings, then the
    hub's *tmux*), its Adopt on a Claude Code pane no agent owns asks first, then adopts that
    pane's conversation into its project, said in a toast. The page's own tests
    (tests/test_tmux_page.py) cover what the adopt does to the pane."""
    from aisquare.models import AdoptableConversation
    from aisquare.services import adopt as adopt_service
    from aisquare.services import fleet as fleet_service

    with store_session() as store:
        project = store.onboard_project(ProjectInfo(id="prj_a", root=tmp_path / "alpha"))
    pane = tmux_panes.Pane(
        session="asq-alpha",
        window_id="@3",
        window_name="by-hand",
        pane_id="%7",
        server_started=None,
        project=project,
        purpose=None,
        agent=None,
        command="claude",
        runs="claude-code",
        started=None,
        dead=False,
        dead_status=None,
        pid=7200,
        tree=(7200, 7201),
    )
    report = TmuxReport(read_at=datetime.now(UTC), panes=[pane])
    monkeypatch.setattr(tmux_page, "default_reader", lambda: lambda: report)
    transcript = tmp_path / "conversation.jsonl"
    plan = adopt_service.PanePlan(
        conversation=AdoptableConversation(
            session_id="0a1b2c3d-4e5f-6789-abcd-ef0123456789",
            agent="claude-code",
            transcript_path=str(transcript),
            slot=1,
            account="main",
            cwd=str(project.root),
            project_id=project.id,
            last_activity=datetime.now(UTC),
            first_prompt="fix the login bug",
            held_by=7201,
        ),
        project=project,
        transcript=transcript,
        holder=7201,
        agent_label="Claude Code",
        exit_command="/exit",
    )
    planned: list[str] = []
    adopted: list[tuple[str, Path]] = []

    def plan_adopt(asked: tmux_panes.Pane, **kwargs: object) -> adopt_service.PanePlan:
        planned.append(asked.pane_id)
        return plan

    def adopt(
        asked: tmux_panes.Pane, shown: adopt_service.PanePlan, **kwargs: object
    ) -> tmux_panes.AdoptReceipt:
        adopted.append((asked.pane_id, shown.transcript))
        agent = FleetAgent(
            id="agt_adopted",
            project_id=project.id,
            label="coder-2",
            role="coder",
            pane_id="%9",
            tmux_socket="rlx-test-no-server",
            cwd=project.root,
            created_at=datetime.now(UTC),
        )
        spawned = fleet_service.SpawnReceipt(agent=agent, asked_label=None, tmux_session="x")
        return tmux_panes.AdoptReceipt(spawned=spawned, plan=shown, closed=True)

    monkeypatch.setattr(tmux_panes, "plan_adopt", plan_adopt)
    monkeypatch.setattr(tmux_panes, "adopt", adopt)

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app = _app(pilot)
        told = toast_log.record(app)
        await pilot.click(app.query_one(SettingsRow))
        await settle_page(app)
        await pilot.click("#hub-tmux")
        page = app.query_one("#tmux", TmuxView)
        await settle_until(app, lambda: page.highlighted is not None)
        await settle_page(app)
        seen: dict[str, object] = {"open": (app.content.current, app.sidebar.selected_key)}
        await pilot.click("#tmux-adopt")
        await settle_until(app, lambda: isinstance(app.screen, ConfirmPaneScreen))
        assert isinstance(app.screen, ConfirmPaneScreen), "Adopt on the tmux page asked nothing"
        seen["asked"] = _shown(app.screen.query_one("#tmux-confirm-question", Static))
        seen["adopted before the confirm"] = list(adopted)
        await pilot.click("#tmux-confirm-yes")
        await settle_until(app, lambda: any(t.startswith("adopted into") for t in told))
        seen["told"] = list(told)
        return seen

    seen = _drive(go)
    assert seen["open"] == ("tmux", SETTINGS_KEY)
    assert "Adopt this Claude Code into alpha?" in str(seen["asked"])
    assert seen["adopted before the confirm"] == [], "nothing adopted before the confirm"
    assert planned == ["%7"]
    assert adopted == [("%7", transcript)], "the pane's conversation, as the confirm showed it"
    assert "adopted into alpha as coder-2: its old window was closed" in seen["told"]  # type: ignore[operator]


def test_the_usage_link_names_no_agent() -> None:
    """Usage & stats and ``metrics stats`` count every agent's sessions (4cc76f2c), so the
    hub's line for the page names none (review r28 of #113, n4)."""
    from aisquare.core.agent_adapters import adapters

    [about] = [about for stem, _label, about in hub_links() if stem == "usage-stats"]

    assert not [adapter.label for adapter in adapters() if adapter.label in about]
    assert "sessions" in about


# --- what the doctor found (review of #261, m9) ----------------------------------------

FAILING = DoctorCheck(name="tmux", status=CheckStatus.fail, detail="not installed")
WARNING = DoctorCheck(name="gh", status=CheckStatus.warn, detail="logged out 9 days ago")
PASSING = DoctorCheck(name="store", status=CheckStatus.ok, detail="v30")
NOT_THE_DOCTOR = "no-such-group"
"""A worker group nothing runs in: ``settle_page`` then waits for the messages alone, and not
for a doctor run the test is holding on purpose."""


class HeldDoctor:
    """The doctor at start answers ``first`` at once; a later run waits for :meth:`release`
    and then answers ``then`` — a run the test reads the page in the middle of."""

    def __init__(self, first: list[DoctorCheck], then: list[DoctorCheck]) -> None:
        self.first, self.then = first, then
        self.runs = 0
        self._go = threading.Event()

    def __call__(self) -> list[DoctorCheck]:
        self.runs += 1
        if self.runs == 1:
            return list(self.first)
        self._go.wait(timeout=10)
        return list(self.then)

    def release(self) -> None:
        self._go.set()


def _doctor_page(app: FleetApp) -> tuple[str, str, str]:
    """The Doctor page's header, report and status line, as they read."""
    return (
        _shown(app.query_one("#doctor-scope", Static)),
        # The problems, then the passing rows behind their fold (Q5): the whole report.
        _shown(app.query_one("#doctor-report", Static))
        + "\n"
        + _shown(app.query_one("#doctor-passed-list", Static)),
        _shown(app.query_one("#doctor-status", Static)),
    )


async def _open_doctor(pilot: Pilot[None], *, group: str | None = None) -> None:
    app = _app(pilot)
    await pilot.click(app.query_one(SettingsRow))
    await settle_page(app)
    await pilot.click("#hub-doctor")
    await settle_page(app, group=group)


def test_what_the_doctor_found_at_start_is_beside_settings_and_on_the_hubs_doctor_link() -> None:
    """The run at start paints a hidden page: the counts beside *⚙ Settings*, muted, and on
    the hub's Doctor link are what say it found something before anyone opens it."""

    async def go(pilot: Pilot[None]) -> tuple[str, str, str]:
        app = _app(pilot)
        row = app.query_one(SettingsRow)
        badge_style = str(row.visual.spans[-1].style)  # type: ignore[attr-defined]
        await pilot.click(row)
        await settle_page(app)
        found = app.query_one(f"#{DOCTOR_FOUND}", Static)
        return _shown(row), badge_style, _shown(found) if found.region.area else ""

    row, style, found = _drive(go, doctor=lambda: [FAILING, WARNING, WARNING, PASSING])
    assert row == f"{icons.SETTINGS_NAME}  ✗ 1  ⚠ 2"
    assert "dim" in style and "not bold" in style, "a muted badge beside the bold name"
    assert found == "the last run found ✗ 1  ⚠ 2", "what is so, drawn under Doctor (SU2)"


def test_all_clear_puts_nothing_beside_settings() -> None:
    async def go(pilot: Pilot[None]) -> tuple[str, bool]:
        app = _app(pilot)
        await pilot.click(app.query_one(SettingsRow))
        await settle_page(app)
        found = app.query_one(f"#{DOCTOR_FOUND}", Static)
        return _shown(app.query_one(SettingsRow)), found.display

    row, found = _drive(go, doctor=lambda: [PASSING])
    assert row == f"{icons.SETTINGS_NAME}"
    assert found is False, "nothing found: no line under Doctor"


def test_doctor_shows_the_report_from_start_while_it_runs_the_checks_again() -> None:
    """The human: the doctor "runs just once when the app starts and then again when someone
    opens it via setting". Opening it runs them again, and until they answer the page is
    the report from start, saying so — then the new one, and the badge follows it."""
    doctor = HeldDoctor(first=[WARNING], then=[PASSING])

    Page = tuple[str, str, str]

    async def go(pilot: Pilot[None]) -> tuple[Page, int, Page, str]:
        app = _app(pilot)
        await _open_doctor(pilot, group=NOT_THE_DOCTOR)
        # The page's own run has reached the doctor, which holds it: the page is mid-run.
        await settle_until(app, lambda: doctor.runs == 2, group=NOT_THE_DOCTOR)
        during = _doctor_page(app)
        runs = doctor.runs
        doctor.release()
        await settle_page(app)
        return during, runs, _doctor_page(app), _shown(app.query_one(SettingsRow))

    during, runs, after, row = _drive(go, doctor=doctor)
    header, report, status = during
    assert header == f"rlx {__version__} · checks for this machine"
    assert "⚠ gh: logged out 9 days ago" in report, "the report from start, at once"
    assert status == "… running the checks again"
    assert runs == 2, "start, then the page's own run (still held)"
    header, report, status = after
    assert "✓ store: v30" in report and "logged out" not in report
    assert status == "", "answered: the status line is clear again"
    assert row == f"{icons.SETTINGS_NAME}", "the badge follows the newest report"


def test_the_doctor_page_names_the_project_its_checks_are_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Settings → Doctor runs for the project most recently selected, and with *⚙ Settings*
    highlighted nothing on screen said which: the header names it, by its nickname, as a
    project, after rlx's version (VR1)."""
    root = tmp_path / "alpha"
    root.mkdir()
    (tmp_path / "beta").mkdir()
    with store_session() as store:
        store.onboard_project(ProjectInfo(id="prj_a", root=root))
        store.set_project_nickname("prj_a", "Payments [v2]")
        # Home is beta (start opens home since L1): the one run at start is about it.
        store.onboard_project(ProjectInfo(id="prj_b", root=tmp_path / "beta"))
        store.set_ui_state("fleet.last_project", "prj_b")

    def no_agents(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        return []

    list_agents_as(monkeypatch, no_agents)
    doctor = HeldDoctor(first=[WARNING], then=[PASSING])

    async def go(pilot: Pilot[None]) -> tuple[tuple[str, str, str], tuple[str, str, str]]:
        app = _app(pilot)
        app.doctor_scope = "prj_a"  # what selecting the project does: it runs nothing
        await _open_doctor(pilot, group=NOT_THE_DOCTOR)
        during = _doctor_page(app)
        doctor.release()
        await settle_page(app)
        return during, _doctor_page(app)

    during, after = _drive(go, doctor=doctor)
    rlx = f"rlx {__version__}"
    assert during[0] == f"{rlx} · checks for the project beta", "still the report from start"
    assert during[2] == "… running the checks for the project Payments [v2]"
    assert after[0] == f"{rlx} · checks for the project Payments [v2]" and after[2] == ""


# --- the status line --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("summary", "dot", "colour"),
    [
        (HeadroomSummary(level="good", percent_left=80.0, usable=3), "●", GREEN),
        (HeadroomSummary(level="fair", percent_left=40.0, usable=2), "●", YELLOW),
        (HeadroomSummary(level="low", percent_left=10.0, usable=2), "●", ORANGE_RED),
        (HeadroomSummary(level="critical", percent_left=2.0, usable=1), "●", RED),
        (HeadroomSummary(level="empty", percent_left=0.0, usable=2), "💀", ""),
        # Offline, a locked Keychain, no usable account: nothing READ — grey, not a skull.
        (HeadroomSummary(level="empty"), "●", "grey50"),
        (HeadroomSummary(level="unknown"), "●", "grey50"),
        (None, "●", "grey50"),
        # Nothing usable and an account needs a login — red only when told EVERY enabled
        # one does (``every_needs_login``, the shell's count); alone it is grey (N2).
        (HeadroomSummary(level="empty", needs_login=2), "●", "grey50"),
    ],
    ids=[
        "good",
        "fair",
        "low",
        "critical",
        "empty",
        "unread",
        "unknown",
        "before-the-first",
        "a-login-due-but-not-every",
    ],
)
def test_the_dot_follows_the_headroom_level(
    summary: HeadroomSummary | None, dot: str, colour: str
) -> None:
    assert headroom_dot(summary) == (dot, colour)
    text = status_line_text(summary)
    assert text.plain.startswith(dot)
    if summary is not None:
        assert f"Accounts: {summary.usable}" in text.plain  # in words (Q8), one count
    else:
        assert text.plain == f"{dot} Accounts", "before the first reading, the word alone"


@pytest.mark.parametrize("width", [38, 45, 60, 90, 200])
@pytest.mark.parametrize("aisquare", ["signed in", "signed out", "unreadable"])
@pytest.mark.usefixtures("tui_login_on")
def test_the_sidebar_names_no_aisquare_and_the_accounts_page_has_the_sign_in(
    monkeypatch: pytest.MonkeyPatch, aisquare: str, width: int
) -> None:
    """R21, the owner (2026-11-17): "hide aisquare mention altogether in sidebar just keep it in
    account view". The line under *⚙ Settings* was ``● aisquare  ● 3x claude 80%``: now the
    agents' dot is its first cell, at every width and in every sign-in state, nothing in the
    sidebar says aisquare, and the Accounts page the line opens still shows the sign-in."""
    from aisquare.services import iam
    from tests.test_ui_accounts import _session

    def session(api_url: str | None = None) -> iam.Session | None:
        if aisquare == "unreadable":
            raise iam.IamError("unreadable", "the session file could not be read")
        return _session() if aisquare == "signed in" else None

    monkeypatch.setattr(iam, "current_session", session)

    async def go(pilot: Pilot[None]) -> tuple[list[str], list[str], str]:
        app = _app(pilot)
        strips = app.screen._compositor.render_full_update(simplify=True).strips
        bar = app.sidebar.region
        sidebar = [
            "".join(segment.text for segment in strip.crop(bar.x, bar.right))
            for y in range(bar.y, bar.bottom)
            for strip in strips[y]
        ]
        at = app.query_one(StatusLine).content_region
        line = [
            "".join(segment.text for segment in strip.crop(at.x, at.right))
            for y in range(at.y, at.bottom)
            for strip in strips[y]
        ]
        await pilot.click(StatusLine)
        await settle_page(app)
        page = app.query_one("#aisquare-status", Static)
        return sidebar, line, _shown(page)

    async def run() -> tuple[list[str], list[str], str]:
        app = FleetApp(
            refresh_seconds=3600,
            doctor=lambda: [],
            accounts=lambda: _overview(_status(1, "me@example.com")),
            headroom=lambda accounts: GOOD,
            headroom_seconds=3600,
        )
        async with app.run_test(size=(width, 40)) as pilot:
            await settle_page(app)
            await to_the_sidebar(app)  # below 70 columns, start on Welcome shows the other side
            return await go(pilot)

    sidebar, line, page = asyncio.run(run())
    assert line and line[0].startswith("● Accounts: 3"), line  # its first cell, no gap
    assert not [row for row in sidebar if "aisquare" in row.lower()], sidebar
    said = {
        "signed in": "✓ Signed in as me@aisquare.studio",
        "signed out": "Not signed in",
        "unreadable": "Not signed in",
    }
    assert page.startswith(said[aisquare]), page


def test_the_help_legend_of_the_line_names_no_aisquare_and_is_the_line_as_drawn() -> None:
    """R21: the ``?`` help's legend of the line under *⚙ Settings* reads as the line does. Its
    ``● aisquare  green signed in · red signed out · grey not known`` row went with the dot. The
    line is one line for every agent's accounts now, and the legend
    shows it each way, drawn by the line's own function: one agent's accounts, two agents'
    with each one's own figure under its mark, and their counts alone."""
    text = HelpScreen("f12").keys_text().plain
    legend = text[
        text.index(f"The line under {icons.SETTINGS_NAME}") : text.index("Esc closes this")
    ]
    assert "aisquare" not in legend.lower(), legend
    agents = [row for row in legend.splitlines() if row.lstrip().startswith("● ") and ": " in row]
    # In the line's own words (Q8), each starting in the same column.
    assert agents == [
        "  ● Accounts: 3 · 58% left",
        "  ● Accounts: ✻3 58% >_1 70%",
        "  ● Accounts: ✻3 >_1",
    ], legend
    assert "never one figure for two agents' quotas" in " ".join(legend.split()), legend


def test_a_login_due_puts_a_warning_on_the_line() -> None:
    due = HeadroomSummary(level="fair", percent_left=30.0, usable=1, needs_login=1)
    assert status_line_text(due).plain == "● Accounts: 1 · 30% left ⚠"
    assert "⚠" not in status_line_text(GOOD).plain


def test_a_login_due_keeps_its_warning_in_the_cells_the_line_has() -> None:
    """Review of #357: in the 16 cells the AISquare dot left of the sidebar's 28,
    ``2x claude 58% ⚠`` was painted ``2x claude 58%…``: the warning, the one thing to do,
    went under the ellipsis. The figure gives way where both do not fit; where they do, both
    show, as in the sidebar's 28 cells now the line has them all (R21), `` left`` too since
    the line is ``● Accounts: 2`` and no longer ``● Claude: 2 accounts``."""
    due = {
        left: HeadroomSummary(level="good", percent_left=left, usable=2, needs_login=1)
        for left in (58.0, 3.0)
    }

    async def go(pilot: Pilot[None]) -> list[str]:
        app = _app(pilot)
        line = app.query_one(StatusLine)
        painted: list[str] = []
        for headroom in (
            due[58.0],
            due[3.0],
            HeadroomSummary(level="good", percent_left=100.0, usable=9),
        ):
            app.sidebar.show_headroom(headroom)
            await pilot.pause()
            # From its first cell of content: its padding is its own (SB1).
            painted.append(composited_text(app, line)[line.gutter.left :].rstrip())
        return painted

    # The sidebar's 28 cells hold the whole line: the figure, " left" and the ⚠ (Q8's words).
    assert _drive(go) == [
        "● Accounts: 2 · 58% left ⚠",
        "● Accounts: 2 · 3% left ⚠",
        "● Accounts: 9 · 100% left",
    ]
    narrow = {left: status_line_text(due[left], width=20).plain for left in due}
    assert narrow == {58.0: "● Accounts: 2 ⚠", 3.0: "● Accounts: 2 · 3% ⚠"}
    wide = status_line_text(due[58.0], width=21)
    assert wide.plain == "● Accounts: 2 · 58% ⚠", "with room, both"
    widest = status_line_text(due[58.0], width=26)
    assert widest.plain == "● Accounts: 2 · 58% left ⚠", "with more, the word too"


def test_the_line_paints_the_injected_headroom() -> None:
    critical = HeadroomSummary(level="critical", percent_left=3.0, usable=2, needs_login=1)

    async def go(pilot: Pilot[None]) -> str:
        return _shown(_app(pilot).query_one(StatusLine))

    assert _drive(go, headroom=lambda accounts: critical) == "● Accounts: 2 · 3% left ⚠"


# --- native Kimi Code off: the line and its legend as 0.10.5 drew them (KM1) ------------------

KIMI_SWITCH = "AISQUARE_EXPERIMENTAL_KIMI"
CODEX_LINE = AgentHeadroom("codex", HeadroomSummary(level="good", percent_left=70.0, usable=1))


def test_off_the_line_is_a_line_an_agent_word_for_word_as_in_0105() -> None:
    """The one line came with native Kimi Code. ``one_line`` off, the function draws 0.10.5's
    lines: an agent's dot, name, count and share left, a line each, and in the cells it has
    `` left`` gives way, then the figure, never the ``⚠``."""
    due = HeadroomSummary(level="good", percent_left=58.0, usable=2, needs_login=1)
    assert (
        status_line_text(GOOD, more=[CODEX_LINE], one_line=False).plain
        == "● Claude: 3 accounts · 80% left\n● Codex: 1 account · 70% left"
    )
    assert status_line_text(due, one_line=False, width=33).plain == (
        "● Claude: 2 accounts · 58% left ⚠"
    )
    assert status_line_text(due, one_line=False, width=28).plain == "● Claude: 2 accounts · 58% ⚠"
    assert status_line_text(due, one_line=False, width=27).plain == "● Claude: 2 accounts ⚠"
    assert status_line_text(None, one_line=False).plain == "● Claude"
    assert status_line_text(GOOD, more=[CODEX_LINE]).plain.startswith("● Accounts: ")


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_the_sidebar_line_and_its_hover_follow_the_switch(
    on: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off, the sidebar's line is 0.10.5's, a line an agent, with no hover; on, the one line
    and its hover. Read as drawn, from the line's own widget."""
    monkeypatch.setenv(KIMI_SWITCH, "1" if on else "0")

    async def go(pilot: Pilot[None]) -> tuple[str, str | None]:
        app = _app(pilot)
        await to_the_sidebar(app)
        app.sidebar.show_headroom(GOOD, more=[CODEX_LINE])
        await pilot.pause()
        line = app.query_one(StatusLine)
        tip = line.tooltip
        return _shown(line), None if tip is None else str(tip)

    shown, tip = _drive(go)
    if on:
        assert shown.startswith("● Accounts: ") and "\n" not in shown, shown
        assert tip is not None and tip.startswith("Claude Code: 3 accounts, 80% left"), tip
    else:  # in the sidebar's 28 cells, `` left`` gives way, as in 0.10.5
        assert shown == "● Claude: 3 accounts · 80%\n● Codex: 1 account · 70%"
        assert tip is None


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_the_help_legend_follows_the_switch(on: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``?`` help's legend of the line reads as the line does: 0.10.5's two rows off, the
    one line's three on."""
    monkeypatch.setenv(KIMI_SWITCH, "1" if on else "0")
    text = HelpScreen("f12").keys_text().plain
    legend = text[
        text.index(f"The line under {icons.SETTINGS_NAME}") : text.index("Esc closes this")
    ]
    rows = [row for row in legend.splitlines() if row.lstrip().startswith("● ") and ": " in row]
    if on:
        assert [row.split(":")[0] for row in rows] == ["  ● Accounts"] * 3, legend
        assert "~58%" in legend
    else:
        assert rows == ["  ● Claude: 3 accounts · 58% left", "  ● Codex: 1 account · 70% left"]
        assert "~58%" not in legend and "under its mark" not in legend


def _delta_e(one: Color, other: Color) -> float:
    """CIE76: the distance in Lab, where about 2.3 is the least an eye tells apart."""
    a, b = rgb_to_lab(one), rgb_to_lab(other)
    return math.dist((a.L, a.a, a.b), (b.L, b.a, b.b))


def test_each_band_paints_a_dot_its_neighbours_cannot_be_taken_for() -> None:
    """The colour the eye gets — the composited strip, the theme applied — band by band, in
    a dark theme and a light one. ``yellow`` was the theme's to paint: textual-dark's is
    #fd971f, an orange beside the 5-25 % band's #ff8700, so 40 % left read as 10 % left
    (validator of PR #261, MAJOR 2: ΔE 10; textual-light's pair was ΔE 28). Each band is
    ΔE 35 or more from the next, and 0 % is the skull."""
    bands = {75.0: "good", 40.0: "fair", 15.0: "low", 3.0: "critical"}

    async def go(pilot: Pilot[None]) -> tuple[dict[str, list[Color]], list[str]]:
        app = _app(pilot)
        line = app.query_one(StatusLine)
        seen: dict[str, list[Color]] = {}
        skulls: list[str] = []
        for theme in ("textual-dark", "textual-light"):
            app.theme = theme
            for left, level in bands.items():
                app.sidebar.show_headroom(HeadroomSummary(level=level, percent_left=left, usable=2))
                await pilot.pause()
                (strip,) = line.render_lines(Region(0, 0, line.size.width, 1))
                (claude,) = [segment for segment in strip if "●" in segment.text]
                assert claude.style is not None and claude.style.color is not None
                seen.setdefault(theme, []).append(Color.from_rich_color(claude.style.color))
            app.sidebar.show_headroom(HeadroomSummary(level="empty", percent_left=0.0, usable=2))
            await pilot.pause()
            skulls.append(composited(line))
        return seen, skulls

    seen, skulls = _drive(go)
    for theme, colours in seen.items():
        gaps = [round(_delta_e(one, other)) for one, other in itertools.pairwise(colours)]
        assert min(gaps) >= 35, (theme, [colour.hex for colour in colours], gaps)
    assert all("💀" in skull for skull in skulls), skulls


def test_the_headroom_is_read_at_start_and_never_on_the_refresh_tick() -> None:
    """The usage cache answers it, at most one network read per account per five minutes —
    and the two-second tick never asks: ticks come and go, each one reading the accounts and
    painting their frame (``_accounts_read``, the 2 s path), and the reader is not called.

    The ticks are the tick's own call, each settled until its frame is painted — not a fast
    timer, whose tick could land as the app is torn down, with the sidebar already gone."""
    calls: list[datetime] = []
    frames: list[datetime] = []

    def reader(accounts: Sequence[ClaudeAccount] | None) -> HeadroomSummary:
        calls.append(datetime.now(UTC))
        return GOOD

    def overview() -> AccountsOverview:
        frames.append(datetime.now(UTC))
        return _overview(_status(1, "me@example.com"), _status(2, "two@example.com"))

    async def go(pilot: Pilot[None]) -> tuple[int, int, int]:
        app = _app(pilot)
        at_start = len(calls)
        for _ in range(5):
            app.refresh_data()  # what the tick runs
            await settle_page(app)
        return at_start, len(calls), len(frames)

    at_start, after, painted = _drive(go, headroom=reader, accounts=overview)
    assert painted >= 6, "the premise: the accounts were read and painted tick after tick"
    assert at_start == 1  # once the first frame landed
    assert after == 1


def test_a_read_asked_for_while_one_runs_is_made_once_after_it() -> None:
    """``refresh_headroom`` dropped a request made while a read was in flight, so a login
    landing mid-read was not counted until the next minute (review of #261, m3)."""
    started: list[int] = []
    release = threading.Event()

    def reader(accounts: Sequence[ClaudeAccount] | None) -> HeadroomSummary:
        started.append(len(started) + 1)
        if len(started) == 2:
            assert release.wait(10)  # the second read is held, as a slow cache read is
        return GOOD

    async def go(pilot: Pilot[None]) -> list[int]:
        app = _app(pilot)
        app.refresh_headroom()  # the second read: held
        await asyncio.sleep(0.1)
        for _ in range(3):
            app.refresh_headroom()  # asked three times meanwhile
        release.set()
        await settle_page(app)
        return list(started)

    assert _drive(go, headroom=reader) == [1, 2, 3], "one read owed, made once, after it"


@pytest.mark.parametrize("slot_1", ["never-signed-in", "token-gone"])
def test_a_signed_out_account_puts_a_warning_on_the_line(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, slot_1: str
) -> None:
    """The real readers, with the accounts on disk: a slot whose login is gone gets *Log in*
    on the Accounts page, and the line's ⚠ — it never reached the summary, which reads only
    signed-in slots (review of #261, m2). A disabled one counts for nothing."""
    calls: list[int] = []

    def usage(account: ClaudeAccount, **kwargs: Any) -> ClaudeUsage:
        calls.append(account.slot)
        return ClaudeUsage(available=True, session_percent=40.0, week_percent=10.0)

    monkeypatch.setattr(accounts_service, "usage", usage)
    good = core.create_account()  # slot 2
    _sign_in(good, "two@example.com")
    gone = core.create_account()  # slot 3: signed out, and disabled
    accounts_service.set_disabled(str(gone.slot), True)
    if slot_1 == "token-gone":
        _sign_in(core.default_account(), "me@example.com", credentials=False)

    async def go(pilot: Pilot[None]) -> tuple[str, HeadroomSummary | None]:
        app = _app(pilot)
        await settle_until(app, lambda: app.sidebar.headroom is not None)
        return _shown(app.query_one(StatusLine)), app.sidebar.headroom

    line, headroom = _drive(
        go, headroom=accounts_service.read_fleet_headroom, accounts=accounts_service.overview
    )
    # Slot 1 signed out, slot 2 good: the 60% and the ⚠, in the sidebar's 28 cells now no
    # AISquare dot takes 12 of them (R21; the figure gives way where both do not fit, #357).
    assert line == "● Accounts: 1 · 60% left ⚠", line
    assert headroom is not None and headroom.needs_login == 1 and headroom.usable == 1
    assert headroom.percent_left == 60.0
    assert calls == [good.slot], "only the signed-in slot was asked"


def test_every_account_signed_out_is_a_red_dot_and_a_warning_not_grey(fake_home: Path) -> None:
    async def go(pilot: Pilot[None]) -> tuple[str, tuple[str, str]]:
        app = _app(pilot)
        await settle_until(app, lambda: app.sidebar.headroom is not None)
        sidebar = app.sidebar
        dot = headroom_dot(sidebar.headroom, every_needs_login=sidebar.every_needs_login)
        return _shown(app.query_one(StatusLine)), dot

    line, dot = _drive(
        go, headroom=accounts_service.read_fleet_headroom, accounts=accounts_service.overview
    )
    assert line.endswith("● Accounts: 0 ⚠"), line
    assert dot == ("●", RED)  # every enabled account needs a login


def test_a_page_change_to_the_accounts_reads_the_headroom_again() -> None:
    """``AccountsChanged`` (a slot added, removed or signed in) re-reads the dot at once."""
    from aisquare.cli.ui.views.accounts import AccountsChanged

    calls: list[Any] = []

    async def go(pilot: Pilot[None]) -> int:
        app = _app(pilot)
        before = len(calls)
        app.post_message(AccountsChanged())
        await settle_page(app)
        return len(calls) - before

    assert _drive(go, headroom=lambda accounts: calls.append(accounts) or GOOD) == 1  # type: ignore[func-returns-value]


def test_red_only_when_every_enabled_account_needs_a_login() -> None:
    nothing_usable = HeadroomSummary(level="empty", needs_login=1)
    assert headroom_dot(nothing_usable, every_needs_login=True) == ("●", RED)
    assert headroom_dot(nothing_usable) == ("●", "grey50")
    usable = HeadroomSummary(level="good", percent_left=80.0, usable=1, needs_login=1)
    assert headroom_dot(usable, every_needs_login=True) == ("●", GREEN), "one is usable"


def test_an_unreachable_main_account_beside_a_signed_out_spare_is_grey_with_a_warning(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's repro (review of #261, N2): slot 1 signed in but the endpoint
    unreachable, slot 2 a spare never signed in. Nothing is usable because nothing could
    be READ — grey, with the ⚠ for the spare; red was "for want of a login"."""

    def usage(account: ClaudeAccount, **kwargs: Any) -> ClaudeUsage:
        return ClaudeUsage(available=False, reason="could not reach the usage endpoint")

    monkeypatch.setattr(accounts_service, "usage", usage)
    _sign_in(core.default_account(), "me@example.com")
    core.create_account()  # slot 2, never signed in

    async def go(pilot: Pilot[None]) -> tuple[str, tuple[str, str]]:
        app = _app(pilot)
        await settle_until(app, lambda: app.sidebar.headroom is not None)
        sidebar = app.sidebar
        dot = headroom_dot(sidebar.headroom, every_needs_login=sidebar.every_needs_login)
        return _shown(app.query_one(StatusLine)), dot

    line, dot = _drive(
        go, headroom=accounts_service.read_fleet_headroom, accounts=accounts_service.overview
    )
    assert line.endswith("● Accounts: 0 ⚠"), line
    assert dot == ("●", "grey50")


def test_a_sign_out_while_an_accounts_read_is_in_flight_reaches_the_warning_at_once() -> None:
    """The reviewer's repro (review of #261, N1): ``AccountsChanged`` marks the headroom due
    and asks for a frame, but the tick's read already in flight carries the frame from
    BEFORE the change. The due read was spent on that frame, and the owed read that held
    the sign-out was painted with no headroom read after it: the ⚠ waited a minute."""
    from aisquare.cli.ui.views.accounts import AccountsChanged

    state = {"signed_out": False}
    hold, entered, release = threading.Event(), threading.Event(), threading.Event()

    def overview() -> AccountsOverview:
        signed_out = state["signed_out"]  # what the files say as the read begins
        if hold.is_set():
            hold.clear()
            entered.set()
            assert release.wait(10)  # then held, as a writer holds the store
        return _overview(
            _status(1, "me@example.com"),
            _status(2, "two@example.com", signed_in=not signed_out),
        )

    async def go(pilot: Pilot[None]) -> tuple[int, int]:
        app = _app(pilot)
        await settle_until(app, lambda: app.sidebar.headroom is not None)
        assert app.sidebar.headroom is not None
        before = app.sidebar.headroom.needs_login
        hold.set()
        app.refresh_data()  # the two-second tick: its read takes the files, then waits
        assert await asyncio.to_thread(entered.wait, 5), "the tick's read began"
        state["signed_out"] = True  # a sign-out lands meanwhile…
        app.post_message(AccountsChanged())  # …and the page says so
        await pilot.pause()
        release.set()
        await settle_until(
            app,
            lambda: app.sidebar.headroom is not None and app.sidebar.headroom.needs_login == 1,
            timeout=5,
        )
        assert app.sidebar.headroom is not None
        return before, app.sidebar.headroom.needs_login

    before, after = _drive(go, headroom=lambda accounts: GOOD, accounts=overview)
    assert before == 0, "the premise: both signed in at first"
    assert after == 1, "the ⚠ follows the sign-out, not a minute later"


# --- Codex accounts on the status line (SCOPE #113, 0.8.1 item 14) -------------------------


def _codex(slot: int, email: str | None, *, signed_in: bool | None = None) -> ClaudeAccountStatus:
    """A Codex slot's row in the frame: slot 0 is the plain codex, the rest managed."""
    status = _status(slot, email, signed_in=signed_in, managed=slot != 0)
    home = Path("/h/.codex") if slot == 0 else Path("/h/.aisquare/codex-accounts") / str(slot)
    account = status.account.model_copy(update={"agent": "codex", "config_dir": home})
    return status.model_copy(update={"account": account, "label": core.label(account)})


def test_every_agents_accounts_are_one_line_each_agent_with_its_own_count_and_figure() -> None:
    """Every agent's accounts on one line, with a mark an agent where there is room, else one
    count of every account. It was a line an agent, ``● Claude: 3 accounts · 80% left`` over
    ``● Codex: 1 account · 10% left ⚠``.

    One line, and no figure that blends two agents' quotas: three
    Claude Code accounts at 80 % and one Codex account at 10 % are never "62 %". Each agent
    keeps its own count and its own figure, in its own band's colour, under its own mark in
    its own colour; the ⚠ is for the Codex slot that is signed out. In less room the figures
    give way to the counts alone, then the marks to the one count, never the ⚠."""
    codex = HeadroomSummary(level="low", percent_left=10.0, usable=1, needs_login=1)
    more = [AgentHeadroom("codex", codex)]
    text = status_line_text(GOOD, more=more)
    assert text.plain == "● Accounts: ✻3 80% >_1 10% ⚠"
    assert "\n" not in text.plain, "one line, however many agents have accounts"
    styled = {text.plain[span.start : span.end]: str(span.style) for span in text.spans}
    claude, other = get_adapter("claude-code").mark, get_adapter("codex").mark
    assert claude is not None and other is not None
    assert (styled["✻"], styled[">_"]) == (claude.colour(True), other.colour(True))
    # Each figure in its own agent's band, and the dot in the band of the least room left.
    assert (styled["80%"], styled["10%"]) == (headroom_dot(GOOD)[1], headroom_dot(codex)[1])
    assert styled["● "] == headroom_dot(codex)[1]
    light = status_line_text(GOOD, more=more, dark=False)
    assert claude.colour(False) in {str(span.style) for span in light.spans}
    fitted = {
        width: status_line_text(GOOD, more=more, width=width).plain for width in range(15, 33)
    }
    assert fitted[32] == fitted[28] == "● Accounts: ✻3 80% >_1 10% ⚠"
    assert fitted[27] == fitted[20] == "● Accounts: ✻3 >_1 ⚠", "the figures give way first"
    assert fitted[19] == fitted[15] == "● Accounts: 4 ⚠", "then the marks, never the ⚠"
    assert all(Text(line).cell_len <= width for width, line in fitted.items()), fitted
    assert not [line for line in fitted.values() if "62%" in line], "never a blended figure"
    # Display ▸ Agent marks off: a figure with no mark beside it would be nobody's.
    assert status_line_text(GOOD, more=more, marks=False).plain == "● Accounts: 4 ⚠"
    assert status_line_text(GOOD).plain == "● Accounts: 3 · 80% left", "one agent's, in words"
    # An agent with no mark of its own (a later release's): the one count.
    unmarked = [AgentHeadroom("an-agent-of-a-later-release", codex)]
    assert status_line_text(GOOD, more=unmarked).plain == "● Accounts: 4 ⚠"
    # An agent nothing was read of has its count and no figure; the others keep theirs.
    unread = [AgentHeadroom("codex", HeadroomSummary(level="unknown"))]
    assert status_line_text(GOOD, more=unread).plain == "● Accounts: ✻3 80% >_0"
    # An old figure (an expired token's last reading) is drawn as one, in the words' tone.
    old = HeadroomSummary(level="good", percent_left=97.0, usable=2, stale=2)
    aged = status_line_text(GOOD, more=[AgentHeadroom("kimi", old)])
    assert aged.plain == "● Accounts: ✻3 80% ⬢2 ~97%"
    styled = {aged.plain[span.start : span.end]: str(span.style) for span in aged.spans}
    assert styled["~97%"] == styled["Accounts:"] != styled["80%"]
    alone = status_line_text(old, name="kimi", width=28)
    assert alone.plain == "● Accounts: 2 · ~97% left"


def test_the_one_dot_is_the_agents_with_the_least_room_left() -> None:
    """One dot for every agent's accounts, and no mean across them: it is the band of the
    agent whose accounts have the least room, the one whose agents stop first. An agent
    nothing was read of does not grey it; with nothing read of any, it is grey."""
    good = HeadroomSummary(level="good", percent_left=80.0, usable=6)
    low = HeadroomSummary(level="low", percent_left=10.0, usable=1)
    unread = HeadroomSummary(level="unknown")
    assert accounts_dot([good]) == headroom_dot(good)
    assert accounts_dot([good, low]) == accounts_dot([low, good]) == headroom_dot(low)
    assert accounts_dot([good, unread]) == headroom_dot(good)
    assert accounts_dot([unread, unread]) == accounts_dot([]) == headroom_dot(None)
    gone = HeadroomSummary(level="empty", needs_login=1)
    assert accounts_dot([gone, gone], every_needs_login=True) == ("●", RED)
    assert accounts_dot([gone, good], every_needs_login=True) == headroom_dot(good)


def test_the_hover_says_each_agents_accounts_and_figure_in_words() -> None:
    """What the line says under marks, and only where it fits, the hover says in words; an
    old figure as one."""
    codex = HeadroomSummary(level="low", percent_left=10.0, usable=1)
    old = HeadroomSummary(level="good", percent_left=97.0, usable=2, stale=1)
    more = [AgentHeadroom("codex", codex), AgentHeadroom("kimi", old)]
    assert status_line_tooltip(GOOD, None, more) == (
        "Claude Code: 3 accounts, 80% left · Codex: 1 account, 10% left · "
        "Kimi Code: 2 accounts, about 97% left when last read. Click to open Accounts."
    )
    assert status_line_tooltip(GOOD, None, []) == "Click to open Accounts."
    assert status_line_tooltip(None, None, []) == "Click to open Accounts."


def test_the_status_line_reads_the_codex_accounts_apart_and_counts_them_with_claudes() -> None:
    """The dot was the Claude accounts' alone, and nothing on the sidebar named a Codex
    account: each agent's accounts are read apart (its usage is its own to ask for) and
    counted in the one line under its mark, the signed-out Codex slot its ⚠."""
    asked: list[list[tuple[str, int]]] = []
    claude = HeadroomSummary(level="fair", percent_left=40.0, usable=1)
    codex = HeadroomSummary(level="good", percent_left=70.0, usable=1)

    def reader(accounts: Sequence[ClaudeAccount] | None) -> HeadroomSummary:
        assert accounts is not None
        asked.append([(account.agent, account.slot) for account in accounts])
        return codex if accounts[0].agent == "codex" else claude

    def overview() -> AccountsOverview:
        return _overview(
            _status(1, "me@example.com"),
            _codex(0, "me@example.com"),
            _codex(3, None, signed_in=False),
        )

    async def go(pilot: Pilot[None]) -> tuple[str, tuple[AgentHeadroom, ...], str]:
        app = _app(pilot)
        await settle_until(app, lambda: bool(app.sidebar.more_headroom))
        line = app.query_one(StatusLine)
        return _shown(line), app.sidebar.more_headroom, str(line.tooltip)

    line, more, hover = _drive(go, headroom=reader, accounts=overview)

    # The sidebar's 28 cells hold both agents' counts, each one's own figure and the ⚠.
    assert line == "● Accounts: ✻1 40% >_1 70% ⚠"
    assert hover == (
        "Claude Code: 1 account, 40% left · Codex: 1 account, 70% left. Click to open Accounts."
    )
    assert asked[-2:] == [[("claude-code", 1)], [("codex", 0), ("codex", 3)]]
    assert more == (AgentHeadroom("codex", codex.model_copy(update={"needs_login": 1})),)


@pytest.mark.parametrize(
    ("codex_slots", "dot"),
    [
        # Claude Code's one account signed out, Codex's one too: every enabled account of
        # every agent needs a login, the one case the dot is red.
        ([(0, False)], RED),
        # A Codex account beside them that is signed in and could not be read: not every
        # enabled account needs a login, so the dot is grey with the ⚠ (N2, over them all).
        ([(0, False), (3, True)], "grey50"),
    ],
    ids=["every-agent's", "one-unread"],
)
def test_the_one_dot_is_red_only_when_every_agents_every_enabled_account_needs_a_login(
    codex_slots: list[tuple[int, bool]], dot: str
) -> None:
    """One dot stands for every agent's accounts, so its red is over them all: it was each
    agent's own line's. Nothing is usable in either case here."""

    def reader(accounts: Sequence[ClaudeAccount] | None) -> HeadroomSummary:
        return HeadroomSummary(level="empty")  # nothing could be read

    def overview() -> AccountsOverview:
        return _overview(
            _status(1, None, signed_in=False),
            *[_codex(slot, "me@example.com", signed_in=signed) for slot, signed in codex_slots],
        )

    async def go(pilot: Pilot[None]) -> tuple[str, bool]:
        app = _app(pilot)
        await settle_until(app, lambda: bool(app.sidebar.more_headroom))
        return _shown(app.query_one(StatusLine)), app.sidebar.every_needs_login

    line, every = _drive(go, headroom=reader, accounts=overview)
    assert line == "● Accounts: ✻0 >_0 ⚠", line
    assert every is (dot == RED)
    each = HeadroomSummary(level="empty", needs_login=1)
    assert accounts_dot([each, each], every_needs_login=every) == ("●", dot)


def test_the_line_paints_the_fleets_share_left_beside_the_count() -> None:
    """#287 slice 2a: the dot had no number. Percent LEFT, as the band means, in its colour."""
    text = status_line_text(HeadroomSummary(level="fair", percent_left=41.6, usable=3))
    assert text.plain == "● Accounts: 3 · 42% left"
    figure = next(span for span in text.spans if text.plain[span.start : span.end] == "42%")
    assert str(figure.style) == headroom_dot(HeadroomSummary(level="fair", percent_left=41.6))[1]
    unread = status_line_text(HeadroomSummary(level="unknown"))
    assert unread.plain == "● Accounts: 0", "no reading, no number"
