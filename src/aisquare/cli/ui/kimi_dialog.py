"""The Accounts page's Kimi box, ``accounts add --kimi`` as a box: *+ Add account*'s ▾, Kimi
Code, and a Kimi row's *Replace key* (#106; *+ Add Kimi account* before).

A Claude Code account that runs on a Kimi Code subscription (``services.kimi_slots``): the
Kimi Code Console key, typed hidden, the region (found by trying both when left on *Find it*)
and the model the slot pins. *Add* checks the key with Kimi off the UI thread and makes the
slot; a key Kimi refuses keeps the box open with Kimi's answer, and nothing is added.

While a Kimi account exists, the box first asks what the key is for, in words: *Replace the
key of account N*, one choice per Kimi account, or *Add another Kimi account*. Nothing is
chosen for the human: a key typed for a new account must not replace a working one's, nor a
rotated key make a second account. Choosing an account shows its region and model, which
its re-key keeps unless they are changed here (R1 S2: the 1M pin was dropped). The key is
held in the field alone until the add: never shown, logged or kept here.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Select, Static
from textual.worker import Worker, WorkerState

from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_kimi
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.models import ClaudeAccountStatus
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import kimi_slots

FIND_REGION = "find"
"""The region pick that tries both regions (``check_key`` with no region)."""

ADD_ANOTHER = "new"
"""The *What this key is for* pick that adds an account beside the Kimi ones there are."""

REGION_CHOICES: tuple[tuple[str, str], ...] = (
    ("Region: find it", FIND_REGION),
    ("Region: global (kimi.ai)", "global"),
    ("Region: China (kimi.com)", "china"),
)
MODEL_CHOICES: tuple[tuple[str, str], ...] = (
    ("Model: K3.1 Pro · 256K", provider_core.DEFAULT_MODEL),
    ("Model: K3.1 Pro · 1M (Pro+)", provider_core.LONG_CONTEXT_MODEL),
)
"""Each says what it picks, with no label above it: the box, with *What this key is for*
and a line of Kimi's answer, fits an 80x24 terminal (*Find it* tries kimi.ai, then kimi.com)."""
ADD_WORKER = "kimi-add"

_CSS = """
KimiAddScreen { align: center middle; }
KimiAddScreen > Vertical { width: 78; max-width: 94%; height: auto; max-height: 100%;
                           overflow-y: auto; border: heavy $accent;
                           background: $surface; padding: 0 1; }
KimiAddScreen .picker-header { height: auto; padding: 1 0 0 0; }
KimiAddScreen .kimi-label { height: 1; margin-top: 1; color: $text-muted; }
KimiAddScreen .kimi-pins { height: auto; margin-top: 1; }
KimiAddScreen .kimi-pins Select { width: 1fr; }
KimiAddScreen #kimi-status { height: auto; }
KimiAddScreen #kimi-status.-refused { color: $text-error; }
KimiAddScreen .picker-buttons { height: auto; align-horizontal: right; padding: 1 0 0 0; }
KimiAddScreen .picker-buttons Button { margin-left: 2; min-width: 10; }
"""


@dataclass(frozen=True)
class KimiSlot:
    """A Kimi account the box can re-key: its number, what the page calls it, its pins."""

    slot: int
    label: str
    region: str
    model: str

    @property
    def words(self) -> str:
        named = "" if self.label == core.default_label(self.slot) else f" ({self.label})"
        return f"Replace the key of account {self.slot}{named} · {self.region} · {self.model}"


def kimi_slots_listed(statuses: Sequence[ClaudeAccountStatus]) -> list[KimiSlot]:
    """The Kimi accounts among an overview's rows (their ``provider``), lowest first."""
    found = [
        KimiSlot(status.account.slot, status.label, provider.region, provider.model)
        for status in statuses
        if (provider := status.provider) is not None and provider.name == provider_core.KIMI
    ]
    return sorted(found, key=lambda one: one.slot)


def kimi_slots_on_disk() -> list[KimiSlot]:
    """The Kimi accounts there are, read from their markers: for a page with no overview yet."""
    return [
        KimiSlot(account.slot, core.label(account), found.region, found.model)
        for account in kimi_slots.kimi_accounts()
        if (found := provider_core.provider_of(account)) is not None
    ]


