"""The Settings hub: what *⚙ Settings* in the sidebar opens.

Its links, each a button, and what is behind it said in the page's panel at the bottom, for
the link under the mouse or the keyboard (SU2, ``settings_kit.HelpPanel``) — *App
settings* (the machine-wide settings, ``views.app_settings``), *Remote control* (the one
Remote page, which ``R`` opens too: ``views.remote``, Q17; only while Remote is on, #46),
*Experimental* (App settings again, its *Agent settings* scrolled to *Experimental*, its last
section, Q18: one obvious way in, #41; the captain's and Remote's switches, #46), *Accounts*
(every agent's accounts here, and the AISquare sign-in while ``ui.tui_login`` shows it:
``views.accounts``), *Personas* (yours and the
bundled ones, for every project: ``views.personas_tab`` with no project, R27), *Usage &
stats* (what all your agents' sessions on this machine spent, ``views.usage_stats``), *Your
week* (what got done in it, or in a month, and a card to keep, ``views.your_week``), *Agent
resources* (what each live agent consumes, ``views.resources``), *tmux* (every window on rlx's
tmux server, ``views.tmux_page``), *Doctor* (the checks, which opening it runs) and, in a release
that has notes, *What's new* (them again, ``cli.ui.whats_new``). A link posts the message the app
routes (*Remote control*, *tmux* and *What's new* show theirs themselves, :func:`open_link`); the
pages it opens keep *⚙ Settings* highlighted in the sidebar. ↑/↓ move between the links, Enter or
a click opens one.

Under them, *Fleet*: *Restart all…* and *Stop all…*, for every running agent of every
project, and *Pause all…* and *Resume all…*, ``fleet pause --all`` and ``fleet resume --all``
(``views.fleet_bulk``). Each asks first, in a dialog that lists who. The action then runs off
the UI thread, with a toast per agent as it is done and one that sums it up. Every button is
greyed while it runs. Each of the four is a ``GuardedButton`` (``click_guard``): a click
that reaches it before the page is painted under the pointer opens nothing. *Restart all…* is
a person's spawn button (AD1): each restart reads the machine afresh, and the ones a busy
machine held are said once, plainly, with *Spawn anyway* for them (``busy_hold``).

Only what is so is drawn under a link: what the newest doctor run found, under *Doctor*.

Remote control and the Captain box were sections of this page (#33), then App settings'
tabs (#41). Remote is one page of its own now; the Captain box ends App settings' first tab.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import replace
from typing import Any, ClassVar

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.message import Message
from textual.widgets import Button, Static
from textual.worker import Worker, WorkerState

from aisquare.cli.ui import icons, tui_login
from aisquare.cli.ui.busy_hold import offer_spawn_anyway
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.settings_kit import (
    ButtonRow,
    ExplainsSettings,
    HelpPanel,
    Note,
    Section,
    SettingRow,
)
from aisquare.cli.ui.sidebar import (
    AccountsSelected,
    AppSettingsSelected,
    DoctorSelected,
    PersonasSelected,
    ResourcesSelected,
    UsageStatsSelected,
    YourWeekSelected,
    doctor_badge,
)
from aisquare.cli.ui.views import tmux_page
from aisquare.cli.ui.views.app_settings import EXPERIMENTAL
from aisquare.cli.ui.views.fleet_bulk import (
    BULK_WORKER,
    ConfirmBulk,
    agent_toast,
    ask_and_start_the_rest,
    bulk_running,
    held_restarts,
    may_not_start,
    not_started_said,
    report_toast,
)
from aisquare.core import experimental
from aisquare.core.claude_accounts import account_agents_named
from aisquare.services import fleet as fleet_service
from aisquare.services import whats_new as whats_new_service

WHATS_NEW = "whats-new"
"""*What's new*'s stem: the one link that is there only while the release has notes (WN1)."""

FLEET_VIA = "rlx app: Settings, Fleet, Restart all"
"""Where a person's *Restart all…* came from, as ``admission.jsonl`` logs a *Spawn anyway*
over auto admission's hold of one of its restarts (AD1)."""


