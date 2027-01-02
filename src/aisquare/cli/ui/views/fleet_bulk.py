"""Settings ▸ Fleet: *Restart all…*, *Stop all…*, *Pause all…* and *Resume all…*, and the
dialog each opens — the one a project card's *Pause agents* / *Resume agents* opens too.

User feedback (2026-10-19): with four managers running, a restart of all of them was
four views and four clicks, and the clicking around between panes had destroyed a
manager more than once. One gesture now does every running agent of every project, or
the managers alone. It is ``fleet_service.bulk``, the service function ``fleet restart
--all`` and ``fleet stop --all`` call.

:class:`ConfirmBulk` reads the plan when it opens (``fleet_service.bulk_plan``, off the
UI thread) and lists what it read, by project: each agent it would act on is a ticked
checkbox, and *Select all* above them ticks or unticks them all (the owner, 2026-11-16:
"select/unselect agents, having a select all at top, so the user can decide how many to
pause"). Confirm hands back the plan it SHOWED, the unticked agents in it skipped as
:data:`~aisquare.services.fleet.NOT_CHOSEN`, and ``bulk`` reads the fleet again before it
acts: for a stop, an agent that ended since is skipped as already exited; one started since
was never shown, so it is left alone. Cancel has the focus, and Escape cancels. The CLI's
``--managers`` is what the pick-list replaced here, and it stays the CLI's.

A restart brings back the agents that died, not only the running ones (#38, after an
outside SIGTERM killed a whole fleet and Restart all restarted none): an agent killed,
crashed or left without its tmux server is listed apart, ``◌ exited (143) — will be
started again``, and the count says how many are running and how many dead. One aisquare
stopped on purpose is left, and says so.

*Pause* and *Resume* are ``fleet pause`` and ``fleet resume`` (``fleet_service.bulk``'s
``pause`` and ``resume``): a pause exits every agent picked and keeps its claim, worktree
and session, and sets the ``fleet-paused`` signal of each project whose every agent was
picked (a partial pick leaves it off, R17's Q-E1); a resume clears it and starts again
exactly the agents a pause stopped. Opened for one project (:class:`BulkAsked`, from its
card's menu or its Settings tab), the dialog lists that project's agents alone, and the shell
runs it (``FleetApp.on_bulk_asked``) with the toasts :func:`agent_toast` and
:func:`report_toast` give Settings ▸ Fleet's.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from typing import Any, ClassVar

from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Static
from textual.worker import Worker, WorkerState

from aisquare.cli.ui import icons, names
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.project_code import ask_and_press_again
from aisquare.cli.ui.sidebar import STATE_CHIP, agent_name, project_name
from aisquare.cli.ui.views.agent import AgentRestarted
from aisquare.models import FleetAgentStatus, ProjectInfo
from aisquare.services import fleet as fleet_service

RESUME_VIA = "rlx app: Resume agents"
"""Where a person's *Resume agents…* came from (``fleet.PersonsPress.via``)."""
BULK_WORKER = "fleet-bulk"
"""The restart, stop, pause or resume of many agents: one at a time, wherever it was asked
(Settings ▸ Fleet, a card's menu, a Settings tab), so each of them waits for it."""
PLAN_WORKER = "fleet-bulk-plan"
"""The dialog's read of what the action would act on."""

VERB: dict[fleet_service.BulkAction, str] = {
    "restart": "Restart",
    "stop": "Stop",
    "pause": "Pause",
    "resume": "Resume",
}
TITLE: dict[fleet_service.BulkAction, str] = {
    "restart": "Restart every running agent, and every one that died?",
    "stop": "Stop every running agent?",
    "pause": "Pause every running agent?",
    "resume": "Resume every paused agent?",
}
PROJECT_TITLE: dict[fleet_service.BulkAction, str] = {
    "pause": "Pause the running agents of {name}?",
    "resume": "Resume the paused agents of {name}?",
}
"""The title for one project (:class:`BulkAsked`); ``{name}`` is its display name."""
ABOUT: dict[fleet_service.BulkAction, str] = {
    "restart": "Each one is started again under its label, with the same role, task, "
    "worktree and account; a running one is stopped first. Its session is resumed from its "
    "transcript when that is on disk. An agent that died without being stopped (killed, "
    "crashed, its tmux server gone) is brought back too; one stopped on purpose is left as "
    "it is.",
    "stop": "Each one is asked to quit (rlx types {exit}) and closed a few seconds later. "
    "The tasks it took go back to the board. Agents that have exited "
    "({exited}) are left as they are.",
    "pause": "Each one is asked to quit (rlx types {exit}), as a stop does, and keeps its name, "
    "task, worktree, account and conversation for a resume. Pausing every agent of a project "
    "pauses the project too, so its manager starts no new agents. Agents that have exited "
    "({exited}) are left as they are.",
    "resume": "Each paused agent is started again under its label, with the same role, task, "
    "worktree and account, its conversation resumed from its transcript when that is on disk, "
    "and its project is no longer paused. An agent that exited without a pause stays as "
    "it is.",
}
"""What each action does, above the list (:func:`about_text`): ``{exit}`` is what a stop or a
pause types into each agent, :func:`exit_words`'s, and never spelled here."""
OWN_EXIT = "each agent's own exit command"
"""What a stop or a pause is said to type into agents whose exit commands differ (a Claude
Code agent beside one whose command is its own), or before the plan says whose they are."""
WILL_START = "will be started again"
"""A dead row a restart brings back (#38), after its state in the dialog's list."""
WILL_RESUME = "will be resumed"
"""A paused row a resume brings back, after its state in the dialog's list."""
WILL_END = "its pause will be ended, not resumed"
"""A paused row whose task closed meanwhile, which a resume stops for good (its claims go back
to the board) rather than resume: after its task's state in the dialog's list."""
NO_AGENT_PAUSED = "no agent is paused; Resume lifts the pause left on"
"""A resume with no agent paused, before the projects whose ``fleet-paused`` signal reads on
(a signal-only pause, an earlier version's): the signal in plain words (finding 17 of #4295),
which tells a project's manager to start nothing until the pause is lifted."""
LIFT_THE_PAUSE = "Lift the pause"
"""That resume's button: it clears the signal alone, with no agent to resume."""


class BulkAsked(Message):
    """*Pause agents* / *Resume agents* for one project — its card's menu, its Settings tab:
    the shell opens :class:`ConfirmBulk` for it and runs what was confirmed."""

    def __init__(self, action: fleet_service.BulkAction, project_id: str) -> None:
        super().__init__()
        self.action: fleet_service.BulkAction = action
        self.project_id = project_id


def applicable(
    agents: Sequence[FleetAgentStatus] | None, *, fleet_paused: bool = False
) -> dict[str, bool]:
    """Whether a pause and a resume would act on any of a project's ``agents``: a pause on one
    with a process, a resume on one the owner paused, or on the project's ``fleet-paused``
    signal when it reads on (``fleet_paused``), which a resume clears: a signal-only pause
    from an earlier version, or one a ``--managers`` resume left on. A done agent (AS1:
    paused by auto-stop once it finished, ``FleetAgentStatus.done``) is no resume's: the
    resume leaves it (``fleet_service.DONE_LEFT``), and *Resume agents…* offered for done
    rows alone opened a dialog with nothing to resume (AS2). Both, when the agents are not
    known (``None``: no frame yet, a collapsed group's member) — the dialog reads them and
    says."""
    if agents is None:
        return {"pause": True, "resume": True}
    return {
        "pause": any(status.state in fleet_service.PROCESS_STATES for status in agents),
        "resume": fleet_paused
        or any(status.state == "paused" and not status.done for status in agents),
    }


def bulk_running(app: App[Any]) -> bool:
    """Whether a restart, stop, pause or resume of many agents runs anywhere in ``app``: one at
    a time, whoever started it (:data:`BULK_WORKER`)."""
    return any(worker.name == BULK_WORKER and not worker.is_finished for worker in app.workers)


def may_not_start(app: App[Any]) -> bool:
    """Whether a restart, stop, pause or resume of many agents may not start now, said in a
    toast: beside another (:func:`bulk_running`), or beside the *Quit…* menu's stop or restart
    of every agent, or the start's return of those the last quit stopped (``quit_menu.busy``,
    which keeps those off these). Two at once walk the same agents in the same order."""
    from aisquare.cli.ui import quit_menu  # it imports this module where it asks

    running = quit_menu.busy(app)
    if running is None:
        return False
    app.notify(
        f"{running} is still running — wait for that first",
        severity="warning",
        timeout=5,
        markup=False,
    )
    return True


def count_words(count: int, *, managers_only: bool, dead: int = 0) -> str:
    """``4 managers``, ``1 agent``, ``3 agents (2 running, 1 dead)``: what the confirm button
    names, with how many died when any did (#38)."""
    noun = "manager" if managers_only else "agent"
    words = f"{count} {noun}{'' if count == 1 else 's'}"
    return f"{words} ({count - dead} running, {dead} dead)" if dead else words


def exit_words(plan: fleet_service.BulkPlan | None) -> str:
    """What a stop or a pause types into the agents ``plan`` acts on, asked of the service
    (``fleet_service.exit_command_for``, what ``fleet stop`` types into each): the one command
    they all share, or :data:`OWN_EXIT` when theirs differ, none is acted on or the plan is
    not read yet. The dialog spelled ``/exit`` for every agent (tester of #58, seq 10298)."""
    if plan is None:
        return OWN_EXIT
    commands = {fleet_service.exit_command_for(row.agent) for row in plan.targets}
    return commands.pop() if len(commands) == 1 else OWN_EXIT


def about_text(action: fleet_service.BulkAction, plan: fleet_service.BulkPlan | None) -> str:
    """What ``action`` does to the agents ``plan`` acts on (:data:`ABOUT`), its exit command
    theirs (:func:`exit_words`)."""
    return ABOUT[action].replace("{exit}", exit_words(plan)).replace("{exited}", icons.EXITED_ICON)


def plan_text(plan: fleet_service.BulkPlan) -> Text:
    """The dialog's list: each project's name, then ``label · role · state`` per agent.

    The rows the action leaves are listed dim with why (an exited agent, the session
    asq runs in); "nothing to restart" heads the list when no row is acted on. A resume
    that is not the owner's (asq run in an agent's window, ``BulkPlan.owners``) lists each
    paused row as refused, with the owner's refusal, never as one that will be resumed. Every
    name is data, appended as text and never as markup.
    """
    text = Text()
    if not plan.targets and plan.acts:  # a resume with no agent paused: the signal alone
        named = [project_name(p) for p in plan.projects if p.id in plan.fleet_paused]
        text.append(f"{NO_AGENT_PAUSED} ", style="bold")
        text.append(", ".join(named) + "\n", style="bold")
    elif not plan.targets:
        text.append(f"nothing to {plan.action}\n", style="bold")
    shown: str | None = None
    for row in plan.rows:
        if row.project.id != shown:
            shown = row.project.id
            text.append(("\n" if text else "") + project_name(row.project) + "\n", style="bold")
        left = row.skip is not None or row.refused is not None
        text.append("  ", style="dim" if left else "")
        text.append_text(row_text(plan.action, row))
        text.append("\n")
    for project, why in plan.unread:
        text.append(f"\n{unread_text(project, why)}\n")
    text.rstrip()
    return text


def row_text(action: fleet_service.BulkAction, row: fleet_service.BulkRow) -> Text:
    """``coder-30 · coder · ▶ working``, and what ``action`` does to it or why it leaves it: one
    row of :func:`plan_text`, and the label of its checkbox in :class:`ConfirmBulk`. A row the
    action leaves (skipped, or refused) is dim. Every name is data, and the agent's own: a question
    that ends or changes agents says label and role as the fleet has them, whatever the person
    calls the roles (NT1)."""
    agent, state = row.agent, row.status.state
    chip, chip_style = STATE_CHIP.get(state, ("·", "dim"))
    line = Text()
    line.append(f"{agent.label} · {agent.role} · ")
    line.append(f"{chip} {state}", style=chip_style)
    if row.skip is not None:
        line.append(f" — left: {row.skip}")
        line.stylize("dim")
    elif row.refused is not None:
        line.append(f" — refused: {row.refused}")
        line.stylize("dim")
    elif action == "resume" and row.closes is not None:
        line.append(f" — {row.closes}: {WILL_END}")
    elif action == "resume":
        line.append(f" — {WILL_RESUME}")
    elif row.dead and action == "restart":
        # Apart from the running ones (#38): its exit, and that it comes back.
        code = fleet_service.exit_code_of(row.status)
        exit_code = f" ({code})" if code is not None else ""
        line.append(f"{exit_code} — {WILL_START}")
    return line