class KimiAddScreen(ModalScreen["kimi_slots.KimiAdded | None"]):
    """What the key is for (when a Kimi account exists), the key, the region, the model,
    *Add* and *Cancel*. Answers the :class:`KimiAdded` of a key Kimi took, or ``None`` at
    Cancel or Escape. ``existing`` is the Kimi accounts there are (:func:`kimi_slots_listed`),
    read from disk when not given. ``replacing`` is the slot of one of them whose key is to be
    replaced, an Accounts row's *Replace key* (#106): the box opens chosen on it, its region and
    model shown, the key field focused."""

    DEFAULT_CSS = _CSS
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]
    AUTO_FOCUS = "#kimi-key"

    def __init__(
        self, existing: Sequence[KimiSlot] | None = None, *, replacing: int | None = None
    ) -> None:
        super().__init__()
        self._adding: Worker[Any] | None = None
        self._existing = list(kimi_slots_on_disk() if existing is None else existing)
        self._replacing = next((one for one in self._existing if one.slot == replacing), None)

    def compose(self) -> ComposeResult:
        intro = Text()
        if self._existing:
            intro.append("Add a Kimi account, or replace one's key", style="bold")
            intro.append(
                "\nChecked with Kimi first, then kept in that account's folder alone.",
                style="dim",
            )
        else:
            intro.append("Add a Kimi account", style="bold")
            intro.append(
                "\nA Claude Code account that runs on your Kimi Code subscription. Paste the "
                "key from the Kimi Code Console (kimi.ai/code/console or kimi.com/code/console). "
                "It is checked with Kimi first, then kept in the new account's folder alone.",
                style="dim",
            )
        with Vertical():
            yield Static(intro, classes="picker-header")
            if self._existing:  # its prompt is its label: the box fits 80x24 with it
                target: Select[str] = Select(
                    [
                        *((one.words, str(one.slot)) for one in self._existing),
                        ("Add another Kimi account", ADD_ANOTHER),
                    ],
                    prompt="Choose: replace an account's key, or add another",
                    allow_blank=True,
                    id="kimi-target",
                )
                if self._replacing is not None:  # a row's Replace key: that account, chosen
                    target.value = str(self._replacing.slot)
                yield target
            yield Static("Kimi Code key", classes="kimi-label")
            yield Input(
                placeholder="sk-kimi-… (from the Kimi Code Console)", password=True, id="kimi-key"
            )
            # Side by side: with *What this key is for* above, one under the other the box
            # passed 24 rows and *Add* fell off an 80x24 terminal.
            replacing = self._replacing
            with Horizontal(classes="kimi-pins"):
                yield Select(
                    REGION_CHOICES,
                    value=replacing.region if replacing is not None else FIND_REGION,
                    allow_blank=False,
                    id="kimi-region",
                )
                yield Select(
                    MODEL_CHOICES,
                    value=replacing.model if replacing is not None else provider_core.DEFAULT_MODEL,
                    allow_blank=False,
                    id="kimi-model",
                )
            yield Static("", id="kimi-status")
            with Horizontal(classes="picker-buttons"):
                yield Button("Add", id="kimi-add", variant="primary")
                yield Button("Cancel", id="kimi-cancel")

    def on_mount(self) -> None:
        self.query_one("#kimi-status", Static).display = False
        if self._existing and self._replacing is None:  # what the key is for comes first
            self.call_after_refresh(self.query_one("#kimi-target", Select).focus)

    @on(Select.Changed, "#kimi-target")
    def _target_changed(self, event: Select.Changed) -> None:
        """An account chosen shows its region and model (kept unless changed here); *Add
        another* the new account's defaults."""
        event.stop()
        chosen = self._chosen(event.value)
        region = self.query_one("#kimi-region", Select)
        model = self.query_one("#kimi-model", Select)
        region.value = chosen.region if chosen is not None else FIND_REGION
        model.value = chosen.model if chosen is not None else provider_core.DEFAULT_MODEL
        self.query_one("#kimi-status", Static).display = False

    def _chosen(self, value: object) -> KimiSlot | None:
        return next((one for one in self._existing if str(one.slot) == value), None)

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
        slot: str | None = None
        if self._existing:
            choice = self.query_one("#kimi-target", Select)
            target = choice.value
            if choice.is_blank():
                self._say("Choose what this key is for first.", refused=True)
                return
            slot = None if target == ADD_ANOTHER else str(target)
        key = self.query_one("#kimi-key", Input).value
        if not key.strip():
            self._say("Paste the key from the Kimi Code Console first.", refused=True)
            return
        region_pick = self.query_one("#kimi-region", Select).value
        region = None if region_pick in (FIND_REGION, Select.NULL) else str(region_pick)
        model = str(self.query_one("#kimi-model", Select).value)
        self._say("Checking the key with Kimi…")
        self.query_one("#kimi-add", Button).disabled = True
        self._adding = self.run_worker(
            lambda: kimi_slots.add(key, region=region, model=model, slot=slot, new=slot is None),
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
            self._say(f"✗ {failure_words(event.worker.error)}", refused=True)

    def _say(self, text: str, *, refused: bool = False) -> None:
        """``text`` on the box's status line: a refusal in the theme's own error ink (its CSS's
        ``$text-error``), anything else dim. Never a colour of its own, which no theme follows:
        it was ``bold red`` on every one (K1R of #824, MINOR 7)."""
        status = self.query_one("#kimi-status", Static)
        status.set_class(refused, "-refused")
        status.update(Text(text, style="" if refused else "dim"))
        status.display = True


def failure_words(error: BaseException | None) -> str:
    """What the box says of a failed add: the service's own words for what it knows (a key
    Kimi refused, a plan without Kimi Code, Kimi out of reach, no Claude Code), the error's for
    anything else."""
    if isinstance(error, kimi_slots.KeyRejected | kimi_slots.NoKimiCode):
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
    for note in added.notes:
        line += f" — {note}"
    return line
