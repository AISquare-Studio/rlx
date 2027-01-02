"""The Accounts page's provider box: a Claude Code account on another provider's key, as a box.

``accounts add --kimi --slot`` and ``accounts add --ergo`` as one box each, opened from the add
button's ▾ (Kimi Code, Amazon Ergo) or a provider row's *Replace key* (#106). Both are
:class:`ProviderAddScreen`: what the key is for (while an account of that provider exists), the
key, typed hidden, the provider's own pins beside each other, a status line, *Add* and
*Cancel*. *Add* checks the key with the provider off the UI thread and makes the slot; a key
the provider refuses keeps the box open with its answer, and nothing is added.

While an account of the provider exists, the box first asks what the key is for, in words:
*Replace the key of account N*, one choice per such account, or *Add another … account*.
Nothing is chosen for the human: a key typed for a new account must not replace a working
one's, nor a rotated key make a second account. Choosing an account shows its pins, which its
re-key keeps unless they are changed here. The key is held in the field alone until the add:
never shown, logged or kept here.

Kimi's box is ``ui.kimi_dialog.KimiKeyScreen`` (its region and model). Amazon Ergo's is
:class:`ErgoAddScreen` here: the AWS Region the Bedrock API key was made in, and the inference
profile (global, or US only).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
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
from aisquare.core.agent_adapters import claude_ergo
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.models import ClaudeAccountStatus
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import ergo_slots, provider_slots

ADD_ANOTHER = "new"
"""The *What this key is for* pick that adds an account beside the ones there are."""


REGION_TITLE = "AWS Region"
"""The Region field's title, on its border: the Region the Bedrock key was made in."""
ERGO_ADD_WORKER = "ergo-add"

PROFILE_CHOICES: tuple[tuple[str, str], ...] = (
    ("Profile: global (any Region)", "global"),
    ("Profile: US only (+10%)", "us"),
)
"""Ergo's inference profiles, each saying what it picks, with no label above it (the box fits an
80x24 terminal): ``global`` serves from any commercial Region, ``us`` keeps requests in US
Regions at 10% more."""

_CSS = """
ProviderAddScreen { align: center middle; }
ProviderAddScreen > Vertical { width: 78; max-width: 94%; height: auto; max-height: 100%;
                               overflow-y: auto; border: heavy $accent;
                               background: $surface; padding: 0 1; }
ProviderAddScreen .picker-header { height: auto; padding: 1 0 0 0; }
ProviderAddScreen .provider-label { height: 1; margin-top: 1; color: $text-muted; }
ProviderAddScreen .provider-pins { height: auto; margin-top: 1; }
ProviderAddScreen .provider-pins Select { width: 1fr; }
ProviderAddScreen .provider-pins SelectCurrent Static#label { height: 1; text-wrap: nowrap;
                                                              text-overflow: ellipsis; }
ProviderAddScreen .provider-pins Input { width: 1fr; border-title-color: $text-muted; }
ProviderAddScreen .provider-status { height: auto; }
ProviderAddScreen .provider-status.-refused { color: $text-error; }
ProviderAddScreen .picker-buttons { height: auto; align-horizontal: right; padding: 1 0 0 0; }
ProviderAddScreen .picker-buttons Button { margin-left: 2; min-width: 10; }
"""


@dataclass(frozen=True)
class KeySlot:
    """An account of a provider the box can re-key: its number, what the page calls it, its
    pins (the region, and the model the slot pins: Kimi's model, Ergo's profile id)."""

    slot: int
    label: str
    region: str
    model: str

    @property
    def shown_model(self) -> str:
        """The model as the choice says it: Ergo's profile by its name (``global``)."""
        return provider_core.ergo_profile(self.model) or self.model

    @property
    def words(self) -> str:
        named = "" if self.label == core.default_label(self.slot) else f" ({self.label})"
        pinned = self.shown_model
        if provider_core.is_ergo_model(self.model):
            pinned += " profile"
        return f"Replace the key of account {self.slot}{named} · {self.region} · {pinned}"


def slots_listed(statuses: Sequence[ClaudeAccountStatus], provider: str) -> list[KeySlot]:
    """The accounts of ``provider`` among an overview's rows (their ``provider``), lowest
    first."""
    found = [
        KeySlot(status.account.slot, status.label, found.region, found.model)
        for status in statuses
        if (found := status.provider) is not None and found.name == provider
    ]
    return sorted(found, key=lambda one: one.slot)