def unread_text(project: ProjectInfo, why: str) -> str:
    """A project whose agents the plan could not list, and why: nothing is done there."""
    return f"⚠ {project_name(project)}: its agents could not be read — {why}"


def picked_plan(plan: fleet_service.BulkPlan, chosen: Collection[str]) -> fleet_service.BulkPlan:
    """``plan`` as a person picked from it: each agent it would act on whose row id is not in
    ``chosen`` is skipped as :data:`~aisquare.services.fleet.NOT_CHOSEN`, so ``bulk`` reports it
    and acts on it not; every other row is as the plan read it."""
    rows = tuple(
        replace(row, skip=fleet_service.NOT_CHOSEN)
        if row.skip is None and row.refused is None and row.agent.id not in chosen
        else row
        for row in plan.rows
    )
    return replace(plan, rows=rows)


SHORT_ROWS = 30
"""Below this many rows the dialog's about text is cut to one line (the whole of it is its
tooltip), so an 80x24 terminal still lists several agents above Confirm and Cancel."""


class PickRow(Checkbox):
    """One agent the action would act on, ticked to act on it — or *Select all* above them
    (``row`` is ``None``). Space toggles it, Enter confirms the dialog, ↑ and ↓ go to the row
    above and below; PgUp, PgDn, Home and End scroll the list."""

    BINDINGS: ClassVar = [
        Binding("enter", "screen.confirm_bulk", "confirm", show=False),
        Binding("up", "screen.move_pick(-1)", show=False),
        Binding("down", "screen.move_pick(1)", show=False),
    ]

    def __init__(
        self,
        label: Text,
        row: fleet_service.BulkRow | None,
        *,
        id: str | None = None,
        classes: str = "bulk-pick",
    ) -> None:
        super().__init__(label, True, id=id, classes=classes)
        self.row = row


class ConfirmBulk(ModalScreen[fleet_service.BulkPlan | None]):
    """ "Restart every running agent?" — the agents it would act on, each a ticked checkbox,
    *Select all* above them, Confirm and Cancel.

    Answers the plan it showed when confirmed, the agents unticked in it skipped as
    :data:`~aisquare.services.fleet.NOT_CHOSEN` (:func:`picked_plan`), ``None`` on Cancel or
    Escape. Confirm names how many are picked, is greyed until the plan is read, and stays
    greyed while it would act on nobody. It is a :class:`GuardedButton`: the dialog opens
    where *Restart all…* was clicked, and a second click that reaches it before the dialog is
    painted is not a confirmation; one after it is, at once. ``project`` keeps it to that
    project's agents (a card's *Pause agents*), its title naming it. The agents the plan
    leaves (exited, refused, the session asq runs in) are listed dim with why, and cannot be
    ticked. *Select all (3 of 5)* is ticked while every agent is; ticking it ticks them all,
    and unticking it unticks them all.

    The keys (R17, the pick-list): ↑ and ↓ move between the checkboxes, *Select all* first,
    from a button too, and the list scrolls as the focus moves; Space ticks or unticks the
    focused one, and Enter confirms from any of them. PgUp PgDn, Home and End scroll the list,
    and Tab still reaches Confirm and Cancel, a focused one showing the one band Cancel shows
    (SMOKE12 O2 of #113: a focused Confirm drew its label orange on a dark band). Twenty rows
    high, a longer list scrolls; a keyboard user never confirms agents they could not read (r37
    finding 6 of #113). Below :data:`SHORT_ROWS` rows the about text is one line.
    """

    CSS = """
    ConfirmBulk { align: center middle; }
    ConfirmBulk #bulk-box {
        width: 72; max-width: 92%; height: auto; max-height: 90%; border: heavy $error;
        background: $surface; padding: 1 2;
    }
    ConfirmBulk #bulk-box.restart, ConfirmBulk #bulk-box.pause, ConfirmBulk #bulk-box.resume {
        border: heavy $warning;
    }
    ConfirmBulk #bulk-title { height: auto; text-style: bold; }
    ConfirmBulk #bulk-about { height: auto; color: $text-muted; margin-bottom: 1; }
    ConfirmBulk #bulk-about.-short { height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    ConfirmBulk #bulk-scroll { height: auto; max-height: 20; margin-top: 1; }
    ConfirmBulk #bulk-list { height: auto; }
    ConfirmBulk .bulk-project { height: 1; text-style: bold; }
    ConfirmBulk .bulk-project.-later { margin-top: 1; }
    ConfirmBulk .bulk-left { height: auto; padding-left: 5; }
    ConfirmBulk PickRow {
        border: none; height: 1; padding: 0 1; width: 100%; background: transparent;
    }
    ConfirmBulk PickRow:focus { text-style: bold reverse; }
    ConfirmBulk #bulk-buttons { height: auto; margin-top: 1; align: right middle; }
    ConfirmBulk #bulk-buttons Button { margin-left: 2; }
    ConfirmBulk #bulk-buttons Button:focus { color: $button-foreground; text-style: bold reverse; }
    """
    BINDINGS: ClassVar = [
        ("escape", "cancel_bulk", "cancel"),
        Binding("up", "move_pick(-1)", show=False),
        Binding("down", "move_pick(1)", show=False),
        *(
            Binding(key, f"scroll_list('{key}')", show=False)
            for key in ("pageup", "pagedown", "home", "end")
        ),
    ]

    def __init__(
        self, action: fleet_service.BulkAction, project: ProjectInfo | None = None
    ) -> None:
        super().__init__()
        self.action: fleet_service.BulkAction = action
        self.project = project
        self.plan: fleet_service.BulkPlan | None = None
        """What the dialog read when it opened: every row, managers and teams alike."""
        self.failed: str | None = None
        self.picks: list[PickRow] = []
        """One checkbox per agent the plan acts on, in the list's order (not *Select all*)."""

    def heading(self) -> str:
        """What the dialog asks: of every project, or of ``project`` by its name."""
        if self.project is not None and self.action in PROJECT_TITLE:
            return PROJECT_TITLE[self.action].format(name=project_name(self.project))
        return TITLE[self.action]

    def compose(self) -> ComposeResult:
        verb = VERB[self.action]
        with Vertical(id="bulk-box", classes=self.action):
            yield Static(Text(self.heading()), id="bulk-title")
            yield Static(Text(about_text(self.action, None)), id="bulk-about")
            select_all = PickRow(Text("Select all"), None, id="bulk-all", classes="")
            select_all.display = False  # until the plan is read, and with nobody to pick
            yield select_all
            listing = VerticalScroll(id="bulk-scroll")
            # Scrolled by the focus moving through its checkboxes and by the dialog's keys,
            # never a stop of Tab's itself: it drew no focus, and an Enter there did nothing
            # (SMOKE12 O2).
            listing.can_focus = False
            with listing, Vertical(id="bulk-list"):
                yield Static(Text("reading the fleet…", style="dim"), classes="bulk-note")
            with Horizontal(id="bulk-buttons"):
                yield GuardedButton(
                    verb,
                    id="bulk-confirm",
                    variant="error" if self.action == "stop" else "warning",
                    disabled=True,
                )
                yield Button("Cancel", id="bulk-cancel")

    def on_mount(self) -> None:
        self.query_one("#bulk-cancel", Button).focus()
        self._fit()
        action = self.action
        scope = [self.project] if self.project is not None else None
        self.run_worker(
            lambda: fleet_service.bulk_plan(action, projects=scope),
            name=PLAN_WORKER,
            group=PLAN_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    def on_resize(self, event: events.Resize) -> None:
        self._fit()

    def _fit(self) -> None:
        """The about text on one line below :data:`SHORT_ROWS` rows, the whole of it its
        tooltip: an 80x24 terminal keeps several agents in sight above the buttons."""
        about = self.query_one("#bulk-about", Static)
        short = self.app.size.height < SHORT_ROWS
        about.set_class(short, "-short")
        about.tooltip = str(about.content) if short else None

    @on(Worker.StateChanged)
    async def _plan_read(self, event: Worker.StateChanged) -> None:
        if event.worker.name != PLAN_WORKER:
            return
        if event.state is WorkerState.SUCCESS and isinstance(
            event.worker.result, fleet_service.BulkPlan
        ):
            self.plan = event.worker.result
        elif event.state is WorkerState.ERROR:
            self.failed = f"could not read the fleet: {event.worker.error}"
        else:
            return
        await self._list()
        self._count()

    async def _list(self) -> None:
        """The plan as rows: each project's name, then a checkbox per agent it acts on, and the
        rows it leaves dim with why. Read once, when the dialog opens."""
        listing = self.query_one("#bulk-list", Vertical)
        await listing.remove_children()
        plan = self.plan
        if plan is None:
            note = self.failed or "reading the fleet…"
            await listing.mount(Static(Text(note, style="dim"), classes="bulk-note"))
            return
        widgets: list[Widget] = []
        if not plan.targets and plan.acts:  # a resume with no agent paused: the signal alone
            named = [project_name(p) for p in plan.projects if p.id in plan.fleet_paused]
            words = f"{NO_AGENT_PAUSED} "
            widgets.append(
                Static(Text(words + ", ".join(named), style="bold"), classes="bulk-note")
            )
        elif not plan.targets:
            widgets.append(
                Static(Text(f"nothing to {plan.action}", style="bold"), classes="bulk-note")
            )
        shown: str | None = None
        self.picks = []
        for row in plan.rows:
            if row.project.id != shown:
                later = shown is not None
                shown = row.project.id
                widgets.append(
                    Static(
                        Text(project_name(row.project)),
                        classes="bulk-project -later" if later else "bulk-project",
                    )
                )
            if row.skip is None and row.refused is None:
                pick = PickRow(row_text(plan.action, row), row)
                self.picks.append(pick)
                widgets.append(pick)
            else:
                widgets.append(Static(row_text(plan.action, row), classes="bulk-left"))
        for project, why in plan.unread:
            widgets.append(Static(Text(unread_text(project, why)), classes="bulk-note"))
        await listing.mount_all(widgets)
        self.query_one("#bulk-all", PickRow).display = bool(self.picks)

    @property
    def chosen(self) -> set[str]:
        """The row ids of the agents ticked now."""
        return {pick.row.agent.id for pick in self.picks if pick.value and pick.row is not None}

    def shown(self) -> fleet_service.BulkPlan | None:
        """The plan as picked now (:func:`picked_plan`): what Confirm answers."""
        if self.plan is None:
            return None
        return picked_plan(self.plan, self.chosen)

    @on(Checkbox.Changed, "#bulk-all")
    def _all_changed(self, event: Checkbox.Changed) -> None:
        """*Select all* ticked or unticked by the person: every agent follows. Its own change
        when a row's tick made it agree (:meth:`_count`) is not one: nothing more moves."""
        event.stop()
        if event.value == (len(self.chosen) == len(self.picks)):
            return
        for pick in self.picks:
            pick.value = event.value

    @on(Checkbox.Changed, ".bulk-pick")
    def _pick_changed(self, event: Checkbox.Changed) -> None:
        event.stop()
        self._count()

    def _count(self) -> None:
        """*Select all*'s tick and count, the about text and Confirm, for what is picked now."""
        confirm = self.query_one("#bulk-confirm", Button)
        plan = self.shown()
        # The agents picked: what each is sent.
        self.query_one("#bulk-about", Static).update(Text(about_text(self.action, plan)))
        self._fit()
        if plan is None:
            confirm.disabled = True
            return
        picked, total = len(self.chosen), len(self.picks)
        select_all = self.query_one("#bulk-all", PickRow)
        select_all.value = picked == total
        select_all.label = Text(f"Select all ({picked} of {total})")
        if total == 0 and plan.acts:  # a resume of the signal alone
            confirm.label = LIFT_THE_PAUSE
            confirm.refresh(layout=True)
            confirm.disabled = False
            return
        # Running and dead apart for a restart (#38); every agent a resume acts on is paused.
        dead = sum(1 for row in plan.targets if row.dead) if self.action == "restart" else 0
        verb = VERB[self.action]
        confirm.label = (
            f"{verb} {count_words(picked, managers_only=plan.managers_only, dead=dead)}"
            if picked
            else verb
        )
        # A new label is not a layout change in Textual, so the button kept the width it was
        # laid out at, for "Restart" while the plan was read: "Restart 2 managers" read
        # "Restart 2" (tester-pr266-ui, real UI).
        confirm.refresh(layout=True)
        confirm.disabled = picked == 0

    @on(Button.Pressed, "#bulk-confirm")
    def _confirm(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_confirm_bulk()

    def action_confirm_bulk(self) -> None:
        """Confirm, a press or Enter on a checkbox: the plan as picked, when it does anything
        and Confirm is not greyed (nobody picked)."""
        plan = self.shown()
        if self.query_one("#bulk-confirm", Button).disabled or plan is None or not plan.acts:
            return
        self.dismiss(plan)

    @on(Button.Pressed, "#bulk-cancel")
    def _cancel(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(None)

    def action_cancel_bulk(self) -> None:
        self.dismiss(None)

    def action_move_pick(self, step: int) -> None:
        """↑ or ↓: the checkbox above or below the focused one, *Select all* first; from a
        button, *Select all* (↓) or the last agent (↑). With nobody to pick, the list scrolls."""
        if not self.picks:
            self.action_scroll_list("down" if step > 0 else "up")
            return
        boxes: list[Widget] = [self.query_one("#bulk-all", PickRow), *self.picks]
        focused = self.focused
        if focused in boxes:
            index = max(0, min(len(boxes) - 1, boxes.index(focused) + step))
        else:
            index = 0 if step > 0 else len(boxes) - 1
        boxes[index].focus()

    def action_scroll_list(self, key: str) -> None:
        """Scroll the list by ``key`` (a binding's), at once, with the focus left where it is."""
        listing = self.query_one("#bulk-scroll", VerticalScroll)
        scroll = {
            "up": listing.scroll_up,
            "down": listing.scroll_down,
            "pageup": listing.scroll_page_up,
            "pagedown": listing.scroll_page_down,
            "home": listing.scroll_home,
            "end": listing.scroll_end,
        }[key]
        scroll(animate=False)


def named(receipt: fleet_service.BulkReceipt) -> str:
    """``coder-1 (alpha)``: the receipt's agent by its label, as an error names one: the words
    after it are the service's, which say the label too."""
    return agent_name(receipt.agent.label, receipt.project)


def named_as_shown(receipt: fleet_service.BulkReceipt) -> str:
    """``Kid 1 (alpha)``: the receipt's agent as every other toast names one."""
    return agent_name(names.shown_as(receipt.agent), receipt.project)


def agent_toast(node: Widget | App[Any], receipt: fleet_service.BulkReceipt, action: str) -> None:
    """One agent's toast, as it is done, from ``node``; a skip is named in the summary instead.

    A restart or a resume is told as the agent view's own restart is, through
    :class:`AgentRestarted`: the shell says it and moves the view to the new row only from the
    replaced row's view, still on screen. From Settings ▸ Fleet or a card's menu, that is
    never, unless the user went there meanwhile.
    """
    result = receipt.result
    if receipt.held is not None:
        return  # a person's restart, held (AD1): said plainly once the run is done
    if receipt.asked is not None:
        return  # waits for the person's answer: asked once the run is done
    if receipt.planned:
        return  # the question said that it is left, and why; the summary says it again
    if receipt.outcome == "failed":
        node.notify(
            f"could not {action} {named(receipt)}: {receipt.why}",
            severity="error",
            timeout=8,
            markup=False,
        )
    elif isinstance(result, fleet_service.RestartReceipt):
        node.post_message(AgentRestarted(result))
    elif isinstance(result, fleet_service.StopReceipt):
        said = f"{icons.PAUSED_ICON} paused" if action == "pause" else "✓ stopped"
        node.notify(f"{said} {named_as_shown(receipt)}", timeout=5, markup=False)
        if result.release_failed:
            node.notify(
                f"claims: {result.release_failed}", severity="warning", timeout=8, markup=False
            )


def report_toast(node: Widget | App[Any], event: Worker.StateChanged, action: str) -> None:
    """The summing-up toast once a :data:`BULK_WORKER` is done, from ``node``: the report's
    summary (:func:`summary_text`), or why it could not run (a pause signal that could not be
    set refuses it before any agent is touched)."""
    report = event.worker.result
    if event.state is WorkerState.SUCCESS and isinstance(report, fleet_service.BulkReport):
        # The held restarts (AD1) are no failure of the run's: said plainly, never in red.
        shown = said(report)
        failed = bool(shown.of("failed") or shown.unread)
        node.notify(
            summary_text(report),
            severity="error" if failed else ("information" if shown.ok else "warning"),
            timeout=12
            if not shown.ok or shown.of("skipped") or held_restarts(report) or asked_starts(report)
            else 6,
            markup=False,
        )
    elif event.state is WorkerState.ERROR:
        node.notify(
            f"could not {action} the agents: {event.worker.error}",
            severity="error",
            timeout=8,
            markup=False,
        )


def said(report: fleet_service.BulkReport) -> fleet_service.BulkReport:
    """``report`` without the agents the person unticked in the pick-list: leaving them was
    their choice, so they are neither counted as skipped nor listed (0.10.2: the toast listed
    each one as skipped, with the reason that it was not picked). Nor the restarts auto
    admission held (AD1), nor those that wait for the person's answer about the project's own
    code: those are said apart, in a person's words (:func:`not_started_said`)."""
    return replace(
        report,
        receipts=tuple(
            receipt
            for receipt in report.receipts
            if not (receipt.outcome == "skipped" and receipt.why == fleet_service.NOT_CHOSEN)
            and receipt.held is None
            and receipt.asked is None
        ),
    )


def held_restarts(report: fleet_service.BulkReport) -> list[fleet_service.BulkReceipt]:
    """The restarts of a person's *Restart all…* auto admission held (AD1), in order."""
    return [receipt for receipt in report.receipts if receipt.held is not None]


def asked_starts(report: fleet_service.BulkReport) -> list[fleet_service.BulkReceipt]:
    """The restarts and resumes that wait for the person's answer about a project's own code."""
    return [receipt for receipt in report.receipts if receipt.asked is not None]


def ask_and_start_the_rest(
    app: App[Any],
    report: fleet_service.BulkReport,
    plan: fleet_service.BulkPlan | None,
    run: Callable[[fleet_service.BulkPlan, fleet_service.PersonsPress], object],
    otherwise: Callable[[], object] | None = None,
) -> bool:
    """Whether ``report`` holds a start that waits for the person's answer about a project's own
    code: then asked, one project at a time, and with the answer every start ``plan`` could not
    make is made again (``run``): the ones auto admission held too, whose hold is read afresh.
    *Cancel* leaves them (``otherwise``)."""
    first = next((receipt.asked for receipt in asked_starts(report)), None)
    if first is None or plan is None:
        return False
    left = {receipt.agent.id for receipt in (*asked_starts(report), *held_restarts(report))}
    only = replace(plan, rows=tuple(row for row in plan.rows if row.agent.id in left))

    def _run_the_rest(press: fleet_service.PersonsPress) -> None:
        if not may_not_start(app):
            run(only, press)

    ask_and_press_again(app, first, _run_the_rest, cancelled=otherwise)
    return True


def not_started_said(receipts: Sequence[fleet_service.BulkReceipt]) -> str:
    """Which agents were not started, by name: ``Not started: coder-4 (alpha) and coder-5
    (alpha).``"""
    held = [named_as_shown(receipt) for receipt in receipts]
    listed = held[0] if len(held) == 1 else f"{', '.join(held[:-1])} and {held[-1]}"
    return f"Not started: {listed}."


def summary_text(report: fleet_service.BulkReport) -> str:
    """``restarted 4 · skipped 1 · failed 0``, then who was skipped and who failed, and why.
    An agent the person unticked is not in it (:func:`said`)."""
    not_started, waiting = held_restarts(report), asked_starts(report)
    report = said(report)
    parts = [report.summary()]
    first = not_started[0].held if not_started else None
    if first is not None:
        parts.append(f"{first.headline} {not_started_said(not_started)}")
    if waiting:
        parts.append(f"rlx asks you about their project first. {not_started_said(waiting)}")
    if report.signals:
        word = "projects paused" if report.action == "pause" else "projects no longer paused"
        parts.append(f"{word}: " + ", ".join(project_name(project) for project in report.signals))
    if report.kept:
        kept = [f"{project_name(project)} ({left} still paused)" for project, left in report.kept]
        parts.append("projects still paused: " + ", ".join(kept))
    parts.extend(fleet_service.copy_said(receipt) for receipt in report.copies)
    skipped = [f"{named(r)} — {r.why}" for r in report.of("skipped")]
    failed = [f"{named(r)} — {r.why}" for r in report.of("failed")]
    unread = [f"{project_name(project)} — {why}" for project, why in report.unread]
    if skipped:
        parts.append("skipped: " + "; ".join(skipped))
    if failed:
        parts.append("failed: " + "; ".join(failed))
    if unread:
        parts.append("not read: " + "; ".join(unread))
    return "\n".join(parts)