def accounts_about() -> str:
    """What *Accounts* opens: every agent's accounts here (``account_agents_named``, which asks
    an experimental agent's switch), and the AISquare sign-in only while the app shows it
    (``ui.tui_login``, LG1)."""
    agents = f"the {account_agents_named('and')} accounts"
    return f"the AISquare sign-in and {agents}" if tui_login.TUI_LOGIN else agents


def experimental_about() -> str:
    """What *Experimental* opens: every box there, in its order (``ExperimentalSection``)."""
    boxes = ["the captain", "Remote", *(switch.key for switch in experimental.BOXED)]
    named = f"{', '.join(boxes[:-1])} and {boxes[-1]}"
    return f"{named}, each off until you turn it on (App settings)"


def links() -> tuple[tuple[str, str, str], ...]:
    """The hub's links, top to bottom: each one's stem, its label and what it opens, said
    under the link the mouse or the keyboard is on. Asked for when the hub is drawn, never
    built as this module is imported: the Accounts line (:func:`accounts_about`) names every
    agent that has accounts here, which asks an experimental agent's switch, and the AISquare
    sign-in only while the app shows it. *What's new* comes last, and only in a release that has
    notes (``services.whats_new.releases_with_notes``)."""
    listed = (
        (
            "app-settings",
            "App settings",
            "agent settings (roles, the fleet, accounts' rules) and your preferences",
        ),
        ("remote", "Remote control", "the fleet on your phone: a link, its QR code and a password"),
        ("experimental", "Experimental", experimental_about()),
        ("accounts", "Accounts", accounts_about()),
        ("personas", "Personas", "who an agent can be: browse, edit and import personas"),
        (
            "usage-stats",
            "Usage & stats",
            "tokens, cost, repositories and accounts across all your agents' sessions",
        ),
        (
            "your-week",
            "Your week",
            "what you got done with rlx this week or month, and a card of it to keep",
        ),
        (
            "resources",
            "Agent resources",
            "CPU, memory, processes and tokens of every running agent, live while open",
        ),
        (
            "tmux",
            "tmux",
            "every window on rlx's tmux server: open one, close or adopt what no agent owns",
        ),
        ("doctor", "Doctor", "the checks — they run when the page opens"),
    )
    if not whats_new_service.releases_with_notes():
        return listed
    return (*listed, (WHATS_NEW, "What's new", "what the last update brought, shown again"))


def open_link(app: App[Any], stem: str, post: Callable[[Message], object] | None = None) -> bool:
    """Open what the link ``stem`` opens, from here or anywhere (*What's new* points at them,
    ``cli.ui.whats_new.highlight_places``); whether there is one. ``post`` posts the message the
    app routes: the app's own ``post_message`` when not given."""
    if stem == "remote":  # the one Remote page, as R opens it (Q17)
        from aisquare.cli.ui.views.remote import open_remote_page  # loaded: Remote is on

        open_remote_page(app)
        return True
    if stem == "tmux":  # a page of its own, shown among the app's (``views.tmux_page``)
        tmux_page.show_page(app)
        return True
    if stem == WHATS_NEW:
        from aisquare.cli.ui import whats_new

        whats_new.open_again(app)
        return True
    message: Message | None = {
        "app-settings": AppSettingsSelected(),
        "experimental": AppSettingsSelected(EXPERIMENTAL),
        "accounts": AccountsSelected(),
        "personas": PersonasSelected(),
        "usage-stats": UsageStatsSelected(),
        "your-week": YourWeekSelected(),
        "resources": ResourcesSelected(),
        "doctor": DoctorSelected(None),
    }.get(stem)
    if message is None:
        return False
    (post or app.post_message)(message)
    return True


DOCTOR_FOUND = "hub-doctor-found"
"""The line under *Doctor*: what the newest doctor run found, while it found something."""

FLEET_ACTIONS: tuple[tuple[fleet_service.BulkAction, str], ...] = (
    ("restart", "Restart all…"),
    ("stop", "Stop all…"),
    ("pause", "Pause all…"),
    ("resume", "Resume all…"),
)
"""The Fleet section's buttons, ``#fleet-<action>-all``: each action and its label."""
FLEET_ABOUT = "Untick an agent to skip it. Paused agents keep their work; Resume brings them back."