def slots_on_disk(provider: str) -> list[KeySlot]:
    """The accounts of ``provider`` there are, read from their markers: for a page with no
    overview yet."""
    return [
        KeySlot(account.slot, core.label(account), found.region, found.model)
        for account in provider_slots.provider_accounts(provider)
        if (found := provider_core.provider_of(account)) is not None
    ]


class ProviderAddScreen(ModalScreen[Any]):
    """What the key is for (while an account of the provider exists), the key, the provider's
    pins (:meth:`pins`), *Add* and *Cancel*. Answers the ``provider_slots.Added`` of a key the
    provider took, or ``None`` at Cancel or Escape. ``existing`` is the provider's accounts
    there are (:func:`slots_listed`), read from disk when not given. ``replacing`` is the slot
    of one of them whose key is to be replaced, an Accounts row's *Replace key* (#106): the box
    opens chosen on it, its pins shown, the key field focused.

    A provider's box says its own words (the class attributes below) and its pins; every id
    is its :attr:`PREFIX`'s (``#kimi-key``, ``#ergo-key``)."""

    DEFAULT_CSS = _CSS
    SCOPED_CSS: ClassVar[bool] = False
    """Each rule starts with ``ProviderAddScreen``, the base of every provider's box: scoped,
    Textual would prefix them with each subclass's own name and none would match."""
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]

    PROVIDER: ClassVar[str] = ""
    """Its ``claude_provider.PROVIDERS`` name."""
    PREFIX: ClassVar[str] = ""
    """Every id's start: ``kimi``, ``ergo``."""
    KEY_LABEL: ClassVar[str] = ""
    KEY_PLACEHOLDER: ClassVar[str] = ""
    CHECKING: ClassVar[str] = ""
    """The status line while the key is checked."""
    NO_KEY: ClassVar[str] = ""
    """The status line for *Add* with no key typed."""
    ADDS: ClassVar[bool] = True
    """Whether the box adds an account too. ``False`` for one that only replaces the key of an
    account there is (Kimi's, since 0.10.8): its button says so, and it never makes a slot."""

    def __init__(
        self, existing: Sequence[KeySlot] | None = None, *, replacing: int | None = None
    ) -> None:
        super().__init__()
        self._adding: Worker[Any] | None = None
        self._existing = list(self.on_disk() if existing is None else existing)
        self._replacing = next((one for one in self._existing if one.slot == replacing), None)

    # --- what a provider's box says ---------------------------------------------------------

    def on_disk(self) -> list[KeySlot]:
        """The provider's accounts there are, from their markers (:func:`slots_on_disk`)."""
        return slots_on_disk(self.PROVIDER)

    @property
    def short(self) -> str:
        return provider_core.PROVIDERS[self.PROVIDER].short

    def intro(self) -> Text:
        """The box's header: what it adds, and how the key is kept."""
        raise NotImplementedError

    def pins(self, replacing: KeySlot | None) -> ComposeResult:
        """The provider's pins, side by side under the key (a new account's defaults, or
        ``replacing``'s own)."""
        raise NotImplementedError

    def show_pins(self, chosen: KeySlot | None) -> None:
        """An account chosen shows its pins (kept unless changed here); *Add another* the new
        account's defaults."""
        raise NotImplementedError

    def adding(self, key: str, slot: str | None) -> Callable[[], Any] | None:
        """The add to run off the UI thread with the pins as they are, or ``None`` when one is
        not usable (said on the status line)."""
        raise NotImplementedError

    def run_add(self, run: Callable[[], Any]) -> Worker[Any]:
        """``run`` as the provider's add worker, off the UI thread: each box names its own
        (a module constant, which ``tests/test_ui_writing_workers.py`` reads from the source)."""
        raise NotImplementedError

    # --- the box ----------------------------------------------------------------------------

    def _part_id(self, part: str) -> str:
        return f"{self.PREFIX}-{part}"

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.intro(), classes="picker-header")
            if self._existing:  # its prompt is its label: the box fits 80x24 with it
                choices = [(one.words, str(one.slot)) for one in self._existing]
                if self.ADDS:
                    choices.append((f"Add another {self.short} account", ADD_ANOTHER))
                target: Select[str] = Select(
                    choices,
                    prompt="Choose: replace an account's key, or add another"
                    if self.ADDS
                    else "Choose the account whose key to replace",
                    allow_blank=True,
                    # A row's Replace key: that account, chosen, and shown. Set after the
                    # constructor, the value took but the Select kept showing its prompt.
                    value=str(self._replacing.slot) if self._replacing is not None else Select.NULL,
                    id=self._part_id("target"),
                )
                yield target
            yield Static(self.KEY_LABEL, classes="provider-label")
            yield Input(placeholder=self.KEY_PLACEHOLDER, password=True, id=self._part_id("key"))
            # Side by side: with *What this key is for* above, one under the other the box
            # passed 24 rows and *Add* fell off an 80x24 terminal.
            with Horizontal(classes="provider-pins"):
                yield from self.pins(self._replacing)
            yield Static("", id=self._part_id("status"), classes="provider-status")
            with Horizontal(classes="picker-buttons"):
                does = "Add" if self.ADDS else "Replace"
                yield Button(does, id=self._part_id("add"), variant="primary")
                yield Button("Cancel", id=self._part_id("cancel"))

    def on_mount(self) -> None:
        self.query_one(f"#{self._part_id('status')}", Static).display = False
        if self._existing and self._replacing is None:  # what the key is for comes first
            self.call_after_refresh(self.query_one(f"#{self._part_id('target')}", Select).focus)

    @on(Select.Changed)
    def _target_changed(self, event: Select.Changed) -> None:
        if event.select.id != self._part_id("target"):
            return
        event.stop()
        self.show_pins(self._chosen(event.value))
        self.query_one(f"#{self._part_id('status')}", Static).display = False

    def _chosen(self, value: object) -> KeySlot | None:
        return next((one for one in self._existing if str(one.slot) == value), None)

    @on(Input.Submitted)
    def _submitted(self, event: Input.Submitted) -> None:
        if event.input.id != self._part_id("key"):
            return
        event.stop()
        self.add()

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        if event.button.id == self._part_id("add"):
            event.stop()
            self.add()
        elif event.button.id == self._part_id("cancel"):
            event.stop()
            self.action_cancel()

    def action_cancel(self) -> None:
        if self._adding is not None and not self._adding.is_finished:
            return  # the slot may be half made: the add finishes, or takes it away, first
        self.dismiss(None)

    def add(self) -> None:
        """Check the key with the provider and make (or refresh) the slot, off the UI thread."""
        if self._adding is not None and not self._adding.is_finished:
            return
        slot: str | None = None
        if self._existing:
            choice = self.query_one(f"#{self._part_id('target')}", Select)
            target = choice.value
            if choice.is_blank():
                self._say("Choose what this key is for first.", refused=True)
                return
            slot = None if target == ADD_ANOTHER else str(target)
        if slot is None and not self.ADDS:  # the account was removed while the page was open
            self._say("That account is gone: there is no key to replace.", refused=True)
            return
        key = self.query_one(f"#{self._part_id('key')}", Input).value
        if not key.strip():
            self._say(self.NO_KEY, refused=True)
            return
        run = self.adding(key, slot)
        if run is None:
            return
        self._say(self.CHECKING)
        self.query_one(f"#{self._part_id('add')}", Button).disabled = True
        self._adding = self.run_add(run)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is not self._adding:
            return
        if event.state is WorkerState.SUCCESS:
            self.dismiss(event.worker.result)
        elif event.state in (WorkerState.ERROR, WorkerState.CANCELLED):
            self.query_one(f"#{self._part_id('add')}", Button).disabled = False
            self._say(f"✗ {failure_words(event.worker.error, adds=self.ADDS)}", refused=True)

    def _say(self, text: str, *, refused: bool = False) -> None:
        """``text`` on the box's status line: a refusal in the theme's own error ink (its CSS's
        ``$text-error``), anything else dim. Never a colour of its own, which no theme follows:
        it was ``bold red`` on every one (K1R of #824, MINOR 7). The box keeps to its end as the
        words are laid out, so they and *Add* stay in view on a short terminal: a 403's words
        ran four lines and pushed the buttons below an 80x24 box (#146, N3).

        Anchored, not scrolled once: the layout that grows the box puts it at its end. One
        ``scroll_end`` after the next refresh read the box's old height whenever the screen ran
        it before the words' relayout reached it (a batch update open, or a slow runner's
        order), and left the words below the box at 0 of 6 rows. Any scroll of the user's, or a
        focus moving up the box, lets go of the anchor; the next words take it again. A resize
        does not: the words and *Add* stay in view, and a focused key field may scroll out."""
        status = self.query_one(f"#{self._part_id('status')}", Static)
        status.set_class(refused, "-refused")
        status.update(Text(text, style="" if refused else "dim"))
        status.display = True
        self.query_one(Vertical).anchor()


class ErgoAddScreen(ProviderAddScreen):
    """Amazon Ergo's box (``accounts add --ergo``): an Amazon Bedrock API key, typed hidden; the
    AWS Region it was made in (a key works in that Region alone) and the inference profile,
    side by side."""

    PROVIDER = provider_core.ERGO
    PREFIX = "ergo"
    AUTO_FOCUS = "#ergo-key"
    KEY_LABEL = "Amazon Bedrock API key"
    KEY_PLACEHOLDER = "ABSK… (long-term, from the Bedrock console's API keys)"
    CHECKING = "Checking the key with Amazon Bedrock…"
    NO_KEY = "Paste an Amazon Bedrock API key first."

    def intro(self) -> Text:
        intro = Text()
        if self._existing:
            intro.append("Add an Amazon Ergo account, or replace one's key", style="bold")
            intro.append(
                "\nChecked with Amazon Bedrock first, then kept in that account's folder alone.",
                style="dim",
            )
            return intro
        intro.append("Add an Amazon Ergo account", style="bold")
        intro.append(
            "\nA Claude Code account that runs on Amazon Ergo through Amazon Bedrock, paid per "
            "token on your AWS bill. Paste a Bedrock API key and name the Region it was made "
            "in. It is checked with Bedrock first (a tiny request), then kept in the new "
            "account's folder alone.",
            style="dim",
        )
        intro.append(f"\n{claude_ergo.KEY_ADVICE}", style="dim")
        return intro

    def pins(self, replacing: KeySlot | None) -> ComposeResult:
        region = Input(
            value=replacing.region if replacing is not None else provider_core.ERGO_DEFAULT_REGION,
            placeholder="AWS Region, e.g. us-west-2",
            id="ergo-region",
        )
        region.border_title = (
            REGION_TITLE  # the field starts filled in: its placeholder never shows
        )
        yield region
        profile = provider_core.ergo_profile(replacing.model) if replacing is not None else None
        yield Select(
            PROFILE_CHOICES,
            value=profile or provider_core.ERGO_DEFAULT_PROFILE,
            allow_blank=False,
            id="ergo-profile",
        )

    def show_pins(self, chosen: KeySlot | None) -> None:
        region = self.query_one("#ergo-region", Input)
        profile = self.query_one("#ergo-profile", Select)
        region.value = chosen.region if chosen is not None else provider_core.ERGO_DEFAULT_REGION
        own = provider_core.ergo_profile(chosen.model) if chosen is not None else None
        profile.value = own or provider_core.ERGO_DEFAULT_PROFILE

    def run_add(self, run: Callable[[], Any]) -> Worker[Any]:
        return self.run_worker(
            run, name=ERGO_ADD_WORKER, group=ERGO_ADD_WORKER, thread=True, exit_on_error=False
        )

    def adding(self, key: str, slot: str | None) -> Callable[[], Any] | None:
        region = self.query_one("#ergo-region", Input).value.strip().lower()
        profile = str(self.query_one("#ergo-profile", Select).value)
        misfit = provider_core.ergo_misfit(region, profile)
        if misfit is not None:  # said before any request: the Region or profile cannot serve
            self._say(f"✗ {misfit}", refused=True)
            return None
        # `ergo_slots.add` looked up at the call: a test stands in for it there.
        return lambda: ergo_slots.add(
            key, region=region, profile=profile, slot=slot, new=slot is None
        )


