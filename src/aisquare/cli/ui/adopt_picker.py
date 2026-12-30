"""*Adopt a conversation…*: ``fleet adopt --list`` as a picker, on the Accounts page (#290).

The conversations no fleet agent owns, every agent's, newest first, as ``services.adopt.recent``
reads them (off the UI thread, before this opens). One a live process still holds, or whose
directory is no onboarded project, is listed with why and cannot be picked: adopting it would
only be refused. Enter on one answers its session id, which the page adopts in a worker; Esc
answers ``None``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option
from textual.worker import Worker, WorkerState

from aisquare.cli.ui import names
from aisquare.cli.ui.busy_hold import offer_spawn_anyway
from aisquare.cli.ui.project_code import ask_and_press_again
from aisquare.core.agent_adapters import recorded_adapter
from aisquare.models import AdoptableConversation
from aisquare.services import adopt as adopt_service
from aisquare.services import fleet as fleet_service


def _ago(now: datetime, then: datetime) -> str:
    seconds = max(int((now - then).total_seconds()), 0)
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def _agent_label(conversation: AdoptableConversation) -> str:
    adapter = recorded_adapter(conversation.agent)
    return adapter.label if adapter is not None else conversation.agent


def _program(conversation: AdoptableConversation) -> str:
    """The program a holder of ``conversation`` runs: ``claude``, as 0.9.2 said it."""
    adapter = recorded_adapter(conversation.agent)
    return adapter.binary if adapter is not None else conversation.agent


def agents_named(conversations: Sequence[AdoptableConversation]) -> bool:
    """Whether the rows name their agent: only where it tells them apart, with more than one
    agent's conversations listed, as ``fleet adopt --list`` does (review r28 of #113, n5).
    One agent's read as 0.9.2's did (C1 of #120)."""
    return len({conversation.agent for conversation in conversations}) > 1


def conversation_text(
    conversation: AdoptableConversation, now: datetime, *, named: bool = False
) -> Text:
    """One row: short id, the agent when ``named`` (:func:`agents_named`), account,
    directory, age; the first prompt under it; why it cannot be adopted, when it cannot. A
    Text, never markup: every field is the user's."""
    agent = _agent_label(conversation) if named else _program(conversation)
    text = Text(conversation.session_id[:8], style="bold")
    shown = f"  {agent}" if named else ""
    text.append(f"{shown}  {conversation.account}  {conversation.cwd or '—'}  ")
    text.append(_ago(now, conversation.last_activity), style="dim")
    if conversation.first_prompt:
        text.append(f"\n  {conversation.first_prompt}", style="dim")
    if conversation.held_by is not None:
        text.append(f"\n  a {agent} still runs it (pid {conversation.held_by})", style="yellow")
    elif conversation.project_id is None:
        text.append("\n  its directory is no onboarded project", style="yellow")
    return text


def adoptable(conversation: AdoptableConversation) -> bool:
    """Whether adopting it could succeed: nothing holds it and a project holds its directory."""
    return conversation.held_by is None and conversation.project_id is not None


class AdoptPicker(ModalScreen[str | None]):
    """Pick a conversation to bring under the fleet; answers its session id or ``None``."""

    CSS = """
    AdoptPicker { align: center middle; }
    #adoptbox { width: 90%; max-width: 110; height: auto; max-height: 80%;
                border: heavy $accent; background: $surface; padding: 1; }
    #adopthint { height: auto; color: $text-muted; }
    #adoptlist { height: auto; max-height: 24; }
    """
    BINDINGS: ClassVar = [("escape", "close_picker", "close")]

    def __init__(self, conversations: Sequence[AdoptableConversation], now: datetime) -> None:
        super().__init__()
        self._conversations = list(conversations)
        self._now = now

    def compose(self) -> ComposeResult:
        with Vertical(id="adoptbox"):
            hint = (
                "adopt a conversation into the fleet — ↑/↓ then Enter · Esc cancels"
                if self._conversations
                else "no conversation outside the fleet on the accounts rlx knows · Esc"
            )
            yield Static(hint, id="adopthint")
            yield OptionList(id="adoptlist")

    def on_mount(self) -> None:
        picker = self.query_one("#adoptlist", OptionList)
        named = agents_named(self._conversations)
        for conversation in self._conversations:
            picker.add_option(
                Option(
                    conversation_text(conversation, self._now, named=named),
                    id=conversation.session_id,
                    disabled=not adoptable(conversation),
                )
            )
        picker.focus()

    @on(OptionList.OptionSelected, "#adoptlist")
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_close_picker(self) -> None:
        self.dismiss(None)


ADOPT_LIST_WORKER = "adopt-list"
"""Reads the conversations *Adopt a conversation…* offers (``services.adopt.recent``): a read
the shell's hand-over waits out (``app._waited_reads``)."""
ADOPT_WORKER = "adopt-conversation"
"""Adopts the one picked (``services.adopt.adopt``): a fleet spawn, so a writer a quit refuses
beside (``app._writing_workers``)."""
ADOPT_VIA = "rlx app: Adopt a conversation"
"""Where a person's *Adopt* came from, as ``admission.jsonl`` logs a *Spawn anyway* over auto
admission's hold of it (AD1)."""

Say = Callable[[str, str], None]
"""How a flow tells the person what happened: its text, and a tone, ``dim`` (under way), ``ok``
or ``error``, as the Accounts page's notice line takes them."""


class AdoptFlow:
    """*Adopt a conversation…*, the Accounts page's button: the conversations read off the UI
    thread, :class:`AdoptPicker`, the one picked adopted on a worker, and what each step says.
    (The sidebar's ``+`` no longer offers it: the owner's sandbox feedback F on 0.10.2.)

    ``node`` runs the two workers and hands their ends to the flow from its
    ``on_worker_state_changed`` (:meth:`adoption_answered`); ``say`` tells the person
    (:data:`Say`)."""

    def __init__(self, node: Widget, say: Say) -> None:
        self.node = node
        # Every name here is one no other function has: tests/test_config_writes_stay_in_the_cli.py
        # ties a call to every function of its name (``say`` is a captain command, and a thread's
        # ``.start()`` reached a method of this flow named ``start``).
        self.report_adoption = say
        self._adopting: str | None = None
        """The session id the adopt running now (or last) was pressed for."""

    def begin_adoption(self) -> None:
        """``fleet adopt --list`` as a picker: read off the UI thread, then shown."""
        self.node.run_worker(
            lambda: adopt_service.recent(),
            name=ADOPT_LIST_WORKER,
            group=ADOPT_LIST_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    def adoption_answered(self, worker: Worker[Any], state: WorkerState) -> bool:
        """Deal with ``worker``'s end when it is one of the flow's; ``True`` when it was."""
        if worker.name == ADOPT_LIST_WORKER:
            if state is WorkerState.SUCCESS and isinstance(worker.result, list):
                picker = AdoptPicker(worker.result, datetime.now(tz=UTC))
                self.node.app.push_screen(picker, self._adopt_conversation_picked)
            elif state is WorkerState.ERROR:
                self.report_adoption(
                    f"✗ the conversations could not be read: {worker.error}", "error"
                )
            return True
        if worker.name == ADOPT_WORKER:
            receipt = worker.result
            if state is WorkerState.SUCCESS and isinstance(receipt, fleet_service.SpawnReceipt):
                agent = receipt.agent
                self.report_adoption(
                    f"✓ adopted {(agent.session_id or '')[:8]} as {names.shown_as(agent)}: it runs "
                    "in the fleet now, on its project's card in the sidebar",
                    "ok",
                )
            elif state is WorkerState.ERROR and isinstance(worker.error, fleet_service.BusyHeld):
                # Auto admission held the person's press (AD1): plain words, Spawn anyway.
                held, session_id = worker.error, self._adopting or ""
                self.report_adoption(f"{held.headline} Nothing was adopted.", "dim")
                offer_spawn_anyway(
                    self.node.app,
                    held,
                    f"Nothing was adopted: {session_id[:8]} is as it was.",
                    ADOPT_VIA,
                    lambda press: self._adopt_conversation_pressed(session_id, press),
                )
            elif state is WorkerState.ERROR and isinstance(
                worker.error, fleet_service.ProjectAsked
            ):
                asked_of = self._adopting or ""
                self.report_adoption(f"Nothing was adopted: {asked_of[:8]} is as it was.", "dim")
                ask_and_press_again(
                    self.node.app,
                    worker.error,
                    lambda press: self._adopt_conversation_pressed(asked_of, press),
                )
            elif state is WorkerState.ERROR:
                self.report_adoption(f"✗ {worker.error}", "error")
            return True
        return False

    def _adopt_conversation_picked(self, session_id: str | None) -> None:
        if session_id is None:
            return
        self._adopt_conversation_pressed(session_id, fleet_service.PersonsPress(via=ADOPT_VIA))

    def _adopt_conversation_pressed(
        self, session_id: str, press: fleet_service.PersonsPress
    ) -> None:
        """Adopt ``session_id`` on a worker, as the person's ``press`` (``fleet.PersonsPress``,
        AD1): auto admission reads the machine afresh, and a hold comes back in their words."""
        self._adopting = session_id
        self.report_adoption(f"adopting {session_id[:8]}…", "dim")
        self.node.run_worker(
            lambda: adopt_service.adopt(session_id, press=press),
            name=ADOPT_WORKER,
            group=ADOPT_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )
