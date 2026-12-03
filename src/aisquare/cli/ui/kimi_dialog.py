"""The Accounts page's *+ Add Kimi account*: ``accounts add --kimi`` as a box.

A Claude Code account that runs on a Kimi Code subscription (``services.kimi_slots``): the
Kimi Code Console key, typed hidden, the region (found by trying both when left on *Find it*)
and the model the slot pins. *Add* checks the key with Kimi off the UI thread and makes the
slot; a key Kimi refuses keeps the box open with Kimi's answer, and nothing is added. Typed
again while a Kimi account exists, the key replaces that account's in place, as the command
does. The key is held in the field alone until the add: never shown, logged or kept here.
"""

from __future__ import annotations

from typing import Any, ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Select, Static
from textual.worker import Worker, WorkerState

from aisquare.core.agent_adapters import claude_kimi
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import kimi_slots

FIND_REGION = "find"
"""The region pick that tries both regions (``check_key`` with no region)."""

REGION_CHOICES: tuple[tuple[str, str], ...] = (
    ("Find it (try kimi.ai, then kimi.com)", FIND_REGION),
    ("Global (kimi.ai)", "global"),
    ("China (kimi.com)", "china"),
)
MODEL_CHOICES: tuple[tuple[str, str], ...] = (
    ("K3.1 Pro (256K context)", provider_core.DEFAULT_MODEL),
    ("K3.1 Pro 1M context (Pro plans and up)", provider_core.LONG_CONTEXT_MODEL),
)
ADD_WORKER = "kimi-add"

_CSS = """
KimiAddScreen { align: center middle; }
KimiAddScreen > Vertical { width: 78; max-width: 94%; height: auto; border: heavy $accent;
                           background: $surface; padding: 0 1; }
KimiAddScreen .picker-header { height: auto; padding: 1 0 0 0; }
KimiAddScreen .kimi-label { height: 1; margin-top: 1; color: $text-muted; }
KimiAddScreen #kimi-status { height: auto; margin-top: 1; }
KimiAddScreen .picker-buttons { height: auto; align-horizontal: right; padding: 1 0; }
KimiAddScreen .picker-buttons Button { margin-left: 2; min-width: 10; }
"""


class KimiAddScreen(ModalScreen["kimi_slots.KimiAdded | None"]):
    """The key, the region, the model, *Add* and *Cancel*. Answers the :class:`KimiAdded` of
    a key Kimi took, or ``None`` at Cancel or Escape."""

    DEFAULT_CSS = _CSS
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]
    AUTO_FOCUS = "#kimi-key"

    def __init__(self) -> None:
        super().__init__()
        self._adding: Worker[Any] | None = None

    def compose(self) -> ComposeResult:
        intro = Text()
        intro.append("Add a Kimi account", style="bold")
        intro.append(
            "\nA Claude Code account that runs on your Kimi Code subscription. Paste the key "
            "from the Kimi Code Console (kimi.ai/code/console or kimi.com/code/console). It "
            "is checked with Kimi first, then kept in the new account's folder alone.",
            style="dim",
        )
        with Vertical():
            yield Static(intro, classes="picker-header")
            yield Static("Kimi Code key", classes="kimi-label")
            yield Input(placeholder="sk-kimi-…", password=True, id="kimi-key")
            yield Static("Region", classes="kimi-label")
            yield Select(REGION_CHOICES, value=FIND_REGION, allow_blank=False, id="kimi-region")
            yield Static("Model", classes="kimi-label")
            yield Select(
                MODEL_CHOICES,
                value=provider_core.DEFAULT_MODEL,
                allow_blank=False,
                id="kimi-model",
            )
            yield Static("", id="kimi-status")
            with Horizontal(classes="picker-buttons"):
                yield Button("Add", id="kimi-add", variant="primary")
                yield Button("Cancel", id="kimi-cancel")

    def on_mount(self) -> None:
        self.query_one("#kimi-status", Static).display = False

    @on(Input.Submitted, "#kimi-key")
    def _submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.add()

    @on(Button.Pressed, "#kimi-add")
    def _add_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.add()

    @on(Button.Pressed, "#kimi-cancel")
    def _cancel_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_cancel()

    def action_cancel(self) -> None:
        if self._adding is not None and not self._adding.is_finished:
            return  # the slot may be half made: the add finishes, or takes it away, first
        self.dismiss(None)

    def add(self) -> None:
        """Check the key with Kimi and make (or refresh) the slot, off the UI thread."""
        if self._adding is not None and not self._adding.is_finished:
            return
        key = self.query_one("#kimi-key", Input).value
        if not key.strip():
            self._say("Paste the key from the Kimi Code Console first.", "bold red")
            return
        region_pick = self.query_one("#kimi-region", Select).value
        region = None if region_pick in (FIND_REGION, Select.BLANK) else str(region_pick)
        model = str(self.query_one("#kimi-model", Select).value)
        self._say("Checking the key with Kimi…", "dim")
        self.query_one("#kimi-add", Button).disabled = True
        self._adding = self.run_worker(
            lambda: kimi_slots.add(key, region=region, model=model),
            name=ADD_WORKER,
            group=ADD_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is not self._adding:
            return
        if event.state is WorkerState.SUCCESS:
            self.dismiss(event.worker.result)
        elif event.state in (WorkerState.ERROR, WorkerState.CANCELLED):
            self.query_one("#kimi-add", Button).disabled = False
            self._say(f"✗ {failure_words(event.worker.error)}", "bold red")

    def _say(self, text: str, style: str) -> None:
        status = self.query_one("#kimi-status", Static)
        status.update(Text(text, style=style))
        status.display = True


def failure_words(error: BaseException | None) -> str:
    """What the box says of a failed add: the service's own words for what it knows (a key
    Kimi refused, Kimi out of reach, no Claude Code), the error's for anything else."""
    if isinstance(error, kimi_slots.KeyRejected):
        return f"{error}. Nothing was added."
    if isinstance(error, accounts_service.AccountsError):
        return str(error)
    if error is None:
        return "the add was cancelled; nothing was added"
    return f"{type(error).__name__}: {error}"


def added_words(added: kimi_slots.KimiAdded) -> str:
    """The Accounts page's line once the box answered."""
    status = added.status
    provider = status.provider
    where = f" ({provider.region} · {provider.model})" if provider is not None else ""
    did = "replaced the key of" if added.refreshed else "added"
    line = f"✓ {did} Kimi account {status.account.slot}{where}"
    if not status.hooks_installed:
        line += " — rlx's hooks did not install into it"
    if not claude_kimi.auto_selectable(status.account):
        line += " · out of automatic selection until you press Enable"
    return line