def failure_words(error: BaseException | None, *, adds: bool = True) -> str:
    """What a box says of a failed add: the service's own words for what it knows (a key the
    provider refused, or the plan it took the key on, the provider out of reach, no Claude
    Code, a bridge that would not start), the error's for anything else."""
    if isinstance(error, provider_slots.KeyRejected | provider_slots.PlanRefused):
        return f"{error}. Nothing was {'added' if adds else 'changed'}."
    if isinstance(error, (accounts_service.AccountsError, provider_core.ModelRefused)):
        return str(error)
    if error is None:
        return f"it was cancelled; nothing was {'added' if adds else 'changed'}"
    return f"{type(error).__name__}: {error}"


def added_words(added: provider_slots.Added) -> str:
    """The Accounts page's line once a box answered: ``✓ added Amazon Ergo (beta) account 9
    (us-west-2 · global.amazon.ergo-1.0)``, the kind as the add menu names it, a beta one's
    mark on it (reviewer-fu2's NIT 6)."""
    status = added.status
    provider = status.provider
    where = f" ({provider.region} · {provider.model})" if provider is not None else ""
    kind = provider.shown if provider is not None else provider_core.KIMI_ROW.shown
    did = "replaced the key of" if added.refreshed else "added"
    line = f"✓ {did} {kind} account {status.account.slot}{where}"
    if not status.hooks_installed:
        line += " — rlx's hooks did not install into it"
    if not core.auto_selectable(status.account):
        line += " · out of automatic selection until you press Enable"
    for note in added.notes:
        line += f" — {note}"
    return line