class SettingsHubView(ExplainsSettings, VerticalScroll, can_focus=False):
    """Settings: a title, then one link per :func:`links`; what the one under the mouse or the
    keyboard opens, in the panel at the bottom (SU2)."""

    DEFAULT_CSS = """
    SettingsHubView { padding: 1 2; }
    SettingsHubView #settings-title { height: 1; text-style: bold; }
    SettingsHubView .hub-row { height: auto; margin: 1 0 0 0; }
    SettingsHubView .hub-link { width: 18; }
    SettingsHubView #settings-help { dock: bottom; }
    """

    BINDINGS: ClassVar = [
        Binding("down", "step(1)", "next", show=False),
        Binding("up", "step(-1)", "previous", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield Static(Text(icons.SETTINGS_NAME), id="settings-title")
        remote = bool(getattr(self.app, "remote_on", experimental.remote_enabled()))
        for stem, label, about in links():
            # What the newest doctor run found is so now: drawn under Doctor, hidden when clear.
            found = Note(id=DOCTOR_FOUND) if stem == "doctor" else None
            if found is not None:
                found.display = False
            row = SettingRow(
                None,
                Button(label, id=f"hub-{stem}", classes="hub-link", compact=True),
                help=about,
                status=found,
                id=f"hub-{stem}-row",
                classes="hub-row",
            )
            # Remote's only while it is on (#46): off, there is nothing of it to open.
            row.display = stem != "remote" or remote
            yield row
        yield Section("Fleet", id="hub-fleet-title")
        yield SettingRow(
            None,
            ButtonRow(
                *(
                    GuardedButton(
                        label,
                        id=f"fleet-{action}-all",
                        classes="hub-link fleet-action",
                        variant="error" if action == "stop" else "default",
                    )
                    for action, label in FLEET_ACTIONS
                ),
                id="hub-fleet-buttons",
            ),
            help=FLEET_ABOUT,
            id="hub-fleet-row",
            classes="hub-row",
        )
        yield HelpPanel(id="settings-help")

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._action: fleet_service.BulkAction = "restart"
        """What the Fleet worker running (or last run) does: its error toast's verb."""
        self._plan: fleet_service.BulkPlan | None = None
        """The plan the Fleet worker running (or last run) acts on: its held restarts' rows,
        for *Spawn anyway* (AD1)."""

    def on_mount(self) -> None:
        self._paint_fleet()
        # The title's mark is the set drawn now (IC1): a switch publishes the theme's signal.
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._paint_title())

    def _paint_title(self) -> None:
        self.query_one("#settings-title", Static).update(Text(icons.SETTINGS_NAME))

    def show_findings(self, failing: int, warning: int) -> None:
        """What the newest doctor run found, under the Doctor link; nothing when all clear."""
        badge = doctor_badge(failing, warning)
        found = self.query_one(f"#{DOCTOR_FOUND}", Static)
        found.update(Text(f"the last run found {badge}" if badge else ""))
        found.display = bool(badge)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        stem = (event.button.id or "").removeprefix("hub-")
        if open_link(self.app, stem, self.post_message):
            event.stop()

    def action_step(self, delta: int) -> None:
        """↑/↓: the link above or below the focused one, stopping at the ends."""
        links = [
            link
            for link in self.query(".hub-link").results(Button)
            if getattr(link.parent, "display", True)  # Remote's row hides while it is off
        ]
        focused = self.app.focused
        if isinstance(focused, Button) and focused in links:
            at = links.index(focused)
        else:
            at = -1 if delta > 0 else len(links)
        links[max(0, min(len(links) - 1, at + delta))].focus()

    def show_remote(self, on: bool) -> None:
        """Remote turned on or off while rlx runs (#46): its link shown, or hidden."""
        self.query_one("#hub-remote-row").display = on

    def focus_first(self) -> None:
        """Put the keyboard on the first link, as the page opens from the keyboard."""
        self.query_one(f"#hub-{links()[0][0]}", Button).focus()

    # --- Fleet: every running agent at once ------------------------------------------

    @property
    def bulk_running(self) -> bool:
        """Whether a restart, stop, pause or resume of many agents is still running: this page's,
        or a card's *Pause agents* the shell runs (:func:`~.fleet_bulk.bulk_running`)."""
        return bulk_running(self.app)

    def _paint_fleet(self) -> None:
        """Every Fleet button greyed while any action runs: one at a time, never two."""
        busy = self.bulk_running
        for action, _ in FLEET_ACTIONS:
            self.query_one(f"#fleet-{action}-all", Button).disabled = busy

    @on(Button.Pressed, ".fleet-action")
    def _fleet_action(self, event: Button.Pressed) -> None:
        event.stop()
        wanted = (event.button.id or "").removeprefix("fleet-").removesuffix("-all")
        action = next((action for action, _ in FLEET_ACTIONS if action == wanted), None)
        if action is not None:
            self.ask(action)

    def ask(self, action: fleet_service.BulkAction) -> None:
        """The dialog for ``action``; on confirm, the action on what it showed."""
        if may_not_start(self.app):
            return

        def confirmed(plan: fleet_service.BulkPlan | None) -> None:
            if plan is not None and plan.acts and not may_not_start(self.app):
                # Restart all is a person's spawn button (AD1): each start reads the machine
                # afresh, and a hold is said plainly, with Spawn anyway (_bulk_done). A resume
                # is one too, for the question about a project's own code.
                starts = action in ("restart", "resume")
                press = fleet_service.PersonsPress(via=FLEET_VIA) if starts else None
                self._run_bulk(plan, press)

        self.app.push_screen(ConfirmBulk(action), confirmed)

    def _run_bulk(
        self, plan: fleet_service.BulkPlan, press: fleet_service.PersonsPress | None = None
    ) -> None:
        """``fleet_service.bulk`` on the plan the dialog showed, off the UI thread, with the
        person's ``press`` for a restart (AD1).

        Each receipt comes back onto the UI thread as it is made (:meth:`_agent_done`). A
        toast that cannot be shown (asq quitting) costs the toast, never the agents after
        it: the service raising out of ``on_receipt`` would end the loop there.
        """
        app, action = self.app, plan.action
        self._action = action
        self._plan = plan

        def tell(receipt: fleet_service.BulkReceipt) -> None:
            with contextlib.suppress(Exception):
                app.call_from_thread(agent_toast, self, receipt, action)

        self.run_worker(
            lambda: fleet_service.bulk(
                action, managers_only=plan.managers_only, shown=plan, on_receipt=tell, press=press
            ),
            name=BULK_WORKER,
            group=BULK_WORKER,
            thread=True,
            exit_on_error=False,
        )
        self._paint_fleet()

    @on(Worker.StateChanged)
    def _bulk_done(self, event: Worker.StateChanged) -> None:
        if event.worker.name != BULK_WORKER:
            return
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return
        report_toast(self, event, self._action)
        self._paint_fleet()
        refresh = getattr(self.app, "refresh_data", None)
        if callable(refresh):
            refresh()
        report = event.worker.result
        if event.state is not WorkerState.SUCCESS or not isinstance(
            report, fleet_service.BulkReport
        ):
            return
        if not ask_and_start_the_rest(
            self.app, report, self._plan, self._run_bulk, lambda: self._offer_held(report)
        ):
            self._offer_held(report)

    def _offer_held(self, report: fleet_service.BulkReport) -> None:
        """The restarts auto admission held (AD1), said once as the agent's own *Restart* says
        one (``busy_hold``): the first hold's words, which agents were not started, and *Spawn
        anyway*, which restarts those alone as the person's choice."""
        not_started, plan = held_restarts(report), self._plan
        first = not_started[0].held if not_started else None
        if first is None or plan is None:
            return
        ids = {receipt.agent.id for receipt in not_started}
        only = replace(plan, rows=tuple(row for row in plan.rows if row.agent.id in ids))

        def _restart_held_anyway(press: fleet_service.PersonsPress) -> None:
            if not may_not_start(self.app):
                self._run_bulk(only, press)

        offer_spawn_anyway(
            self.app, first, not_started_said(not_started), FLEET_VIA, _restart_held_anyway
        )
